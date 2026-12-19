"""Beige Slicer: local app server.

Run:  python server.py        (opens http://127.0.0.1:8075 in your browser)

Only this PC can open it. It slices with the Orca-Flashforge engine already
installed on this PC and sends prints to the printer over Wi-Fi.
"""
import base64
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

ET_ERRORS = (ParseError, BadZipFile)

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "engine"))
import connect  # noqa: E402
import import3mf  # noqa: E402
import slicer  # noqa: E402
import timing  # noqa: E402
import bedscan  # noqa: E402
from paths import DATA  # noqa: E402

VERSION = "1.5"

PORTS = range(8075, 8080)   # first free one is used; Discord knows all five
PORT = 8075
APP_DIR = ROOT / "app"
CONFIG = DATA / "config.json"  # printer IP, serial and check code; stays on this PC
PRINTERS = json.loads((ROOT / "engine" / "printers.json").read_text(encoding="utf-8"))
slicer.use_bundled(PRINTERS)  # Beige's own OrcaSlicer, when installed with it
import myprinters  # noqa: E402
import batch  # noqa: E402
import netscan  # noqa: E402
import discordlink  # noqa: E402
import watcher as watcher_mod  # noqa: E402
import startup  # noqa: E402
import k1cam  # noqa: E402
import tray as tray_mod  # noqa: E402
import plateview  # noqa: E402
from concurrent.futures import ThreadPoolExecutor  # noqa: E402
PRINTERS.update(myprinters.load())   # printers people added themselves
JOBS = {}
PROJECTS = {}  # uploaded 3MF files, sliced as they are
SCAN = [None]  # the bed scan running now, if any
LAST_SENT = {}
CLEARED = {}   # printer -> the finished file someone said was taken off the bed
DONE_STATES = {"completed", "complete", "finished", "cancel", "cancelled", "stopped"}  # the last print sent, so any window can follow its layers
MAX_UPLOAD = 300 * 1024 * 1024


CONFIG_LOCK = threading.RLock()  # a read during a write would look like "no settings" and get saved over them


def load_config():
    with CONFIG_LOCK:
        try:
            return json.loads(CONFIG.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"printer": "ad5x"}


def save_config(cfg):
    with CONFIG_LOCK:
        CONFIG.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


# One upload at a time per printer, and never a start on top of a running print.
SENDING = set()
SENDING_LOCK = threading.Lock()


def send_to(pid, pdef, printer, path, filename, start=True, **kw):
    with SENDING_LOCK:
        if pid in SENDING:
            raise connect.PrinterError("Already sending a file to this printer. Wait for it to finish.")
        SENDING.add(pid)
    try:
        if start:
            st = printer.status()
            if str(st.get("state") or "").lower() in batch.BUSY:
                raise connect.PrinterError("The printer's busy, so nothing was started. Try when it's free.")
            # No filament station there: don't ask the printer to feed from one.
            if (st.get("online") and not st.get("hasStation")
                    and (pdef.get("slots", 1) < 2 or pdef["connection"]["driver"] == "bambu")):
                kw.pop("slot", None)
        result = printer.send(path, filename, start=start, **kw)
        if start:
            CLEARED.pop(pid, None)   # a new print: the bed isn't "cleared" any more
        return result
    finally:
        with SENDING_LOCK:
            SENDING.discard(pid)


def nozzle_of(pid, cfg):
    n = cfg.get("nozzle")
    return n if n in slicer.nozzles(PRINTERS[pid]) else "0.4"


CONN_KEYS = ("ip", "serial", "checkCode", "port", "nozzle", "user")


def printer_cfg(cfg, pid):
    """This printer's own connection settings. Every printer keeps its own (so a
    batch can send to all of them); older single-printer configs are read as
    belonging to the printer that was selected."""
    own = (cfg.get("printers") or {}).get(pid)
    if own is None and pid == (cfg.get("printer") or "ad5x"):
        own = {k: cfg[k] for k in CONN_KEYS if k in cfg}
    return {**{k: v for k, v in cfg.items() if k not in CONN_KEYS and k != "printers"}, **(own or {})}


# ---------- printers that moved: routers hand out new addresses ----------
# When nothing listens at a printer's saved address any more, look for that same
# printer on the network in the background and save where it went: Flashforge by
# serial number, the others by their network name (or the only one of that model).
MOVED = {}                      # pid -> when we last went looking
LOOKING = set()                 # pids being looked for right now
SCAN_LOCK = threading.Lock()
SCAN_CACHE = [0.0, []]          # one network scan serves every printer for 30 s
TUNE_OK = {}                    # pid -> True if that Klipper printer has an M300 macro (checked once)


def _scan_cached():
    with SCAN_LOCK:
        if time.time() - SCAN_CACHE[0] > 30:
            SCAN_CACHE[:] = [time.time(), netscan.scan()]
        return SCAN_CACHE[1]


def tune_cap(pid, drv, so, mi):
    """Can this printer play the done-tune? Explicit setting wins; Bambu and Elegoo can't;
    else what the profile says; a Klipper printer with no say is known only by its M300 macro."""
    if "tune" in so:
        return bool(so["tune"])
    if drv in ("bambu", "elegoo"):
        return False
    t = (mi.get("end") or {}).get("tune")
    if t is not None:
        return bool(t)
    return bool(TUNE_OK.get(pid, False)) if drv == "moonraker" else False


def check_tune(pid, printer):
    """After a Klipper printer answered once: look (in the background) for an M300 macro."""
    if pid in TUNE_OK or not hasattr(printer, "has_macro"):
        return
    TUNE_OK[pid] = False   # claim it so we only ask once

    def look():
        try:
            TUNE_OK[pid] = bool(printer.has_macro("M300"))
        except Exception:
            TUNE_OK[pid] = False
    threading.Thread(target=look, daemon=True).start()


def maybe_relocate(pid, pdef, pc):
    """Called when a printer didn't answer. Returns True if it's being looked for."""
    driver = pdef["connection"]["driver"]
    port = int(pc.get("port") or pdef["connection"].get("default_port") or connect.driver_info(driver).get("port") or 0)
    if not port or not pc.get("ip"):
        return False
    if pid in LOOKING:
        return True
    if netscan._open(pc["ip"], port, 1.0):
        return False   # it's there: something else is wrong (say the check code)
    if time.time() - MOVED.get(pid, 0) < 300:
        return False   # looked in the last 5 minutes and didn't find it: probably switched off
    MOVED[pid] = time.time()
    LOOKING.add(pid)
    threading.Thread(target=_relocate, args=(pid, driver, dict(pc)), daemon=True).start()
    return True


def _relocate(pid, driver, pc):
    try:
        found = [f for f in _scan_cached() if f.get("driver") == driver]
        cfg = load_config()
        taken = {printer_cfg(cfg, k).get("ip") for k in PRINTERS if k != pid}
        if pc.get("serial"):
            # Flashforge and Bambu announce their serial number: that's an exact match.
            hit = [f for f in found if f.get("serial") == pc.get("serial")]
        elif pc.get("hostname"):
            hit = [f for f in found if f.get("hostname") == pc.get("hostname")]
        else:
            hit = [f for f in found if f.get("printer") == pid and f["ip"] not in taken]
        if len(hit) != 1 or hit[0]["ip"] == pc.get("ip") or hit[0]["ip"] in taken:
            return   # (never take an address another saved printer already has)
        f = hit[0]
        cfg = load_config()
        kept = {k: v for k, v in printer_cfg(cfg, pid).items() if k in CONN_KEYS or k == "hostname"}
        own = cfg.setdefault("printers", {}).setdefault(pid, kept)
        own["ip"] = f["ip"]
        if f.get("port"):
            own["port"] = str(f["port"])
        if f.get("hostname"):
            own["hostname"] = f["hostname"]
        save_config(cfg)
        MOVED.pop(pid, None)
        print(f"{pid} moved to {f['ip']}", flush=True)
    except Exception as e:
        print(f"Looking for {pid} failed: {e}", flush=True)
    finally:
        LOOKING.discard(pid)


def default_pid(cfg=None):
    """The printer you picked if it still exists, else the first ready one, else the first."""
    cfg = cfg if cfg is not None else load_config()
    if cfg.get("printer") in PRINTERS:
        return cfg["printer"]
    for k, v in PRINTERS.items():
        if v.get("ready"):
            return k
    return next(iter(PRINTERS))


def current_printer():
    cfg = load_config()
    pid = default_pid(cfg)
    return pid, PRINTERS[pid], printer_cfg(cfg, pid)


def chosen_printer(want=None):
    """The printer the page says it's showing (another window may have switched), else the selected one."""
    if want and want in PRINTERS:
        return want, PRINTERS[want], printer_cfg(load_config(), want)
    return current_printer()


def configured_printers():
    """Printers with a connection set up: [(pid, pdef, cfg)]."""
    cfg = load_config()
    out = []
    for pid, pdef in PRINTERS.items():
        pc = printer_cfg(cfg, pid)
        drv = pdef["connection"]["driver"]
        if pdef.get("ready") and (drv == "none" or pc.get("ip")):
            out.append((pid, pdef, pc))
    return out


WATCHER = watcher_mod.Watcher(configured_printers, connect)   # posts to Discord when linked


def leftover_job_hint(printer, err):
    """The AD5X says "busy" while its screen still shows the last job as
    cancelled or finished. Say what to tap instead of just "busy"."""
    # The text below is Flashforge-specific, so other printers just get the plain error.
    if not isinstance(printer, connect.Flashforge):
        return str(err)
    try:
        state = printer.status().get("state")
    except Exception:
        return str(err)
    if state in ("cancel", "cancelled"):
        return "The printer's screen is still showing the cancelled print. Tap OK on the printer to clear it, then try again."
    if state in ("completed", "complete"):
        return "The printer's screen is still showing the finished print. Tap Done on the printer to clear it, then try again."
    return str(err)


# File names: a 5-digit number that counts up, then a short description (up to 8
# characters), e.g. 00042_keycaps.gcode. Nobody needs "New+keycaps+slim+design+no+need+support".
_FILLER = {"new", "design", "no", "need", "support", "supports", "slim", "the", "and", "a", "an", "of", "by",
           "for", "with", "v1", "v2", "v3", "final", "model", "print", "printable", "remix", "fixed", "plate",
           "copy", "stl", "3mf", "easy", "free", "simple", "version", "xxs", "xxxs", "xs"}
_FILE_LOCK = threading.Lock()


def short_desc(name):
    base = re.sub(r"\.(stl|3mf|obj|gcode)$", "", name or "", flags=re.I)
    words = [w for w in re.split(r"[^A-Za-z0-9]+", base) if w]
    keep = [w for w in words if w.lower() not in _FILLER and not w.isdigit() and not re.fullmatch(r"v?\d+(\.\d+)*", w.lower())]
    # The longest of the first few real words says the most ("xxxs whistle by" -> whistle).
    pick = max(keep[:3], key=len) if keep else (words[0] if words else "model")
    return pick.lower()[:8] or "model"


def file_name(name):
    """00042_keycaps.gcode: the next number (kept in the config) plus a short description."""
    if (name or "").startswith("timing."):
        return "timing.gcode"   # Beige's own timing slices don't use up a number
    with _FILE_LOCK:
        cfg = load_config()
        n = int(cfg.get("file_no") or 0) % 99999 + 1
        cfg["file_no"] = n
        save_config(cfg)
    return f"{n:05d}_{short_desc(name)}.gcode"


def clean_file_name(name):
    """A name typed by hand: letters, numbers, - and _, up to 40 characters, ending .gcode."""
    base = re.sub(r"\.gcode$", "", (name or "").strip(), flags=re.I)
    base = re.sub(r"\.{2,}", ".", re.sub(r"[^A-Za-z0-9._-]+", "_", base)).strip("._")[:40].rstrip("._-")
    return (base or "model") + ".gcode"


def safe_name(name):
    base = re.sub(r"\.(stl|3mf|obj)$", "", name or "model", flags=re.I)
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._") or "model"
    # Short names read better on the printer's screen.
    return (base[:30].rstrip("._-") or "model") + ".gcode"



def drop_unsupported_start(pid, pdef, pc, settings):
    """One rule: if this printer can't park or play a tune, don't ask it to."""
    start = settings.get("start")
    if not isinstance(start, dict) or not (start.get("tune") or start.get("park")):
        return
    drv = pdef["connection"]["driver"]
    so = pdef.get("start_options") or {}
    try:
        mi = slicer.machine_info(pdef) or {}
    except Exception:
        mi = {}
    start = dict(start)
    if not tune_cap(pid, drv, so, mi):
        start.pop("tune", None)
    if not (bool((mi.get("end") or {}).get("park")) or bool(so.get("park_end"))):
        start.pop("park", None)
    settings["start"] = start


def to_heads(pdef, parts, materials, tool_slots):
    """One rule for every printer: the slot you pick is the one it prints from, and
    it's written into the G-code itself (T0 = slot 1 ... T3 = slot 4). So a U1, a
    Klipper toolchanger, an AD5X or a G-code file saved to USB all agree. Flashforge
    also gets the same choice when the job is sent (materialMappings, toolId = slot).
    Each part goes on its picked slot, with that slot's material."""
    n = pdef.get("slots", 1)
    if not tool_slots or n < 2:
        return parts, materials
    heads = [int(h) for h in tool_slots]
    remapped = [materials[0]] * n
    for t, h in enumerate(heads):
        if 0 <= h < n and t < len(materials):
            remapped[h] = materials[t]
    parts = [(stl, heads[t] if t < len(heads) and 0 <= heads[t] < n else t) for stl, t in parts]
    return parts, remapped


class Handler(BaseHTTPRequestHandler):
    server_version = "BeigeSlicer/" + VERSION

    def log_message(self, fmt, *args):
        sys.stderr.write("  " + fmt % args + "\n")

    # Only answer pages opened from this PC (stops other websites poking the printer).
    def _allowed(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            self._json({"error": "Open the app at http://127.0.0.1:%d" % PORT}, 403)
            return False
        origin = self.headers.get("Origin")
        # Same address and port as this app: another program's page on localhost is "another site" too.
        if origin and urlparse(origin).netloc != self.headers.get("Host"):
            self._json({"error": "Requests from other sites are blocked."}, 403)
            return False
        return True

    def _json(self, data, code=200):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_UPLOAD:
            raise ValueError("That file is too big (over 300 MB).")
        return self.rfile.read(n) if n else b""

    def _json_body(self):
        raw = self._body()
        return json.loads(raw.decode() or "{}")

    # ------------------------------------------------------------ GET
    def do_GET(self):
        if not self._allowed():
            return
        url = urlparse(self.path)
        p = url.path
        try:
            if p == "/api/info":
                return self._info()
            if p == "/api/ping":
                LAST_PING[0] = time.time()
                return self._json({"ok": True})
            if p == "/api/hello":    # how a second copy tells Beige from some other program on this port
                return self._json({"app": "beige-slicer", "version": VERSION})
            if p == "/discord/callback":
                return self._discord_callback(parse_qs(url.query))
            if p == "/api/discord":
                return self._discord_status()
            if p == "/api/camera.jpg":
                pid, pdef, cfg = current_printer()
                printer = connect.connect(pdef, cfg)
                img = printer.snapshot() if hasattr(printer, "snapshot") else None
                if not img:
                    return self._json({"error": "No picture from the printer's camera."}, 404)
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(img)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(img)
                return
            if p == "/api/fleet":
                return self._fleet()
            if p == "/api/status":
                return self._status()
            if p == "/api/myprinters/find":
                return self._json({"printers": myprinters.find()})
            if p == "/api/myprinters/options":
                q = parse_qs(url.query)
                return self._json(myprinters.options(q["app"][0], q["machine"][0]))
            if p == "/api/bedscan":
                return self._json({"scan": SCAN[0].view() if SCAN[0] else None, "history": bedscan.load()})
            if p == "/api/bedmap":
                return self._bedmap()
            m = re.fullmatch(r"/api/job/([0-9a-f]{12})/gcode", p)
            if m:
                return self._download(m.group(1))
            return self._static(p)
        except Exception as e:  # keep the server up whatever happens
            return self._json({"error": str(e)}, 500)

    def _static(self, p):
        rel = "index.html" if p in ("/", "") else p.lstrip("/")
        f = (APP_DIR / rel).resolve()
        if APP_DIR.resolve() not in f.parents or not f.is_file():
            self.send_error(404)
            return
        types = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css",
                 ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png",
                 ".woff2": "font/woff2", ".ico": "image/x-icon", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
        data = f.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", types.get(f.suffix, "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _info(self):
        pid, _, cfg = current_printer()
        printers = []
        allcfg = load_config()
        for k, v in PRINTERS.items():
            pc = printer_cfg(allcfg, k)
            drv, so = v["connection"]["driver"], v.get("start_options") or {}
            info = connect.driver_info(drv)
            try:
                mi = slicer.machine_info(slicer.for_nozzle(v, nozzle_of(k, pc))) or {}
            except Exception:
                mi = {}
            printers.append({"id": k, "label": v["label"], "ready": v.get("ready", False), "note": v.get("note"),
                             "bed": v["bed"], "slots": v["slots"], "problems": slicer.check(v),
                             "fields": v["connection"].get("fields") or info.get("fields") or [],
                             "labels": info.get("labels") or {}, "placeholders": info.get("placeholders") or {},
                             "geom": {g: mi[g] for g in ("origin", "size", "printable", "keepout", "tower", "prime_line", "max_z") if g in mi},
                             "limits": mi.get("limits") or {},
                             "help": v["connection"].get("help"),
                             "materials": list(v["slicer"]["filaments"].keys()),
                             "nozzles": slicer.nozzles(v), "tested": v.get("tested"),
                             "custom": bool(v.get("custom")), "from": v.get("from"),
                             "driver": drv, "experimental": bool(info.get("experimental")),
                             # What this printer can do, so the app hides options it can't use.
                             "caps": {"quick_bed": bool(so.get("quick_mesh")), "bed_skip": drv in ("flashforge", "bambu"),
                                      "flow": drv in ("flashforge", "bambu"),
                                      "park": bool((mi.get("end") or {}).get("park")) or bool(so.get("park_end")),
                                      "tune": tune_cap(k, drv, so, mi),
                                      "bed_scan": drv == "flashforge", "bed_map": drv in ("flashforge", "moonraker"),
                                      "station": drv in ("flashforge", "bambu")},
                             "connection": {"ip": pc.get("ip", ""), "serial": pc.get("serial", ""),
                                            "port": pc.get("port", ""), "user": pc.get("user", ""),
                                            "hasCheckCode": bool(pc.get("checkCode")), "nozzle": nozzle_of(k, pc)}})
        self._json({"printer": pid, "printers": printers, "version": VERSION,
                    "nozzle": nozzle_of(pid, cfg),
                    "timing": timing.model(pid, PRINTERS[pid]),
                    "connection": {"ip": cfg.get("ip", ""), "serial": cfg.get("serial", ""),
                                   "port": cfg.get("port", ""), "user": cfg.get("user", ""),
                                   "hasCheckCode": bool(cfg.get("checkCode"))}})

    def _status(self):
        pid, pdef, cfg = chosen_printer((parse_qs(urlparse(self.path).query).get("printer") or [None])[0])
        try:
            printer = connect.connect(pdef, cfg)
            st = printer.status()
            if pdef["connection"]["driver"] == "moonraker":
                check_tune(pid, printer)
            if LAST_SENT.get("job") in JOBS and JOBS[LAST_SENT["job"]]["printer"] == pid:
                st["sentJob"] = LAST_SENT
            return self._json(st)
        except connect.PrinterError as e:
            if maybe_relocate(pid, pdef, cfg):
                return self._json({"online": False, "looking": True,
                                   "error": "It isn't at its saved address any more. Looking for it on the network…"})
            return self._json({"online": False, "error": str(e)})

    def _fleet(self):
        """Every set-up printer's status at once, for the printer dialog."""
        def one(item):
            pid, pdef, pc = item
            row = {"printer": pid, "label": pdef["label"], "driver": pdef["connection"]["driver"]}
            if row["driver"] == "none":
                return {**row, "online": False, "state": "no connection"}
            try:
                printer = connect.connect(pdef, pc)
                st = printer.status()
                if row["driver"] == "moonraker":
                    check_tune(pid, printer)
                row = {**row, **{k: st.get(k) for k in ("online", "state", "progress", "file", "nozzle", "bed")}}
                # Finished or cancelled and nobody has said the bed is clear yet.
                if str(st.get("state") or "").lower() in batch.BUSY:
                    CLEARED.pop(pid, None)   # printing again, maybe the same file name
                done = str(st.get("state") or "").lower() in DONE_STATES
                row["needsClear"] = done and CLEARED.get(pid) != (st.get("file") or "")
                return row
            except Exception as e:
                if maybe_relocate(pid, pdef, pc):
                    return {**row, "online": False, "looking": True,
                            "error": "It isn't at its saved address any more. Looking for it on the network…"}
                return {**row, "online": False, "error": str(e)}
        with ThreadPoolExecutor(8) as ex:
            return self._json({"printers": list(ex.map(one, configured_printers()))})

    def _download(self, job_id):
        job = JOBS.get(job_id)
        if not job:
            return self._json({"error": "That sliced file is gone. Slice again."}, 404)
        data = Path(job["gcode"]).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/x-gcode")
        self.send_header("Content-Disposition", f'attachment; filename="{job["filename"]}"')
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    # ------------------------------------------------------------ POST
    def do_POST(self):
        if not self._allowed():
            return
        url = urlparse(self.path)
        p = url.path
        try:
            if p == "/api/config":
                return self._config()
            if p == "/api/discover":
                ip = self._json_body().get("ip") if int(self.headers.get("Content-Length") or 0) else None
                if ip:
                    return self._json({"printers": [connect.find_flashforge_at(ip)]})
                return self._json({"printers": connect.discover_flashforge()})
            if p == "/api/scan":
                cfg = load_config()
                setup = {printer_cfg(cfg, pid).get("ip"): pid for pid in PRINTERS}
                found = netscan.scan()
                for f in found:
                    f["setup"] = setup.get(f["ip"])
                    f["experimental"] = bool(connect.driver_info(f.get("driver")).get("experimental"))
                    f["label"] = PRINTERS[f["printer"]]["label"] if f.get("printer") in PRINTERS else None
                return self._json({"printers": found})
            if p == "/api/batch/plan":
                return self._batch_plan(parse_qs(url.query))
            if p == "/api/batch/send":
                return self._batch_send()
            if p == "/api/slice":
                return self._slice(parse_qs(url.query))
            if p == "/api/import3mf":
                return self._import3mf()
            m = re.fullmatch(r"/api/job/([0-9a-f]{12})/send", p)
            if m:
                return self._send(m.group(1))
            m = re.fullmatch(r"/api/job/([0-9a-f]{12})/name", p)
            if m:
                job = JOBS.get(m.group(1))
                if not job:
                    raise ValueError("That sliced file is gone. Slice again.")
                job["filename"] = clean_file_name(self._json_body().get("filename"))
                return self._json({"filename": job["filename"]})
            if p == "/api/webrtc":
                body = self._json_body()
                pid, pdef, cfg = current_printer()
                printer = connect.connect(pdef, cfg)
                if not hasattr(printer, "webrtc"):
                    raise ValueError("This printer has no live camera.")
                return self._json({"answer": printer.webrtc(body["offer"])})
            if p == "/api/clear":
                return self._clear()
            if p == "/api/control":
                return self._control()
            if p == "/api/myprinters/add":
                b = self._json_body()
                entry = myprinters.build(b.get("app"), b.get("machine"), b.get("process"),
                                         b.get("driver") or "moonraker", (b.get("label") or "").strip() or None)
                pid = myprinters.add(entry)
                PRINTERS[pid] = entry
                cfg = load_config()
                cfg["printer"] = pid
                save_config(cfg)
                return self._json({"ok": True, "id": pid, "printer": entry})
            if p == "/api/myprinters/remove":
                pid = self._json_body().get("id")
                if pid in PRINTERS and PRINTERS[pid].get("custom") and myprinters.remove(pid):
                    PRINTERS.pop(pid, None)
                    cfg = load_config()
                    (cfg.get("printers") or {}).pop(pid, None)
                    if cfg.get("printer") == pid:
                        cfg["printer"] = default_pid(cfg)
                    save_config(cfg)
                    return self._json({"ok": True})
                return self._json({"error": "That isn't one of your added printers."}, 400)
            if p == "/api/bedscan":
                return self._bedscan()
            if p == "/api/open":
                return self._open()
            if p.startswith("/api/discord/"):
                return self._discord_post(p.rsplit("/", 1)[-1])
            return self._json({"error": "Unknown request"}, 404)
        except connect.PrinterError as e:
            return self._json({"error": str(e)}, 502)
        except (ValueError, RuntimeError) as e:
            return self._json({"error": str(e)}, 400)
        except Exception as e:
            return self._json({"error": f"Something went wrong: {e}"}, 500)

    def _config(self):
        body = self._json_body()
        if body.get("printer") and body["printer"] not in PRINTERS:
            raise ValueError("That printer isn't here any more. Reload the page.")
        port = str(body.get("port") or "").strip()
        if port and not (port.isdigit() and 0 < int(port) < 65536):
            raise ValueError("The port is just a number, like 7125.")
        cfg = load_config()
        # Move an old single-printer config into the per-printer list first.
        cfg.setdefault("printers", {})
        old = cfg.get("printer") or "ad5x"
        if old not in cfg["printers"] and any(k in cfg for k in CONN_KEYS):
            cfg["printers"][old] = {k: cfg[k] for k in CONN_KEYS if k in cfg}
        for k in CONN_KEYS:
            cfg.pop(k, None)
        # Settings can be saved for any printer; "select" also makes it the one you print on.
        if body.get("printer") in PRINTERS and body.get("select", True):
            cfg["printer"] = body["printer"]
        pid = body["printer"] if body.get("printer") in PRINTERS else (
            default_pid(cfg))
        own = cfg["printers"].setdefault(pid, {})
        for k in ("ip", "serial", "port"):
            if k in body:
                own[k] = str(body[k]).strip()
        if "user" in body:
            if str(body["user"] or "").strip():
                own["user"] = str(body["user"]).strip()
            else:
                own.pop("user", None)   # blank clears it
        if "hostname" in body:
            if body["hostname"]:
                own["hostname"] = str(body["hostname"]).strip()
            else:
                own.pop("hostname", None)   # typed by hand: the old name may not fit
        MOVED.pop(pid, None)   # new details: look again straight away if needed
        if body.get("nozzle"):
            n = f"{float(body['nozzle']):g}"
            if n in slicer.nozzles(PRINTERS[pid]):
                own["nozzle"] = n
        if body.get("checkCode"):  # blank means keep the saved one
            own["checkCode"] = str(body["checkCode"]).strip()
        save_config(cfg)
        return self._json({"ok": True})

    def _slice(self, q):
        pid, pdef, cfg = current_printer()
        # ?printer=id slices for another set-up printer (timing a split between printers).
        other = (q.get("printer") or [None])[0]
        if other and other != pid and other in PRINTERS:
            pid, pdef, cfg = other, PRINTERS[other], printer_cfg(load_config(), other)
        pdef = slicer.for_nozzle(pdef, nozzle_of(pid, cfg))
        settings = json.loads(base64.b64decode(self.headers.get("X-Settings") or "e30=").decode())
        body = self._body()
        layout = self.headers.get("X-Parts")
        if layout:
            # Several STLs back to back: [{"bytes": n, "tool": 0-based colour}, ...]
            parts, at = [], 0
            for entry in json.loads(base64.b64decode(layout).decode()):
                n = int(entry["bytes"])
                parts.append((body[at:at + n], int(entry["tool"])))
                at += n
            if at != len(body):
                raise ValueError("The model upload was cut short. Try again.")
        else:
            parts = [(body, 0)]
        if not settings.get("project") and any(len(stl) < 84 for stl, _ in parts):
            raise ValueError("No model was sent.")
        materials = settings.get("materials") or [settings.get("filament_type")]
        if not settings.get("project"):
            parts, materials = to_heads(pdef, parts, materials, settings.get("tool_slots"))
        drop_unsupported_start(pid, pdef, cfg, settings)
        name = (q.get("name") or ["model.stl"])[0]
        project = None
        if settings.get("project"):
            project = PROJECTS.get(settings["project"])
            if not project:
                raise ValueError("That 3MF is no longer loaded. Open it again.")
        workdir = slicer.new_workdir()
        extra_notes = []
        if project and settings.get("tool_slots") and pdef.get("slots", 1) > 1:
            # Same rule as a plain model: the slot you picked for each colour is the one
            # it prints from, so move the file's colours (and painted areas) there.
            heads = [int(h) for h in settings["tool_slots"]]
            _, materials = to_heads(pdef, [], materials, heads)
            try:
                moved = Path(workdir) / "remapped.3mf"
                import3mf.remap_tools(project, moved, {t: h for t, h in enumerate(heads)})
                project = str(moved)
            except Exception:
                extra_notes.append("Couldn't move this file's colours to your slots, so it uses the file's own order.")
        result = slicer.slice_parts(pdef, [] if project else parts, settings, materials, workdir,
                                    project=project, scale=float(settings.get("scale") or 1))
        result["notes"] = list(result.get("notes") or []) + extra_notes
        thumb = None
        if self.headers.get("X-Thumb"):
            try:
                thumb = base64.b64decode(self.headers["X-Thumb"])
                slicer.add_thumbnail(result["gcode"], thumb, 140, 110)
            except (ValueError, OSError):
                thumb = None
        job_id = uuid.uuid4().hex[:12]
        st = result["stats"]
        JOBS[job_id] = {"gcode": result["gcode"], "filename": file_name(name), "printer": pid,
                        "start": settings.get("start") or {}, "est_print": st.get("time"),
                        "bed_temp": st.get("bed_temp"), "grams": st.get("grams"),
                        "goal": settings.get("goal"), "thumb": thumb}
        return self._json({"job": job_id, "filename": JOBS[job_id]["filename"], "printer": pid,
                           "stats": result["stats"], "notes": result["notes"]})

    def _import3mf(self):
        data = self._body()
        try:
            model = import3mf.read_3mf(data)
        except (KeyError, *ET_ERRORS) as e:
            raise ValueError(f"Couldn't read this 3MF ({e}).")
        pid = uuid.uuid4().hex[:12]
        path = Path(slicer.new_workdir()) / "project.3mf"
        path.write_bytes(data)
        PROJECTS[pid] = str(path)
        return self._json({
            "project": pid, "painted": model["painted"],
            "paint_tools": model.get("paint_tools", []),
            "colors": model["colors"], "notes": model["notes"],
            "objects": model["objects"],
            "parts": [{"name": p["name"], "tool": p["tool"], "object": p["object"],
                       "positions": base64.b64encode(p["positions"].tobytes()).decode()} for p in model["parts"]],
        })

    # ------------------------------------------------------------ batch
    def _batch_plan(self, q):
        """Slice one model for several printers, splitting N copies between them."""
        base = json.loads(base64.b64decode(self.headers.get("X-Settings") or "e30=").decode())
        stl = self._body()
        if len(stl) < 84:
            raise ValueError("No model was sent.")
        total = max(1, min(int(base.get("batch_total") or 1), 500))
        want = base.get("batch_printers") or []
        name = (q.get("name") or ["model.stl"])[0]
        thumb = None
        if self.headers.get("X-Thumb"):
            try:
                thumb = base64.b64decode(self.headers["X-Thumb"])
            except ValueError:
                thumb = None
        chosen = [(pid, pdef, pc) for pid, pdef, pc in configured_printers() if pid in want]
        if not chosen:
            raise ValueError("Tick at least one printer that's set up.")
        material = (base.get("materials") or [base.get("filament_type") or "PLA"])[0]
        size = batch.stl_size(stl)

        def look(item):
            pid, pdef, pc = item
            if pdef["connection"]["driver"] == "none":
                return pid, None, None
            try:
                return pid, connect.connect(pdef, pc).status(), None
            except Exception as e:
                return pid, None, str(e)
        with ThreadPoolExecutor(8) as ex:
            looks = {pid: (st, err) for pid, st, err in ex.map(look, chosen)}
        rows, skipped = [], []
        for pid, pdef, pc in chosen:
            st, err = looks[pid]
            if err:
                skipped.append({"printer": pid, "label": pdef["label"], "why": "can't reach it: " + err})
                continue
            if st and st.get("online") is False:
                skipped.append({"printer": pid, "label": pdef["label"], "why": "can't reach it"})
                continue
            if st and str(st.get("state", "")).lower() in batch.BUSY:
                skipped.append({"printer": pid, "label": pdef["label"],
                                "why": f"busy printing {st.get('file') or ''}".strip()})
                continue
            noz = nozzle_of(pid, pc)
            pdn = slicer.for_nozzle(pdef, noz)
            s = dict(base)
            drop_unsupported_start(pid, pdn, pc, s)
            for k in ("batch_total", "batch_printers", "copies", "project"):
                s.pop(k, None)
            if base.get("layer_04"):
                s["layer_height"] = slicer.scaled_layer(base["layer_04"], noz)
            mat_key, _ = slicer.filament_for(pdn, material)
            s["materials"] = [mat_key]
            s["filament_type"] = mat_key
            # The slot each printer prints from: the one you picked for it in the app
            # (batch_slots, 0-based), else the closest match to your colour and material.
            want_slot = (base.get("batch_slots") or {}).get(pid)
            slot, heads = None, None
            if st and st.get("hasStation"):
                slot = batch.pick_slot(st, material, None if want_slot is None else int(want_slot) + 1, base.get("batch_color"))
                if not slot:
                    skipped.append({"printer": pid, "label": pdef["label"], "why": "no filament loaded in any slot"})
                    continue
            elif pdn.get("slots", 1) > 1:
                h = int(want_slot) if want_slot is not None and 0 <= int(want_slot) < pdn["slots"] else 0
                slot = {"tool": h, "slot": h + 1, "material": mat_key, "matched": want_slot is not None, "picked": True, "in_file": True}
            if slot and pdn.get("slots", 1) > 1 and int(slot["slot"]) <= pdn["slots"]:
                # Same rule as a normal slice: the slot goes into the G-code (T0 = slot 1).
                heads = [int(slot["slot"]) - 1]
                slot = {**slot, "tool": heads[0]}
            rows.append({"id": pid, "pdef": pdn, "cfg": pc, "settings": s, "slot": slot, "heads": heads, "nozzle": noz,
                         "room": batch.bed_room(size, pdn.get("bed") or [220, 220])})
        if not rows:
            return self._json({"printers": [], "skipped": skipped, "left": total, "total": total, "finish": 0})

        # 1. One copy on each printer: how long does a copy really take there?
        def parts_of(r):
            return to_heads(r["pdef"], [(stl, 0)], r["settings"]["materials"], r["heads"])

        def one(r):
            ps, mats = parts_of(r)
            res = slicer.slice_parts(r["pdef"], ps, {**r["settings"], "copies": 1}, mats, slicer.new_workdir())
            return r["id"], res
        with ThreadPoolExecutor(4) as ex:
            singles = dict(ex.map(one, rows))
        for r in rows:
            st1 = singles[r["id"]]["stats"]
            m = timing.model(r["id"], PRINTERS[r["id"]])
            bed_mode = (r["settings"].get("start") or {}).get("bed", "normal")
            r["factor"] = m.get("factor") or 1
            r["per_copy"] = (st1.get("time") or 600) * r["factor"]
            r["prep"] = timing.heat_secs(m, st1.get("bed_temp")) + (m.get("bed") or {}).get(bed_mode, 0)
            r["learned"] = m.get("prints", 0)

        # 2. Split so they all finish about together.
        counts, left = batch.split(total, rows)

        # 3. Slice each printer's real plate.
        def plate(r):
            n = counts[r["id"]]
            if n == 1:
                return r["id"], singles[r["id"]]
            ps, mats = parts_of(r)
            res = slicer.slice_parts(r["pdef"], ps, {**r["settings"], "copies": n}, mats, slicer.new_workdir())
            return r["id"], res
        with ThreadPoolExecutor(4) as ex:
            plates = dict(ex.map(plate, [r for r in rows if counts[r["id"]] > 0]))
        batch_id = uuid.uuid4().hex[:8]
        out = []
        for r in rows:
            n = counts[r["id"]]
            if not n:
                out.append({"printer": r["id"], "label": r["pdef"]["label"], "count": 0, "room": r["room"]})
                continue
            res = plates[r["id"]]
            st = res["stats"]
            fit = st.get("copies") or n
            if fit < n:
                left += n - fit
            if thumb:
                try:
                    slicer.add_thumbnail(res["gcode"], thumb, 140, 110)
                except (ValueError, OSError):
                    pass
            est = st.get("time") or r["per_copy"] * fit
            real = est * r["factor"] + r["prep"]
            job_id = uuid.uuid4().hex[:12]
            # A new name for every batch, so a printer never starts (or shows) an
            # older file of the same name it still has saved.
            fname = file_name(name)
            JOBS[job_id] = {"gcode": res["gcode"], "filename": fname, "printer": r["id"],
                            "start": r["settings"].get("start") or {}, "est_print": st.get("time"),
                            "bed_temp": st.get("bed_temp"), "grams": st.get("grams"),
                            "goal": r["settings"].get("goal"), "batch": batch_id,
                            "slot": None if (r["slot"] or {}).get("in_file") else r["slot"], "copies": fit}
            try:
                preview = base64.b64encode(plateview.render_plate(
                    res["gcode"], r["pdef"].get("bed") or [220, 220], 480, 360, (200, 190, 170))).decode()
            except Exception:
                preview = None
            out.append({"printer": r["id"], "label": r["pdef"]["label"], "count": fit, "asked": n,
                        "room": r["room"], "job": job_id, "filename": fname, "time": round(real),
                        "slicer_time": est, "grams": st.get("grams"), "nozzle": r["nozzle"],
                        "layer": r["settings"].get("layer_height"), "slot": r["slot"],
                        "learned": r["learned"], "preview": preview,
                        # A note about the slot (e.g. the picked one was empty) goes with the slicer's notes.
                        "notes": (res.get("notes") or []) + ([r["slot"]["note"]] if (r["slot"] or {}).get("note") else [])})
        return self._json({"batch": batch_id, "total": total, "left": left, "printers": out, "skipped": skipped,
                           "finish": max([p.get("time") or 0 for p in out] or [0])})

    def _batch_send(self):
        """Start every plate of a batch. One printer failing doesn't stop the rest."""
        body = self._json_body()
        results = []
        cfg_all = load_config()
        for job_id in body.get("jobs") or []:
            job = JOBS.get(job_id)
            if not job:
                results.append({"job": job_id, "ok": False, "error": "That plate is gone. Plan again."})
                continue
            pid = job["printer"]
            opts = job.get("start") or {}
            try:
                if pid not in PRINTERS:
                    raise ValueError("That printer was removed. Plan again.")
                pdef, pc = PRINTERS[pid], printer_cfg(cfg_all, pid)
                printer = connect.connect(pdef, pc)
                try:
                    r = send_to(pid, pdef, printer, job["gcode"], job["filename"], start=True, slot=job.get("slot"),
                                level=opts.get("bed", "normal") == "normal", flow=False)
                except connect.PrinterError as e:
                    raise connect.PrinterError(leftover_job_hint(printer, e))
                timing.track(pid, lambda pdef=pdef, pc=pc: connect.connect(pdef, pc).status(), {
                    "file": job["filename"], "bed": opts.get("bed", "normal"), "soak": int(opts.get("soak") or 0),
                    "flow": False, "bed_temp": job.get("bed_temp"), "est_print": job.get("est_print")})
                results.append({"job": job_id, "printer": pid, "ok": True, "message": r.get("message")})
            except Exception as e:
                results.append({"job": job_id, "printer": pid, "ok": False, "error": str(e)})
        return self._json({"results": results})

    def _send(self, job_id):
        job = JOBS.get(job_id)
        if not job:
            raise ValueError("That sliced file is gone. Slice again.")
        body = self._json_body()
        pid, pdef, cfg = chosen_printer(body.get("printer"))
        if job["printer"] != pid or body.get("printer") not in (None, pid):
            raise ValueError("This file was sliced for a different printer. Slice again.")
        printer = connect.connect(pdef, cfg)
        start = body.get("start", True)
        try:
            result = send_to(pid, pdef, printer, job["gcode"], job["filename"], start=start,
                             slot=body.get("slots") or body.get("slot"), level=body.get("level", True),
                             flow=bool(body.get("flow")))
        except connect.PrinterError as e:
            raise connect.PrinterError(leftover_job_hint(printer, e))
        if start and result.get("ok", True):
            LAST_SENT.update(job=job_id, filename=job["filename"])
            WATCHER.note_job(pid, job["filename"], job.get("grams"), job.get("est_print"), job.get("goal"), job.get("thumb"))
            # Time this print in the background so later estimates use real numbers.
            opts = job.get("start") or {}
            timing.track(pid, lambda: connect.connect(pdef, cfg).status(), {
                "file": job["filename"], "bed": opts.get("bed", "normal"), "soak": int(opts.get("soak") or 0),
                "flow": bool(body.get("flow")), "bed_temp": job.get("bed_temp"), "est_print": job.get("est_print")})
        return self._json(result)

    def _bedmap(self):
        """The latest bed map for the printer you're on: the printer's own mesh where
        it shares one (Klipper/Moonraker), else Beige's own bed scan (AD5X)."""
        pid, pdef, cfg = current_printer()
        driver = pdef["connection"]["driver"]
        if driver == "moonraker" and cfg.get("ip"):
            try:
                pts = connect.connect(pdef, cfg).bed_mesh()
            except connect.PrinterError as e:
                return self._json({"points": [], "why": str(e)})
            return self._json({"points": pts, "source": "printer"} if pts else {"points": [], "why": "The printer has no saved bed mesh yet."})
        if driver == "flashforge":
            # Older scans didn't record the printer; only Flashforge printers can scan.
            for s in reversed(bedscan.load()):
                if s.get("complete") and s.get("printer") in (None, pid) and len(s.get("points") or []) >= 4:
                    return self._json({"points": s["points"], "source": "scan", "at": s.get("at")})
            return self._json({"points": [], "why": "No bed scan yet. Use \"See your bed\" to make one."})
        return self._json({"points": [], "why": "This printer doesn't share its bed map."})

    def _bedscan(self):
        body = self._json_body()
        if body.get("action") == "cancel":
            # Only ever the printer that's scanning, not whichever is selected now.
            if SCAN[0] and SCAN[0].printer in PRINTERS:
                SCAN[0].stop = True
                _, pdef, cfg = chosen_printer(SCAN[0].printer)
                try:
                    connect.connect(pdef, cfg).control("cancel")
                except connect.PrinterError:
                    pass
            return self._json({"ok": True})
        pid, pdef, cfg = current_printer()
        printer = connect.connect(pdef, cfg)
        if SCAN[0] and SCAN[0].state in ("starting", "scanning"):
            raise ValueError("A bed scan is already running.")
        if pdef["connection"]["driver"] != "flashforge":
            raise ValueError("Bed scan only works on Flashforge printers for now.")
        st = printer.status()
        if st.get("state") not in ("ready", "completed", "standby", "complete"):
            raise connect.PrinterError(leftover_job_hint(printer, "The printer's busy. Try when it's free."))
        lo, hi = (pdef.get("start_options") or {}).get("mesh_limits", [15, min(pdef["bed"][:2]) - 15])
        points = bedscan.grid(lo, hi)
        bed = max(0, min(100, int(body.get("bed") or 50)))
        path = bedscan.build_file(slicer, pdef, slicer.new_workdir(), points, bed)
        try:
            send_to(pid, pdef, printer, path, "beige-bed-scan.gcode", start=True, level=False)
        except connect.PrinterError as e:
            raise connect.PrinterError(leftover_job_hint(printer, e))
        SCAN[0] = bedscan.Scan(cfg["ip"], points, lambda: connect.connect(pdef, cfg).status(), printer=pid).start()
        return self._json({"ok": True, "scan": SCAN[0].view()})

    # ------------------------------------------------------------ Discord (Print Lads)
    def _discord_status(self):
        st = discordlink.public_status()
        st["printers"] = [{"id": pid, "label": pdef["label"], "driver": pdef["connection"]["driver"]}
                          for pid, pdef, _ in configured_printers() if pdef["connection"]["driver"] != "none"]
        st["problems"] = {k: v for k, v in WATCHER.errors.items()}
        st["startup"] = startup.is_on()
        st["k1photo"] = k1cam.available()
        st["port"] = PORT
        return self._json(st)

    def _discord_callback(self, q):
        err = (q.get("error") or [""])[0]
        try:
            if err:
                raise discordlink.DiscordError("You didn't allow it on Discord, so nothing was connected." if err == "access_denied"
                                               else f"Discord said: {err}")
            discordlink.finish((q.get("code") or [""])[0], (q.get("state") or [""])[0])
            title, msg, ok = "Connected", "Print Lads is linked. You can close this tab and go back to Beige Slicer.", True
        except discordlink.DiscordError as e:
            title, msg, ok = "Not connected", str(e), False
        page = (f"<!doctype html><meta charset=utf-8><title>{title}</title>"
                "<body style='background:#000;color:#fff;font:18px system-ui;display:grid;place-items:center;height:100vh;margin:0'>"
                f"<div style='max-width:30em;padding:2em'><h1 style='margin:0 0 .4em'>{title}</h1><p>{msg.replace('<', '&lt;')}</p></div>")
        body = page.encode()
        self.send_response(200 if ok else 400)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _discord_post(self, action):
        body = self._json_body() if int(self.headers.get("Content-Length") or 0) else {}
        if action == "connect":
            webbrowser.open(discordlink.begin(PORT))
            return self._json({"ok": True})
        if action == "disconnect":
            return self._json(discordlink.disconnect())
        if action == "options":
            if "startup" in body:
                startup.set_on(bool(body["startup"]), ROOT / "server.py")
            return self._json(discordlink.set_options(body))
        if action == "test":
            try:
                discordlink.post(embed=discordlink.embed("", "Print Lads is connected. Your printers will talk here."),
                                 username="Print Lads")
            except discordlink.DiscordError as e:
                return self._json({"error": str(e)}, 502)
            return self._json({"ok": True})
        raise ValueError("Unknown request.")

    def _open(self):
        """Open a link in the normal browser (only the maker's own channel)."""
        url = self._json_body().get("url") or ""
        if not re.fullmatch(r"https://(www\.)?youtube\.com/@ladbeige[\w/?=&-]*", url):
            raise ValueError("That link isn't allowed.")
        webbrowser.open(url)
        return self._json({"ok": True})

    def _clear(self):
        """"All good, bed's clear": remember it, and tell printers that need it."""
        body = self._json_body()
        pid = body.get("printer")
        if pid not in PRINTERS:
            raise ValueError("Unknown printer.")
        printer = connect.connect(PRINTERS[pid], printer_cfg(load_config(), pid))
        try:
            st = printer.status()
        except connect.PrinterError:
            st = {}
        note = None
        if hasattr(printer, "clear"):
            try:
                printer.clear()
            except connect.PrinterError as e:
                note = str(e)
        CLEARED[pid] = st.get("file") or ""
        return self._json({"ok": True, "note": note})

    def _control(self):
        body = self._json_body()
        if body.get("action") not in ("pause", "resume", "cancel"):
            raise ValueError("Unknown action.")
        if body.get("printer") and body["printer"] not in PRINTERS:   # don't cancel some other printer instead
            raise ValueError("That printer isn't here any more. Reload the page.")
        pid, pdef, cfg = chosen_printer(body.get("printer"))   # any set-up printer, not just the selected one
        return self._json(connect.connect(pdef, cfg).control(body["action"]))


EDGE_PATHS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]
LAST_PING = [time.time()]


def open_app_window(url):
    """Open the app in its own window (Edge or Chrome app mode, no tabs or
    address bar). Returns the browser process, or None if it fell back to the
    normal browser."""
    exe = next((p for p in EDGE_PATHS if os.path.exists(p)), None)
    if not exe:
        webbrowser.open(url)
        return None
    profile = Path(os.environ.get("LOCALAPPDATA", str(ROOT))) / "BeigeSlicer" / "window"
    profile.mkdir(parents=True, exist_ok=True)
    return subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
                             "--no-default-browser-check", "--window-size=1400,900"])


def fix_shortcut():
    """Keep the one "Beige Slicer" shortcut (next to the files folder) pointing
    at this copy, so it still works after the folder is moved."""
    if ROOT.name.lower() != "files" or os.name != "nt":
        return
    pyw = Path(sys.executable).with_name("pythonw.exe")
    if not pyw.exists():
        return

    def q(p):
        return str(p).replace("'", "''")
    ps = (f"$l=(New-Object -ComObject WScript.Shell).CreateShortcut('{q(ROOT.parent / 'Beige Slicer.lnk')}');"
          f"$l.TargetPath='{q(pyw)}';$l.Arguments='\"{q(ROOT / 'server.py')}\" --app';"
          f"$l.WorkingDirectory='{q(ROOT)}';$l.IconLocation='{q(APP_DIR / 'beige.ico')},0';"
          "$l.Description='Beige Slicer: slice and print on your 3D printers';$l.Save()")
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                       creationflags=0x08000000, timeout=20, capture_output=True)  # no window
    except (OSError, subprocess.SubprocessError):
        pass


def is_beige(port):
    """True when what answers on this port is Beige Slicer, not some other program."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/hello", timeout=1) as r:
            return json.loads(r.read()).get("app") == "beige-slicer"
    except (OSError, ValueError):
        return False


def pick_port():
    """(port, already_running): Beige's own copy if one is up, else the first free port."""
    for port in PORTS:
        if is_beige(port):
            return port, True
    for port in PORTS:
        try:
            with socket.socket() as s:
                s.bind(("127.0.0.1", port))
            return port, False
        except OSError:
            continue
    return None, False


def keep_running():
    """Keep watching after the window is closed? (Only once Discord is linked.)"""
    st = discordlink.public_status()
    return st["connected"] and st["enabled"] and st["background"]


def main():
    global PORT
    app_mode = "--app" in sys.argv or "--background" in sys.argv   # hidden: no console
    background = "--background" in sys.argv                        # tray only, no window
    open_browser = "--no-browser" not in sys.argv
    if app_mode:
        # pythonw has no console: send messages and errors to a log file.
        logfile = DATA / "server.log"     # a second launch must not wipe the running copy's log
        log = open(logfile, "a" if logfile.exists() and logfile.stat().st_size < 500_000 else "w", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
    port, running = pick_port()
    if port is None:
        msg = (f"Beige Slicer needs one of the ports {PORTS[0]} to {PORTS[-1]} and they're all busy. "
               "Close the program using them and try again.")
        print(msg)
        if app_mode and os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, msg, "Beige Slicer", 0x10)
        return
    PORT = port
    url = f"http://127.0.0.1:{PORT}"
    if running:
        if not background:
            open_app_window(url) if app_mode else webbrowser.open(url)   # another window on the running app
        return
    httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Beige Slicer is running at {url}")
    WATCHER.start()
    state = {"tray": None}

    def quit_all():
        k1cam.stop()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    def ensure_tray():
        if state["tray"] is None and os.name == "nt":
            t = tray_mod.Tray(APP_DIR / "beige.ico", "Beige Slicer: watching your printers", show_window, quit_all)
            state["tray"] = t if t.start() else None
            print("Tray icon:", "on" if state["tray"] else "could not be made")
        return state["tray"] is not None

    def wait_for_window(win):
        if win is not None:
            win.wait()                  # the app window was closed
        else:
            # Normal browser tab: stop once the page has stopped checking in.
            LAST_PING[0] = time.time()
            while time.time() - LAST_PING[0] < 150:   # hidden tabs only check in about once a minute
                time.sleep(5)
        if keep_running() and ensure_tray():
            return                      # stay up in the tray, still posting
        quit_all()

    def show_window():
        threading.Thread(target=lambda: wait_for_window(open_app_window(url)), daemon=True).start()

    if background:
        if not ensure_tray():
            print("No tray icon could be made, so there is nothing to keep running.")
            return
    elif app_mode:
        win = open_app_window(url)
        threading.Thread(target=fix_shortcut, daemon=True).start()
        threading.Thread(target=lambda: wait_for_window(win), daemon=True).start()
    else:
        print("Leave this window open while you use it. Press Ctrl+C to stop.")
        if open_browser:
            threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    httpd.server_close()
    if state["tray"]:
        state["tray"].stop()
    k1cam.stop()


if __name__ == "__main__":
    main()

"""Print Lads: watches your printers and posts to your Discord channel.

Read-only: it never starts, pauses or stops anything. It says when a print
starts, when it's halfway, and when it's done (with a picture). A print that
fails or is cancelled is closed quietly and never announced.
"""
import io
import json
import random
import re
import threading
import time
import urllib.request

import discordlink
import k1cam
from paths import DATA

POLL = 15                       # seconds between looks at each printer
STATS = DATA / "watcher_stats.json"
BUSY_START = {"printing", "heating", "starting", "busy", "resuming", "loading", "calibrate_doing", "downloading"}
BUSY_ANY = BUSY_START | {"paused", "pause", "pausing", "canceling", "cancelling"}
FINISHED = {"complete", "completed", "finished", "done"}
MILESTONES = (1, 10, 25, 50, 100, 250, 500, 1000)

LINES = {
    "start": ["{n} is on it: **{f}**.", "{n} has started **{f}**.", "{n} is making **{f}** now.",
              "**{f}** is underway on {n}."],
    "half": ["{n}: halfway through **{f}**.", "{n} is halfway there with **{f}**.", "Half of **{f}** is done on {n}."],
    "done": ["{n} finished **{f}**.", "**{f}** is done on {n}.", "{n} has made **{f}**."],
}


def pretty_file(name):
    base = re.sub(r"\.(gcode|gco|g|3mf|bgcode)$", "", str(name or "a print"), flags=re.I)
    base = re.sub(r"^\d{5}[ _-]*", "", base)       # Beige's own numbering
    return base.replace("_", " ").strip() or "a print"


def fmt_time(sec):
    sec = int(max(0, sec or 0))
    h, m = divmod(sec // 60, 60)
    return f"{h} h {m:02d} min" if h else f"{max(m, 1)} min"


def fraction(driver, value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if driver == "creality_k1":
        v /= 100.0
    return max(0.0, min(v, 1.0))


def png_of(data):
    """Discord shows PNG/JPEG but not the BMP some printers serve."""
    if not data or data[:2] != b"BM":
        return data
    try:
        from PIL import Image
        out = io.BytesIO()
        Image.open(io.BytesIO(data)).convert("RGB").save(out, "PNG")
        return out.getvalue()
    except Exception:
        return None


def key_of(name):
    return re.sub(r"\.(gcode|gco|g|3mf|bgcode)$", "", re.sub(r"^.*[\\/]", "", str(name or "")), flags=re.I).lower()


class Watcher:
    def __init__(self, get_printers, connect_mod, poster=None):
        self.get_printers = get_printers      # () -> [(pid, pdef, cfg)]
        self.connect = connect_mod
        self.poster = poster or discordlink.post
        self.runs = {}                        # pid -> the print being followed
        self.jobs = {}                        # pid -> details of the last print sent from Beige
        self.thread = None
        self.stop_flag = threading.Event()
        self.lock = threading.RLock()
        self.errors = {}                      # pid -> last problem, for the app
        self.stats = self._load_stats()

    # ------------------------------------------------------------ outside hooks
    def note_job(self, pid, filename, grams=None, estimate=None, goal=None, thumb=None):
        """Called when Beige sends a print, so the post can say more about it."""
        with self.lock:
            self.jobs[pid] = {"file": key_of(filename), "grams": grams, "estimate": estimate,
                              "goal": goal, "thumb": thumb, "at": time.time()}

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_flag.clear()
        self.thread = threading.Thread(target=self._loop, name="print-lads", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_flag.set()

    # ------------------------------------------------------------ loop
    def _loop(self):
        while not self.stop_flag.is_set():
            try:
                self.tick()
            except Exception as e:                       # never let the watcher die
                self.errors["watcher"] = str(e)
            self.stop_flag.wait(POLL)

    def tick(self):
        cfg = discordlink.load()
        if not discordlink.webhook_url(cfg) or cfg.get("enabled", True) is False:
            return
        threads = []
        for pid, pdef, pc in self.get_printers():
            if pid in (cfg.get("off") or []) or pdef["connection"]["driver"] == "none":
                continue
            t = threading.Thread(target=self._one, args=(pid, pdef, pc, cfg), daemon=True)
            t.start()
            threads.append(t)
        for t in threads:
            t.join(40)

    def _one(self, pid, pdef, pc, cfg):
        try:
            printer = self.connect.connect(pdef, pc)
            st = printer.status()
            self.errors.pop(pid, None)
        except Exception as e:
            self.errors[pid] = str(e)
            run = self.runs.get(pid)
            if run:
                run["offline"] = run.get("offline") or time.time()
                if time.time() - run["offline"] > 900:   # gone for 15 minutes: stop following
                    self.runs.pop(pid, None)
            return
        try:
            self.observe(pid, pdef, pc, cfg, printer, st)
        except Exception as e:
            self.errors[pid] = f"post failed: {e}"

    # ------------------------------------------------------------ the state machine
    def observe(self, pid, pdef, pc, cfg, printer, st, now=None):
        now = now or time.time()
        driver = pdef["connection"]["driver"]
        state = str(st.get("state") or "").lower()
        frac = fraction(driver, st.get("progress"))
        file = st.get("file")
        run = self.runs.get(pid)
        if run:
            run.pop("offline", None)

        if state in BUSY_ANY and file:
            if not run:
                if state in BUSY_START:
                    self.runs[pid] = run = {"file": file, "t0": now, "seen": 1, "told_start": False,
                                            "half": False, "photo": None, "frac": 0.0}
                else:
                    return
            elif key_of(run["file"]) != key_of(file):
                self.runs.pop(pid, None)             # a different file already: start fresh next look
                return
            else:
                run["seen"] += 1
            if frac is not None:
                run["frac"] = max(run["frac"], frac)
            if run["seen"] >= 2 and not run["told_start"]:
                run["told_start"] = True
                self._say(pid, pdef, pc, cfg, "start", run, printer, st, now)
            if frac is not None and frac >= 0.5 and not run["half"] and run["told_start"]:
                run["half"] = True
                self._say(pid, pdef, pc, cfg, "half", run, printer, st, now)
            layer, layers = _num(st.get("layer")), _num(st.get("layers"))
            if (not run["photo"]) and ((frac is not None and frac >= 0.97) or (layer and layers and layer >= layers)):
                run["photo"] = self._photo(pid, pdef, pc, printer, st) or b""
            return

        if not run:
            return
        # Not busy any more.
        self.runs.pop(pid, None)
        finished = state in FINISHED or (run["frac"] >= 0.97 and state not in ("cancel", "cancelled", "error", "stopped"))
        if finished and run["told_start"]:
            run["elapsed"] = st.get("elapsed") or (now - run["t0"])
            self._say(pid, pdef, pc, cfg, "done", run, printer, st, now)
        # Anything else (cancelled, failed) is closed without a word.

    # ------------------------------------------------------------ posting
    def _name(self, pid, pdef, cfg):
        return (cfg.get("names") or {}).get(pid) or pdef.get("label") or pid

    def _job(self, pid, run):
        j = self.jobs.get(pid)
        if j and (j["file"] == key_of(run["file"]) or time.time() - j["at"] < 3 * 3600):
            return j
        return None

    def _preview(self, pid, pdef, pc, printer, st, run):
        j = self._job(pid, run)
        if j and j.get("thumb"):
            return j["thumb"]
        url = st.get("thumb")
        if url and str(url).startswith("http"):
            try:
                with urllib.request.urlopen(url, timeout=8) as r:
                    img = png_of(r.read())
                if img and len(img) > 800:                      # the printer's generic icon is tiny
                    return img
            except OSError:
                pass
        return None

    def _photo(self, pid, pdef, pc, printer, st):
        try:
            if hasattr(printer, "snapshot") and getattr(printer, "has_snapshot", lambda: True)():
                img = printer.snapshot()
                if img:
                    return img
        except Exception:
            pass
        if pdef["connection"]["driver"] == "creality_k1":
            return k1cam.photo(pid, pc.get("ip"))
        return None

    def _say(self, pid, pdef, pc, cfg, kind, run, printer, st, now):
        name = self._name(pid, pdef, cfg)
        f = pretty_file(run["file"])
        rng = random.Random(f"{pid}{run['t0']}{kind}")
        line = rng.choice(LINES[kind]).format(n=name, f=f)
        job = self._job(pid, run) or {}
        fields, image = [], None
        if kind == "start":
            image = self._preview(pid, pdef, pc, printer, st, run)
            est = job.get("estimate")
            fields = [("Estimate", fmt_time(est) if est else None),
                      ("Filament", f"{job['grams']:.0f} g" if job.get("grams") else None),
                      ("Goal", job.get("goal"))]
        elif kind == "done":
            image = run.get("photo") or self._preview(pid, pdef, pc, printer, st, run)
            fields = [("Took", fmt_time(run.get("elapsed"))),
                      ("Filament", f"{job['grams']:.0f} g" if job.get("grams") else None)]
        emb = discordlink.embed("", line, fields)
        if image:
            nm = "photo.jpg" if image[:2] == b"\xff\xd8" else "photo.png"
        else:
            nm = "photo.png"
        self.poster(embed=emb, username=name, image=image, image_name=nm)
        if kind == "done":
            self._count(pid, run.get("elapsed") or 0, name)

    # ------------------------------------------------------------ stats and milestones
    def _load_stats(self):
        try:
            return json.loads(STATS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"prints": 0, "seconds": 0, "per": {}}

    def _count(self, pid, seconds, name):
        s = self.stats
        s["prints"] += 1
        s["seconds"] += int(seconds)
        p = s["per"].setdefault(pid, {"prints": 0, "seconds": 0})
        p["prints"] += 1
        p["seconds"] += int(seconds)
        try:
            STATS.write_text(json.dumps(s), encoding="utf-8")
        except OSError:
            pass
        if s["prints"] in MILESTONES:
            n = s["prints"]
            text = "First print on the board." if n == 1 else f"That's print number **{n}**."
            self.poster(embed={"description": text + f" {fmt_time(s['seconds'])} of printing so far.", "color": discordlink.BEIGE},
                        username="Print Lads")


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None

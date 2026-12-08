"""Duet boards (RepRapFirmware 2 and 3) over rr_connect / rr_upload."""
import json
import time
import urllib.error
import urllib.parse
import urllib.request

import connect

TIMEOUT = 6
STATES = {"idle": "idle", "processing": "printing", "simulating": "printing", "paused": "paused",
          "pausing": "paused", "resuming": "printing", "halted": "error", "off": "error",
          "busy": "busy", "changingtool": "busy", "cancelling": "busy", "updating": "busy"}
# RRF2 rr_status letters
LETTERS = {"I": "idle", "P": "printing", "S": "paused", "D": "paused", "R": "printing",
           "H": "error", "F": "busy", "T": "busy", "B": "busy", "C": "busy", "M": "busy", "A": "paused"}


def _now():
    return urllib.parse.quote(time.strftime("%Y-%m-%dT%H:%M:%S"))


class Duet:
    def __init__(self, cfg):
        self.ip = (cfg.get("ip") or "").strip()
        if not self.ip:
            raise connect.PrinterError("Printer IP is needed.")
        self.password = cfg.get("checkCode") or ""
        self.port = int(cfg.get("port") or 80)
        self.base = f"http://{self.ip}:{self.port}"
        self.key = None

    def _get(self, path, headers=None, timeout=TIMEOUT, data=None, method=None):
        h = dict(headers or {})
        if self.key:
            h["X-Session-Key"] = self.key
        req = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            raise connect.PrinterError(f"The Duet said no ({e.code}).")
        except (OSError, urllib.error.URLError) as e:
            raise connect.PrinterError(f"Can't reach the Duet at {self.base}. Is it on and on the same Wi-Fi? ({e})")
        try:
            return json.loads(raw.decode("utf-8", "replace")) if raw else {}
        except ValueError:
            return {}

    def _connect(self):
        r = self._get(f"/rr_connect?password={urllib.parse.quote(self.password)}&time={_now()}")
        err = r.get("err")
        if err == 1:
            raise connect.PrinterError("The Duet's password is wrong.")
        if err == 2:
            raise connect.PrinterError("The Duet has no free sessions. Close other tabs or apps using it and retry.")
        if err not in (0, None):
            raise connect.PrinterError(f"The Duet refused to connect (error {err}).")
        self.key = str(r["sessionKey"]) if r.get("sessionKey") is not None else None

    def _disconnect(self):
        try:
            self._get("/rr_disconnect")
        except connect.PrinterError:
            pass
        self.key = None

    def _gcode(self, code):
        self._get("/rr_gcode?gcode=" + urllib.parse.quote(code))

    def status(self):
        self._connect()
        try:
            try:
                return self._status3()
            except connect.PrinterError:
                return self._status2()
        finally:
            self._disconnect()

    def _status3(self):
        m = (self._get("/rr_model?flags=d99fn") or {}).get("result")
        if not isinstance(m, dict):
            raise connect.PrinterError("no model")
        heat = m.get("heat") or {}
        heaters = heat.get("heaters") or []
        tools = m.get("tools") or []
        nozzle = bed = None
        try:
            nozzle = heaters[tools[0]["heaters"][0]]["current"]
        except (IndexError, KeyError, TypeError):
            pass
        try:
            bed = heaters[heat["bedHeaters"][0]]["current"]
        except (IndexError, KeyError, TypeError):
            pass
        job = m.get("job") or {}
        f = job.get("file") or {}
        size = f.get("size") or 0
        pos = job.get("filePosition") or 0
        name = f.get("fileName")
        st = str((m.get("state") or {}).get("status") or "").lower()
        return {
            "online": True, "name": "Duet printer", "state": STATES.get(st, "busy"),
            "progress": min(1.0, pos / size) if size else 0.0,
            "file": name.split("/")[-1] if name else None,
            "remaining": (job.get("timesLeft") or {}).get("file"),
            "elapsed": job.get("duration"),
            "layer": (job.get("layer") or None), "layers": f.get("numLayers"),
            "nozzle": nozzle, "bed": bed, "slots": [], "hasStation": False,
        }

    def _status2(self):
        s = self._get("/rr_status?type=3") or {}
        temps = s.get("temps") or {}
        cur = temps.get("current") or []
        # first heater is the bed on RRF2, the next the first tool
        return {
            "online": True, "name": "Duet printer",
            "state": LETTERS.get(str(s.get("status") or "")[:1], "busy"),
            "progress": (s.get("fractionPrinted") or 0) / 100.0,
            "file": None, "remaining": (s.get("timesLeft") or [None])[0],
            "layer": s.get("currentLayer"),
            "nozzle": cur[1] if len(cur) > 1 else None, "bed": cur[0] if cur else None,
            "slots": [], "hasStation": False,
        }

    def send(self, gcode_path, filename, start=True, slot=None, level=True, flow=False):
        with open(gcode_path, "rb") as f:
            data = f.read()
        self._connect()
        try:
            name = urllib.parse.quote("0:/gcodes/" + filename)
            r = self._get(f"/rr_upload?name={name}&time={_now()}", data=data, method="POST", timeout=120,
                          headers={"Content-Type": "application/octet-stream"})
            if r.get("err") not in (0, None):
                raise connect.PrinterError("The Duet couldn't save the file. Is its SD card in?")
            if start:
                self._gcode(f'M32 "0:/gcodes/{filename}"')
        finally:
            self._disconnect()
        return {"ok": True, "message": "Sent. The printer is starting." if start else "Uploaded."}

    def control(self, action):
        self._connect()
        try:
            if action == "pause":
                self._gcode("M25")
            elif action == "resume":
                self._gcode("M24")
            else:
                self._gcode("M25")
                self._gcode("M0")
        finally:
            self._disconnect()
        return {"ok": True}


def probe(ip, port):
    """{"name"} if a Duet answers here, else None. Never raises."""
    try:
        base = f"http://{ip}:{int(port)}"
        with urllib.request.urlopen(base + "/rr_connect?password=", timeout=2) as r:
            j = json.loads(r.read(65536).decode("utf-8", "replace"))
        if not isinstance(j, dict) or "err" not in j:
            return None
        name = "Duet"
        try:
            with urllib.request.urlopen(base + "/rr_model?key=network.name", timeout=2) as r:
                n = json.loads(r.read(65536).decode("utf-8", "replace")).get("result")
            if isinstance(n, str) and n:
                name = n
        except Exception:
            pass
        out = {"name": name}
        if name != "Duet":
            out["hostname"] = name
        try:
            urllib.request.urlopen(base + "/rr_disconnect", timeout=2).read()
        except Exception:
            pass
        return out
    except Exception:
        return None

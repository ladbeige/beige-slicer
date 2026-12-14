"""OctoPrint over its REST API (X-Api-Key). Works for any printer behind OctoPrint."""
import json
import urllib.error
import urllib.request

import connect

TIMEOUT = 6
STATES = {"printing": "printing", "paused": "paused", "pausing": "paused", "operational": "idle",
          "error": "error", "offline": "error", "closed": "error", "cancelling": "busy",
          "starting": "busy", "finishing": "busy"}


class OctoPrint:
    def __init__(self, cfg):
        self.ip = (cfg.get("ip") or "").strip()
        if not self.ip:
            raise connect.PrinterError("Printer IP is needed.")
        self.key = (cfg.get("checkCode") or "").strip()
        if not self.key:
            raise connect.PrinterError("OctoPrint needs its API key (OctoPrint settings > API).")
        self.port = int(cfg.get("port") or 80)
        self.base = f"http://{self.ip}:{self.port}"

    def _req(self, method, path, body=None, headers=None, timeout=TIMEOUT, allow=()):
        h = {"X-Api-Key": self.key}
        h.update(headers or {})
        req = urllib.request.Request(self.base + path, data=body, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            if e.code in allow:
                return None
            if e.code in (401, 403):
                raise connect.PrinterError("OctoPrint refused the API key. Copy it again from OctoPrint's settings.")
            raise connect.PrinterError(f"OctoPrint said no ({e.code}).")
        except (OSError, urllib.error.URLError) as e:
            raise connect.PrinterError(f"Can't reach OctoPrint at {self.base}. Is it on and on the same Wi-Fi? ({e})")
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            return {}

    def _json(self, path, **kw):
        return self._req("GET", path, **kw)

    def _snap_url(self):
        try:
            cam = (self._json("/api/settings") or {}).get("webcam") or {}
        except connect.PrinterError:
            return None
        url = cam.get("snapshotUrl")
        if not url:
            return None
        if url.startswith("/"):
            return self.base + url
        for local in ("127.0.0.1", "localhost"):
            url = url.replace(local, self.ip)
        return url

    def status(self):
        job = self._json("/api/job") or {}
        # 409 means the printer isn't connected to OctoPrint, so no temps
        pr = self._json("/api/printer", allow=(409,)) or {}
        temps = pr.get("temperature") or {}
        raw = str(job.get("state") or "").lower()
        state = STATES.get(raw.split(" ")[0], "idle" if raw.startswith("operational") else "busy")
        prog = job.get("progress") or {}
        comp = prog.get("completion")
        out = {
            "online": True, "name": "OctoPrint", "state": state,
            "progress": (comp or 0) / 100.0,
            "file": ((job.get("job") or {}).get("file") or {}).get("name"),
            "remaining": prog.get("printTimeLeft"),
            "elapsed": prog.get("printTime"),
            "nozzle": (temps.get("tool0") or {}).get("actual"),
            "bed": (temps.get("bed") or {}).get("actual"),
            "slots": [], "hasStation": False,
        }
        url = self._snap_url()
        if url:
            out["snapshot"] = True
        return out

    def send(self, gcode_path, filename, start=True, slot=None, level=True, flow=False):
        with open(gcode_path, "rb") as f:
            data = f.read()
        fields = {"select": "true", "print": "true" if start else "false"}
        body, ctype = connect._multipart(fields, "file", filename, data)
        r = self._req("POST", "/api/files/local", body, {"Content-Type": ctype}, timeout=120)
        if start and isinstance(r, dict) and r.get("effectivePrint") is False:
            raise connect.PrinterError("Uploaded, but OctoPrint didn't start it. Is the printer connected to OctoPrint?")
        return {"ok": True, "message": "Sent. The printer is starting." if start else "Uploaded."}

    def control(self, action):
        if action == "cancel":
            body = {"command": "cancel"}
        else:
            body = {"command": "pause", "action": "pause" if action == "pause" else "resume"}
        r = self._req("POST", "/api/job", json.dumps(body).encode(), {"Content-Type": "application/json"}, allow=(409,))
        if r is None:
            raise connect.PrinterError(f"OctoPrint couldn't {action}: there's no print it can do that to.")
        return {"ok": True}

    def snapshot(self):
        url = self._snap_url() or f"http://{self.ip}/webcam/?action=snapshot"
        try:
            with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
                return r.read()
        except Exception:
            return None


def probe(ip, port):
    """{"name"} if OctoPrint answers here, else None. Never raises."""
    try:
        base = f"http://{ip}:{int(port)}"
        with urllib.request.urlopen(base + "/", timeout=2) as r:
            head = r.read(65536).decode("utf-8", "replace")
            hdrs = str(r.headers)
        if "OctoPrint" in head or "OctoPrint" in hdrs:
            return {"name": "OctoPrint"}
        try:
            urllib.request.urlopen(base + "/api/version", timeout=2)
        except urllib.error.HTTPError as e:
            # OctoPrint answers 403 without a key; check the body says so
            if e.code == 403 and "OctoPrint" in e.read(4096).decode("utf-8", "replace"):
                return {"name": "OctoPrint"}
    except Exception:
        pass
    return None

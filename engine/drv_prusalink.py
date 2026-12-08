"""PrusaLink (Prusa MK4, MK3.9, XL, MINI, CORE) over /api/v1."""
import json
import urllib.error
import urllib.parse
import urllib.request

import connect

TIMEOUT = 6
STATES = {"IDLE": "idle", "READY": "idle", "FINISHED": "finished", "STOPPED": "cancelled",
          "BUSY": "busy", "PRINTING": "printing", "PAUSED": "paused", "ATTENTION": "error",
          "ERROR": "error"}


class PrusaLink:
    def __init__(self, cfg):
        self.ip = (cfg.get("ip") or "").strip()
        if not self.ip:
            raise connect.PrinterError("Printer IP is needed.")
        self.user = (cfg.get("user") or "").strip()
        self.secret = (cfg.get("checkCode") or "").strip()
        if not self.secret:
            raise connect.PrinterError("PrusaLink needs its password or API key (printer Settings > Network).")
        self.port = int(cfg.get("port") or 80)
        self.base = f"http://{self.ip}:{self.port}"
        if self.user:
            pw = urllib.request.HTTPPasswordMgrWithDefaultRealm()
            pw.add_password(None, self.base, self.user, self.secret)
            self.opener = urllib.request.build_opener(urllib.request.HTTPDigestAuthHandler(pw))
        else:
            self.opener = urllib.request.build_opener()

    def _req(self, method, path, body=None, headers=None, timeout=TIMEOUT, allow=()):
        h = {} if self.user else {"X-Api-Key": self.secret}
        h.update(headers or {})
        req = urllib.request.Request(self.base + path, data=body, method=method, headers=h)
        try:
            with self.opener.open(req, timeout=timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            if e.code in allow:
                return None
            if e.code == 401:
                raise connect.PrinterError("PrusaLink refused the login. Check the user name and password (or API key).")
            if e.code == 409:
                raise connect.PrinterError("The printer is busy or that file already exists on it.")
            raise connect.PrinterError(f"PrusaLink said no ({e.code}).")
        except (OSError, urllib.error.URLError) as e:
            raise connect.PrinterError(f"Can't reach the printer at {self.base}. Is it on and on the same Wi-Fi? ({e})")
        try:
            return json.loads(raw.decode("utf-8", "replace")) if raw else {}
        except ValueError:
            return {}

    def _storage(self):
        data = self._req("GET", "/api/v1/storage") or {}
        for s in data.get("storage_list", []):
            if s.get("available", True) and not s.get("read_only") and s.get("path"):
                return s["path"].rstrip("/")
        raise connect.PrinterError("The printer has no writable storage. Put a USB stick in it.")

    def status(self):
        st = self._req("GET", "/api/v1/status") or {}
        pr = st.get("printer") or {}
        job = st.get("job") or {}
        state = STATES.get(str(pr.get("state") or "").upper(), "busy")
        name = None
        if job.get("id") is not None:
            try:
                j = self._req("GET", "/api/v1/job", allow=(204, 404)) or {}
                f = j.get("file") or {}
                name = f.get("display_name") or f.get("name")
            except connect.PrinterError:
                pass
        return {
            "online": True, "name": "Prusa printer", "state": state,
            "progress": (job.get("progress") or 0) / 100.0,
            "file": name,
            "remaining": job.get("time_remaining"),
            "elapsed": job.get("time_printing"),
            "nozzle": pr.get("temp_nozzle"), "bed": pr.get("temp_bed"),
            "slots": [], "hasStation": False,
        }

    def send(self, gcode_path, filename, start=True, slot=None, level=True, flow=False):
        with open(gcode_path, "rb") as f:
            data = f.read()
        path = f"/api/v1/files{self._storage()}/{urllib.parse.quote(filename)}"
        self._req("PUT", path, data, {
            "Print-After-Upload": "?1" if start else "?0", "Overwrite": "?1",
            "Content-Type": "text/x.gcode"}, timeout=120)
        return {"ok": True, "message": "Sent. The printer is starting." if start else "Uploaded."}

    def control(self, action):
        j = self._req("GET", "/api/v1/job", allow=(204, 404)) or {}
        jid = j.get("id")
        if jid is None:
            raise connect.PrinterError("There's no job running to control.")
        if action == "cancel":
            self._req("DELETE", f"/api/v1/job/{jid}")
        else:
            self._req("PUT", f"/api/v1/job/{jid}/{'pause' if action == 'pause' else 'resume'}")
        return {"ok": True}


def probe(ip, port):
    """{"name"} if PrusaLink answers here, else None. Never raises."""
    try:
        try:
            with urllib.request.urlopen(f"http://{ip}:{int(port)}/", timeout=2) as r:
                head = r.read(65536).decode("utf-8", "replace")
            if "PrusaLink" in head or "Prusa Link" in head:
                return {"name": "PrusaLink"}
        except urllib.error.HTTPError as e:
            if e.code == 401 and "Printer API" in str(e.headers.get("WWW-Authenticate", "")):
                return {"name": "PrusaLink"}
    except Exception:
        pass
    return None

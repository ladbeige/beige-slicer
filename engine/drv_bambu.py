"""Bambu Lab LAN driver: tiny MQTT client for status/control, FTPS for upload.

Stdlib only. The MQTT part is just enough of 3.1.1 to talk to the printer.
"""
import ftplib
import hashlib
import io
import json
import os
import socket
import ssl
import struct
import threading
import time
import zipfile

import connect  # only touched at call time, so the circular import is fine

MQTT_PORT = 8883
FTP_PORT = 990
CAM_PORT = 6000
USER = "bblp"
IDLE_STOP = 600     # stop the background client after 10 min with no status() calls
PING_EVERY = 30

STATE = {"IDLE": "idle", "PREPARE": "heating", "RUNNING": "printing",
         "PAUSE": "paused", "FINISH": "finished", "FAILED": "cancelled"}


def _tls_ctx():
    # printers use a self-signed cert, so we can't verify it
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _open_sock(ip=None, port=MQTT_PORT, tls=True, timeout=8):
    """Open a socket to the printer. Tests swap this out for a fake broker."""
    s = socket.create_connection((ip, port), timeout=timeout)
    if tls:
        s = _tls_ctx().wrap_socket(s, server_hostname=ip)
    return s


# ---- MQTT bits ----

def _varint(n):
    out = bytearray()
    while True:
        b = n % 128
        n //= 128
        out.append(b | 0x80 if n else b)
        if not n:
            return bytes(out)


def _str(s):
    b = s.encode() if isinstance(s, str) else s
    return struct.pack(">H", len(b)) + b


def _packet(first, body):
    return bytes([first]) + _varint(len(body)) + body


def _recv_exact(s, n):
    buf = b""
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("closed")
        buf += chunk
    return buf


def _read_packet(s):
    """Return (first byte, body). Reads in pieces since TLS splits frames."""
    first = _recv_exact(s, 1)[0]
    mult, n = 1, 0
    while True:
        b = _recv_exact(s, 1)[0]
        n += (b & 0x7F) * mult
        if not b & 0x80:
            break
        mult *= 128
        if mult > 128 ** 3:
            raise ConnectionError("bad length")
    return first, (_recv_exact(s, n) if n else b"")


def _connect_pkt(client_id, user, password, keepalive=60):
    body = _str("MQTT") + bytes([4, 0xC2]) + struct.pack(">H", keepalive)
    body += _str(client_id) + _str(user) + _str(password)
    return _packet(0x10, body)


def _subscribe_pkt(topic, pid=1):
    return _packet(0x82, struct.pack(">H", pid) + _str(topic) + b"\x00")


def _publish_pkt(topic, payload):
    if not isinstance(payload, bytes):
        payload = payload.encode()
    return _packet(0x30, _str(topic) + payload)


def _merge(dst, src):
    # dicts merge deeper, everything else (incl. lists) is replaced
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _merge(dst[k], v)
        else:
            dst[k] = v
    return dst


class _Client(threading.Thread):
    """One per (ip, serial). Keeps the latest merged `print` report."""
    _all = {}
    _lock = threading.Lock()

    def __init__(self, ip, serial, code):
        super().__init__(daemon=True)
        self.ip, self.serial, self.code = ip, serial, code
        self.cache = {}
        self.ready = threading.Event()
        self.stop = False
        self.error = None
        self.auth_bad = False
        self.last_use = time.time()
        self.sock = None
        self.wlock = threading.Lock()

    @classmethod
    def get(cls, ip, serial, code):
        with cls._lock:
            c = cls._all.get((ip, serial))
            if c is None or not c.is_alive() or c.code != code:
                if c:
                    c.stop = True
                c = cls(ip, serial, code)
                cls._all[(ip, serial)] = c
                c.start()
            c.last_use = time.time()
            return c

    def publish(self, payload):
        data = _publish_pkt("device/%s/request" % self.serial, json.dumps(payload))
        with self.wlock:
            if not self.sock:
                raise connect.PrinterError("Not connected to the Bambu printer yet.")
            self.sock.sendall(data)

    def run(self):
        backoff = 2
        while not self.stop and time.time() - self.last_use < IDLE_STOP:
            try:
                self._session()
                backoff = 2
            except _AuthError:
                self.auth_bad = True
                self.error = "Access code is wrong. Check the code on the printer's screen."
                break
            except Exception as e:
                self.error = str(e) or e.__class__.__name__
            finally:
                with self.wlock:
                    s, self.sock = self.sock, None
                if s:
                    try:
                        s.close()
                    except Exception:
                        pass
            for _ in range(backoff * 2):
                if self.stop or time.time() - self.last_use >= IDLE_STOP:
                    break
                time.sleep(0.5)
            backoff = min(backoff * 2, 30)
        with self._lock:
            if self._all.get((self.ip, self.serial)) is self:
                del self._all[(self.ip, self.serial)]

    def _session(self):
        s = _open_sock(self.ip, MQTT_PORT, True)
        s.settimeout(10)
        s.sendall(_connect_pkt("beige-" + os.urandom(4).hex(), USER, self.code))
        first, body = _read_packet(s)
        if first >> 4 != 2 or len(body) < 2:
            raise ConnectionError("bad CONNACK")
        if body[1] in (4, 5):
            raise _AuthError()
        if body[1] != 0:
            raise ConnectionError("broker said no (%d)" % body[1])
        s.sendall(_subscribe_pkt("device/%s/report" % self.serial))
        with self.wlock:
            self.sock = s
        self.publish({"pushing": {"sequence_id": "0", "command": "pushall"}})
        self.error = None
        s.settimeout(1.0)
        last_ping = time.time()
        while not self.stop and time.time() - self.last_use < IDLE_STOP:
            if time.time() - last_ping >= PING_EVERY:
                with self.wlock:
                    s.sendall(b"\xc0\x00")
                last_ping = time.time()
            try:
                first, body = _read_packet(s)
            except (socket.timeout, TimeoutError):
                continue
            except ssl.SSLError as e:
                if "timed out" in str(e):
                    continue
                raise
            if first >> 4 == 3:
                self._on_publish(first, body)

    def _on_publish(self, first, body):
        tlen = struct.unpack(">H", body[:2])[0]
        i = 2 + tlen
        if (first >> 1) & 3:   # QoS>0 has a packet id, we only subscribe at 0
            i += 2
        try:
            msg = json.loads(body[i:].decode("utf-8", "replace"))
        except ValueError:
            return
        p = msg.get("print") if isinstance(msg, dict) else None
        if isinstance(p, dict):
            _merge(self.cache, p)
            self.ready.set()


class _AuthError(Exception):
    pass


# ---- upload ----

class _FTPS(ftplib.FTP_TLS):
    """Implicit FTPS (port 990). The stock class only does explicit."""
    use_tls = True   # tests flip this off to talk to a plain fake server

    def connect(self, host="", port=0, timeout=-999, source_address=None):
        if host:
            self.host = host
        if port:
            self.port = port
        if timeout != -999:
            self.timeout = timeout
        self.sock = socket.create_connection((self.host, self.port), self.timeout)
        self.af = self.sock.family
        if self.use_tls:
            self.sock = self.context.wrap_socket(self.sock, server_hostname=self.host)
        self.file = self.sock.makefile("r", encoding=self.encoding)
        self.welcome = self.getresp()
        return self.welcome

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p and self.use_tls:
            # data channel must reuse the control session or the printer refuses
            conn = self.context.wrap_socket(conn, server_hostname=self.host,
                                            session=self.sock.session)
        return conn, size


def _wrap_3mf(gcode_bytes):
    """Put plain G-code in the smallest 3MF the printer will accept."""
    md5 = hashlib.md5(gcode_bytes).hexdigest()
    ct = ('<?xml version="1.0" encoding="UTF-8"?>'
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
          '<Default Extension="gcode" ContentType="text/x.gcode"/>'
          '<Default Extension="md5" ContentType="text/plain"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel-1" '
            'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    model = ('<?xml version="1.0" encoding="UTF-8"?>'
             '<model unit="millimeter" xml:lang="en-US" '
             'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
             '<resources/><build/></model>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", rels)
        z.writestr("3D/3dmodel.model", model)
        z.writestr("Metadata/plate_1.gcode", gcode_bytes)
        z.writestr("Metadata/plate_1.gcode.md5", md5)
    return buf.getvalue(), md5


def _ams_map(slots):
    """Tool index -> AMS slot index (0-based), -1 for unused tools."""
    if isinstance(slots, dict):
        slots = [slots]
    slots = [s for s in (slots or []) if s and s.get("slot")]
    if not slots:
        return []
    m = [-1] * (max(int(s.get("tool", 0)) for s in slots) + 1)
    for s in slots:
        m[int(s.get("tool", 0))] = int(s["slot"]) - 1
    return m


def project_payload(name, md5, slots, level=True, flow=False):
    m = _ams_map(slots)
    return {"print": {
        "sequence_id": "1", "command": "project_file",
        "param": "Metadata/plate_1.gcode", "url": "ftp:///" + name, "md5": md5,
        "subtask_name": name.replace(".gcode.3mf", ""),
        "project_id": "0", "profile_id": "0", "task_id": "0", "subtask_id": "0",
        "timelapse": False, "bed_type": "auto",
        "bed_levelling": bool(level), "flow_cali": bool(flow),
        "vibration_cali": False, "layer_inspect": False,
        "use_ams": bool(m), "ams_mapping": m}}


class Bambu:
    def __init__(self, cfg):
        self.ip = (cfg.get("ip") or "").strip()
        self.serial = (cfg.get("serial") or "").strip()
        self.code = (cfg.get("checkCode") or "").strip()
        if not self.ip:
            raise connect.PrinterError("Add the printer's IP address first.")
        if not self.serial:
            raise connect.PrinterError("Add the printer's serial number first (it's on the printer's screen under device info).")
        if not self.code:
            raise connect.PrinterError("Add the printer's access code first (on its screen under network).")

    def _client(self):
        c = _Client.get(self.ip, self.serial, self.code)
        if not c.ready.wait(5):
            if c.auth_bad:
                raise connect.PrinterError(c.error)
            return c, False
        return c, True

    def status(self):
        c, ok = self._client()
        if not ok:
            return {"online": False, "name": "Bambu Lab", "state": "error", "progress": 0,
                    "file": "", "remaining": 0, "nozzle": 0, "bed": 0, "layer": 0,
                    "layers": 0, "elapsed": 0, "slots": [], "hasStation": False,
                    "snapshot": True}
        p = c.cache
        slots = []
        ams = (p.get("ams") or {}).get("ams") or []
        for i, unit in enumerate(ams):
            for t in (unit.get("tray") or []):
                try:
                    j = int(t.get("id", len(slots) % 4))
                except (TypeError, ValueError):
                    j = 0
                col = (t.get("tray_color") or "")[:6]
                slots.append({"slot": i * 4 + j + 1, "loaded": bool(t.get("tray_type")),
                              "material": t.get("tray_type") or "",
                              "color": "#" + (col if len(col) == 6 else "888888").upper()})
        gs = p.get("gcode_state") or "IDLE"
        return {
            "online": True, "name": p.get("subtask_name") or "Bambu Lab",
            "state": STATE.get(gs, "busy"),
            "progress": max(0.0, min(1.0, (p.get("mc_percent") or 0) / 100)),
            "file": p.get("subtask_name") or p.get("gcode_file") or "",
            "remaining": int((p.get("mc_remaining_time") or 0) * 60),
            "nozzle": p.get("nozzle_temper") or 0, "bed": p.get("bed_temper") or 0,
            "layer": p.get("layer_num") or 0, "layers": p.get("total_layer_num") or 0,
            "elapsed": 0, "slots": slots, "hasStation": bool(ams), "snapshot": True}

    def send(self, gcode_path, filename, start=True, slot=None, level=True, flow=False):
        with open(gcode_path, "rb") as f:
            data = f.read()
        base = os.path.basename(filename or gcode_path)
        for ext in (".3mf", ".gcode"):
            if base.lower().endswith(ext):
                base = base[:-len(ext)]
        name = base + ".gcode.3mf"
        blob, md5 = _wrap_3mf(data)
        try:
            ftp = _FTPS(context=_tls_ctx() if _FTPS.use_tls else None)
            ftp.connect(self.ip, FTP_PORT, timeout=30)
            ftp.login(USER, self.code, secure=_FTPS.use_tls)
            if _FTPS.use_tls:
                ftp.prot_p()
            conn = ftp.transfercmd("STOR " + name)
            view = memoryview(blob)
            for i in range(0, len(view), 65536):
                conn.sendall(view[i:i + 65536])
            conn.close()   # no unwrap(): the printer hangs on a TLS goodbye
            try:
                ftp.voidresp()
            except Exception:
                pass
            try:
                ftp.close()
            except Exception:
                pass
        except ftplib.error_perm as e:
            if str(e).startswith("530"):
                raise connect.PrinterError("Access code is wrong. Check the code on the printer's screen.")
            raise connect.PrinterError("The printer refused the upload: %s" % e)
        except (OSError, ftplib.Error) as e:
            raise connect.PrinterError("Couldn't upload to the Bambu printer: %s" % e)
        if not start:
            return {"ok": True, "message": "Sent %s to the printer." % name}
        c = _Client.get(self.ip, self.serial, self.code)
        c.ready.wait(5)
        if c.auth_bad:
            raise connect.PrinterError(c.error)
        c.publish(project_payload(name, md5, slot, level, flow))
        return {"ok": True, "message": "Sent %s and started the print." % name}

    def control(self, action):
        cmd = {"pause": "pause", "resume": "resume", "cancel": "stop"}.get(action)
        if not cmd:
            raise connect.PrinterError("Unknown action: %s" % action)
        c, ok = self._client()
        if not ok:
            raise connect.PrinterError("Couldn't reach the Bambu printer.")
        c.publish({"print": {"sequence_id": "0", "command": cmd, "param": ""}})
        return {"ok": True}

    def snapshot(self):
        """One JPEG frame from the P1/A1 camera, or None (X1 uses RTSP instead)."""
        try:
            s = _open_sock(self.ip, CAM_PORT, True, timeout=5)
            try:
                s.settimeout(5)
                s.sendall(struct.pack("<IIII", 0x40, 0x3000, 0, 0)
                          + USER.encode().ljust(32, b"\0") + self.code.encode().ljust(32, b"\0"))
                hdr = _recv_exact(s, 16)
                n = struct.unpack("<I", hdr[:4])[0]
                if not 0 < n < 8_000_000:
                    return None
                img = _recv_exact(s, n)
                return img if img[:2] == b"\xff\xd8" else None
            finally:
                s.close()
        except Exception:
            return None


# ---- discovery ----

def _parse_ssdp(data):
    try:
        text = data.decode("utf-8", "replace")
    except Exception:
        return None
    if "bambu" not in text.lower():
        return None
    h = {}
    for line in text.splitlines()[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            h[k.strip().lower()] = v.strip()
    loc = h.get("location", "").replace("http://", "").split("/")[0].split(":")[0]
    if not loc:
        return None
    return {"ip": loc, "name": h.get("devname.bambu.com", ""),
            "serial": h.get("usn", ""), "model": h.get("devmodel.bambu.com", "")}


def discover(wait=3.0):
    """Listen for the printers' SSDP broadcasts. Never raises."""
    found = {}
    s = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("", 2021))
        try:
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                         socket.inet_aton("239.255.255.250") + socket.inet_aton("0.0.0.0"))
        except OSError:
            pass
        end = time.time() + wait
        while time.time() < end:
            s.settimeout(max(0.1, end - time.time()))
            try:
                data, _ = s.recvfrom(4096)
            except (socket.timeout, OSError):
                continue
            r = _parse_ssdp(data)
            if r:
                found[r["ip"]] = r
    except Exception:
        return []
    finally:
        if s:
            s.close()
    return list(found.values())

"""Talk to printers over the local network.

flashforge: the HTTP API on port 8898 that Flashforge's own apps use (5M, 5M Pro, AD5X).
    Field names come from the community docs at
    https://gitlab.com/parallel-7/flashforge-api-docs (AD5X firmware 1.1.7).
moonraker: Klipper's web API. For a Snapmaker U1 (port 80), or an AD5X running ZMOD (port 7125).
creality_k1: Creality K1 / K1C / K1 Max stock firmware (WebSocket on 9999, HTTP upload).
"""
import base64
import http.client
import json
import re
import socket
import time
import urllib.error
import urllib.request
import uuid

TIMEOUT = 6


class PrinterError(Exception):
    pass


def _post_json(url, body, timeout=TIMEOUT):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            out = json.loads(r.read().decode("utf-8", "replace"))
    except (OSError, http.client.HTTPException) as e:
        raise PrinterError(f"Can't reach the printer at {url.split('/')[2]}. Is it on and on the same Wi-Fi? ({e})")
    except ValueError:
        raise PrinterError("The printer answered with something that isn't JSON.")
    if not isinstance(out, dict):
        raise PrinterError("The printer answered with something unexpected.")
    return out


def _multipart(fields, file_field, filename, data):
    boundary = "----easyslicer" + uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
                  f'Content-Type: application/octet-stream\r\n\r\n').encode())
    parts.append(data)
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _raw_post(host, port, path, body, headers, timeout=120):
    """POST with header names exactly as given. (urllib rewrites them as
    "Serialnumber", and the printer's own apps send "serialNumber".)"""
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.putrequest("POST", path)
        for k, v in headers.items():
            conn.putheader(k, v)
        conn.putheader("Content-Length", str(len(body)))
        conn.endheaders()
        conn.send(body)
        r = conn.getresponse()
        text = r.read().decode("utf-8", "replace")
    except (OSError, http.client.HTTPException) as e:
        raise PrinterError(f"Upload failed: can't reach the printer ({e}).")
    finally:
        conn.close()
    try:
        out = json.loads(text)
    except ValueError:
        raise PrinterError("The printer answered the upload with something that isn't JSON.")
    if not isinstance(out, dict):
        raise PrinterError("The printer answered the upload with something unexpected.")
    return out


# ---------------------------------------------------------------- Flashforge

class Flashforge:
    PORT = 8898

    def __init__(self, cfg):
        self.ip = (cfg.get("ip") or "").strip()
        self.serial = (cfg.get("serial") or "").strip()
        self.code = (cfg.get("checkCode") or "").strip()
        if not (self.ip and self.serial and self.code):
            raise PrinterError("Printer IP, serial number and check code are all needed.")
        self.base = f"http://{self.ip}:{self.PORT}"

    def _auth(self):
        return {"serialNumber": self.serial, "checkCode": self.code}

    def status(self):
        r = _post_json(self.base + "/detail", self._auth())
        if r.get("code") != 0:
            raise PrinterError(_ff_error(r))
        d = r.get("detail") or {}
        slots = []
        ms = d.get("matlStationInfo") or {}
        for s in ms.get("slotInfos") or []:
            slots.append({
                "slot": s.get("slotId"),
                "loaded": bool(s.get("hasFilament")),
                "material": s.get("materialName") or "",
                "color": s.get("materialColor") or "#888888",
            })
        return {
            "online": True,
            "name": d.get("name") or "AD5X",
            "state": d.get("status") or "unknown",
            "progress": d.get("printProgress"),
            "file": d.get("printFileName"),
            "remaining": d.get("estimatedTime"),
            "nozzle": d.get("rightTemp") or d.get("leftTemp"),
            "bed": d.get("platTemp"),
            "firmware": d.get("firmwareVersion"),
            "layer": d.get("printLayer"),
            "layers": d.get("targetPrintLayer"),
            "elapsed": d.get("printDuration"),
            "thumb": d.get("printFileThumbUrl") or "",
            # Flashforge's own camera, when one is fitted (the 5M Pro has one built in).
            "camera": d.get("cameraStreamUrl") or "",
            "slots": sorted(slots, key=lambda s: s["slot"] or 0),
            "hasStation": bool(d.get("hasMatlStation")),
        }

    def send(self, gcode_path, filename, start=True, slot=None, level=True, flow=False):
        with open(gcode_path, "rb") as f:
            data = f.read()
        headers = {
            "flowCalibration": "true" if flow else "false",
            "serialNumber": self.serial,
            "checkCode": self.code,
            "fileSize": str(len(data)),
            "printNow": "true" if start else "false",
            "levelingBeforePrint": "true" if level else "false",
        }
        # slot: one dict, or a list with one entry per colour in the model:
        # {"tool": 0-based colour, "slot": IFS slot 1-4, "material", "color" (spool), "toolColor" (model)}
        slots = slot if isinstance(slot, list) else ([{"tool": 0, **slot}] if slot else [])
        if not start:
            # Saved, not started: no colour choices, so the printer asks for them
            # when you start the file from its screen.
            pass
        elif slots:
            mapping = [{
                "toolId": int(x.get("tool", i)),
                "slotId": int(x["slot"]),
                "materialName": x.get("material") or "PLA",
                "toolMaterialColor": x.get("toolColor") or x.get("color") or "#FFFFFF",
                "slotMaterialColor": x.get("color") or "#FFFFFF",
            } for i, x in enumerate(slots)]
            headers.update({
                "useMatlStation": "true",
                "gcodeToolCnt": str(len(mapping)),
                "materialMappings": base64.b64encode(json.dumps(mapping).encode()).decode(),
            })
        else:
            headers["useMatlStation"] = "false"
        body, ctype = _multipart({}, "gcodeFile", filename, data)
        headers["Content-Type"] = ctype
        resp = _raw_post(self.ip, self.PORT, "/uploadGcode", body, headers)
        if resp.get("code") != 0:
            raise PrinterError(_ff_error(resp))
        return {"ok": True, "message": "Sent. The printer is starting." if start else "Sent to the printer's storage."}

    def clear(self):
        """The network version of tapping Done after a print, so the printer takes
        the next file. Flashforge's own apps send this; not yet confirmed on every
        model, so a refusal is reported, not hidden."""
        r = _post_json(self.base + "/control", {**self._auth(),
                       "payload": {"cmd": "stateCtrl_cmd", "args": {"action": "setClearPlatform"}}})
        if r.get("code") != 0:
            raise PrinterError("The printer didn't take the clear command. Tap Done on its screen instead.")
        return {"ok": True}

    def control(self, action):
        cmd = {"pause": "pause", "resume": "continue", "cancel": "cancel"}[action]
        r = _post_json(self.base + "/control", {**self._auth(),
                       "payload": {"cmd": "jobCtl_cmd", "args": {"jobID": "", "action": cmd}}})
        if r.get("code") != 0:
            raise PrinterError(_ff_error(r))
        return {"ok": True}


def _ff_error(r):
    code = r.get("code")
    known = {1: "The printer says the check code is different. It can change (say after a reset or switching LAN mode), "
                "so copy it again from the printer's network screen, where its IP address is shown.",
             2: "The printer is busy. Wait for the current job to finish.",
             3: "The printer can't find that file.",
             -1: "The printer rejected the request (parameter error)."}
    return known.get(code, f"The printer said: {r.get('message') or 'error'} (code {code}).")


def _valid_ip(ip):
    try:
        socket.inet_aton(ip)
        return ip.count(".") == 3
    except OSError:
        return False


def find_flashforge_at(ip, wait=2.0):
    """Ask one IP directly, for when the Wi-Fi search finds nothing. Broadcasts
    don't cross between networks (an IoT or guest Wi-Fi and the main one), and
    some mesh routers drop them.

    1. The same discovery packet, sent straight to the IP.
    2. The older TCP port 8899 ("~M115" lists the machine name and serial).
    3. Port 8898 open but no serial: it's there, the serial must be typed in.
    """
    ip = (ip or "").strip()
    if not _valid_ip(ip):
        raise PrinterError("That doesn't look like an IP address (like 192.168.1.50).")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(0.3)
    try:
        sock.bind(("", 0))
        for port in (48899, 19000):
            try:
                sock.sendto(b"easy-slicer", (ip, port))
            except OSError:
                pass
        end = time.time() + wait
        while time.time() < end:
            try:
                data, (src, _) = sock.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError:
                break
            if src == ip and len(data) > 0x92:
                return {"ip": ip, "how": "udp",
                        "name": data[0:128].split(b"\0")[0].decode("utf-8", "replace"),
                        "serial": data[0x92:0x92 + 128].split(b"\0")[0].decode("utf-8", "replace"),
                        "lanOnly": data[0x90] == 0}
    finally:
        sock.close()

    try:
        with socket.create_connection((ip, 8899), timeout=3) as c:
            c.settimeout(3)

            def ask(cmd):
                c.sendall(cmd.encode() + b"\r\n")
                buf = b""
                while b"ok" not in buf.lower() and len(buf) < 4096:
                    chunk = c.recv(1024)
                    if not chunk:
                        break
                    buf += chunk
                return buf.decode("utf-8", "replace")

            ask("~M601 S1")
            info = ask("~M115")
            try:
                ask("~M602")
            except OSError:
                pass
        fields = {}
        for line in info.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                fields[k.strip().lower()] = v.strip()
        serial = fields.get("sn") or fields.get("serial number") or ""
        name = fields.get("machine name") or fields.get("machine type") or ""
        if serial or name:
            return {"ip": ip, "name": name, "serial": serial, "how": "tcp8899"}
    except OSError:
        pass

    try:
        socket.create_connection((ip, 8898), timeout=3).close()
        return {"ip": ip, "name": "Flashforge printer", "serial": "", "how": "port8898"}
    except OSError:
        pass
    raise PrinterError(f"Nothing answered at {ip}. Check the IP on the printer (Settings, Network) "
                       "and that this PC can reach that network.")


def discover_flashforge(wait=2.5):
    """Find Flashforge printers on this network. Any UDP packet gets a reply."""
    found = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(0.3)
    try:
        sock.bind(("", 0))
        for target in (("255.255.255.255", 48899), ("225.0.0.9", 19000)):
            try:
                sock.sendto(b"easy-slicer", target)
            except OSError:
                pass
        end = time.time() + wait
        while time.time() < end:
            try:
                data, (ip, _) = sock.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError:
                break
            if len(data) < 196:
                continue
            name = data[0:128].split(b"\0")[0].decode("utf-8", "replace")
            serial = data[0x92:0x92 + 128].split(b"\0")[0].decode("utf-8", "replace") if len(data) >= 0x92 + 1 else ""
            mode = data[0x90] if len(data) > 0x90 else None
            found[ip] = {"ip": ip, "name": name, "serial": serial, "lanOnly": mode == 0}
    finally:
        sock.close()
    return list(found.values())


# ---------------------------------------------------------------- Moonraker

class Moonraker:
    def __init__(self, cfg):
        self.ip = (cfg.get("ip") or "").strip()
        if not self.ip:
            raise PrinterError("Printer IP is needed.")
        self.port = int(cfg.get('port') or 7125)
        self.base = f"http://{self.ip}:{self.port}"

    _woke = {}   # ip -> when the camera was last woken

    def snapshot(self):
        """A JPEG from a Snapmaker U1's camera (stock firmware lets it sleep;
        camera.start_monitor wakes it and it writes camera/monitor.jpg, checked
        on firmware 2.1.2). None for printers without one."""
        if time.time() - self._woke.get(self.ip, 0) > 8:
            try:
                s, buf = _ws_open(self.ip, self.port, path="/websocket")
                try:
                    _ws_send(s, json.dumps({"jsonrpc": "2.0", "method": "camera.start_monitor",
                                            "params": {"domain": "lan", "interval": 1}, "id": 1}))
                    _ws_messages(s, buf, 0.5)
                finally:
                    s.close()
            except (OSError, PrinterError):
                return None
            fresh = self.ip not in self._woke
            self._woke[self.ip] = time.time()
            if fresh:
                time.sleep(2.5)
        try:
            with urllib.request.urlopen(self.base + "/server/files/camera/monitor.jpg", timeout=TIMEOUT) as r:
                return r.read()
        except Exception:
            return None

    def has_macro(self, name):
        """True when the printer has a G-code macro with this name."""
        try:
            with urllib.request.urlopen(self.base + "/printer/objects/list", timeout=TIMEOUT) as r:
                return "gcode_macro " + name.lower() in [o.lower() for o in json.loads(r.read())["result"]["objects"]]
        except Exception:
            return False

    def has_snapshot(self):
        try:
            with urllib.request.urlopen(self.base + "/printer/objects/list", timeout=TIMEOUT) as r:
                return "defect_detection" in json.loads(r.read())["result"]["objects"]
        except Exception:
            return False

    def bed_mesh(self):
        """The printer's last probed bed mesh as [{x, y, z}], or [] if it has none."""
        try:
            with urllib.request.urlopen(self.base + "/printer/objects/query?bed_mesh", timeout=TIMEOUT) as r:
                m = json.loads(r.read())["result"]["status"].get("bed_mesh") or {}
        except Exception as e:
            raise PrinterError(f"Can't reach the printer at {self.base} ({e}).")
        rows = m.get("probed_matrix") or []
        lo, hi = m.get("mesh_min") or [0, 0], m.get("mesh_max") or [0, 0]
        if not rows or not rows[0] or len(rows) < 2 or len(rows[0]) < 2:
            return []
        ny, nx = len(rows), len(rows[0])
        return [{"x": round(lo[0] + i * (hi[0] - lo[0]) / (nx - 1), 2), "y": round(lo[1] + j * (hi[1] - lo[1]) / (ny - 1), 2),
                 "z": round(float(z), 4)} for j, row in enumerate(rows) for i, z in enumerate(row)]

    def status(self):
        url = self.base + "/printer/objects/query?print_stats&display_status&virtual_sdcard&extruder&heater_bed"
        try:
            with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
                s = json.loads(r.read())["result"]["status"]
        except Exception as e:
            raise PrinterError(f"Can't reach the printer at {self.base} ({e}).")
        return {
            "online": True, "name": "Klipper printer",
            "state": s.get("print_stats", {}).get("state", "unknown"),
            # Some setups never fill display_status, so fall back to the file position.
            "progress": s.get("display_status", {}).get("progress") or s.get("virtual_sdcard", {}).get("progress"),
            "file": s.get("print_stats", {}).get("filename"),
            "nozzle": s.get("extruder", {}).get("temperature"),
            "bed": s.get("heater_bed", {}).get("temperature"),
            "slots": [], "hasStation": False,
            # A camera that gives still pictures (Snapmaker U1): the app refreshes it.
            "snapshot": self.ip in self._woke or self.has_snapshot(),
        }

    def send(self, gcode_path, filename, start=True, slot=None, level=True, flow=False):
        with open(gcode_path, "rb") as f:
            data = f.read()
        body, ctype = _multipart({"print": "true" if start else "false"}, "file", filename, data)
        req = urllib.request.Request(self.base + "/server/files/upload", data=body, method="POST",
                                     headers={"Content-Type": ctype})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                reply = r.read()
        except Exception as e:
            raise PrinterError(f"Upload failed ({e}).")
        try:
            d = json.loads(reply)
            d = d.get("result", d)
            refused = start and d.get("print_started") is False and not d.get("print_queued")
        except (ValueError, AttributeError):
            refused = False
        if refused:
            raise PrinterError("The file was uploaded but the printer didn't start it. Check its screen.")
        return {"ok": True, "message": "Sent. The printer is starting." if start else "Uploaded."}

    def control(self, action):
        path = {"pause": "/printer/print/pause", "resume": "/printer/print/resume", "cancel": "/printer/print/cancel"}[action]
        _post_json(self.base + path, {})
        return {"ok": True}


# ---------------------------------------------------------------- Creality K1 family (stock firmware)

def _ws_open(ip, port, protocol=None, timeout=TIMEOUT, path="/"):
    """A tiny WebSocket client (the K1's stock firmware talks JSON over one)."""
    s = socket.create_connection((ip, port), timeout=timeout)
    key = base64.b64encode(uuid.uuid4().bytes).decode()
    s.sendall((f"GET {path} HTTP/1.1\r\nHost: {ip}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
               + (f"Sec-WebSocket-Protocol: {protocol}\r\n" if protocol else "") + "\r\n").encode())
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = s.recv(1024)
        if not chunk:
            raise PrinterError("The printer closed the connection.")
        head += chunk
    if b" 101 " not in head.split(b"\r\n", 1)[0]:
        raise PrinterError("The printer didn't accept the connection.")
    return s, head.split(b"\r\n\r\n", 1)[1]


def _ws_send(s, text):
    data = text.encode()
    mask = uuid.uuid4().bytes[:4]
    n = len(data)
    head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + n.to_bytes(2, "big"))
    s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))


def _ws_messages(s, buf, seconds):
    """Text messages received over the next few seconds."""
    end = time.time() + seconds
    out = []
    while True:
        while len(buf) >= 2:
            n, at = buf[1] & 0x7F, 2
            if n == 126:
                if len(buf) < 4:
                    break
                n, at = int.from_bytes(buf[2:4], "big"), 4
            elif n == 127:
                if len(buf) < 10:
                    break
                n, at = int.from_bytes(buf[2:10], "big"), 10
            if len(buf) < at + n:
                break
            if buf[0] & 0x0F == 1:
                out.append(buf[at:at + n].decode("utf-8", "replace"))
            buf = buf[at + n:]
        left = end - time.time()
        if left <= 0:
            break
        s.settimeout(left)
        try:
            chunk = s.recv(65536)
        except socket.timeout:
            break
        if not chunk:
            break
        buf += chunk
    return out


class CrealityK1:
    """K1 / K1C / K1 Max on stock firmware: status and start over the WebSocket
    on port 9999, upload over HTTP on port 80 (what Creality Print itself uses)."""
    STATES = {1: "printing", 9: "printing", 5: "paused", 4: "stopped", 2: "finished", 0: "idle"}

    def __init__(self, cfg):
        self.ip = (cfg.get("ip") or "").strip()
        if not self.ip:
            raise PrinterError("Printer IP is needed.")

    def _talk(self, cmd, seconds):
        try:
            s, buf = _ws_open(self.ip, 9999, "wsslicer")
        except OSError as e:
            raise PrinterError(f"Can't reach the printer at {self.ip} ({e}).")
        try:
            _ws_send(s, json.dumps(cmd, separators=(",", ":")))
            return _ws_messages(s, buf, seconds)
        except OSError as e:
            raise PrinterError(f"Lost the printer at {self.ip} ({e}).")
        finally:
            s.close()

    def status(self):
        st = {}
        for m in self._talk({"method": "get", "params": {"ReqPrinterPara": 1}}, 2.5):
            try:
                d = json.loads(m)
            except ValueError:
                continue
            if isinstance(d, dict):
                st.update(d)

        def num(v):
            try:
                return float(v)
            except (TypeError, ValueError):
                return None
        code = num(st.get("state"))
        state = self.STATES.get(int(code) if code is not None else 0, "idle")
        file = (st.get("printFileName") or "").replace("\\", "/").rsplit("/", 1)[-1] or None
        return {"online": True, "name": st.get("hostname") or "Creality K1",
                "state": state, "progress": num(st.get("printProgress")), "file": file,
                "nozzle": num(st.get("nozzleTemp")), "bed": num(st.get("bedTemp0")),
                "slots": [], "hasStation": False,
                # The K1's camera is live WebRTC; the app talks to it through /api/webrtc.
                "webrtc": True}

    def webrtc(self, offer_b64):
        """Pass the browser's WebRTC offer to the camera, return its answer. Creality's
        format: base64 of {"type": "offer", "sdp": ...} both ways."""
        # Browsers hide this PC's address behind a random ".local" name, which the
        # printer can't look up; put the real address (the one facing the printer) back.
        offer = json.loads(base64.b64decode(offer_b64))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((self.ip, 8000))
            mine = s.getsockname()[0]
        offer["sdp"] = re.sub(r"[0-9a-fA-F-]{36}\.local", mine, offer["sdp"])
        offer_b64 = base64.b64encode(json.dumps(offer).encode()).decode()
        req = urllib.request.Request(f"http://{self.ip}:8000/call/webrtc_local", data=offer_b64.encode(),
                                     headers={"Content-Type": "plain/text"}, method="POST")
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.read().decode().strip()

    def send(self, gcode_path, filename, start=True, slot=None, level=True, flow=False):
        with open(gcode_path, "rb") as f:
            data = f.read()
        body, ctype = _multipart({}, "file", filename, data)
        req = urllib.request.Request(f"http://{self.ip}/upload/{filename}", data=body, method="POST",
                                     headers={"Content-Type": ctype})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                r.read()
        except Exception as e:
            raise PrinterError(f"Upload failed ({e}).")
        if start:
            self._talk({"method": "set",
                        "params": {"opGcodeFile": "printprt:/usr/data/printer_data/gcodes/" + filename}}, 1.5)
        return {"ok": True, "message": "Sent. The printer is starting." if start else "Uploaded."}

    def control(self, action):
        name, value = {"pause": ("pause", 1), "resume": ("pause", 0), "cancel": ("stop", 1)}[action]
        self._talk({"method": "set", "params": {name: value}}, 1)
        return {"ok": True}


class NoConnection:
    """A printer added without a network connection: slice and save the file."""
    def __init__(self, cfg):
        pass

    def status(self):
        raise PrinterError("This printer has no network connection set up. Slice, then save the file and copy it over.")

    send = control = lambda self, *a, **k: self.status()


DRIVERS = {"flashforge": Flashforge, "moonraker": Moonraker, "creality_k1": CrealityK1, "none": NoConnection}

# What each driver needs and how to describe it. "module"/"cls" mean the driver
# lives in its own file and is loaded only when used. "port" is what netscan probes.
DRIVER_INFO = {
    "moonraker": {"label": "Klipper / Moonraker (Voron, Sovol, Elegoo, Snapmaker, Qidi...)", "fields": ["ip", "port"],
                  "labels": {}, "placeholders": {}, "port": 7125, "default_port": 7125,
                  "help": "The printer's IP address. Port is usually 7125 (Snapmaker U1: 80)."},
    "creality_k1": {"label": "Creality stock firmware (K1, K1C, K1 Max, Ender-3 V3, Hi...)", "fields": ["ip"],
                    "labels": {}, "placeholders": {}, "port": 9999,
                    "help": "The printer's IP address: Settings, Network on the printer."},
    "flashforge": {"label": "Flashforge (AD5X, Adventurer 5M / 5M Pro)", "fields": ["ip", "serial", "checkCode"],
                   "labels": {}, "placeholders": {}, "port": 8898,
                   "help": "IP, serial number (Settings, About) and check code (network screen)."},
    "none": {"label": "No connection: slice and save the file only", "fields": [],
             "labels": {}, "placeholders": {}, "help": "Slices to a file you copy over yourself."},
    "octoprint": {"label": "OctoPrint (experimental)", "experimental": True, "fields": ["ip", "port", "checkCode"],
                  "labels": {"checkCode": "API key"}, "placeholders": {"checkCode": "From OctoPrint, Settings, API"},
                  "port": 80, "default_port": 80, "module": "drv_octoprint", "cls": "OctoPrint",
                  "help": "The IP address of the OctoPrint box and an API key (OctoPrint settings, Application Keys)."},
    "prusalink": {"label": "PrusaLink, experimental (Prusa MK4, MK3.9, XL, MINI, CORE)", "experimental": True, "fields": ["ip", "user", "checkCode"],
                  "labels": {"user": "User name (blank = API key)", "checkCode": "Password or API key"},
                  "placeholders": {"user": "maker"}, "port": 80, "module": "drv_prusalink", "cls": "PrusaLink",
                  "help": "The printer's IP address, plus the user name and password (or API key) from the printer's network settings."},
    "bambu": {"label": "Bambu Lab LAN mode (experimental)", "experimental": True, "fields": ["ip", "serial", "checkCode"],
              "labels": {"checkCode": "Access code"}, "placeholders": {"serial": "Printer's serial number"},
              "port": 8883, "module": "drv_bambu", "cls": "Bambu",
              "help": "Turn on LAN mode on the printer. IP, serial number and access code are on its network screen."},
    "elegoo": {"label": "Elegoo SDCP, experimental (Centauri Carbon, Saturn...)", "experimental": True, "fields": ["ip"],
               "labels": {}, "placeholders": {}, "port": 3030, "module": "drv_elegoo", "cls": "ElegooSDCP",
               "help": "The printer's IP address: Settings, Network on the printer."},
    "duet": {"label": "Duet / RepRapFirmware (experimental)", "experimental": True, "fields": ["ip", "checkCode"],
             "labels": {"checkCode": "Password (blank if none)"}, "placeholders": {}, "port": 80,
             "module": "drv_duet", "cls": "Duet",
             "help": "The board's IP address, plus its password if you set one."},
}


def driver_class(name):
    if name in DRIVERS:
        return DRIVERS[name]
    info = DRIVER_INFO.get(name)
    if not info or not info.get("module"):
        raise PrinterError(f"Beige can't talk to this kind of printer yet ({name}). "
                           "Slice, then save the file and copy it over.")
    try:
        import importlib
        return getattr(importlib.import_module(info["module"]), info["cls"])
    except (ImportError, AttributeError) as e:
        raise PrinterError(f"The {info['label']} connection isn't available in this install ({e}).")


def driver_info(name):
    info = DRIVER_INFO.get(name)
    if not info:
        return {}
    out = {k: v for k, v in info.items() if k not in ("module", "cls")}
    out["fields"] = list(info["fields"])
    out["labels"] = dict(info.get("labels", {}))
    out["placeholders"] = dict(info.get("placeholders", {}))
    return out


def connect(printer_def, cfg):
    conn = printer_def["connection"]
    if conn.get("default_port") and not cfg.get("port"):
        cfg = {**cfg, "port": conn["default_port"]}
    return driver_class(conn["driver"])(cfg)

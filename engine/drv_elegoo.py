"""Elegoo printers that speak SDCP (Centauri Carbon and friends).

Status and commands go over a WebSocket on port 3030, uploads over HTTP on the
same port, and finding printers uses a UDP broadcast on port 3000.
"""
import hashlib
import json
import socket
import time
import urllib.error
import urllib.request
import uuid

import connect

CHUNK = 1024 * 1024


def _parse_udp(data):
    try:
        d = json.loads(data.decode("utf-8", "replace"))
    except ValueError:
        return None
    d = d.get("Data") if isinstance(d, dict) else None
    return d if isinstance(d, dict) and d.get("MainboardID") else None


class ElegooSDCP:
    UDP_PORT = 3000      # a class attribute so tests can point it at a fake
    _boards = {}         # ip -> MainboardID, it never changes for a printer

    def __init__(self, cfg):
        self.ip = (cfg.get("ip") or "").strip()
        if not self.ip:
            raise connect.PrinterError("Printer IP is needed.")
        self.port = int(cfg.get("port") or 3030)

    def _board(self):
        if self.ip in self._boards:
            return self._boards[self.ip]
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.5)
        try:
            for _ in range(3):
                try:
                    sock.sendto(b"M99999", (self.ip, self.UDP_PORT))
                    data, _addr = sock.recvfrom(8192)
                except socket.timeout:
                    continue
                except OSError:
                    break
                d = _parse_udp(data)
                if d:
                    self._boards[self.ip] = d["MainboardID"]
                    return d["MainboardID"]
        finally:
            sock.close()
        raise connect.PrinterError(f"The printer at {self.ip} didn't answer. Is it on and on the same Wi-Fi?")

    def _request(self, board, cmd, data, rid=None):
        rid = rid or uuid.uuid4().hex
        return rid, json.dumps({"Id": "", "Data": {"Cmd": cmd, "Data": data, "RequestID": rid,
                                                    "MainboardID": board, "TimeStamp": int(time.time()), "From": 1},
                                "Topic": "sdcp/request/" + board})

    def _talk(self, cmds, seconds):
        """Send commands over one websocket, return everything it says back as dicts."""
        board = self._board()
        try:
            s, buf = connect._ws_open(self.ip, self.port, path="/websocket")
        except OSError as e:
            raise connect.PrinterError(f"Can't reach the printer at {self.ip} ({e}).")
        try:
            for cmd, data in cmds:
                connect._ws_send(s, self._request(board, cmd, data)[1])
            raw = connect._ws_messages(s, buf, seconds)
        except OSError as e:
            raise connect.PrinterError(f"Lost the printer at {self.ip} ({e}).")
        finally:
            s.close()
        out = []
        for m in raw:
            try:
                d = json.loads(m)
            except ValueError:
                continue
            if isinstance(d, dict):
                out.append(d)
        return out

    def _command(self, cmd, data):
        for d in self._talk([(cmd, data)], 1.5):
            r = d.get("Data") or {}
            if r.get("Cmd") == cmd and isinstance((r.get("Data") or {}), dict):
                ack = (r.get("Data") or {}).get("Ack", 0)
                if ack not in (0, None):
                    raise connect.PrinterError(f"The printer refused that (code {ack}).")
                return r.get("Data") or {}
        return {}

    def status(self):
        msgs = self._talk([(0, {}), (386, {"Enable": 1})], 1.5)
        st, cam = None, ""
        for d in msgs:
            if isinstance(d.get("Status"), dict):
                st = d["Status"]
            r = (d.get("Data") or {})
            if r.get("Cmd") == 386:
                url = ((r.get("Data") or {}).get("VideoUrl") or "")
                if url and not url.startswith("http"):
                    url = "http://" + url
                cam = url
        if st is None:
            raise connect.PrinterError("The printer didn't send its status. Try again in a moment.")
        info = st.get("PrintInfo") or {}
        cur = st.get("CurrentStatus") or [0]
        cur = cur if isinstance(cur, list) else [cur]
        ps = info.get("Status")
        if ps == 6:
            state = "paused"
        elif ps == 16:
            state = "heating"
        elif 1 in cur:
            state = "printing"
        elif ps == 9:
            state = "finished"
        elif ps == 8:
            state = "cancelled"
        else:
            state = "idle"
        tot, now = info.get("TotalTicks"), info.get("CurrentTicks")
        out = {
            "online": True, "name": "Elegoo printer", "state": state,
            "progress": (info.get("Progress") or 0) / 100.0,
            "file": info.get("Filename") or None,
            "remaining": max(0, (tot - now) // 1000) if isinstance(tot, (int, float)) and isinstance(now, (int, float)) else None,
            "nozzle": st.get("TempOfNozzle"), "bed": st.get("TempOfHotbed"),
            "layer": info.get("CurrentLayer"), "layers": info.get("TotalLayer"),
            "elapsed": now // 1000 if isinstance(now, (int, float)) else None,
            "slots": [], "hasStation": False,
        }
        if cam:
            out["camera"] = cam
        return out

    def send(self, gcode_path, filename, start=True, slot=None, level=True, flow=False):
        with open(gcode_path, "rb") as f:
            data = f.read()
        md5 = hashlib.md5(data).hexdigest()
        uid = uuid.uuid4().hex
        url = f"http://{self.ip}:{self.port}/uploadFile/upload"
        for off in range(0, max(len(data), 1), CHUNK):
            body, ctype = connect._multipart(
                {"S-File-MD5": md5, "Check": 1, "Offset": off, "Uuid": uid, "TotalSize": len(data)},
                "File", filename, data[off:off + CHUNK])
            req = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": ctype})
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    resp = json.loads(r.read().decode("utf-8", "replace"))
            except (OSError, ValueError) as e:
                raise connect.PrinterError(f"Upload failed ({e}).")
            if str(resp.get("code")) != "000000":
                raise connect.PrinterError(f"The printer refused the upload: {resp.get('message') or resp.get('code')}.")
        if start:
            self._command(128, {"Filename": "/local/" + filename, "StartLayer": 0,
                                "Calibration_switch": int(bool(level)), "PrintPlatformType": 0, "Tlapse": 0})
        return {"ok": True, "message": "Sent. The printer is starting." if start else "Uploaded."}

    def control(self, action):
        self._command({"pause": 129, "resume": 131, "cancel": 130}[action], {})
        return {"ok": True}


def discover(wait=2.5):
    """Find Elegoo printers on this network: [{ip, name, mainboard, model}]."""
    found = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(0.3)
    try:
        try:
            sock.bind(("", 0))
            sock.sendto(b"M99999", ("255.255.255.255", ElegooSDCP.UDP_PORT))
        except OSError:
            return []
        end = time.time() + wait
        while time.time() < end:
            try:
                data, (src, _p) = sock.recvfrom(8192)
            except socket.timeout:
                continue
            except OSError:
                break
            d = _parse_udp(data)
            if d:
                ip = d.get("MainboardIP") or src
                found[ip] = {"ip": ip, "name": d.get("Name") or d.get("MachineName") or "Elegoo printer",
                             "mainboard": d["MainboardID"], "model": d.get("MachineName") or ""}
    finally:
        sock.close()
    return list(found.values())

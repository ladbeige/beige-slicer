"""Bed scan: Beige Slicer probes the bed itself and builds its own map.

The stock AD5X won't hand over its bed mesh, but it will say where the nozzle
is (~M114 on TCP port 8899). So the app sends a small job that touches the bed
at a grid of points and pauses at each one, and reads the height where the
nozzle stopped. Heights are relative: the map shows how far each spot sits
above or below the average, which is what matters for the first layer.
"""
import json
import re
import socket
import struct
import threading
import time
from pathlib import Path

from paths import DATA

SCANS = DATA / "bedscans.json"
N = 5                 # 5 x 5 points
DWELL_MS = 2500       # pause at each touch so the app can read the height
SAFE_Z = 5.0
TIMEOUT = 20 * 60


def grid(lo, hi, n=N):
    """Points row by row, snaking back and forth to keep travel short."""
    step = (hi - lo) / (n - 1)
    pts = []
    for j in range(n):
        row = [(round(lo + i * step, 1), round(lo + j * step, 1)) for i in range(n)]
        pts += row if j % 2 == 0 else row[::-1]
    return pts


def _box_stl(size=10.0, height=0.4):
    """A tiny flat box, sliced only to borrow a real file's header."""
    s, h = size / 2, height
    v = [(-s, -s, 0), (s, -s, 0), (s, s, 0), (-s, s, 0), (-s, -s, h), (s, -s, h), (s, s, h), (-s, s, h)]
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    out = bytearray(80) + struct.pack("<I", len(faces))
    for f in faces:
        out += struct.pack("<3f", 0, 0, 0)
        for i in f:
            out += struct.pack("<3f", *v[i])
        out += b"\0\0"
    return bytes(out)


def build_file(slicer, printer, workdir, points, bed_temp):
    """A job the printer will run like a print: a real slice's header and
    settings block, with the probing routine as the body."""
    res = slicer.slice_parts(printer, [(_box_stl(), 0)], {}, ["PLA"], workdir)
    text = Path(res["gcode"]).read_text(encoding="utf-8", errors="replace")
    a = text.index("; EXECUTABLE_BLOCK_START")
    b = text.index("; EXECUTABLE_BLOCK_END")
    body = [
        "; EXECUTABLE_BLOCK_START",
        "; Beige Slicer bed scan: touch the bed at each point and pause there",
        f"M140 S{bed_temp}", "M104 S150 ; warm, not oozing", f"M190 S{bed_temp}",
        "G28", "G90", "M109 S150",
    ]
    for x, y in points:
        body += [f"G1 Z{SAFE_Z} F900", f"G1 X{x} Y{y} F6000", "PROBE", f"G4 P{DWELL_MS}"]
    body += ["G1 Z20 F900", "G1 X110 Y200 F6000", "M104 S0", "M140 S0", "M84", ""]
    path = Path(workdir) / "beige-bed-scan.gcode"
    path.write_text(text[:a] + "\n".join(body) + "\n" + text[b:], encoding="utf-8")
    return str(path)


def _ask(c, cmd, wait=2.0):
    c.sendall((cmd + "\r\n").encode())
    c.settimeout(wait)
    out, t = b"", time.time()
    while time.time() - t < wait:
        try:
            d = c.recv(65536)
        except socket.timeout:
            break
        if not d:
            break
        out += d
        if out.rstrip().endswith(b"ok"):
            break
    return out.decode(errors="replace")


POS = re.compile(r"X:(-?[\d.]+)\s+Y:(-?[\d.]+)\s+Z:(-?[\d.]+)")


class Scan:
    """Follows one scan job and records the touch height at each point."""

    def __init__(self, ip, points, get_status, port=8899, printer=None):
        self.printer = printer
        self.ip, self.port, self.points, self.get_status = ip, port, points, get_status
        self.z = {}            # point index -> height
        self.state = "starting"
        self.error = ""
        self.started = time.time()
        self.stop = False

    def view(self):
        return {"state": self.state, "error": self.error, "total": len(self.points),
                "done": len(self.z), "elapsed": int(time.time() - self.started),
                "points": [{"x": x, "y": y, "z": self.z.get(i)} for i, (x, y) in enumerate(self.points)]}

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()
        return self

    def _near(self, x, y):
        for i, (px, py) in enumerate(self.points):
            if abs(px - x) < 0.3 and abs(py - y) < 0.3:
                return i
        return None

    def _run(self):
        try:
            with socket.create_connection((self.ip, self.port), timeout=5) as c:
                _ask(c, "~M601 S1")
                recent, last_check, moved = [], 0, False
                while not self.stop and time.time() - self.started < TIMEOUT:
                    m = POS.search(_ask(c, "~M114"))
                    if m:
                        x, y, z = (float(v) for v in m.groups())
                        recent = (recent + [(x, y, z)])[-3:]
                        i = self._near(x, y)
                        if i is not None:
                            moved = True
                            self.state = "scanning"
                        # Stopped below the safe height at a grid point: that's a touch.
                        if (i is not None and i not in self.z and z < SAFE_Z - 0.5 and len(recent) == 3
                                and all(abs(r[2] - z) < 0.0005 and abs(r[0] - x) < 0.01 for r in recent)):
                            self.z[i] = round(z, 3)
                    if len(self.z) == len(self.points):
                        self.state = "done"
                        break
                    if time.time() - last_check > 5:
                        last_check = time.time()
                        try:
                            st = self.get_status() or {}
                        except Exception:   # one missed answer must not leave the scan "running" for good
                            st = {}
                        busy = st.get("state") not in ("ready", "completed", "cancel", "standby", "complete", "cancelled")
                        if not busy and time.time() - self.started > 60:
                            self.state = "stopped" if moved else "didnt_start"
                            break
                    time.sleep(0.3)
                else:
                    if not self.stop:
                        self.state = "timeout"
                _ask(c, "~M602")
        except OSError as e:
            self.state, self.error = "error", f"Lost touch with the printer ({e})."
        if self.stop:
            self.state = "cancelled"
        if self.z:
            save(self.view(), getattr(self, "printer", None))


def load():
    try:
        return json.loads(SCANS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def save(view, printer=None):
    scans = load()
    scans.append({"at": time.strftime("%Y-%m-%d %H:%M"), "points": view["points"], "complete": view["state"] == "done",
                  "printer": printer})
    SCANS.write_text(json.dumps(scans[-10:], indent=1), encoding="utf-8")

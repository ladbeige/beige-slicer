"""A still photo from a Creality K1's camera, for the Discord posts.

The K1 only streams live WebRTC (port 8000). go2rtc, a small free program, turns
that into a picture, but needs ffmpeg to do it. If either is missing this simply
returns None and the post uses the model's preview instead.
"""
import os
import shutil
import socket
import subprocess
import threading
import urllib.request
from pathlib import Path

from paths import DATA

ROOT = Path(__file__).resolve().parent.parent
PORT = 18984          # not go2rtc's usual 1984, so it never meets one you run yourself
LOCK = threading.Lock()
PROC = [None]
STREAMS = {}


def find_go2rtc():
    for p in (ROOT / "go2rtc" / "go2rtc.exe", DATA / "go2rtc" / "go2rtc.exe"):
        if p.is_file():
            return p
    return None


def find_ffmpeg():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    for p in (ROOT / "ffmpeg" / "ffmpeg.exe", DATA / "ffmpeg" / "ffmpeg.exe"):
        if p.is_file():
            return str(p)
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    if base.is_dir():
        for p in base.glob("Gyan.FFmpeg*/**/bin/ffmpeg.exe"):
            return str(p)
    return None


def available():
    return bool(find_go2rtc() and find_ffmpeg())


def _up():
    try:
        socket.create_connection(("127.0.0.1", PORT), timeout=0.5).close()
        return True
    except OSError:
        return False


def _config(ffmpeg):
    lines = ["api:", f'  listen: "127.0.0.1:{PORT}"', "rtsp:", '  listen: ""', "webrtc:", '  listen: ""',
             "ffmpeg:", f"  bin: {ffmpeg.replace(chr(92), '/')}", "streams:"]
    for key, ip in STREAMS.items():
        lines.append(f"  {key}: webrtc:http://{ip}:8000/call/webrtc_local#format=creality")
    return "\n".join(lines) + "\n"


def _start(ffmpeg):
    exe = find_go2rtc()
    cfg = DATA / "go2rtc.yaml"
    text = _config(ffmpeg)
    if _up():
        if cfg.is_file() and cfg.read_text() == text:
            return
        stop()                      # a new printer: restart with its stream added
    cfg.write_text(text, encoding="utf-8")
    PROC[0] = subprocess.Popen([str(exe), "-config", str(cfg)], cwd=str(exe.parent),
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    for _ in range(20):
        if _up():
            return
        import time
        time.sleep(0.25)


def stop():
    p = PROC[0]
    PROC[0] = None
    if p and p.poll() is None:
        p.terminate()


def photo(pid, ip):
    """JPEG bytes, or None."""
    ffmpeg = find_ffmpeg()
    if not (find_go2rtc() and ffmpeg and ip):
        return None
    key = "k_" + "".join(c for c in pid if c.isalnum())
    with LOCK:
        if STREAMS.get(key) != ip:
            STREAMS[key] = ip
        try:
            _start(ffmpeg)
        except OSError:
            return None
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/frame.jpeg?src={key}", timeout=25) as r:
            data = r.read()
        return data if data[:2] == b"\xff\xd8" else None
    except OSError:
        return None

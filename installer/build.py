"""Build the Windows installer: dist/BeigeSlicer-<version>-setup.exe

    python installer/build.py

What goes in (from this repo, nothing else):
  - the app files git tracks (server.py, engine/, app/, orca-profiles/, docs, licences)
  - orca/: OrcaSlicer 2.5.3 portable (python tools/get_orca.py downloads it, checked by hash)
  - python/: Python's official embeddable build plus Pillow, private to Beige

Needs Inno Setup 6 (winget install JRSoftware.InnoSetup) and Python 3.12 with pip.
"""
import hashlib
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
STAGE = HERE / "stage"
CACHE = HERE / "cache"
PY_VER = "3.12.10"
PY_URL = f"https://www.python.org/ftp/python/{PY_VER}/python-{PY_VER}-embed-amd64.zip"
PY_SHA256 = "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"
PILLOW = "pillow==11.3.0"
# Tracked files that are for developers, not for people installing the app.
SKIP = ("installer/", "tools/", "docs/", "examples/", "requirements.txt", "Start Beige Slicer.vbs", ".gitignore")


def version():
    m = re.search(r'^VERSION = "([^"]+)"', (REPO / "server.py").read_text(encoding="utf-8"), re.M)
    return m.group(1)


def iscc():
    for p in (Path.home() / "AppData/Local/Programs/Inno Setup 6/ISCC.exe",
              Path("C:/Program Files (x86)/Inno Setup 6/ISCC.exe"), Path("C:/Program Files/Inno Setup 6/ISCC.exe")):
        if p.is_file():
            return p
    sys.exit("Inno Setup 6 not found. Install it: winget install JRSoftware.InnoSetup")


def fetch(url, dest, sha256=None):
    if not dest.is_file():
        print("Downloading", url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(url) as r, open(dest, "wb") as f:
            shutil.copyfileobj(r, f)
    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    if sha256 and digest != sha256:
        dest.unlink()
        sys.exit(f"{dest.name} doesn't match its known hash. Deleted; nothing built.")
    return digest


def main():
    ver = version()
    if not (REPO / "orca" / "orca-slicer.exe").is_file():
        subprocess.run([sys.executable, str(REPO / "tools" / "get_orca.py")], check=True)

    shutil.rmtree(STAGE, ignore_errors=True)
    STAGE.mkdir(parents=True)

    # 1. App files: exactly what git tracks, minus the developer bits.
    files = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True).stdout.splitlines()
    n = 0
    for f in files:
        if f.startswith(SKIP) or f in SKIP:
            continue
        dst = STAGE / f
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / f, dst)
        n += 1
    print(f"App files: {n}")

    # 2. The slicing engine.
    shutil.copytree(REPO / "orca", STAGE / "orca")

    # 2b. go2rtc (MIT): the K1 camera photo for Discord posts.
    if not (REPO / "go2rtc" / "go2rtc.exe").is_file():
        subprocess.run([sys.executable, str(REPO / "tools" / "get_go2rtc.py")], check=True)
    shutil.copytree(REPO / "go2rtc", STAGE / "go2rtc")

    # 3. Python, private to Beige: the official embeddable build plus Pillow.
    zpath = CACHE / f"python-{PY_VER}-embed-amd64.zip"
    print("Python embeddable sha256:", fetch(PY_URL, zpath, PY_SHA256))
    with zipfile.ZipFile(zpath) as z:
        z.extractall(STAGE / "python")
    pth = next((STAGE / "python").glob("python*._pth"))
    # Look in its own site-packages and in the app folder; keep isolated otherwise.
    pth.write_text(pth.read_text().replace("#import site", "import site") + "Lib\\site-packages\n..\n")
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--no-deps", "--only-binary=:all:",
                    "--platform", "win_amd64", "--python-version", PY_VER.rsplit(".", 1)[0],
                    "--target", str(STAGE / "python" / "Lib" / "site-packages"), PILLOW], check=True)

    # 4. Check the private Python can run the app's imports before packing it.
    out = subprocess.run([str(STAGE / "python" / "python.exe"), "-c",
                          "import sys; sys.path.insert(0, 'engine'); import PIL, server, slicer, connect, batch, netscan, discordlink, watcher, tray, k1cam, startup; print('imports ok')"],
                         cwd=STAGE, capture_output=True, text=True)
    print(out.stdout.strip() or out.stderr.strip())
    if out.returncode:
        sys.exit("The bundled Python can't load the app. Nothing built.")

    for c in list(STAGE.rglob("__pycache__")):   # made by the check above; not shipped
        shutil.rmtree(c)

    # 5. Compile the installer.
    subprocess.run([str(iscc()), f"/DAppVersion={ver}", "/Q", str(HERE / "beige-slicer.iss")], check=True)
    exe = REPO / "dist" / f"BeigeSlicer-{ver}-setup.exe"
    print(f"Built {exe} ({exe.stat().st_size / 1e6:.0f} MB)")
    print("sha256", hashlib.sha256(exe.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()

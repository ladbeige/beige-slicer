"""Download go2rtc, the small free program Beige uses to take a photo from a
Creality K1 / K1C camera for its Discord posts (MIT licence).

The installer already includes it. Run this only when running from source:
    python tools/get_go2rtc.py
It goes into the "go2rtc" folder next to this file.
"""
import hashlib
import io
import sys
import urllib.request
import zipfile
from pathlib import Path

URL = "https://github.com/AlexxIT/go2rtc/releases/download/v1.9.15/go2rtc_win64.zip"
SHA256 = "5b448fc90f15c925406d8da0984301985e385050222c1c2bbdf0a76fe4b1e9cb"
DEST = Path(__file__).resolve().parents[1] / "go2rtc"


def main(dest=DEST):
    if (dest / "go2rtc.exe").is_file():
        print("Already there:", dest)
        return
    print("Downloading go2rtc 1.9.15 (about 8 MB)...")
    with urllib.request.urlopen(URL) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != SHA256:
        sys.exit("The download doesn't match go2rtc's published file. Nothing was installed.")
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        z.extract("go2rtc.exe", dest)
    print("Done:", dest)


if __name__ == "__main__":
    main()

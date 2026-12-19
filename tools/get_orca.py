"""Download the slicing engine Beige Slicer uses: OrcaSlicer 2.5.3 (portable).

The installer already includes it. Run this only when running Beige from the
source code:  python tools/get_orca.py

It goes into the "orca" folder next to this file, private to Beige. An
OrcaSlicer you installed yourself is never touched.
"""
import hashlib
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

URL = ("https://github.com/OrcaSlicer/OrcaSlicer/releases/download/v2.5.3/"
       "OrcaSlicer_Windows_V2.5.3_x64_portable.zip")
SHA256 = "b584b648c650e317fa506490317a57f38d1cf9b71d94656c717ce8ed395ea5e2"
HERE = Path(__file__).resolve().parents[1]   # the repo folder, not tools/
DEST = HERE / "orca"


def main():
    if (DEST / "orca-slicer.exe").is_file():
        print("Already there:", DEST)
        return
    zpath = HERE / "orca-download.zip"
    print("Downloading OrcaSlicer 2.5.3 portable (about 200 MB)...")
    h = hashlib.sha256()
    with urllib.request.urlopen(URL) as r, open(zpath, "wb") as out:
        while chunk := r.read(1 << 20):
            h.update(chunk)
            out.write(chunk)
    if h.hexdigest() != SHA256:
        zpath.unlink()
        sys.exit("The download doesn't match OrcaSlicer's published file. Nothing was installed.")
    print("Unpacking...")
    tmp = HERE / "orca-unpack"
    shutil.rmtree(tmp, ignore_errors=True)
    with zipfile.ZipFile(zpath) as z:
        z.extractall(tmp)
    tmp.rename(DEST)
    zpath.unlink()
    print("Done:", DEST)


if __name__ == "__main__":
    main()

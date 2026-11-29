"""Where Beige Slicer keeps your settings: the BeigeSlicer folder in LOCALAPPDATA.
That keeps the app folder clean, and a newer version can replace it."""
import os
import shutil
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "BeigeSlicer"
DATA.mkdir(parents=True, exist_ok=True)

# Older versions kept settings next to server.py (or one folder up): bring them over.
for name in ("config.json", "history.json"):
    new = DATA / name
    for old in (APP / name, APP.parent / name):
        if old.exists() and not new.exists():
            try:
                shutil.copy2(old, new)
            except OSError:
                pass

"""Find and flatten Orca-Flashforge / OrcaSlicer system profiles.

Orca system profiles inherit from each other ("inherits": "<parent name>").
The command-line slicer wants complete files, so we walk the chain and merge.
"""
import json
import os
from pathlib import Path


def vendor_dirs(app_names):
    """System profile folders for the given slicer app data names."""
    roots = []
    for app in app_names:
        base = Path(os.environ.get("APPDATA", "")) / app / "system"
        if base.is_dir():
            roots.append(base)
    return roots


def user_dirs(app_names):
    """The person's own saved presets: <app>/user/<account>/ (machine, process, filament)."""
    out = []
    for app in app_names:
        base = Path(os.environ.get("APPDATA", "")) / app / "user"
        if base.is_dir():
            out += [d for d in base.iterdir() if d.is_dir()]
    return out


class ProfileStore:
    """vendor "*" loads every vendor (for finding printers); users= adds the
    person's own presets, which inherit from the system ones."""
    def __init__(self, system_dirs, vendor, users=()):
        self.by_name = {}
        self.kind = {}      # name -> "machine" | "process" | "filament"
        self.mine = set()   # names of the person's own presets
        for root in system_dirs:
            dirs = [p for p in root.iterdir() if p.is_dir()] if vendor == "*" else [root / vendor, root / "OrcaFilamentLibrary"]
            for d in dirs:
                if d.is_dir():
                    self._load(d, False)
        for d in users:
            self._load(d, True)

    def _load(self, d, mine):
        for f in d.rglob("*.json"):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except (ValueError, UnicodeDecodeError, OSError):
                continue
            if not (isinstance(data, dict) and "name" in data):
                continue
            name = data["name"]
            if mine:
                self.by_name[name] = data   # their own copy wins
                self.mine.add(name)
            else:
                self.by_name.setdefault(name, data)
            parts = {p.lower() for p in f.parts}
            for k in ("machine", "process", "filament"):
                if k in parts:
                    self.kind.setdefault(name, k)

    def chain(self, name):
        """This preset and everything it inherits from, nearest first."""
        out, seen = [], set()
        while name and name not in seen and name in self.by_name:
            seen.add(name)
            out.append(name)
            name = self.by_name[name].get("inherits")
        return out

    def has(self, name):
        return name in self.by_name

    def flatten(self, name):
        chain, seen = [], set()
        while name:
            if name in seen:
                raise ValueError(f"Profile loop at {name}")
            seen.add(name)
            data = self.by_name.get(name)
            if data is None:
                raise KeyError(f"Profile not found: {name}")
            chain.append(data)
            name = data.get("inherits")
        merged = {}
        for data in reversed(chain):
            merged.update(data)
        merged.pop("inherits", None)
        merged["from"] = "system"
        return merged

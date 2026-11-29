"""Add your own printer: find printers and presets in the Orca-based slicers on
this PC (system ones and the person's own saved presets), and turn one into a
Beige Slicer printer. Saved in my_printers.json next to config.json, so an
update to Beige Slicer never wipes them.
"""
import json
import re
from pathlib import Path

from paths import DATA
from profiles import ProfileStore, vendor_dirs, user_dirs

FILE = DATA / "my_printers.json"
ORCA = "C:/Program Files/OrcaSlicer/orca-slicer.exe"

# Orca-family slicers we can read presets from, and which program slices them.
APPS = {
    "OrcaSlicer": {"label": "OrcaSlicer", "exe": [ORCA]},
    "Orca-Flashforge": {"label": "Orca-Flashforge", "exe": [
        "C:/Program Files/Flashforge/Orca-Flashforge/orca-flashforge.exe",
        "C:/Program Files/Orca-Flashforge/orca-flashforge.exe"]},
    # Snapmaker's own command line crashes; plain OrcaSlicer slices its presets.
    "Snapmaker_Orca": {"label": "Snapmaker Orca", "exe": [ORCA],
                       "replace": {"{if filament_is_high_temperature[0]}": "{if false}"}},
    "BambuStudio": {"label": "Bambu Studio", "exe": ["C:/Program Files/Bambu Studio/bambu-studio.exe"],
                    "untested": True},
}

DRIVERS = {
    "moonraker": {"label": "Klipper / Moonraker (Voron, Sovol, Elegoo, Snapmaker, Qidi...)", "fields": ["ip", "port"],
                  "default_port": 7125, "help": "The printer's IP address. Port is usually 7125 (Snapmaker U1: 80)."},
    "creality_k1": {"label": "Creality stock firmware (K1, K1C, K1 Max, Ender-3 V3, Hi...)", "fields": ["ip"],
                    "help": "The printer's IP address: Settings, Network on the printer."},
    "flashforge": {"label": "Flashforge (AD5X, Adventurer 5M / 5M Pro)", "fields": ["ip", "serial", "checkCode"],
                   "help": "IP, serial number (Settings, About) and check code (network screen)."},
    "none": {"label": "No connection: slice and save the file only", "fields": [],
             "help": "Slices to a file you copy over yourself."},
}

MATERIALS = ["PLA", "PLA-HS", "SILK", "MATTE", "PETG", "TPU", "ABS", "ASA"]
_cache = {}


def _exe(app):
    return next((p for p in APPS[app]["exe"] if Path(p).is_file()), None)


def _store(app):
    if app not in _cache:
        _cache[app] = ProfileStore(vendor_dirs([app]), "*", user_dirs([app]))
    return _cache[app]


def _first(v):
    return v[0] if isinstance(v, list) and v else v


def _vendor_of(app, name):
    """The system vendor folder a preset (or what it inherits from) lives in."""
    store = _store(app)
    for n in store.chain(name):
        for root in vendor_dirs([app]):
            for vdir in root.iterdir():
                if vdir.is_dir() and any(vdir.rglob(f"{n}.json")):
                    return vdir.name
    return None


def _flat(app, name):
    store = _store(app)
    merged = {}
    for n in reversed(store.chain(name)):
        merged.update(store.by_name[n])
    return merged


def find():
    """Every printer we could add: [{app, app_label, name, mine, untested}]."""
    out = []
    for app in APPS:
        if not _exe(app) or not vendor_dirs([app]):
            continue
        store = _store(app)
        for name, data in store.by_name.items():
            if store.kind.get(name) != "machine":
                continue
            mine = name in store.mine
            if not mine and str(data.get("instantiation", "true")).lower() != "true":
                continue
            if not mine and not data.get("printer_model") and not data.get("inherits"):
                continue
            out.append({"app": app, "app_label": APPS[app]["label"], "name": name, "mine": mine,
                        "untested": bool(APPS[app].get("untested"))})
    # Their own presets first, then by slicer and name.
    return sorted(out, key=lambda m: (not m["mine"], m["app_label"], m["name"].lower()))


def _compatible(app, machine, kind):
    """Process or filament presets made for this printer (or what it's based on)."""
    store = _store(app)
    family = set(store.chain(machine))
    out = []
    for name in store.by_name:
        if store.kind.get(name) != kind:
            continue
        flat = _flat(app, name)
        if name not in store.mine and str(flat.get("instantiation", "true")).lower() != "true":
            continue
        cp = flat.get("compatible_printers") or []
        if isinstance(cp, str):
            cp = [cp]
        if cp and family & set(cp):
            out.append((name, flat))
    return out


def options(app, machine):
    """What to pick from once the printer is chosen: processes and filaments."""
    procs = _compatible(app, machine, "process")
    store = _store(app)

    def layer(flat):
        try:
            return float(_first(flat.get("layer_height")) or 0)
        except ValueError:
            return 0
    procs.sort(key=lambda p: (p[0] not in store.mine, abs(layer(p[1]) - 0.2),
                              "standard" not in p[0].lower(), "support" in p[0].lower(), p[0]))
    fils = _compatible(app, machine, "filament")
    return {
        "processes": [{"name": n, "mine": n in store.mine, "layer": layer(f)} for n, f in procs],
        "filaments": [{"name": n, "mine": n in store.mine, "type": str(_first(f.get("filament_type")) or "")}
                      for n, f in fils],
        "drivers": [{"id": k, **v} for k, v in DRIVERS.items()],
        "guess_driver": guess_driver(app, machine),
    }


def guess_driver(app, machine):
    m = machine.lower()
    if app == "Orca-Flashforge" or "flashforge" in m:
        return "flashforge"
    if re.search(r"\bk1|ender-3 v3|creality hi\b", m):
        return "creality_k1"
    if app == "BambuStudio":
        return "none"
    return "moonraker"


def build(app, machine, process=None, driver="moonraker", label=None):
    """A printers.json-style entry for this printer."""
    if app not in APPS or not _exe(app):
        raise ValueError(f"{app} isn't installed on this PC.")
    store = _store(app)
    if store.kind.get(machine) != "machine":
        raise ValueError(f"Couldn't find the printer profile {machine!r}.")
    opts = options(app, machine)
    if not opts["processes"]:
        raise ValueError(f"No print settings were found for {machine}. Open {APPS[app]['label']} once with this printer.")
    process = process if process in [p["name"] for p in opts["processes"]] else opts["processes"][0]["name"]
    # Filament per material: their own preset first, then the printer maker's, then generic.
    table = {}
    for want in MATERIALS:
        base = want.split("-")[0]
        best = None
        for f in opts["filaments"]:
            t = f["type"].upper()
            n = f["name"].upper()
            hit = (t == base and (want == base or want.split("-")[1] in n)) or (want == "PLA-HS" and t == "PLA" and (" HS" in n or "HIGH SPEED" in n))
            if not hit:
                continue
            score = (0 if f["mine"] else 1, 0 if "GENERIC" in n else 1, len(n))
            if best is None or score < best[0]:
                best = (score, f["name"])
        if best:
            table[want] = best[1]
    if "PLA" not in table:
        raise ValueError("No PLA filament preset was found for this printer.")
    m = _flat(app, machine)
    pts = [tuple(float(c) for c in p.split("x")) for p in (m.get("printable_area") or ["0x0", "220x220"])]
    w = max(p[0] for p in pts) - min(p[0] for p in pts)
    d = max(p[1] for p in pts) - min(p[1] for p in pts)
    h = float(_first(m.get("printable_height")) or 250)
    nozzle = str(_first(m.get("nozzle_diameter")) or "0.4")
    extruders = len(m.get("nozzle_diameter") or [1]) if isinstance(m.get("nozzle_diameter"), list) else 1
    vendor = _vendor_of(app, machine) or "*"
    drv = DRIVERS.get(driver) or DRIVERS["moonraker"]
    entry = {
        "label": label or re.sub(r"\s*-\s*Copy$", "", machine),
        "ready": True, "custom": True,
        "bed": [round(w), round(d), round(h)], "slots": max(1, extruders),
        "slicer": {"app_data": app, "vendor": vendor, "exe": APPS[app]["exe"], "user_presets": True,
                   "machine": machine, "process": process, "filaments": table,
                   "nozzles": {nozzle: {"machine": machine, "process": process}}},
        "connection": {"driver": driver, "fields": drv["fields"], "help": drv["help"]},
        "from": {"app": APPS[app]["label"], "machine": machine, "process": process},
    }
    if APPS[app].get("replace"):
        entry["slicer"]["start_gcode_replace"] = APPS[app]["replace"]
    if drv.get("default_port"):
        entry["connection"]["default_port"] = drv["default_port"]
    return entry


def load():
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def add(entry):
    mine = load()
    slug = re.sub(r"[^a-z0-9]+", "-", entry["label"].lower()).strip("-")
    base = "my-" + (re.sub(r"^my-", "", slug)[:30] or "printer")
    pid, n = base, 2
    while pid in mine:
        pid, n = f"{base}-{n}", n + 1
    mine[pid] = entry
    FILE.write_text(json.dumps(mine, indent=2), encoding="utf-8")
    return pid


def remove(pid):
    mine = load()
    if mine.pop(pid, None) is not None:
        FILE.write_text(json.dumps(mine, indent=2), encoding="utf-8")
        return True
    return False

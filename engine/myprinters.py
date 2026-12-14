"""Add your own printer: find printers and presets in the Orca-based slicers on
this PC (system ones and the person's own saved presets), and turn one into a
Beige Slicer printer. Saved in my_printers.json next to config.json, so an
update to Beige Slicer never wipes them.
"""
import json
import re
from pathlib import Path

import connect
from paths import DATA, BUNDLED_EXE, BUNDLED_PROFILES
from profiles import ProfileStore, vendor_dirs, user_dirs

FILE = DATA / "my_printers.json"
ORCA = "C:/Program Files/OrcaSlicer/orca-slicer.exe"

# Orca-family slicers we can read presets from, and which program slices them.
APPS = {
    # Beige's own engine and profiles: nothing else to install.
    "Beige": {"label": "Built into Beige", "exe": [str(BUNDLED_EXE)], "profiles": str(BUNDLED_PROFILES)},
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

# Built from connect.DRIVER_INFO so the list lives in one place.
DRIVERS = {k: {kk: vv for kk, vv in connect.driver_info(k).items() if kk != "port"}
           for k in connect.DRIVER_INFO}

# Built-in printers that failed to set up or slice with engine 2.5.3: not offered.
# (Someone's own slicer can still bring them in.)
HIDDEN_BRANDS = {"BenFab", "Cubicon", "RH3D", "Wanhao"}
HIDDEN = {"Prusa CORE One 0.8 nozzle", "Prusa CORE One L 0.8 nozzle", "Prusa MK4S 0.8 nozzle"}

MATERIALS = ["PLA", "PLA-HS", "SILK", "MATTE", "PETG", "TPU", "ABS", "ASA"]
_cache = {}
_index_cache = {}

# When a printer brand has no filament of its own for a material, use OrcaSlicer's
# shared ones (the OrcaFilamentLibrary), like OrcaSlicer itself does.
GENERIC = {"PLA": "Generic PLA", "PLA-HS": "Generic PLA High Speed", "SILK": "Generic PLA Silk",
           "MATTE": "Generic PLA Matte", "PETG": "Generic PETG", "TPU": "Generic TPU",
           "ABS": "Generic ABS", "ASA": "Generic ASA"}


def _exe(app):
    return next((p for p in APPS[app]["exe"] if Path(p).is_file()), None)


def _roots(app):
    """Where this app's system profiles are."""
    prof = APPS[app].get("profiles")
    if prof:
        return [Path(prof)] if Path(prof).is_dir() else []
    return vendor_dirs([app])


def _users(app):
    return () if APPS[app].get("profiles") else user_dirs([app])


def _store(app, vendor):
    """One brand's profiles (plus OrcaSlicer's shared filaments and the person's
    own presets). Brands reuse names like "Generic PLA" and "fdm_process_common"
    with different contents, so each brand is kept separate."""
    key = (app, vendor)
    if key not in _cache:
        _cache[key] = ProfileStore(_roots(app), vendor, _users(app))
    return _cache[key]


def _read(f):
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError, OSError):
        return None
    return data if isinstance(data, dict) and "name" in data else None


def _index(app):
    """Every printer profile: {name: {"vendor", "data", "mine"}}. Reads only the
    machine folders, so it's quick even with 140+ brands."""
    if app in _index_cache:
        return _index_cache[app]
    idx = {}
    for root in _roots(app):
        for vdir in root.iterdir():
            mdir = vdir / "machine"
            if not vdir.is_dir() or vdir.name == "OrcaFilamentLibrary" or not mdir.is_dir():
                continue
            for f in mdir.rglob("*.json"):
                data = _read(f)
                if data:
                    idx.setdefault(data["name"], {"vendor": vdir.name, "data": data, "mine": False})
    # The person's own printers: their brand is the brand of what they're based on.
    mine = {}
    for d in _users(app):
        for f in (d / "machine").glob("*.json") if (d / "machine").is_dir() else ():
            data = _read(f)
            if data:
                mine[data["name"]] = data
    for name, data in mine.items():
        parent, seen = data.get("inherits"), {name}
        while parent in mine and parent not in seen:
            seen.add(parent)
            parent = mine[parent].get("inherits")
        if parent in idx:
            idx[name] = {"vendor": idx[parent]["vendor"], "data": data, "mine": True}
    _index_cache[app] = idx
    return idx


def _first(v):
    return v[0] if isinstance(v, list) and v else v


def _vendor_of(app, name):
    hit = _index(app).get(name)
    return hit["vendor"] if hit else None


def _flat(app, name, vendor=None):
    store = _store(app, vendor or _vendor_of(app, name))
    merged = {}
    for n in reversed(store.chain(name)):
        merged.update(store.by_name[n])
    return merged


def find():
    """Every printer we could add: [{app, app_label, name, mine, untested}]."""
    out = []
    for app in APPS:
        if not _exe(app) or not _roots(app):
            continue
        for name, hit in _index(app).items():
            if app == "Beige" and (name in HIDDEN or hit["vendor"] in HIDDEN_BRANDS):
                continue
            data = hit["data"]
            if not hit["mine"]:
                if str(data.get("instantiation", "true")).lower() != "true":
                    continue
                if not data.get("printer_model") and not data.get("inherits"):
                    continue
            out.append({"app": app, "app_label": APPS[app]["label"], "name": name, "mine": hit["mine"], "vendor": hit["vendor"],
                        "untested": bool(APPS[app].get("untested"))})
    # Their own presets first, then other installed slicers, then the built-in list.
    # Within a printer the usual 0.4 nozzle comes first, so it's the one picked by default.
    return sorted(out, key=lambda m: (not m["mine"], m["app"] == "Beige", m["app_label"],
                                      re.sub(r"\s*[\d.]+ nozzle", "", m["name"].lower()),
                                      "0.4 nozzle" not in m["name"], m["name"].lower()))


def _matches(cond, machine):
    """The simple "this preset is for printers like..." rules (Prusa uses them):
    terms joined by "and". Anything it doesn't understand counts as no."""
    for term in str(cond).split(" and "):
        notes = re.fullmatch(r"\s*printer_notes\s*=~\s*/(.*)/\s*", term)
        nozzle = re.fullmatch(r"\s*nozzle_diameter\[0\]\s*==\s*([\d.]+)\s*", term)
        if notes:
            text = machine.get("printer_notes") or ""
            text = "\n".join(text) if isinstance(text, list) else str(text)
            try:
                if not re.search(notes.group(1), text, re.S):
                    return False
            except re.error:
                return False
        elif nozzle:
            if float(_first(machine.get("nozzle_diameter")) or 0) != float(nozzle.group(1)):
                return False
        else:
            return False
    return True


def _compatible(app, machine, kind):
    """Process or filament presets made for this printer (or what it's based on)."""
    vendor = _vendor_of(app, machine)
    store = _store(app, vendor)
    family = set(store.chain(machine))
    out = []
    for name in store.by_name:
        if store.kind.get(name) != kind:
            continue
        flat = _flat(app, name, vendor)
        if name not in store.mine and str(flat.get("instantiation", "true")).lower() != "true":
            continue
        cp = flat.get("compatible_printers") or []
        if isinstance(cp, str):
            cp = [cp]
        cond = flat.get("compatible_printers_condition")
        if (cp and family & set(cp)) or (not cp and cond and _matches(cond, _flat(app, machine, vendor))):
            out.append((name, flat))
    return out


def options(app, machine):
    """What to pick from once the printer is chosen: processes and filaments."""
    store = _store(app, _vendor_of(app, machine))
    procs = _compatible(app, machine, "process")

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
    if app == "BambuStudio" or "bambu lab" in m:
        return "bambu"
    if "elegoo centauri" in m:
        return "elegoo"
    if re.search(r"prusa.*(mk4|mk3\.9|xl|mini|core)", m) or re.search(r"(mk4|mk3\.9|core one)", m):
        return "prusalink"
    return "moonraker"


def build(app, machine, process=None, driver="moonraker", label=None):
    """A printers.json-style entry for this printer."""
    if app not in APPS or not _exe(app):
        raise ValueError(f"{app} isn't installed on this PC.")
    vendor = _vendor_of(app, machine)
    if not vendor:
        raise ValueError(f"Couldn't find the printer profile {machine!r}.")
    store = _store(app, vendor)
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
        else:
            # Else the shared one; OrcaSlicer's library names these "... @System".
            shared = next((n for n in (GENERIC[want], GENERIC[want] + " @System") if store.has(n)), None)
            if shared:
                table[want] = shared
    if "PLA" not in table:
        raise ValueError("No PLA filament preset was found for this printer.")
    m = _flat(app, machine, vendor)
    area = m.get("printable_area") or ["0x0", "220x220"]
    if isinstance(area, str):   # some brands write it as one line of text
        area = area.split(",")
    pts = [tuple(float(c) for c in p.split("x")) for p in area if p.strip()]
    w = max(p[0] for p in pts) - min(p[0] for p in pts)
    d = max(p[1] for p in pts) - min(p[1] for p in pts)
    h = float(_first(m.get("printable_height")) or 250)
    nozzle = str(_first(m.get("nozzle_diameter")) or "0.4")
    extruders = len(m.get("nozzle_diameter") or [1]) if isinstance(m.get("nozzle_diameter"), list) else 1
    # One nozzle fed by a multi-material unit (AMS style) still has several colours to pick from.
    smm = _first(m.get("single_extruder_multi_material"))
    if extruders == 1 and str(smm).strip().lower() in ("1", "true"):
        extruders = 4
    drv = DRIVERS.get(driver) or DRIVERS["moonraker"]
    entry = {
        "label": label or re.sub(r"\s*-\s*Copy$", "", machine),
        "ready": True, "custom": True,
        "bed": [round(w), round(d), round(h)], "slots": max(1, extruders),
        "slicer": {"app_data": APPS[app]["label"] if APPS[app].get("profiles") else app, "vendor": vendor,
                   "exe": APPS[app]["exe"], "user_presets": not APPS[app].get("profiles"),
                   "machine": machine, "process": process, "filaments": table,
                   "nozzles": {nozzle: {"machine": machine, "process": process}}},
        "connection": {"driver": driver, "fields": drv["fields"], "help": drv["help"],
                       "labels": drv.get("labels", {}), "placeholders": drv.get("placeholders", {})},
        "from": {"app": APPS[app]["label"], "machine": machine, "process": process},
    }
    # Some beds are centred on 0,0; the slicer needs to know where the corner is.
    minx, miny = min(p[0] for p in pts), min(p[1] for p in pts)
    if minx or miny:
        entry["bed_origin"] = [round(minx, 2), round(miny, 2)]
    if APPS[app].get("replace"):
        entry["slicer"]["start_gcode_replace"] = APPS[app]["replace"]
    if APPS[app].get("profiles"):
        entry["slicer"]["profiles_dir"] = str(APPS[app]["profiles"])
    if APPS[app].get("drop_keys"):
        entry["slicer"]["drop_keys"] = APPS[app]["drop_keys"]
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

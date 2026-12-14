"""Run the printer maker's own Orca-based slicer from the command line.

We hand it complete (flattened) profiles plus the few settings the app picked,
and read the time and filament estimate back from the G-code header.
"""
import json
import math
import re
import shutil
import zipfile
import subprocess
import tempfile
from pathlib import Path

from profiles import ProfileStore, vendor_dirs, user_dirs
from paths import BUNDLED_EXE, BUNDLED_PROFILES, BUNDLED_LABEL
import repair

# Settings the app is allowed to change in the process profile.
PROCESS_KEYS = {
    "layer_height", "wall_loops", "sparse_infill_density", "sparse_infill_pattern",
    "enable_support", "support_type", "support_style", "support_top_z_distance",
    "support_bottom_z_distance", "support_object_xy_distance", "support_interface_top_layers",
    "support_on_build_plate_only", "support_threshold_angle", "brim_type", "brim_width",
    "skirt_loops", "skirt_distance", "skirt_height", "brim_ears_max_angle", "brim_ears_detection_length",
    "outer_wall_speed", "inner_wall_speed", "sparse_infill_speed", "internal_solid_infill_speed",
    "top_surface_speed", "gap_infill_speed", "travel_speed", "initial_layer_speed",
    "initial_layer_infill_speed", "default_acceleration", "outer_wall_acceleration",
    "inner_wall_acceleration", "travel_acceleration", "initial_layer_acceleration", "slow_down_layers",
    "top_shell_layers", "top_shell_thickness", "bottom_shell_layers", "bottom_shell_thickness",
}
FILAMENT_KEYS = {"filament_max_volumetric_speed"}

_stores = {}


def _store(printer):
    s = printer["slicer"]
    mine = bool(s.get("user_presets"))
    key = (s.get("profiles_dir") or s["app_data"], s["vendor"], mine)
    if key not in _stores:
        roots = [Path(s["profiles_dir"])] if s.get("profiles_dir") else vendor_dirs([s["app_data"]])
        _stores[key] = ProfileStore(roots, s["vendor"], user_dirs([s["app_data"]]) if mine else ())
    return _stores[key]


def use_bundled(printers):
    """Point the built-in printers at Beige's own OrcaSlicer and profiles, when
    they're installed with Beige. Each printer's "bundled" entry gives the
    profile names in that version. Without them, the slicer set in
    printers.json is used (handy for development)."""
    if not (BUNDLED_EXE.is_file() and BUNDLED_PROFILES.is_dir()):
        return printers
    for p in printers.values():
        b = p.get("bundled")
        if not b:
            continue
        s = p["slicer"]
        s.update(exe=[str(BUNDLED_EXE)], profiles_dir=str(BUNDLED_PROFILES), app_data=BUNDLED_LABEL,
                 vendor=b.get("vendor", s["vendor"]))
        s.pop("user_presets", None)
        s["filaments"] = {**s.get("filaments", {}), **b.get("filaments", {})}
        for nz, e in (b.get("nozzles") or {}).items():
            cur = s.setdefault("nozzles", {}).setdefault(nz, {})
            cur.update({k: v for k, v in e.items() if k != "filaments"})
            if e.get("filaments"):
                cur["filaments"] = {**cur.get("filaments", {}), **e["filaments"]}
        for k in ("machine", "process"):
            if b.get(k):
                s[k] = b[k]
        for k in ("machine_overrides", "bed_temps", "nozzle_temps"):
            if b.get(k):
                s[k] = {**(s.get(k) or {}), **b[k]}
        if b.get("drop_keys"):
            s["drop_keys"] = b["drop_keys"]
        if "start_gcode_replace" in b:
            s["start_gcode_replace"] = b["start_gcode_replace"]
    return printers


def find_exe(printer):
    for p in printer["slicer"]["exe"]:
        if Path(p).is_file():
            return p
    return None


def check(printer):
    """What is missing before this printer can slice."""
    problems = []
    if not find_exe(printer):
        problems.append(f"{printer['slicer']['app_data']} is not installed")
    else:
        store = _store(printer)
        s = printer["slicer"]
        for name in [s["machine"], s["process"]]:
            if not store.has(name):
                problems.append(f"Profile missing: {name}" + ("" if s.get("profiles_dir") else f" (open {s['app_data']} once so it downloads its profiles)"))
    return problems


def nozzles(printer):
    """Nozzle sizes this printer has profiles for, e.g. ["0.4", "0.6", "0.8"]."""
    return list((printer["slicer"].get("nozzles") or {}).keys()) or ["0.4"]


def for_nozzle(printer, nozzle):
    """A copy of the printer set up for this nozzle size (machine, process and
    any filament profiles that differ). Unknown sizes keep the default."""
    table = printer["slicer"].get("nozzles") or {}
    key = f"{float(nozzle):g}" if nozzle else None
    if key not in table:
        return printer
    p = json.loads(json.dumps(printer))
    v = table[key]
    p["slicer"]["machine"], p["slicer"]["process"] = v["machine"], v["process"]
    p["slicer"]["filaments"] = {**p["slicer"]["filaments"], **(v.get("filaments") or {})}
    p["nozzle"] = key
    return p


def scaled_layer(layer, nozzle):
    """Goal layer heights are for a 0.4 nozzle; scale them to this one."""
    n = float(nozzle or 0.4)
    return round(round(float(layer) * n / 0.4 / 0.02) * 0.02, 2)


def _first(v):
    return v[0] if isinstance(v, list) and v else v


def _str(v):
    if isinstance(v, bool):
        return "1" if v else "0"
    return str(v)


def _plates(f):
    """Bed types to write a temperature for: the four Orca has always had, plus
    ones this slicer version knows (supertack) only if the profile already has them.
    "textured_cool" isn't an Orca key, so it's gone."""
    return ("cool", "eng", "hot", "textured") + tuple(
        p for p in ("supertack",) if f"{p}_plate_temp" in f)


# ---- what the machine profile says about the printer (bed shape, limits, ...) ----

def _num(v):
    """First number in a value (list, "200", 200), or None for blank, 0, "50%" or junk."""
    v = _first(v)
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _fmt(n):
    return str(int(n)) if abs(n - round(n)) < 1e-9 else f"{n:g}"


def _points(v):
    """["0x0", "20x0"] or "0x0,20x0" -> [(0.0, 0.0), (20.0, 0.0)]."""
    items = v if isinstance(v, list) else str(v or "").split(",")
    out = []
    for it in items:
        m = re.fullmatch(r"\s*(-?[\d.]+)\s*x\s*(-?[\d.]+)\s*", str(it))
        if m:
            out.append((float(m.group(1)), float(m.group(2))))
    return out


def _strip_templates(text):
    """G-code without comments and without lines inside {if ...}{endif} blocks
    (those only run for some prints, so they say nothing about the usual path)."""
    out, depth = [], 0
    for raw in (text or "").split("\n"):
        line = raw.split(";")[0].strip()
        if not line:
            continue
        if line.startswith("{"):
            if re.match(r"\{\s*if\b", line):
                depth += 1
            elif re.match(r"\{\s*endif\b", line):
                depth = max(0, depth - 1)
            if "{" in line and "}" not in line:
                depth += 1          # a multi-line {...} script block
            continue
        if line.startswith("}"):
            depth = max(0, depth - 1)
            continue
        if depth == 0:
            out.append(line)
    return out


def _prime_segments(start):
    """Printing lines in the start G-code (the purge line), as [x0, y0, x1, y1].
    A move with {..} or [..] in it leaves us not knowing where the head is, until
    the next move that sets both X and Y."""
    x = y = None
    rel = False          # G91
    rel_e = False        # M83
    last_e = 0.0
    segs = []
    for raw in (start or "").split("\n"):
        line = raw.split(";")[0].strip()
        if not line:
            continue
        word = line.split()[0].upper()
        if word == "G90":
            rel = False
        elif word == "G91":
            rel = True
        elif word == "M82":
            rel_e = False
        elif word == "M83":
            rel_e = True
        elif word == "G92":
            m = re.search(r"\bE(-?[\d.]+)", line)
            if m:
                last_e = float(m.group(1))
        elif word in ("G0", "G1", "G2", "G3"):
            if "{" in line or "[" in line:
                x = y = None
                continue
            v = dict(re.findall(r"\b([XYE])(-?[\d.]+)", line))
            if rel:
                x = y = None
                continue
            nx = float(v["X"]) if "X" in v else x
            ny = float(v["Y"]) if "Y" in v else y
            e_up = False
            if "E" in v:
                e = float(v["E"])
                e_up = e > 0 if rel_e else e > last_e
                if not rel_e:
                    last_e = e
            # Only a straight move that pushes filament and goes somewhere is a printed line.
            if word in ("G0", "G1") and e_up and None not in (x, y, nx, ny) and (nx, ny) != (x, y):
                segs.append([x, y, nx, ny])
            x, y = nx, ny
        elif word == "G28":
            x = y = None
    # Merge segments that carry on in a straight line.
    merged = []
    for s in segs:
        if merged:
            p = merged[-1]
            if abs(p[2] - s[0]) < 0.01 and abs(p[3] - s[1]) < 0.01:
                dx1, dy1, dx2, dy2 = p[2] - p[0], p[3] - p[1], s[2] - s[0], s[3] - s[1]
                if abs(dx1 * dy2 - dy1 * dx2) < 0.01 * max(1.0, abs(dx1) + abs(dy1)) and dx1 * dx2 + dy1 * dy2 > 0:
                    p[2], p[3] = s[2], s[3]
                    continue
        merged.append(list(s))
    return merged


def _derive(machine, process, printer):
    """Everything Beige wants to know about the printer, from flattened profiles.
    Coordinates are relative to the bed's min corner."""
    pa = _points(machine.get("printable_area")) or [(0.0, 0.0), (220.0, 0.0), (220.0, 220.0), (0.0, 220.0)]
    ox, oy = min(p[0] for p in pa), min(p[1] for p in pa)
    w, d = max(p[0] for p in pa) - ox, max(p[1] for p in pa) - oy
    rel = [[round(px - ox, 3), round(py - oy, 3)] for px, py in pa]
    corners = {(0.0, 0.0), (w, 0.0), (w, d), (0.0, d)}
    rect = len(pa) == 4 and {(round(a, 2), round(b, 2)) for a, b in rel} == {(round(a, 2), round(b, 2)) for a, b in corners}
    keep = []
    ex = _points(machine.get("bed_exclude_area"))
    if len(ex) >= 2:
        x0, y0, x1, y1 = min(p[0] for p in ex), min(p[1] for p in ex), max(p[0] for p in ex), max(p[1] for p in ex)
        if x1 - x0 > 0.01 and y1 - y0 > 0.01:
            keep.append([round(x0 - ox, 3), round(y0 - oy, 3), round(x1 - ox, 3), round(y1 - oy, 3)])
    tw = _num(process.get("prime_tower_width")) or 35.0
    try:
        brim = float(_first(process.get("prime_tower_brim_width")))
    except (TypeError, ValueError):
        brim = -1.0
    if brim < 0:
        brim = 3.0
    prime = [[round(a - ox, 3), round(b - oy, 3), round(c - ox, 3), round(e - oy, 3)]
             for a, b, c, e in _prime_segments(machine.get("machine_start_gcode"))]
    flavor = str(_first(machine.get("gcode_flavor")) or "marlin")
    opts = printer.get("start_options") or {}
    end_text = machine.get("machine_end_gcode") or ""
    end_lines = _strip_templates(end_text)
    park = bool(opts.get("park_end")) or any(
        re.match(r"(M84|M18)\b", l, re.I) or (re.match(r"G[0-3]\b", l, re.I) and re.search(r"\b[XYZ]-?\d", l, re.I))
        for l in end_lines)
    if "tune" in opts:
        tune = bool(opts["tune"])
    elif any(re.search(r"^\s*M300\b", str(machine.get(k) or ""), re.M | re.I)
             for k in ("machine_start_gcode", "machine_end_gcode", "before_layer_change_gcode", "layer_change_gcode")):
        tune = True
    elif flavor in ("marlin", "marlin2", "reprapfirmware", "repetier"):
        tune = True
    elif flavor == "klipper":
        tune = None
    else:
        tune = False
    sx, sy = _num(_first(machine.get("machine_max_speed_x"))), _num(_first(machine.get("machine_max_speed_y")))
    speeds = [n for n in (sx, sy) if n]
    accel = _num(machine.get("machine_max_acceleration_extruding")) or _num(
        machine.get("machine_max_acceleration_x")) or _num(machine.get("machine_max_acceleration_y"))
    return {
        "origin": [ox, oy], "size": [w, d], "max_z": _num(machine.get("printable_height")),
        "printable": None if rect else rel, "keepout": keep,
        "tower": {"width": tw, "brim": brim}, "prime_line": prime, "flavor": flavor,
        "end": {"park": park, "tune": tune},
        "limits": {"speed": min(speeds) if speeds else None, "accel": accel,
                   "travel_accel": _num(machine.get("machine_max_acceleration_travel")),
                   "nozzle_max": 300, "bed_max": 110},
    }


_info_cache = {}


def _machine_dicts(printer):
    """The machine and process profiles as slice_parts will use them."""
    s = printer["slicer"]
    store = _store(printer)
    machine, process = store.flatten(s["machine"]), store.flatten(s["process"])
    for old, new in (s.get("start_gcode_replace") or {}).items():
        machine["machine_start_gcode"] = (machine.get("machine_start_gcode") or "").replace(old, new)
    for k, v in (s.get("machine_overrides") or {}).items():
        cur = machine.get(k)
        machine[k] = [str(v)] * len(cur) if isinstance(cur, list) and cur else str(v)
    return machine, process


def machine_info(printer):
    """Bed shape, keep-out areas, tower size, purge line, end behaviour and speed
    limits for this printer (see _derive). {} when the profiles can't be read.
    A "geom" entry in printers.json overrides any key."""
    try:
        s = printer["slicer"]
        key = (str(s.get("profiles_dir") or s["app_data"]), s["machine"], s["process"],
               json.dumps([s.get("start_gcode_replace"), s.get("machine_overrides"), printer.get("start_options")],
                          sort_keys=True))
        if key not in _info_cache:
            _info_cache[key] = _derive(*_machine_dicts(printer), printer)
        info = json.loads(json.dumps(_info_cache[key]))
        for k, v in (printer.get("geom") or {}).items():
            info[k] = v
        return info
    except Exception:
        return {}


def _in_poly(x, y, poly, edge=1.0):
    """Point inside a polygon, counting anything within `edge` mm of its outline."""
    n, inside = len(poly), False
    for i in range(n):
        (x0, y0), (x1, y1) = poly[i], poly[(i + 1) % n]
        dx, dy = x1 - x0, y1 - y0
        L2 = dx * dx + dy * dy
        t = 0 if not L2 else max(0, min(1, ((x - x0) * dx + (y - y0) * dy) / L2))
        if math.hypot(x - (x0 + t * dx), y - (y0 + t * dy)) <= edge:
            return True
        if (y0 > y) != (y1 > y) and x < (x1 - x0) * (y - y0) / (y1 - y0) + x0:
            inside = not inside
    return inside


def _rect_ok(r, keepout, printable, pad=0.0):
    """True if rectangle r = [x0, y0, x1, y1] misses every keep-out rectangle (with
    `pad` mm to spare) and sits inside the printable outline."""
    for k in keepout or ():
        if r[0] < k[2] + pad and r[2] > k[0] - pad and r[1] < k[3] + pad and r[3] > k[1] - pad:
            return False
    if printable:
        for cx, cy in ((r[0], r[1]), (r[2], r[1]), (r[2], r[3]), (r[0], r[3])):
            if not _in_poly(cx, cy, printable, 0.01):
                return False
    return True


def _absolute(info, key):
    """Keep-out rectangles / printable outline from machine info, in G-code coordinates."""
    ox, oy = info.get("origin") or (0, 0)
    if key == "keepout":
        return [[k[0] + ox, k[1] + oy, k[2] + ox, k[3] + oy] for k in info.get("keepout") or ()]
    return [(p[0] + ox, p[1] + oy) for p in info["printable"]] if info.get("printable") else None


def _limit_process(process, own, goals, fixed, limits):
    """Keep speeds and accelerations inside what the printer can do. goals are
    the keys Beige set (they only ever slow down from the profile's own value);
    fixed are Beige's own printer fixes (only capped). Returns True if anything dropped."""
    lowered = False
    for k in list(goals) + list(fixed):
        if k not in process or not (k.endswith("_speed") or k.endswith("_acceleration")):
            continue
        v = _num(process[k])
        if not v:
            continue
        new = v
        if k.endswith("_speed"):
            if k in goals and _num(own.get(k)):
                new = min(new, _num(own.get(k)))
            if limits.get("speed"):
                new = min(new, limits["speed"])
        else:
            cap = limits.get("travel_accel") if k == "travel_acceleration" else limits.get("accel")
            if cap:
                new = min(new, cap)
        if new < v - 1e-9:
            process[k] = _fmt(new)
            lowered = True
    return lowered


def _clamp_temps(f, nozzle_set, bed_set, own_bed, limits):
    """Nozzle temperature (when Beige set it) inside the filament's own range and
    the printer's maximum; bed temperature no hotter than the profile or 110.
    Returns True if anything was lowered."""
    lowered = False
    if nozzle_set:
        lo, hi = _num(f.get("nozzle_temperature_range_low")), _num(f.get("nozzle_temperature_range_high"))
        top = min(hi or 1e9, limits.get("nozzle_max") or 1e9)
        for k in ("nozzle_temperature", "nozzle_temperature_initial_layer"):
            v = _num(f.get(k))
            if not v:
                continue
            new = min(v, top)
            if lo:
                new = max(new, min(lo, top))
            if new < v:
                lowered = True
            if new != v:
                f[k] = [_fmt(new)]
    if bed_set:
        cap = max(limits.get("bed_max") or 110, own_bed or 0)
        for plate in _plates(f):
            for k in (f"{plate}_plate_temp", f"{plate}_plate_temp_initial_layer"):
                v = _num(f.get(k))
                if v and v > cap:
                    f[k] = [_fmt(cap)]
                    lowered = True
    return lowered


def filament_for(printer, material):
    table = printer["slicer"]["filaments"]
    m = (material or "PLA").upper()
    for key in (m, m.replace(" ", "-")):
        if key in table:
            return key, table[key]
    for key in ("SILK", "MATTE", "PETG", "TPU", "ABS", "ASA", "PLA"):
        if key in m and key in table:
            return key, table[key]
    # A strong/flexible material with no profile must not quietly print on PLA
    # settings (wrong temps ruin the print, or the nozzle). Plain PLA-ish names are fine.
    for fam in ("ABS", "ASA", "PETG", "TPU", "NYLON", "PA", "PC"):
        hit = fam in m if len(fam) > 2 else re.search(r"(^|[^A-Z])" + fam + r"([^A-Z]|$)", m)
        if hit and fam not in table:
            raise ValueError(f"{printer['label']} has no {fam} filament profile, so Beige can't slice {fam} for it. "
                             f"Pick another material, or add a {fam} profile in Orca.")
    return "PLA", table["PLA"]


def parse_time(text):
    secs = 0
    for num, unit in re.findall(r"(\d+)\s*([dhms])", text):
        secs += int(num) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[unit]
    return secs


_MOVE = re.compile(r"^G[123] [^;]*")
_AXIS = re.compile(r"([XYE])(-?[\d.]+)")


def off_bed(gcode_path, bed, origin=(0, 0), keepout=None, printable=None):
    """Every printed (extruding) move must land on the bed. Returns a short
    description of what's off it, or "" when everything fits. origin is the
    bed's min corner (custom printers can have it below 0). keepout (rectangles)
    and printable (outline) are in G-code coordinates; printing in a keep-out
    area, or outside the outline, counts as off the bed too."""
    ox, oy = origin
    lo_x, lo_y, hi_x, hi_y = ox - 1.0, oy - 2.5, ox + bed[0] + 1.0, oy + bed[1] + 1.0
    x = y = 0.0
    feature, bad = "", {}
    with open(gcode_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith("; FEATURE:"):
                feature = line[10:].strip()
                continue
            m = _MOVE.match(line)
            if not m:
                continue
            v = dict(_AXIS.findall(m.group(0)))
            x = float(v.get("X", x))
            y = float(v.get("Y", y))
            moved = "X" in v or "Y" in v      # a move that only pushes filament prints nothing new
            # Start/end purge lines are allowed past the edge (some printers purge at Y -3).
            if feature in ("", "Custom"):
                continue
            if not (moved and float(v.get("E", 0)) > 0):
                continue
            if not (lo_x <= x <= hi_x and lo_y <= y <= hi_y):
                bad[feature or "print"] = (round(x), round(y))
            elif any(k[0] + 0.3 < x < k[2] - 0.3 and k[1] + 0.3 < y < k[3] - 0.3 for k in keepout or ()):
                bad[feature or "print"] = (round(x), round(y))
            elif printable and not _in_poly(x, y, printable, 1.0):
                bad[feature or "print"] = (round(x), round(y))
    return ", ".join(f"{k} (around X {p[0]}, Y {p[1]})" for k, p in bad.items())


def _scan_boxes(lines):
    """Bounding boxes of printed moves: the prime tower, and everything else
    (the purge line and tool-change code don't count)."""
    x = y = 0.0
    feature, tower, rest = "", None, None
    grow = lambda b, x, y: [min(b[0], x), min(b[1], y), max(b[2], x), max(b[3], y)] if b else [x, y, x, y]
    for line in lines:
        if line.startswith("; FEATURE:"):
            feature = line[10:].strip()
            continue
        m = _MOVE.match(line)
        if not m:
            continue
        v = dict(_AXIS.findall(m.group(0)))
        x, y = float(v.get("X", x)), float(v.get("Y", y))
        if ("X" in v or "Y" in v) and float(v.get("E", 0)) > 0:
            if feature == "Prime tower":
                tower = grow(tower, x, y)
            elif feature not in ("Custom", "", "Skirt"):
                rest = grow(rest, x, y)
    return tower, rest


def fix_tower(gcode_path, bed, origin=(0, 0), keepout=None, printable=None):
    """Orca leaves the colour-change tower at its default spot (X 165, Y 250)
    when slicing from the command line, which is off a 220 mm bed, and it can't
    be told otherwise. If the tower is off the bed (or in a keep-out area), move every move that lands
    in the tower's area to a free corner. Nothing else prints off the bed, so
    those moves are all tower moves. Arcs (I/J) are relative, so they move too.
    Returns a note for the user, or ""."""
    lines = open(gcode_path, encoding="utf-8", errors="replace").read().split("\n")
    tower, rest = _scan_boxes(lines)
    if not tower:
        return ""
    ox, oy = origin
    if (tower[0] >= ox and tower[1] >= oy and tower[2] <= ox + bed[0] and tower[3] <= oy + bed[1]
            and _rect_ok(tower, keepout, printable, 1.0)):
        return ""
    w, h = tower[2] - tower[0], tower[3] - tower[1]
    gap = 6
    spots = [(ox + bed[0] - w - gap, oy + bed[1] - h - gap), (ox + gap, oy + bed[1] - h - gap),
             (ox + bed[0] - w - gap, oy + 8), (ox + gap, oy + 8)]
    if keepout or printable:      # odd-shaped beds: also try the sides and middle
        spots += [(ox + (bed[0] - w) / 2, oy + bed[1] - h - gap), (ox + (bed[0] - w) / 2, oy + 8),
                  (ox + gap, oy + (bed[1] - h) / 2), (ox + bed[0] - w - gap, oy + (bed[1] - h) / 2)]
    spot = None
    for sx, sy in spots:
        if not _rect_ok([sx, sy, sx + w, sy + h], keepout, printable, 2.0):
            continue
        if not rest or sx + w + gap < rest[0] or sx - gap > rest[2] or sy + h + gap < rest[1] or sy - gap > rest[3]:
            spot = (sx, sy)
            break
    if not spot:
        return "The colour-change tower doesn't fit beside this model. Shrink the model to make room."
    dx, dy = spot[0] - tower[0], spot[1] - tower[1]
    pad = 3
    inside = lambda x, y: tower[0] - pad <= x <= tower[2] + pad and tower[1] - pad <= y <= tower[3] + pad
    x = y = 0.0
    out = []
    feature = ""
    for line in lines:
        if line.startswith("; FEATURE:"):
            feature = line[10:].strip()
        m = _MOVE.match(line)
        if m:
            v = dict(_AXIS.findall(m.group(0)))
            if "X" in v or "Y" in v:
                x, y = float(v.get("X", x)), float(v.get("Y", y))
                prints = float(v.get("E", 0)) > 0
                if inside(x, y) and (feature == "Prime tower" or not prints):
                    head, _, comment = line.partition(";")
                    head = re.sub(r" [XY]-?[\d.]+", "", head.rstrip())
                    word, _, args = head.partition(" ")
                    head = f"{word} X{x + dx:.3f} Y{y + dy:.3f}" + (" " + args if args else "")
                    line = head + (" ;" + comment if comment else "")
        out.append(line)
    open(gcode_path, "w", encoding="utf-8").write("\n".join(out))
    return ""


def read_stats(gcode_path):
    stats = {}
    with open(gcode_path, "r", encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f):
            if i > 5000 or (i > 400 and all(k in stats for k in ("time", "grams", "bed_actual", "nozzle_actual"))):
                break
            if "total estimated time:" in line:
                stats["time"] = parse_time(line.split("total estimated time:")[1])
            elif line.startswith("; filament used [g] ="):
                per = [float(x) for x in re.findall(r"[\d.]+", line.split("=")[1])]
                stats["grams"] = sum(per)
                stats["grams_per_color"] = per
            elif line.startswith("; total layer number:"):
                stats["layers"] = int(re.findall(r"\d+", line)[0])
            elif line.startswith("M190 S") and "bed_actual" not in stats:
                stats["bed_actual"] = line.split()[1][1:]
            elif line.startswith("M104 S") and "nozzle_actual" not in stats and not line.startswith("M104 S150"):
                stats["nozzle_actual"] = line.split()[1][1:]
            elif line.startswith("; max_z_height:"):
                stats["height"] = float(re.findall(r"[\d.]+", line)[0])
    return stats


def slice_stl(printer, stl_bytes, settings, workdir):
    """Slice one single-colour STL."""
    return slice_parts(printer, [(stl_bytes, 0)], settings, [settings.get("filament_type")], workdir)


def slice_parts(printer, parts, settings, materials, workdir, project=None, scale=1.0):
    """Slice one model made of parts. parts: [(stl_bytes, tool)], tool is 0-based
    and indexes materials (one material name per colour). Returns the G-code
    path, stats and notes."""
    exe = find_exe(printer)
    if not exe:
        raise RuntimeError(f"{printer['slicer']['app_data']} is not installed on this PC.")
    if not parts and not project:
        raise ValueError("No model was sent.")
    if not materials or (parts and max(t for _, t in parts) >= len(materials)):
        raise ValueError("Each colour needs a filament.")
    if len(materials) > printer.get("slots", 1) and not project:
        raise ValueError(f"This printer has {printer.get('slots', 1)} slots, the model needs {len(materials)} colours.")
    store = _store(printer)
    s = printer["slicer"]
    work = Path(workdir)
    out = work / "out"
    out.mkdir(parents=True, exist_ok=True)
    notes = []
    origin = tuple(printer.get("bed_origin") or (0, 0))   # custom printers can have the bed's corner below 0

    machine = store.flatten(s["machine"])
    for key, value in machine.items():   # a few brands wrap their G-code in a list
        if key.endswith("_gcode") and isinstance(value, list):
            machine[key] = "\n".join(value)
    process = store.flatten(s["process"])
    # Start G-code fixes for profiles made for another Orca fork (the U1's uses
    # Snapmaker-only variables that plain OrcaSlicer can't read).
    for old, new in (s.get("start_gcode_replace") or {}).items():
        if old not in (machine.get("machine_start_gcode") or ""):
            print(f"start_gcode_replace: pattern not found for {printer['label']}", flush=True)
        machine["machine_start_gcode"] = (machine.get("machine_start_gcode") or "").replace(old, new)
    # Printer values pinned to what was tested on the real printer (say, the
    # AD5X's 0.8 mm retraction from Flashforge's own profile). Lists keep their
    # length: one value per extruder.
    for k, v in (s.get("machine_overrides") or {}).items():
        cur = machine.get(k)
        machine[k] = [str(v)] * len(cur) if isinstance(cur, list) and cur else str(v)

    info = _derive(machine, process, printer)
    limits = info["limits"]
    keepout, printable = _absolute(info, "keepout"), _absolute(info, "printable")
    lowered = False

    # Layer height must stay inside what the machine allows.
    if "layer_height" in settings:
        # Fall back on the nozzle size when the profile doesn't say (a 0.6 nozzle
        # takes thicker layers than a 0.4). Never above 75% of the nozzle.
        noz = float(_first(machine.get("nozzle_diameter")) or 0.4)
        hi = min(float(_first(machine.get("max_layer_height")) or round(noz * 0.7, 2)), round(noz * 0.75, 2))
        lo = float(_first(machine.get("min_layer_height")) or round(noz * 0.2, 2))
        want = float(settings["layer_height"])
        got = min(max(want, lo), hi)
        if got != want:
            notes.append(f"Layer height set to {got} mm, the {'most' if got < want else 'least'} this printer allows.")
        settings = {**settings, "layer_height": got}

    # Printer-specific fixes (the AD5X's gentler corners), before the goal settings.
    own = dict(process)
    for k, v in (s.get("process_overrides") or {}).items():
        process[k] = _str(v)
    for k, v in settings.items():
        if k in PROCESS_KEYS:
            process[k] = _str(v)
    # Goals only ever slow the print down, and never past what the printer can do.
    lowered |= _limit_process(process, own, [k for k in settings if k in PROCESS_KEYS],
                              list(s.get("process_overrides") or {}), limits)
    # Top and bottom asked for in mm: turn into layers at the final layer height,
    # so a thick layer never leaves a thin, holey top.
    lh = float(_first(process.get("layer_height")) or 0.2)
    for side in ("top", "bottom"):
        mm = settings.get(f"{side}_mm")
        if mm:
            process[f"{side}_shell_layers"] = str(max(3, math.ceil(float(mm) / lh - 0.01)))
            process[f"{side}_shell_thickness"] = _str(mm)
    # Tree supports refuse to slice when the tip is thinner than the support line
    # (the U1's 0.8 nozzle profile leaves the tip at Orca's 0.8, the line is 0.82).
    width = _num(process.get("support_line_width"))
    if width and width > (_num(process.get("tree_support_tip_diameter")) or 0.8):
        process["tree_support_tip_diameter"] = _fmt(width)
    process["compatible_printers"] = [s["machine"]]
    process["name"] = s["process"]

    filaments, fil_files, mat_keys, fil_names = [], [], [], []
    for i, mat in enumerate(materials):
        mat_key, fil_name = filament_for(printer, mat)
        asked = (mat or "PLA").upper()
        if mat_key == "PLA" and not re.fullmatch(r"PLA\+?", asked):
            notes.append(f"No {asked} profile for this printer, so it uses its PLA settings.")
        f = store.flatten(fil_name)
        for k, v in settings.items():
            if k in FILAMENT_KEYS:
                asked = _num(v)
                mine = _num(f.get(k))
                f[k] = [_str(min(asked, mine) if asked and mine else v)]
                lowered |= bool(asked and mine and mine < asked)
        # How much plastic this printer can really melt (mm³/s) per material. The
        # K1C profile allows more than PLA melts at 220 °C, which leaves gappy,
        # messy tops. Never raises the profile's own limit.
        cap = (s.get("flow_caps") or {}).get(mat_key)
        if cap:
            try:
                cur = float(_first(f.get("filament_max_volumetric_speed")) or 0)
            except ValueError:
                cur = 0
            if not cur or cur > cap:
                f["filament_max_volumetric_speed"] = [_str(cap)]
        own_bed = max([_num(f.get(f"{p}_plate_temp")) or 0 for p in _plates(f)] + [0])
        # Our own bed temperature for this material, if set (replaces Flashforge's default).
        bed = (s.get("bed_temps") or {}).get(mat_key)
        if bed:
            # Every bed type, so it applies whichever plate the profile picks.
            for plate in _plates(f):
                f[f"{plate}_plate_temp"] = f[f"{plate}_plate_temp_initial_layer"] = [str(bed)]
        # Our own nozzle temperature for this material, if set (AD5X PLA: 230, fewer thin
        # lines and snags than Flashforge's 210).
        noz = (s.get("nozzle_temps") or {}).get(mat_key)
        if noz:
            f["nozzle_temperature"] = f["nozzle_temperature_initial_layer"] = [str(noz)]
        # Temperatures picked by hand (the /print "Temps" button) win over everything.
        if settings.get("nozzle_temp"):
            f["nozzle_temperature"] = f["nozzle_temperature_initial_layer"] = [str(int(settings["nozzle_temp"]))]
        if settings.get("bed_temp"):
            for plate in _plates(f):
                f[f"{plate}_plate_temp"] = f[f"{plate}_plate_temp_initial_layer"] = [str(int(settings["bed_temp"]))]
        lowered |= _clamp_temps(f, bool(noz or settings.get("nozzle_temp")),
                                bool(bed or settings.get("bed_temp")), own_bed, limits)
        # Our own fan settings for this material: calmer than Flashforge's 100% all the time.
        for k, v in ((s.get("fans") or {}).get(mat_key) or {}).items():
            f[k] = [str(v)]
        f["compatible_printers"] = [s["machine"]]
        f["name"] = fil_name
        fn = f"filament{i + 1}.json"
        (work / fn).write_text(json.dumps(f, indent=1), encoding="utf-8")
        filaments.append(f); fil_files.append(fn); mat_keys.append(mat_key); fil_names.append(fil_name)
    if len(materials) > 1:
        families = {("PLA" if k in ("PLA", "PLA-HS", "SILK", "MATTE") else k) for k in mat_keys}
        if len(families) > 1:
            notes.append("This mixes " + " and ".join(sorted(families)) + ". Different materials often don't stick to each other.")

    notes += apply_start_options(printer, machine, settings.get("start") or {}, info)
    if lowered:
        notes.append("Some settings were lowered to stay inside this printer's limits.")

    # Settings the slicer's command line trips over (OrcaSlicer 2.5.3 crashes on
    # the U1's printer_extruder_id). Listed per printer in printers.json.
    for k in printer["slicer"].get("drop_keys") or ():
        machine.pop(k, None)
    for fn, data in (("machine.json", machine), ("process.json", process)):
        (work / fn).write_text(json.dumps(data, indent=1), encoding="utf-8")
    models = []
    for i, (stl, _) in enumerate(parts):
        # Like "Fix model" in Orca: broken meshes (holes, doubled edges) go through the
        # Windows repair service first. Clean ones are left alone.
        stl, fixed = repair.fix(stl)
        if fixed:
            notes.append(fixed if len(parts) == 1 else f"Part {i + 1}: {fixed}")
        m = work / f"part{i + 1}.stl"
        m.write_bytes(stl)
        models.append(str(m))

    copies = int(settings.get("copies") or 1)
    cmd = [exe, "--load-settings", "machine.json;process.json", "--load-filaments", ";".join(fil_files)]
    if project:
        # A 3MF project keeps its parts, painted colours and modifiers; the slicer
        # reads them itself. Only the first plate is sliced. The print settings
        # saved in it are left out: Beige's own are used, and the ones a newer
        # Bambu Studio writes make this slicer refuse the whole file.
        target = work / "model.3mf"
        with zipfile.ZipFile(project) as src, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                if item.filename.lower() != "metadata/project_settings.config":
                    dst.writestr(item, src.read(item.filename))
        if abs(scale - 1) > 1e-6:
            cmd += ["--scale", f"{scale:.5f}"]
        cmd += ["--allow-newer-file", "--arrange", "1", "--slice", "1", "--outputdir", "out", str(target)]
    else:
        if len(parts) > 1:
            cmd += ["--load-filament-ids", ",".join(str(t + 1) for _, t in parts), "--assemble"]
        elif parts and parts[0][1] > 0:
            # One part on a later filament/toolhead (the U1's T1-T3).
            cmd += ["--load-filament-ids", str(parts[0][1] + 1)]
        if copies > 1 and len(parts) == 1:
            # The number is the total on the bed. Arrange may turn them to fit more.
            cmd += ["--clone-objects", str(copies), "--allow-rotations"]
        # Copies that don't fit spill onto plate 2, 3…; only plate 1 is printed, so
        # only plate 1 is sliced (a copy hanging off a later plate can't fail it).
        # keep_place: the app already put the parts where they should print (plates laid
        # out around a bumpy patch of the bed), so don't move them.
        keep = bool(settings.get("keep_place")) and copies <= 1
        one_colour = len({tool for _, tool in parts}) < 2
        if one_colour:
            # Every part on one filament (a single-colour plate from a multicolour set):
            # nothing to change between, so no purge tower.
            process["enable_prime_tower"] = ["0"]
            (work / "process.json").write_text(json.dumps(process, indent=1), encoding="utf-8")
        if keep and not one_colour and len(materials) > 1:
            # Without arranging, the slicer refuses a tower left off the bed, so put it
            # in the back-right corner (the app keeps that corner free on laid-out plates;
            # fix_tower still moves it if a part is in the way).
            bw, bd = (printer.get("bed") or [220, 220])[:2]
            ox, oy = origin
            tw, br = info["tower"]["width"], info["tower"]["brim"]
            full = tw + 2 * br            # the brim runs round the tower too
            # The app can say where (a corner the parts leave free); else back right.
            spot = settings.get("tower_xy")
            tx, ty = (float(spot[0]), float(spot[1])) if spot else (ox + bw - tw - br - 6, oy + bd - tw - br - 6)
            clamp = lambda x, y: (min(max(x, ox + 2 + br), ox + bw - tw - 2 - br), min(max(y, oy + 2 + br), oy + bd - tw - 2 - br))
            tx, ty = clamp(tx, ty)
            if not _rect_ok([tx - br, ty - br, tx - br + full, ty - br + full], keepout, printable, 1.0):
                # Blocked (a keep-out area, or off the bed's shape): try the corners and sides.
                m = 6 + br
                for cx, cy in ((ox + bw - tw - m, oy + bd - tw - m), (ox + m, oy + bd - tw - m),
                               (ox + bw - tw - m, oy + m), (ox + m, oy + m),
                               (ox + (bw - tw) / 2, oy + bd - tw - m), (ox + (bw - tw) / 2, oy + m)):
                    cx, cy = clamp(cx, cy)
                    if _rect_ok([cx - br, cy - br, cx - br + full, cy - br + full], keepout, printable, 1.0):
                        tx, ty = cx, cy
                        break
            process["wipe_tower_x"] = [f"{tx:g}"]
            process["wipe_tower_y"] = [f"{ty:g}"]
            (work / "process.json").write_text(json.dumps(process, indent=1), encoding="utf-8")
        cmd += ["--arrange", "0" if keep else "1", "--orient", "0", "--ensure-on-bed", "--slice", "1" if copies > 1 else "0",
                "--outputdir", "out", *models]
    flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    proc = subprocess.run(cmd, cwd=work, capture_output=True, text=True, errors="replace",
                          timeout=900, creationflags=flags)
    gcodes = sorted(out.glob("*.gcode"))
    if not gcodes:
        log = (proc.stdout or "") + (proc.stderr or "")
        errors = [l.split("]", 3)[-1].strip() for l in log.splitlines()
                  if "[error]" in l and "exclude triangles" not in l and "parent path" not in l]
        plain = [l.strip() for l in log.splitlines() if l.strip() and not l.startswith("[")]
        # The usual failures in plain words: Orca's own point at its settings and command line.
        for sign, say in (
                ("temperatures are incompatible", "These materials print at temperatures too far apart to share one print. "
                                                  "Pick the same kind of filament for every colour."),
                ("fully inside the print volume", "This doesn't fit on the printer's bed. Make it smaller, or print fewer parts at once."),
                ("Loading of a model file failed", "The slicer couldn't read this model. The file may be damaged, empty or completely flat."),
                ("The print is empty", "Nothing would print: the model is too small or too thin for this nozzle.")):
            if sign in log:
                raise RuntimeError(say)
        raise RuntimeError("The slicer could not slice this model. " + (" ".join((errors or plain)[-3:]) or f"Exit code {proc.returncode}."))
    gcode = work / "print.gcode"
    shutil.move(str(gcodes[0]), gcode)
    bed = printer.get("bed") or [220, 220]
    tower_note = fix_tower(gcode, bed, origin, keepout, printable)
    if tower_note:
        notes.append(tower_note)
    stats = read_stats(gcode)
    tower_at, _ = _scan_boxes(gcode.read_text(encoding="utf-8", errors="replace").split("\n"))
    if tower_at:
        ix, iy = info["origin"]
        stats["tower_box"] = [round(tower_at[0] - ix, 2), round(tower_at[1] - iy, 2),
                              round(tower_at[2] - ix, 2), round(tower_at[3] - iy, 2)]
    _orca_stats(gcode, stats)
    outside = off_bed(gcode, bed, origin, keepout, printable)
    if outside:
        notes.append(f"Careful: part of this print is off the bed: {outside}. Don't send it; "
                     "the printer would stop or crash. If it's the colour-change tower, make the model smaller "
                     "or move it so the tower fits.")
        stats["off_bed"] = outside
    copies = int(settings.get("copies") or 1)
    if copies > 1 and not project:
        text = gcode.read_text(encoding="utf-8", errors="replace")
        fit = max(len(set(re.findall(r"; start printing object, unique label id: (\d+)", text))),
                  len(set(re.findall(r"EXCLUDE_OBJECT_DEFINE NAME=(\S+)", text))))
        if fit:
            stats["copies"] = fit
            if fit < copies:
                notes.append(f"Only {fit} fit on the bed (you asked for {copies}), even turned to fit. "
                             f"Print the other {copies - fit} as a second plate.")
    used = [i for i, g in enumerate(stats.get("grams_per_color") or []) if g > 0]
    if not used and len(materials) > 1:
        # No per-colour weights: read the tools the G-code really switches to (the
        # settings block at the end lists every filament, so stop before it).
        body = gcode.read_text(encoding="utf-8", errors="replace").split("; CONFIG_BLOCK_START")[0]
        used = sorted({int(t) for t in re.findall(r"^T(\d+)\b", body, re.M) if int(t) < len(materials)})
    if used:
        stats["colors_used"] = used
    elif parts and not project:
        # Nothing readable in the G-code: the colours are the ones the parts were given.
        stats["colors_used"] = sorted({t for _, t in parts})
    else:
        stats["colors_used"] = list(range(len(materials)))
    if len(stats["colors_used"]) > printer.get("slots", 1):
        raise ValueError(f"This model uses {len(stats['colors_used'])} colours. The printer has {printer.get('slots', 1)} slots.")
    stats.update({
        "material": mat_keys[0],
        "filament_profile": fil_names[0],
        "filament_profiles": fil_names,
        # Toolchangers switch idle heads off first (M104 S0 T1), so a 0 read from the
        # G-code isn't the printing temperature: use the filament's own then.
        "nozzle_temp": (stats.get("nozzle_actual") if str(stats.get("nozzle_actual") or "0").strip("0.") else None)
                       or (filaments[0].get("nozzle_temperature") or ["?"])[0],
        "bed_temp": stats.get("bed_actual") or max((f.get("hot_plate_temp") or ["0"])[0] for f in filaments),
        "layer_height": process.get("layer_height"),
        "colors": len(materials),
    })
    return {"gcode": str(gcode), "stats": stats, "notes": notes}


# Tunes the printer plays from its own speaker when a print ends (M300 S=pitch Hz,
# P=length ms; 0 Hz is a rest). Placeholders until the user picks the real ones.
TUNES = {
    "chime": [(1047, 150), (1319, 150), (1568, 300)],
    "fanfare": [(523, 120), (659, 120), (784, 120), (1047, 300), (0, 120), (784, 120), (1047, 500)],
}


def tune_gcode(name):
    notes = TUNES.get(name)
    if not notes:
        return ""
    out = [f"; Beige Slicer: play the '{name}' tune"]
    for hz, ms in notes:
        out.append(f"G4 P{ms}" if hz == 0 else f"M300 S{hz} P{ms}")
    return "\n".join(out) + "\n"


def _start_anchor(start):
    """Line index to insert soak / quick-mesh lines at, or None if there's no safe
    spot. (a) after the first M190; else (b) after the last G28 that comes before
    the first extruding move; else None (a one-line START_PRINT macro does it all
    itself, and inserting at the top would run before anything is set up)."""
    for i, l in enumerate(start):
        if l.strip().startswith("M190"):
            return i + 1
    first_e = next((i for i, l in enumerate(start)
                    if re.match(r"\s*G1\b[^;]*\bE", l)), len(start))
    g28 = [i for i, l in enumerate(start[:first_e]) if l.strip().startswith("G28")]
    return g28[-1] + 1 if g28 else None


def apply_start_options(printer, machine, opts, info=None):
    """Add the usual start/end G-code tweaks to the machine profile.

    opts: {"bed": "quick" | "normal" | "off", "soak": seconds, "park": bool, "tune": name}
    "normal" and "off" are handled by the printer itself (the upload's
    levelingBeforePrint flag); "quick" adds a small mesh over the print area.
    info: machine info (derived from the machine when not given).
    """
    cfg = printer.get("start_options") or {}
    info = info or _derive(machine, {}, printer)
    notes = []
    start = (machine.get("machine_start_gcode") or "").split("\n")
    at = _start_anchor(start)
    add = []
    soak = int(opts.get("soak") or 0)
    if soak > 0 and at is None:
        notes.append("Heat soak isn't available for this printer: its start routine heats the bed itself.")
        soak = 0
    if soak > 0:
        add += [f"; Beige Slicer: heat soak {soak // 60} min so the bed settles", f"G4 P{soak * 1000}"]
    if opts.get("bed") == "quick":
        if cfg.get("quick_mesh") and at is None:
            notes.append("Quick bed check isn't available for this printer: its start routine heats the bed itself.")
        elif cfg.get("quick_mesh"):
            lo, hi = cfg.get("mesh_limits", [15, 205])
            add += [
                "; Beige Slicer: quick bed check, 3x3 points over the print area only",
                "M104 S150 ; warm the nozzle without oozing while probing",
                "BED_MESH_CLEAR",
                "BED_MESH_CALIBRATE MESH_MIN={max(%d,first_layer_print_min[0]-5)},{max(%d,first_layer_print_min[1]-5)} "
                "MESH_MAX={min(%d,first_layer_print_max[0]+5)},{min(%d,first_layer_print_max[1]+5)} PROBE_COUNT=3,3"
                % (lo, lo, hi, hi),
                # Back up to printing heat and WAIT before the purge. Without this the
                # purge ran at ~150 °C: nothing came out and the first layer started cold.
                "M109 S[nozzle_temperature_initial_layer] ; heat back up and wait before purging",
            ]
        else:
            notes.append("Quick bed check isn't available for this printer, so it uses its normal check.")
    if add:
        start[at:at] = add
        machine["machine_start_gcode"] = "\n".join(start)

    # Park and tune go in front of the motors-off line, so they still have motors.
    tail = []
    if opts.get("park"):
        if cfg.get("park_end"):
            tail += ["; Beige Slicer: lift and park the head at the back so the print is easy to grab",
                     "G91", "G1 Z10 F600", "G90", cfg["park_end"]]
        elif info["end"]["park"] is False:
            notes.append("This printer parks the head itself when it finishes.")
        else:
            ox, oy = info["origin"]
            w, d = info["size"]
            top = info.get("max_z")
            z = "{min(max_layer_z + 10, %s)}" % (_fmt(top) if top else "max_print_height")
            tail += ["; Beige Slicer: lift and park the head at the back so the print is easy to grab",
                     f"G90", f"G1 Z{z} F600", f"G1 X{_fmt(ox + w / 2)} Y{_fmt(oy + d - 10)} F6000"]
    tune = tune_gcode(opts.get("tune") or "")
    if tune and info["end"]["tune"] is False:
        notes.append("This printer can't play tunes.")
    elif tune:
        tail += tune.rstrip("\n").split("\n")
    if tail:
        end = (machine.get("machine_end_gcode") or "").rstrip("\n").split("\n")
        i = next((n for n, l in enumerate(end) if re.match(r"\s*(M84|M18)\b", l, re.I)), len(end))
        end[i:i] = tail
        machine["machine_end_gcode"] = "\n".join(end) + "\n"
    return notes


def add_thumbnail(gcode_path, png, w, h):
    """Write a PNG preview into the G-code the way Orca's desktop app does.
    The command-line slicer can't draw one itself (it has no screen)."""
    import base64
    b64 = base64.b64encode(png).decode()
    block = (["; THUMBNAIL_BLOCK_START", f"; thumbnail begin {w}x{h} {len(b64)}"]
             + ["; " + b64[i:i + 78] for i in range(0, len(b64), 78)]
             + ["; thumbnail end", "; THUMBNAIL_BLOCK_END", ""])
    # newline="" keeps the file's own line endings exactly as the slicer wrote them.
    with open(gcode_path, encoding="utf-8", errors="surrogateescape", newline="") as f:
        text = f.read()
    if "; thumbnail begin" in text[:200000]:
        return
    nl = "\r\n" if "\r\n" in text[:2000] else "\n"
    marker = "; HEADER_BLOCK_END" + nl
    at = text.find(marker)
    at = at + len(marker) if 0 <= at < 20000 else 0
    with open(gcode_path, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write(text[:at] + nl.join(block) + nl + text[at:])


def new_workdir():
    return tempfile.mkdtemp(prefix="easy-slicer-")


def _orca_stats(gcode, stats):
    """Plain OrcaSlicer writes time and grams in its own words; fill any gaps."""
    if stats.get("time") and stats.get("grams"):
        return
    text = Path(gcode).read_text(encoding="utf-8", errors="replace")
    text = text[:30000] + text[-60000:]
    if not stats.get("time"):
        m = re.search(r"estimated printing time \(normal mode\) = ([^\r\n]+)", text)
        if m:
            secs = sum(int(n) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[u]
                       for n, u in re.findall(r"(\d+)\s*([dhms])", m.group(1)))
            stats["time"] = secs or None
    if not stats.get("grams"):
        m = re.search(r"; total filament used \[g\] = ([\d.]+)", text)
        if m:
            stats["grams"] = round(float(m.group(1)), 2)
        else:
            m = re.search(r"; filament used \[g\] = ([^\r\n]+)", text)
            if m:
                stats["grams"] = round(sum(float(x) for x in re.findall(r"[\d.]+", m.group(1))), 2)

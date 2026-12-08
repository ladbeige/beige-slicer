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


def off_bed(gcode_path, bed, origin=(0, 0)):
    """Every printed (extruding) move must land on the bed. Returns a short
    description of what's off it, or "" when everything fits. origin is the
    bed's min corner (custom printers can have it below 0)."""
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
            if moved and float(v.get("E", 0)) > 0 and not (lo_x <= x <= hi_x and lo_y <= y <= hi_y):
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


def fix_tower(gcode_path, bed, origin=(0, 0)):
    """Orca leaves the colour-change tower at its default spot (X 165, Y 250)
    when slicing from the command line, which is off a 220 mm bed, and it can't
    be told otherwise. If the tower is off the bed, move every move that lands
    in the tower's area to a free corner. Nothing else prints off the bed, so
    those moves are all tower moves. Arcs (I/J) are relative, so they move too.
    Returns a note for the user, or ""."""
    lines = open(gcode_path, encoding="utf-8", errors="replace").read().split("\n")
    tower, rest = _scan_boxes(lines)
    if not tower:
        return ""
    ox, oy = origin
    if tower[0] >= ox and tower[1] >= oy and tower[2] <= ox + bed[0] and tower[3] <= oy + bed[1]:
        return ""
    w, h = tower[2] - tower[0], tower[3] - tower[1]
    gap = 6
    spots = [(ox + bed[0] - w - gap, oy + bed[1] - h - gap), (ox + gap, oy + bed[1] - h - gap),
             (ox + bed[0] - w - gap, oy + 8), (ox + gap, oy + 8)]
    spot = None
    for sx, sy in spots:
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
    for k, v in (s.get("process_overrides") or {}).items():
        process[k] = _str(v)
    for k, v in settings.items():
        if k in PROCESS_KEYS:
            process[k] = _str(v)
    # Top and bottom asked for in mm: turn into layers at the final layer height,
    # so a thick layer never leaves a thin, holey top.
    lh = float(_first(process.get("layer_height")) or 0.2)
    for side in ("top", "bottom"):
        mm = settings.get(f"{side}_mm")
        if mm:
            process[f"{side}_shell_layers"] = str(max(3, math.ceil(float(mm) / lh - 0.01)))
            process[f"{side}_shell_thickness"] = _str(mm)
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
                f[k] = [_str(v)]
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

    notes += apply_start_options(printer, machine, settings.get("start") or {})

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
            tw = float(_first(process.get("prime_tower_width")) or 35)
            # The app can say where (a corner the parts leave free); else back right.
            spot = settings.get("tower_xy")
            tx, ty = (float(spot[0]), float(spot[1])) if spot else (ox + bw - tw - 6, oy + bd - tw - 6)
            tx, ty = min(max(tx, ox + 2), ox + bw - tw - 2), min(max(ty, oy + 2), oy + bd - tw - 2)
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
        raise RuntimeError("The slicer could not slice this model. " + (" ".join((errors or plain)[-3:]) or f"Exit code {proc.returncode}."))
    gcode = work / "print.gcode"
    shutil.move(str(gcodes[0]), gcode)
    bed = printer.get("bed") or [220, 220]
    tower_note = fix_tower(gcode, bed, origin)
    if tower_note:
        notes.append(tower_note)
    stats = read_stats(gcode)
    _orca_stats(gcode, stats)
    outside = off_bed(gcode, bed, origin)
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
        "nozzle_temp": stats.get("nozzle_actual") or (filaments[0].get("nozzle_temperature") or ["?"])[0],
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


def apply_start_options(printer, machine, opts):
    """Add the usual start/end G-code tweaks to the machine profile.

    opts: {"bed": "quick" | "normal" | "off", "soak": seconds, "park": bool}
    "normal" and "off" are handled by the printer itself (the upload's
    levelingBeforePrint flag); "quick" adds a small mesh over the print area.
    """
    cfg = printer.get("start_options") or {}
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
    if opts.get("park") and cfg.get("park_end"):
        end = machine.get("machine_end_gcode") or ""
        machine["machine_end_gcode"] = end.rstrip("\n") + (
            "\n; Beige Slicer: lift and park the head at the back so the print is easy to grab"
            "\nG91\nG1 Z10 F600\nG90\n" + cfg["park_end"] + "\n")
    tune = tune_gcode(opts.get("tune") or "")
    if tune:
        machine["machine_end_gcode"] = (machine.get("machine_end_gcode") or "").rstrip("\n") + "\n" + tune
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

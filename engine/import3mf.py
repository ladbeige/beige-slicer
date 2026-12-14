"""Read a 3MF project into coloured parts.

Handles plain 3MF and the Bambu Studio / OrcaSlicer flavour (MakerWorld
downloads), where each part's filament is stored in
Metadata/model_settings.config and the filament colours in
Metadata/project_settings.config. The file is used as a box of parts: every
object on every plate is read, so the app can ask how many of each to print
and lay them out itself. Its print settings are ignored (Beige's own are used).

Returns triangles already in bed coordinates, one entry per part:
  {"name", "tool" (0-based), "positions" (float32 x,y,z per corner), "object"}
and one entry per object: {"name", "text" (embossed text, if any), "plate"}.
"""
import io
import json
import re
import zipfile
import xml.etree.ElementTree as ET
from array import array

NS = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
PROD_PATH = "{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}path"
MAX_TRIANGLES = 3_000_000
MAX_UNPACKED = 1 << 30   # bytes, all files in the zip together
SIMPLIFY_OVER = 50_000   # triangles in one mesh
SIMPLIFY_GRID = 0.05     # mm

IDENTITY = (1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0)


def _matrix(text):
    if not text:
        return IDENTITY
    v = [float(x) for x in text.split()]
    return tuple(v) if len(v) == 12 else IDENTITY


def _mul(a, b):
    """Apply a after b (3MF row-vector 3x4 matrices: p' = p * M)."""
    # Expand to 4x4 (row vectors), multiply b then a.
    def full(m):
        return [[m[0], m[1], m[2], 0], [m[3], m[4], m[5], 0], [m[6], m[7], m[8], 0], [m[9], m[10], m[11], 1]]
    A, B = full(a), full(b)
    C = [[sum(B[i][k] * A[k][j] for k in range(4)) for j in range(4)] for i in range(4)]
    return (C[0][0], C[0][1], C[0][2], C[1][0], C[1][1], C[1][2], C[2][0], C[2][1], C[2][2], C[3][0], C[3][1], C[3][2])


class Reader:
    def __init__(self, data, simplify=False):
        self.simplify = simplify
        self.z = zipfile.ZipFile(io.BytesIO(data))
        # A tiny file can unpack to many GB (a zip bomb) and take the PC down.
        if sum(i.file_size for i in self.z.infolist()) > MAX_UNPACKED:
            raise ValueError("This 3MF unpacks to over 1 GB, which is too big to open.")
        self.names = {n.lower(): n for n in self.z.namelist()}
        self.docs = {}
        self.triangles = 0
        self.painted = False
        self.paint_tools = set()   # 0-based tools used by painted triangles
        self.meshes = {}
        self.simplified = False

    def _doc(self, path):
        path = path.lstrip("/")
        if path not in self.docs:
            real = self.names.get(path.lower())
            if not real:
                raise ValueError(f"The 3MF refers to a missing file: {path}")
            raw = self.z.read(real)
            try:
                root = ET.fromstring(raw)
            except ET.ParseError:
                # Some apps (e.g. Creality Print) use the "p:" prefix without declaring it.
                fixed = raw.replace(b"<model ", b'<model xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" ', 1)
                root = ET.fromstring(fixed)
            objs = {o.get("id"): o for o in root.iter(NS + "object")}
            self.docs[path] = (root, objs)
        return self.docs[path]

    def _mesh(self, obj):
        """Vertices and triangles of one <object><mesh>, read once per object.

        Very detailed meshes (some MakerWorld parts are 150k+ triangles for a
        17 mm keycap) are simplified by merging corners closer than 0.05 mm.
        That is far finer than a 0.4 mm nozzle and 0.2 mm layers, so the print
        doesn't change, but a file that reuses one such part 48 times stays loadable.
        """
        key = id(obj)
        if key in self.meshes:
            return self.meshes[key]
        mesh = obj.find(NS + "mesh")
        if mesh is None:
            self.meshes[key] = ([], [])
            return self.meshes[key]
        verts = [(float(v.get("x")), float(v.get("y")), float(v.get("z")))
                 for v in mesh.find(NS + "vertices").iter(NS + "vertex")]
        tris = []
        for t in mesh.find(NS + "triangles").iter(NS + "triangle"):
            code = t.get("paint_color") or t.get("mmu_segmentation") or t.get("slic3rpe:mmu_segmentation")
            if code:
                self.painted = True
                self.paint_tools |= _paint_tools(code)
            tris.append((int(t.get("v1")), int(t.get("v2")), int(t.get("v3"))))
        if self.simplify and len(tris) > SIMPLIFY_OVER and not self.painted:
            verts, tris = _simplify(verts, tris, SIMPLIFY_GRID)
            self.simplified = True
        self.meshes[key] = (verts, tris)
        return self.meshes[key]

    def mesh_positions(self, obj, m):
        """Triangles of one <object><mesh> transformed by m, as a float array."""
        verts, tris = self._mesh(obj)
        out = array("f")
        if not tris:
            return out
        tv = [(x * m[0] + y * m[3] + z * m[6] + m[9],
               x * m[1] + y * m[4] + z * m[7] + m[10],
               x * m[2] + y * m[5] + z * m[8] + m[11]) for x, y, z in verts]
        for a, b, c in tris:
            out.extend(tv[a]); out.extend(tv[b]); out.extend(tv[c])
        self.triangles += len(tris)
        if self.triangles > MAX_TRIANGLES:
            raise TooDetailed("This model is too detailed (over 3 million triangles).")
        return out


def _simplify(verts, tris, grid):
    """Merge corners that fall in the same grid cell; drop triangles that collapse."""
    cell_of, sums, new_verts = {}, [], []
    index = []
    for x, y, z in verts:
        k = (round(x / grid), round(y / grid), round(z / grid))
        i = cell_of.get(k)
        if i is None:
            i = cell_of[k] = len(sums)
            sums.append([0.0, 0.0, 0.0, 0])
        acc = sums[i]
        acc[0] += x; acc[1] += y; acc[2] += z; acc[3] += 1
        index.append(i)
    new_verts = [(a[0] / a[3], a[1] / a[3], a[2] / a[3]) for a in sums]
    seen, out = set(), []
    for a, b, c in tris:
        a, b, c = index[a], index[b], index[c]
        if a == b or b == c or a == c:
            continue
        k = frozenset((a, b, c))
        if k in seen:
            continue
        seen.add(k)
        out.append((a, b, c))
    return new_verts, out


# ---------- painted colours (PrusaSlicer / Orca TriangleSelector encoding) ----------
# Each triangle's paint is a hex string read from its LAST char; every nibble is
# read least-significant bit first. A node is 2 bits (how many sides were split);
# a split node has 2 more bits (special side) then n+1 children; a leaf is 2 bits
# of state, or `11` plus 4 more bits for states 3 and up. State 0 = unpainted,
# state k = filament k (1-based).
MAX_STATE = 18


def _bits(hexstr):
    for ch in reversed(hexstr):
        v = int(ch, 16)
        for i in range(4):
            yield (v >> i) & 1


def _decode(hexstr):
    """Hex string -> tree. Leaf = ("leaf", state); split = ("split", n, special, [children])."""
    it = _bits(hexstr)

    def take(n):
        v = 0
        for i in range(n):
            try:
                v |= next(it) << i
            except StopIteration:
                raise ValueError("Paint data ends too early.")
        return v

    def node():
        n = take(2)
        if n:
            special = take(2)
            return ("split", n, special, [node() for _ in range(n + 1)])
        state = take(2)
        if state == 3:
            state = 3 + take(4)
        return ("leaf", state)
    return node()


def _encode(tree):
    """Tree -> hex string (the inverse of _decode)."""
    bits = []

    def put(v, n):
        bits.extend((v >> i) & 1 for i in range(n))

    def walk(t):
        if t[0] == "leaf":
            state = t[1]
            if not 0 <= state <= MAX_STATE:
                raise ValueError(f"Paint state {state} is out of range.")
            put(0, 2)
            if state < 3:
                put(state, 2)
            else:
                put(3, 2)
                put(state - 3, 4)
        else:
            _, n, special, kids = t
            if not 1 <= n <= 3 or len(kids) != n + 1:
                raise ValueError("Bad paint split.")
            put(n, 2)
            put(special, 2)
            for k in kids:
                walk(k)
    walk(tree)
    while len(bits) % 4:
        bits.append(0)
    nibbles = [sum(bits[i + j] << j for j in range(4)) for i in range(0, len(bits), 4)]
    return "".join("%X" % v for v in reversed(nibbles))


def _map_tree(tree, fn):
    if tree[0] == "leaf":
        return ("leaf", fn(tree[1]))
    return ("split", tree[1], tree[2], [_map_tree(k, fn) for k in tree[3]])


def _leaf_states(tree):
    if tree[0] == "leaf":
        return {tree[1]}
    out = set()
    for k in tree[3]:
        out |= _leaf_states(k)
    return out


_TOOL_CACHE = {}


def _paint_tools(code):
    """0-based tools one paint string uses (empty if it can't be read)."""
    got = _TOOL_CACHE.get(code)
    if got is None:
        try:
            got = frozenset(k - 1 for k in _leaf_states(_decode(code)) if k >= 1)
        except ValueError:
            got = frozenset()
        if len(_TOOL_CACHE) < 100_000:
            _TOOL_CACHE[code] = got
    return got


PAINT_ATTR = re.compile(rb'(\s(?:paint_color|(?:slic3rpe:)?mmu_segmentation)=")([0-9A-Fa-f]*)(")')
EXTRUDER_META = re.compile(rb'(key="extruder"\s+value=")(\d+)(")')
EXTRUDER_OPT = re.compile(rb'(<option\s+opt_key="extruder">)(\d+)(</option>)')
BLOCK = re.compile(rb'<(part|volume)\b.*?</\1>', re.S)
OBJECT_BLOCK = re.compile(rb'(<object\b[^>]*[^/]>)(.*?)(</object>)', re.S)


def _remap_paint(data, tool_map, cache):
    def fix(m):
        code = m.group(2).decode()
        if not code:
            return m.group(0)
        if code not in cache:
            cache[code] = _encode(_map_tree(_decode(code), lambda k: tool_map[k - 1] + 1 if k >= 1 and (k - 1) in tool_map else k))
        return m.group(1) + cache[code].encode() + m.group(3)
    return PAINT_ATTR.sub(fix, data)


def _remap_number(pattern, data, tool_map):
    def fix(m):
        n = int(m.group(2))
        return m.group(1) + str(tool_map.get(n - 1, n - 1) + 1 if n >= 1 else n).encode() + m.group(3)
    return pattern.sub(fix, data)


def _add_object_extruders(data, first, pe):
    """Give every object with no extruder of its own the first colour's slot."""
    tag = (b'<metadata type="object" key="extruder" value="%d"/>' if pe else b'<metadata key="extruder" value="%d"/>') % first
    def fix(m):
        own = BLOCK.sub(b"", m.group(2))
        if b'key="extruder"' in own:
            return m.group(0)
        return m.group(1) + tag + m.group(2) + m.group(3)
    return OBJECT_BLOCK.sub(fix, data)


def remap_tools(src_path, dst_path, tool_map):
    """Copy a 3MF, moving its colours: tool_map {0-based colour: 0-based slot}.

    Painted colours, object/part extruders and layer-range extruders all move;
    every other byte of the file is copied as it was."""
    tool_map = {int(k): int(v) for k, v in tool_map.items()}
    first = tool_map.get(0, 0) + 1
    cache = {}
    with zipfile.ZipFile(src_path) as src:
        names = {i.filename.lower() for i in src.infolist()}
        has_cfg = ("metadata/model_settings.config" in names) or ("metadata/slic3r_pe_model.config" in names)
        out = []
        for item in src.infolist():
            data = src.read(item.filename)
            low = item.filename.lower()
            if low.startswith("3d/") and low.endswith(".model"):
                data = _remap_paint(data, tool_map, cache)
            elif low == "metadata/model_settings.config":
                data = _remap_number(EXTRUDER_META, data, tool_map)
                if first != 1:
                    data = _add_object_extruders(data, first, False)
            elif low == "metadata/slic3r_pe_model.config":
                data = _remap_number(EXTRUDER_META, data, tool_map)
                if first != 1:
                    data = _add_object_extruders(data, first, True)
            elif low.endswith("layer_config_ranges.xml"):
                data = _remap_number(EXTRUDER_OPT, data, tool_map)
            out.append((item, data))
        extra = None
        if not has_cfg and first != 1:
            # A plain 3MF has no extruder info at all: say it for each object built.
            ids = []
            for item, data in out:
                if item.filename.lower() == "3d/3dmodel.model":
                    ids = re.findall(rb'<item\b[^>]*\bobjectid="(\d+)"', data)
            if ids:
                body = b"".join(b'<object id="%s"><metadata key="extruder" value="%d"/></object>' % (i, first) for i in ids)
                extra = b'<?xml version="1.0" encoding="UTF-8"?><config>' + body + b"</config>"
        with zipfile.ZipFile(dst_path, "w") as dst:
            for item, data in out:
                dst.writestr(item, data, compress_type=item.compress_type)
            if extra:
                dst.writestr("Metadata/model_settings.config", extra, compress_type=zipfile.ZIP_DEFLATED)


class TooDetailed(ValueError):
    pass


def read_3mf(data):
    try:
        try:
            return _read(Reader(data))
        except TooDetailed:
            # Only when the full detail won't fit: merge facets finer than 0.05 mm and try again.
            return _read(Reader(data, simplify=True))
    except (AttributeError, IndexError, TypeError):
        # Parts of the file aren't where or what they should be.
        raise ValueError("This 3MF is damaged or not laid out like a 3MF. Export it again.")


def _read(r):
    main_path = "3D/3dmodel.model"
    root, objs = r._doc(main_path)

    # Filament per object and per part (Bambu / Orca projects).
    obj_tool, part_tool, part_kind, names, texts = {}, {}, {}, {}, {}
    obj_plate = None
    cfg_name = r.names.get("metadata/model_settings.config")
    if cfg_name:
        cfg = ET.fromstring(r.z.read(cfg_name))
        for o in cfg.iter("object"):
            oid = o.get("id")
            md = {m.get("key"): m.get("value") for m in o.findall("metadata")}
            if md.get("extruder"):
                obj_tool[oid] = int(md["extruder"])
            names[oid] = md.get("name")
            for p in o.findall("part"):
                pmd = {m.get("key"): m.get("value") for m in p.findall("metadata")}
                key = (oid, p.get("id"))
                if pmd.get("extruder"):
                    part_tool[key] = int(pmd["extruder"])
                part_kind[key] = p.get("subtype") or "normal_part"
                names[key] = pmd.get("name")
                ti = p.find("text_info")
                if ti is not None and ti.get("text") and oid not in texts:
                    texts[oid] = ti.get("text")
        # Empty plates don't count, so there's always something on "plate 1".
        plates = [p for p in cfg.findall("plate") if p.find("model_instance") is not None]
        if plates:
            obj_plate = {}
            for n, plate in enumerate(plates, 1):
                for inst in plate.iter("model_instance"):
                    md = {m.get("key"): m.get("value") for m in inst.findall("metadata")}
                    if md.get("object_id"):
                        obj_plate.setdefault(md["object_id"], n)
            obj_plate = obj_plate or None

    colors = []
    proj = r.names.get("metadata/project_settings.config")
    if proj:
        try:
            colors = json.loads(r.z.read(proj)).get("filament_colour") or []
        except ValueError:
            colors = []

    parts, objects = [], []
    build = root.find(NS + "build")
    for item in (build.iter(NS + "item") if build is not None else []):
        oid = item.get("objectid")
        if obj_plate is not None and oid not in obj_plate:
            continue  # parked off every plate in the designer's file
        obj = objs.get(oid)
        if obj is None:
            continue
        ob = len(objects)
        objects.append({"name": re.sub(r"\.(stl|obj|step|3mf)$", "", names.get(oid) or obj.get("name") or f"Part {ob + 1}", flags=re.I),
                        "text": texts.get(oid), "plate": (obj_plate or {}).get(oid, 1)})
        m_item = _matrix(item.get("transform"))
        base_tool = obj_tool.get(oid, 1)
        comps = obj.find(NS + "components")
        if comps is None:
            pos = r.mesh_positions(obj, m_item)
            parts.append({"name": names.get(oid) or obj.get("name") or f"Part {len(parts) + 1}",
                          "tool": max(base_tool - 1, 0), "positions": pos, "object": ob})
            continue
        for c in comps.iter(NS + "component"):
            cid = c.get("objectid")
            kind = part_kind.get((oid, cid), "normal_part")
            if kind != "normal_part":
                continue  # modifiers, negative parts, support blockers
            path = c.get(PROD_PATH) or main_path
            _, cobjs = r._doc(path)
            cobj = cobjs.get(cid)
            if cobj is None:
                continue
            m = _mul(m_item, _matrix(c.get("transform")))
            pos = r.mesh_positions(cobj, m)
            tool = (part_tool.get((oid, cid)) or base_tool) - 1   # 0 = the object's own
            parts.append({"name": names.get((oid, cid)) or names.get(oid) or f"Part {len(parts) + 1}",
                          "tool": max(tool, 0), "positions": pos, "object": ob})

    parts = [p for p in parts if len(p["positions"])]
    if not parts:
        raise ValueError("No printable parts found in this 3MF.")
    tools_used = sorted({p["tool"] for p in parts} | r.paint_tools)
    if len(tools_used) > 4:
        raise ValueError(f"This model uses {len(tools_used)} colours. Beige can handle up to 4.")
    notes = []
    if r.simplified:
        notes.append("Some parts were very finely detailed, so tiny facets under 0.05 mm were merged. Prints won't look any different.")
    if r.painted:
        notes.append("Painted colours print as painted, from the slots you pick.")
    used = sorted({p["object"] for p in parts})
    remap = {o: i for i, o in enumerate(used)}
    for p in parts:
        p["object"] = remap[p["object"]]
    objects = [objects[o] for o in used]
    return {"parts": parts, "objects": objects, "colors": colors, "notes": notes, "painted": r.painted,
            "paint_tools": sorted(r.paint_tools)}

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
    def __init__(self, data):
        self.z = zipfile.ZipFile(io.BytesIO(data))
        self.names = {n.lower(): n for n in self.z.namelist()}
        self.docs = {}
        self.triangles = 0
        self.painted = False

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

    def mesh_positions(self, obj, m):
        """Triangles of one <object><mesh> transformed by m, as a float array."""
        mesh = obj.find(NS + "mesh")
        out = array("f")
        if mesh is None:
            return out
        verts = [(float(v.get("x")), float(v.get("y")), float(v.get("z")))
                 for v in mesh.find(NS + "vertices").iter(NS + "vertex")]
        tv = [(x * m[0] + y * m[3] + z * m[6] + m[9],
               x * m[1] + y * m[4] + z * m[7] + m[10],
               x * m[2] + y * m[5] + z * m[8] + m[11]) for x, y, z in verts]
        for t in mesh.find(NS + "triangles").iter(NS + "triangle"):
            if not self.painted and (t.get("paint_color") or t.get("mmu_segmentation") or t.get("slic3rpe:mmu_segmentation")):
                self.painted = True
            for k in ("v1", "v2", "v3"):
                out.extend(tv[int(t.get(k))])
        self.triangles += len(out) // 9
        if self.triangles > MAX_TRIANGLES:
            raise ValueError("This model is too detailed (over 3 million triangles).")
        return out


def read_3mf(data):
    r = Reader(data)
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
        plates = cfg.findall("plate")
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
                          "tool": base_tool - 1, "positions": pos, "object": ob})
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
            tool = part_tool.get((oid, cid), base_tool) - 1
            parts.append({"name": names.get((oid, cid)) or names.get(oid) or f"Part {len(parts) + 1}",
                          "tool": max(tool, 0), "positions": pos, "object": ob})

    parts = [p for p in parts if len(p["positions"])]
    if not parts:
        raise ValueError("No printable parts found in this 3MF.")
    tools_used = sorted({p["tool"] for p in parts})
    if len(tools_used) > 4:
        raise ValueError(f"This model uses {len(tools_used)} colours. The AD5X has 4 slots.")
    notes = []
    if r.painted:
        notes.append("This model has painted colours. Painted areas aren't supported yet and print in the part's own colour.")
    used = sorted({p["object"] for p in parts})
    remap = {o: i for i, o in enumerate(used)}
    for p in parts:
        p["object"] = remap[p["object"]]
    objects = [objects[o] for o in used]
    return {"parts": parts, "objects": objects, "colors": colors, "notes": notes, "painted": r.painted}

"""Model repair, like "Fix model" in Orca / Bambu Studio.

Those slicers hand the mesh to the Windows 3D Print service
(Windows.Graphics.Printing3D, Printing3DModel.RepairAsync), which closes holes,
removes stray and duplicate faces and makes the mesh watertight. The Orca CLI
can't do that, so we do the same thing here: STL -> 3MF -> repair.ps1 -> STL.

Only meshes that need it are repaired (open or non-manifold edges), so a clean
model is sliced untouched.
"""
import io
import math
import struct
import subprocess
import tempfile
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

PS1 = Path(__file__).with_name("repair.ps1")
NS = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
MAX_TRIANGLES = 2_000_000  # the Windows service gets slow and hungry past this


def read_stl(data):
    """Triangles as a list of 9-float tuples. Handles binary and ASCII STL."""
    if len(data) >= 84:
        n = struct.unpack_from("<I", data, 80)[0]
        if 84 + n * 50 == len(data):
            tris = []
            for i in range(n):
                tris.append(struct.unpack_from("<9f", data, 84 + i * 50 + 12))
            return tris
    text = data.decode("ascii", errors="replace")
    pts = [tuple(float(x) for x in line.split()[1:4]) for line in text.splitlines()
           if line.strip().startswith("vertex")]
    return [pts[i] + pts[i + 1] + pts[i + 2] for i in range(0, len(pts) - 2, 3)]


def write_stl(tris):
    out = io.BytesIO()
    out.write(b"Beige Slicer repaired".ljust(80, b" "))
    out.write(struct.pack("<I", len(tris)))
    for t in tris:
        ux, uy, uz = t[3] - t[0], t[4] - t[1], t[5] - t[2]
        vx, vy, vz = t[6] - t[0], t[7] - t[1], t[8] - t[2]
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        ln = math.sqrt(nx * nx + ny * ny + nz * nz) or 1
        out.write(struct.pack("<12fH", nx / ln, ny / ln, nz / ln, *t, 0))
    return out.getvalue()


def _index(tris):
    """Weld corners that sit on the same spot (to the micron)."""
    ids, verts, faces = {}, [], []
    for t in tris:
        f = []
        for k in range(0, 9, 3):
            key = (round(t[k] * 1000), round(t[k + 1] * 1000), round(t[k + 2] * 1000))
            i = ids.get(key)
            if i is None:
                i = ids[key] = len(verts)
                verts.append(t[k:k + 3])
            f.append(i)
        faces.append(f)
    return verts, faces


def problems(tris):
    """Counts of things that make a mesh not watertight."""
    verts, faces = _index(tris)
    edges, degenerate = {}, 0
    for a, b, c in faces:
        if a == b or b == c or a == c:
            degenerate += 1
            continue
        for x, y in ((a, b), (b, c), (c, a)):
            e = (x, y) if x < y else (y, x)
            edges[e] = edges.get(e, 0) + 1
    open_edges = sum(1 for n in edges.values() if n == 1)
    shared = sum(1 for n in edges.values() if n > 2)
    return {"open_edges": open_edges, "non_manifold": shared, "degenerate": degenerate}


def to_3mf(tris):
    verts, faces = _index(tris)
    faces = [f for f in faces if len(set(f)) == 3]
    v = "".join(f'<vertex x="{x:.6f}" y="{y:.6f}" z="{z:.6f}"/>' for x, y, z in verts)
    t = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in faces)
    model = ('<?xml version="1.0" encoding="UTF-8"?>'
             '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
             f'<resources><object id="1" type="model"><mesh><vertices>{v}</vertices><triangles>{t}</triangles></mesh></object></resources>'
             '<build><item objectid="1"/></build></model>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>')
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
        z.writestr("3D/3dmodel.model", model)
    return buf.getvalue()


def from_3mf(data):
    """All mesh triangles in the 3MF's build, in model coordinates."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(".model"))
        root = ET.fromstring(z.read(name))
    objects = {obj.get("id"): obj for obj in root.iter(NS + "object")}

    def matrix(el):
        m = [float(x) for x in (el.get("transform") or "").split()]
        return m if len(m) == 12 else None

    def apply(m, t):
        p = []
        for k in range(0, 9, 3):
            x, y, z = t[k:k + 3]
            p += [x * m[0] + y * m[3] + z * m[6] + m[9],
                  x * m[1] + y * m[4] + z * m[7] + m[10],
                  x * m[2] + y * m[5] + z * m[8] + m[11]]
        return tuple(p)

    def triangles(oid, depth=0):
        """An object's triangles; Windows wraps the mesh in a component object."""
        obj = objects.get(oid)
        if obj is None or depth > 8:
            return []
        mesh = obj.find(NS + "mesh")
        if mesh is not None:
            vs = [(float(v.get("x")), float(v.get("y")), float(v.get("z"))) for v in mesh.iter(NS + "vertex")]
            return [vs[int(t.get("v1"))] + vs[int(t.get("v2"))] + vs[int(t.get("v3"))]
                    for t in mesh.iter(NS + "triangle")]
        out = []
        for c in obj.iter(NS + "component"):
            sub, m = triangles(c.get("objectid"), depth + 1), matrix(c)
            out += [apply(m, t) for t in sub] if m else sub
        return out

    tris = []
    for item in root.iter(NS + "item"):
        sub, m = triangles(item.get("objectid")), matrix(item)
        tris += [apply(m, t) for t in sub] if m else sub
    return tris


def fix(stl_bytes, force=False):
    """Returns (stl_bytes, note). The note is None when nothing was done."""
    tris = read_stl(stl_bytes)
    # NaN or infinite corners can't be welded: leave the file for the slicer to judge.
    if not tris or len(tris) > MAX_TRIANGLES or not all(math.isfinite(c) for t in tris for c in t):
        return stl_bytes, None
    before = problems(tris)
    if not force and not before["open_edges"] and not before["non_manifold"]:
        return stl_bytes, None
    with tempfile.TemporaryDirectory(prefix="beige-repair-") as d:
        src, dst = Path(d) / "in.3mf", Path(d) / "out.3mf"
        src.write_bytes(to_3mf(tris))
        flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
        proc = subprocess.run(["powershell", "-MTA", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PS1), str(src), str(dst)],
                              capture_output=True, text=True, errors="replace", timeout=300, creationflags=flags)
        if proc.returncode != 0 or not dst.is_file():
            why = (proc.stderr or proc.stdout or "").strip().splitlines()
            return stl_bytes, "Couldn't fix the model with Windows' repair" + (f" ({why[0][:120]})" if why else "") + ". Slicing it as it is."
        fixed = from_3mf(dst.read_bytes())
    if not fixed:
        return stl_bytes, "Windows' repair gave back an empty model. Slicing it as it is."
    after = problems(fixed)
    bits = []
    if before["open_edges"]:
        bits.append(f"closed {before['open_edges']} open edges")
    if before["non_manifold"]:
        bits.append(f"sorted {before['non_manifold']} doubled-up edges")
    left = after["open_edges"] + after["non_manifold"]
    note = "Fixed the model: " + (", ".join(bits) or "tidied the mesh") + "."
    if left:
        note += f" {left} problem edges are left; it should still slice."
    return write_stl(fixed), note


if __name__ == "__main__":
    import sys
    data = Path(sys.argv[1]).read_bytes()
    print("before:", problems(read_stl(data)))
    out, note = fix(data, force="--force" in sys.argv)
    print(note)
    print("after:", problems(read_stl(out)))
    if len(sys.argv) > 2 and not sys.argv[2].startswith("--"):
        Path(sys.argv[2]).write_bytes(out)

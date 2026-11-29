"""Draw a whole sliced plate from its G-code: the bed, and every copy's outer
walls and tops, seen from the front-right. Used for batch and copies previews."""
import io
import math


def _png(img):
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


PLATE_TYPES = {"outer wall": 0.75, "overhang wall": 0.75, "external perimeter": 0.75,
               "top surface": 1.0, "ironing": 1.0, "brim": 0.6, "skirt": 0.45}


def render_plate(gcode_path, bed, w, h, colour=(200, 190, 170), bg=(17, 17, 17)):
    """The whole plate as sliced: the bed with every copy's outer walls and tops,
    drawn from the G-code, seen from the front-right like the model preview."""
    from PIL import Image, ImageDraw
    import re
    segs = []          # (z, x0, y0, x1, y1, shade)
    x = y = z = 0.0
    kind = None
    move = re.compile(r"([XYZE])(-?[\d.]+)")
    with open(gcode_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith(";"):
                low = line.lower()
                if low.startswith(";type:") or low.startswith("; feature:"):
                    kind = PLATE_TYPES.get(line.split(":", 1)[1].strip().lower())
                continue
            if not (line.startswith("G1 ") or line.startswith("G0 ") or line.startswith("G2 ") or line.startswith("G3 ")):
                continue
            v = dict(move.findall(line.split(";", 1)[0]))
            nx, ny = float(v.get("X", x)), float(v.get("Y", y))
            if "Z" in v:
                z = float(v["Z"])
            if kind and float(v.get("E", 0)) > 0 and (nx != x or ny != y):
                segs.append((z, x, y, nx, ny, kind))
            x, y = nx, ny
    bw, bd = bed[0], bed[1]
    img = Image.new("RGB", (w * 2, h * 2), bg)
    az, el = math.radians(-35), math.radians(30)
    ca, sa, ce, se = math.cos(az), math.sin(az), math.cos(el), math.sin(el)

    def proj(px, py, pz):
        x1, y1 = px * ca - py * sa, px * sa + py * ca
        return x1, pz * ce + y1 * se, y1 * ce - pz * se
    top = max([s[0] for s in segs] + [1])
    # Frame the parts (plus a margin of bed around them), not the whole bed.
    m = 15
    fx = [min(min(s[1], s[3]) for s in segs) - m, max(max(s[1], s[3]) for s in segs) + m] if segs else [0, bw]
    fy = [min(min(s[2], s[4]) for s in segs) - m, max(max(s[2], s[4]) for s in segs) + m] if segs else [0, bd]
    corners = [proj(cx, cy, cz) for cx in fx for cy in fy for cz in (0, top)]
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    k = min(w * 2 * 0.92 / (max(xs) - min(xs)), h * 2 * 0.92 / (max(ys) - min(ys)))
    ox = (w * 2 - (max(xs) - min(xs)) * k) / 2 - min(xs) * k
    oy = (h * 2 + (max(ys) - min(ys)) * k) / 2 + min(ys) * k

    def sc(px, py, pz):
        a = proj(px, py, pz)
        return a[0] * k + ox, oy - a[1] * k, a[2]
    d = ImageDraw.Draw(img)
    plate = [sc(0, 0, 0), sc(bw, 0, 0), sc(bw, bd, 0), sc(0, bd, 0)]
    d.polygon([p[:2] for p in plate], fill=(38, 38, 38), outline=(90, 90, 90))
    width = max(1, round(0.45 * k))
    # Bottom layer first, and inside a layer the far side first, so nearer and
    # higher lines cover what's behind them.
    segs.sort(key=lambda s: (round(s[0], 2), -(proj((s[1] + s[3]) / 2, (s[2] + s[4]) / 2, s[0])[2])))
    lx, ly = 0.6, -0.8
    for zz, x0, y0, x1, y1, base in segs:
        dx, dy = x1 - x0, y1 - y0
        n = math.hypot(dx, dy) or 1
        face = abs((dy * lx - dx * ly) / n)
        shade = base if base >= 1.0 else base * (0.55 + 0.45 * face)
        col = tuple(int(c * shade) for c in colour)
        a, b = sc(x0, y0, zz), sc(x1, y1, zz)
        d.line([a[:2], b[:2]], fill=col, width=width)
    return _png(img.resize((w, h), Image.LANCZOS))

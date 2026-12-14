"""Batch printing: one model, lots of copies, spread over several printers so
they all finish at about the same time.

The split uses each printer's real speed: one copy is sliced on every printer
first, the slicer's time is corrected by what that printer has really taken
before (timing.model factor), and its usual warm-up is added. Copies then go,
one at a time, to whichever printer would finish soonest with one more, as
long as its bed has room.
"""
import math
import struct

BUSY = {"printing", "paused", "pause", "pausing", "busy", "heating", "resuming", "starting",
        "calibrate_doing", "canceling", "cancelling", "downloading", "loading"}
GAP = 8   # mm between copies on the bed (arrange spacing plus a little brim)


def stl_size(data):
    """Footprint (width, depth) in mm of an STL, binary or text."""
    xs, ys = [], []
    if data[:5].lower() == b"solid" and b"facet" in data[:1000]:
        for line in data.decode("utf-8", "replace").splitlines():
            line = line.strip()
            if line.startswith("vertex"):
                _, x, y, _z = line.split()[:4]
                xs.append(float(x))
                ys.append(float(y))
    else:
        n = struct.unpack_from("<I", data, 80)[0]
        for i in range(n):
            v = struct.unpack_from("<9f", data, 84 + i * 50 + 12)
            xs += v[0::3]
            ys += v[1::3]
    if not xs:
        return 0, 0
    return max(xs) - min(xs), max(ys) - min(ys)


def bed_room(size, bed):
    """How many copies fit on one bed, either way round. A careful guess: the
    slicer's own arrange then places them for real (and may fit more)."""
    w, d = size
    if w <= 0 or d <= 0:
        return 1
    best = 0
    for a, b in ((w, d), (d, w)):
        across = int((bed[0] + GAP) // (a + GAP))
        deep = int((bed[1] + GAP) // (b + GAP))
        best = max(best, across * deep)
    return best


def split(total, printers):
    """printers: [{"id", "per_copy" (s), "prep" (s), "room" (copies)}].
    Returns ({id: count}, left over that didn't fit anywhere)."""
    counts = {p["id"]: 0 for p in printers}
    for _ in range(total):
        best, best_end = None, math.inf
        for p in printers:
            if counts[p["id"]] >= p["room"]:
                continue
            end = p["prep"] + (counts[p["id"]] + 1) * p["per_copy"]
            if end < best_end:
                best, best_end = p, end
        if best is None:
            break
        counts[best["id"]] += 1
    return counts, total - sum(counts.values())


def family(material):
    u = (material or "").upper()
    return next((m for m in ("TPU", "PETG", "ABS", "ASA") if m in u), "PLA")


def _hex_dist(a, b):
    """How far apart two #rrggbb colours are (bigger = less alike)."""
    try:
        x = [int(a.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)]
        y = [int(b.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)]
        return sum((p - q) ** 2 for p, q in zip(x, y))
    except (AttributeError, ValueError):
        return 10 ** 6


def pick_slot(status, material, slot=None, color=None):
    """For a printer with a filament station (AD5X IFS): the slot you picked
    (1-based) when it's loaded; else the loaded slot whose material matches, nearest
    colour first; else the first loaded one. None if it has no station."""
    slots = [s for s in (status or {}).get("slots") or [] if s.get("loaded")]
    if not slots:
        return None
    picked = next((s for s in slots if slot is not None and s.get("slot") == slot), None)
    if picked:
        return {"tool": 0, "slot": picked["slot"], "material": picked.get("material") or material,
                "color": picked.get("color"), "matched": True, "picked": True}
    want = family(material)
    same = [s for s in slots if family(s.get("material")) == want]
    if color:
        same.sort(key=lambda s: _hex_dist(color, s.get("color")))
    match = same[0] if same else None
    s = match or slots[0]
    out = {"tool": 0, "slot": s["slot"], "material": s.get("material") or material,
           "color": s.get("color"), "matched": match is not None}
    if slot is not None:
        # They asked for a slot that's empty: say so instead of swapping quietly.
        out["note"] = f"Slot {slot} is empty, so it uses slot {s['slot']} ({out['material']})."
    return out

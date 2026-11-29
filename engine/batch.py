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

BUSY = {"printing", "paused", "pausing", "busy", "heating", "resuming", "starting"}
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


def pick_slot(status, material):
    """For a printer with a filament station (AD5X IFS): the loaded slot whose
    material matches, else the first loaded one. None if it has no station."""
    slots = [s for s in (status or {}).get("slots") or [] if s.get("loaded")]
    if not slots:
        return None
    want = family(material)
    match = next((s for s in slots if family(s.get("material")) == want), None)
    s = match or slots[0]
    return {"tool": 0, "slot": s["slot"], "material": s.get("material") or material,
            "color": s.get("color"), "matched": match is not None}

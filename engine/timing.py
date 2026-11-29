"""How long a print really takes, start to finish.

The slicer's estimate only covers the printing itself. Before that the printer
heats up, checks the bed, maybe soaks and runs flow calibration. Those times
start as guesses from printers.json ("prep_guess") and are replaced by what
this printer actually took, measured on real prints sent from the app.

history.json (next to server.py) keeps one line per tracked print.
"""
import json
import statistics
import threading
import time
import uuid
from pathlib import Path

from paths import DATA  # noqa: E402
HISTORY = DATA / "history.json"
_lock = threading.Lock()

DEFAULT_GUESS = {"base": 30, "bed_heat_per_c": 2.0, "nozzle_heat": 45,
                 "bed": {"quick": 75, "normal": 240, "off": 0}, "flow": 120}
IDLE = {"ready", "completed", "complete", "cancel", "cancelled", "standby"}


def _load():
    try:
        return json.loads(HISTORY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _save(items):
    with _lock:
        HISTORY.write_text(json.dumps(items[-200:], indent=1), encoding="utf-8")


def _upsert(rec):
    """Save now and again later, so a print still counts if the app is closed mid-print."""
    items = [h for h in _load() if h.get("id") != rec["id"]]
    items.append(dict(rec))
    _save(items)


def guess(printer):
    g = dict(DEFAULT_GUESS)
    g.update(printer.get("prep_guess") or {})
    return g


def heat_secs(g, bed_temp):
    return g["base"] + g["bed_heat_per_c"] * max(0, float(bed_temp or 60) - 25) + g["nozzle_heat"]


def model(printer_id, printer):
    """Numbers the app uses to show time. Learned values replace guesses."""
    g = guess(printer)
    runs = [h for h in _load() if h.get("printer") == printer_id]
    bed, learned = dict(g["bed"]), {}
    for mode in bed:
        # Time spent getting ready, minus the parts we know exactly or guess separately.
        extra = [h["prep_actual"] - h.get("soak", 0) - heat_secs(g, h.get("bed_temp"))
                 - (g["flow"] if h.get("flow") else 0)
                 for h in runs if h.get("bed") == mode and h.get("prep_actual") is not None]
        if extra:
            bed[mode] = max(0, round(statistics.median(extra)))
            learned[mode] = len(extra)
    ratios = [h["print_actual"] / h["est_print"] for h in runs
              if h.get("print_actual") and h.get("est_print") and h.get("status") == "completed"]
    factor = min(1.6, max(0.6, statistics.median(ratios))) if ratios else 1.0
    return {"base": g["base"], "bed_heat_per_c": g["bed_heat_per_c"], "nozzle_heat": g["nozzle_heat"],
            "bed": bed, "flow": g["flow"], "factor": round(factor, 3),
            "learned": learned, "prints": len(ratios)}


def track(printer_id, get_status, record, poll=10, max_hours=72):
    """Watch one print in the background and write down how long each part took.

    get_status(): returns the printer's status dict (connect.*.status()).
    record: what was sent (bed mode, soak, flow, bed temp, slicer estimate).
    """
    rec = dict(record, id=uuid.uuid4().hex[:12], printer=printer_id, sent_at=time.time(), status="sent")

    def run():
        started = printing_seen = None
        errors = 0
        end = time.time() + max_hours * 3600
        while time.time() < end:
            time.sleep(poll)
            try:
                st = get_status()
                errors = 0
            except Exception:
                errors += 1
                if errors > 180:  # 30 min without an answer
                    break
                continue
            state = (st.get("state") or "").lower()
            prog = st.get("progress") or 0
            prog = prog * 100 if prog <= 1 else prog
            if state not in IDLE:
                printing_seen = True
            if started is None and state == "printing" and prog > 0:
                started = time.time()
                rec["prep_actual"] = round(started - rec["sent_at"])
                rec["status"] = "printing"
                _upsert(rec)
            if printing_seen and state in IDLE:
                if state in ("completed", "complete") or (started and prog >= 99):
                    rec["status"] = "completed"
                    if started:
                        rec["print_actual"] = round(time.time() - started)
                else:
                    rec["status"] = "cancelled"
                break
        rec["finished_at"] = time.time()
        if rec.get("prep_actual") is not None or rec["status"] == "completed":
            _upsert(rec)

    threading.Thread(target=run, daemon=True).start()

"""Test hook for crash-safety checks: with PG_ABORT_AT=<point> the process dies at that point, once (hard exit, no cleanup, like a
power cut). Points: `model` (before uncached model call number PG_ABORT_MODEL_AFTER, default 1), `promote` (project file written, not yet
verified), `report` (report half written). The marker file in PG_ABORT_DIR (default: cwd) makes it one-shot, so the resumed run goes through.
Without PG_ABORT_AT this does nothing."""
import os


def hit(point, n=None):
    if os.environ.get("PG_ABORT_AT") != point:
        return
    if point == "model" and n != int(os.environ.get("PG_ABORT_MODEL_AFTER", "1")):
        return
    marker = os.path.join(os.environ.get("PG_ABORT_DIR", "."), ".pg_abort_" + point)
    if os.path.exists(marker):
        return
    open(marker, "w").close()
    os._exit(137)

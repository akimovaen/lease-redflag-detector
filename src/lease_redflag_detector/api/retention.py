"""The traces of the API are kept `TRACE_KEEP_DAYS` days, then deleted.

Every request and every try of a check writes its trace to `data/agent/traces/` (the
`agent-data` volume in compose); without this the folder only grows. The worker
deletes the traces older than that every hour and when it starts (`clean`, an arq
cron job: one worker runs it however many there are). Seven days by default, two at
least: an action waits for the lawyer 48 hours and a check's result is kept as long,
and both name their trace. Only `*.jsonl` files of that folder go: the traces of the
evals live in `results/`, in the repository. With no worker running (`make api`
alone) nothing is deleted; the API's `traces_bytes` (`size`, read when the metrics
are asked for) shows the folder growing all the same.
"""

import logging
import time
from pathlib import Path

from lease_redflag_detector.api import metrics

log = logging.getLogger("lease_redflag_detector.api.retention")

KEEP_DAYS = 7.0
MIN_KEEP_DAYS = 2.0  # an action waits 48 hours, a check's result is kept as long


def size(folder: Path) -> int:
    """The bytes of the traces in the folder now: a stat of each, milliseconds for a
    week of them, so the API reads it in its event loop when the metrics are asked
    for, not in the thread pool the tools share, which a hung tool may fill."""
    total = 0
    for path in folder.glob("*.jsonl") if folder.is_dir() else []:
        try:
            total += path.stat().st_size
        except FileNotFoundError:  # deleted meanwhile
            continue
    return total


def clean(folder: Path, keep_days: float, now: float | None = None) -> tuple[int, int]:
    """Delete the traces older than `keep_days`; how many went, and the bytes of
    those that stay."""
    cutoff = (now if now is not None else time.time()) - keep_days * 86400
    deleted, kept = 0, 0
    for path in folder.glob("*.jsonl") if folder.is_dir() else []:
        try:
            stat = path.stat()
            if stat.st_mtime < cutoff:
                path.unlink()
                deleted += 1
            else:
                kept += stat.st_size
        except FileNotFoundError:  # another process took it first
            continue
    metrics.TRACES_DELETED.inc(deleted)
    log.info("traces cleaned", extra={"deleted": deleted, "kept_bytes": kept})
    return deleted, kept

"""Keeps the sources up to date while the program is open (APScheduler, in-process).

Every few minutes one job looks at which sources are due and reads them in one go
(`runner.run_all`: news feeds side by side, then the source left alone for longest). A source is due

* when its own `schedule` came round after it was last read, also while the computer was off or asleep;
* when it was last read more than `recheck_after_hours` ago, whatever its schedule;
* an hour after it failed, once: many failures are over by then (a site busy or under maintenance);
* when it was never read (a new version of the program can bring a new source).

So nothing is missed for good: a collection cut short by closing the program goes on at the next
start from where it stopped, and without an internet connection (a computer just switched on or just
woken) the same sources are simply still due a few minutes later. Runs left 'running' by a previous
process are recorded as interrupted at start-up.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.base import BaseTrigger
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from .collectors import runner
from .collectors.base import Collector
from .collectors.registry import get_collector
from .config import get_settings
from .models import utcnow

log = logging.getLogger(__name__)
_scheduler: BackgroundScheduler | None = None
_offline_noted = False

TIMEZONE = "Europe/Rome"
LOOK_EVERY_MINUTES = 5
RETRY_FAILED_AFTER = timedelta(hours=1)
BRIEFING_GRACE_S = 6 * 3600       # a morning briefing missed by more than this is not wanted any more


@lru_cache(maxsize=None)
def _trigger(schedule: tuple[tuple[str, object], ...]) -> BaseTrigger:
    spec = dict(schedule)
    kinds = {"cron": CronTrigger, "interval": IntervalTrigger}
    return kinds[spec.pop("trigger", "interval")](**spec, timezone=TIMEZONE)


def is_due(collector: Collector, read: runner.LastRead, now: datetime) -> bool:
    if read.ended is None or now - read.ended > timedelta(hours=get_settings().recheck_after_hours):
        return True
    if read.failures == 1 and now - read.ended >= RETRY_FAILED_AFTER:
        return True
    since = read.ended.replace(tzinfo=timezone.utc)      # stored as naive UTC
    turn = _trigger(tuple(sorted(collector.schedule.items()))).get_next_fire_time(since, since)
    return turn is not None and turn <= now.replace(tzinfo=timezone.utc)


def sources_due(now: datetime | None = None) -> list[str]:
    """Enabled sources to read now, in the order they will be read."""
    now = now or utcnow()
    reads = runner.last_reads()
    return [k for k in runner.waiting_order(reads=reads) if is_due(get_collector(k), reads[k], now)]


def _look(trigger: str) -> None:
    """Start reading what is due (in the background; a collection already running goes on alone)."""
    global _offline_noted
    from .api import memo
    from .api.meta import start_collection

    if trigger == "startup":
        memo.wait_until_ready()
    due = sources_due()
    if not due:
        return
    if not runner.is_online():
        if not _offline_noted:
            log.info("no internet connection: %d sources wait", len(due))
            runner.record_offline(due, trigger)      # once, not at every look: the app shows "offline"
            _offline_noted = True
        return
    _offline_noted = False
    if start_collection(keys=due, trigger=trigger):
        log.info("reading %d sources (%s)", len(due), trigger)


def _daily_briefing() -> None:
    from .db import session_scope
    from .services.briefing import generate_daily

    with session_scope() as s:
        generate_daily(s)


def start() -> BackgroundScheduler | None:
    global _scheduler, _offline_noted
    if _scheduler is not None:
        return _scheduler
    try:
        runner.fail_interrupted_runs()   # left 'running' by a previous process
    except Exception:  # pragma: no cover - never block start-up
        log.exception("could not close interrupted collection runs")
    if not get_settings().scheduler_enabled:
        return None
    _offline_noted = False
    # A look missed while the computer slept happens once, on waking, however late.
    sched = BackgroundScheduler(job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": None},
                                timezone=TIMEZONE)
    sched.add_job(_look, args=["startup"], id="sources:start")          # now
    sched.add_job(_look, "interval", minutes=LOOK_EVERY_MINUTES, args=["schedule"], id="sources")
    sched.add_job(_daily_briefing, "cron", hour=7, minute=0, id="briefing", misfire_grace_time=BRIEFING_GRACE_S)
    try:
        # Corrections from the owner's other computers: pulled shortly after start-up (the starter data
        # is merged before the server starts), then every PALADEX_CORRECTIONS_SYNC_MINUTES.
        from .services import corrections_sync

        corrections_sync.schedule(sched)
    except Exception:  # pragma: no cover - never block start-up
        log.exception("corrections synchronisation not scheduled")
    sched.start()
    _scheduler = sched
    return sched


def shutdown() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None

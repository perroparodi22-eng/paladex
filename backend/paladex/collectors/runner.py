"""Run collectors, record CollectionRun rows, keep Source status up to date."""
from __future__ import annotations

import logging
import queue
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from datetime import datetime, timedelta
from typing import NamedTuple, TypeVar
from urllib.parse import urlsplit

import httpx
from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.exc import OperationalError

from ..config import get_settings
from ..db import session_scope
from ..enums import RunStatus
from ..models import CollectionRun, Source, utcnow
from .base import (
    CollectContext,
    Collector,
    CollectorError,
    MissingKey,
    Offline,
    RunCounters,
    new_client,
)
from .registry import all_collectors, get_collector

log = logging.getLogger(__name__)

# One collection at a time per source (scheduler + manual button can overlap).
_locks: dict[str, threading.Lock] = {}
_global_lock = threading.Lock()

# One SQLite writer at a time among collectors and the post-collection hooks. A collector keeps
# its write transaction open from the first archived download until its next checkpoint, across
# several (paced) HTTP calls; SQLite allows a single writer, so a second collector started
# meanwhile by the scheduler, the start-up catch-up or the "Aggiorna dati" button would otherwise
# fail with "database is locked" after the busy timeout and lose its run. Waiting is fine: every
# caller runs on a worker thread (scheduler pool, collect thread, CLI). Re-entrant so a caller may
# hold it across a collection and its hooks.
_write_lock = threading.RLock()

INTERRUPTED_ERROR = "interrupted (app stopped or database locked)"

# Conversions, checks, alerts and translations follow a collection every few minutes, not only at
# its end: the app may be closed first.
HOOKS_EVERY_S = 240

_T = TypeVar("_T")
Answers = dict[str, Callable[[], httpx.Response]]      # see `CollectContext.downloads`


def _retry_if_locked(fn: Callable[[], _T], what: str, attempts: int = 4, delay: float = 2.0) -> _T:
    """Run `fn` (one short transaction), retrying a few times when SQLite reports the database as
    locked by another writer (e.g. an API request), so run bookkeeping is not lost."""
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except OperationalError as exc:
            if "locked" not in str(exc).lower() or attempt == attempts:
                raise
            log.warning("database locked while %s (attempt %s/%s); retrying", what, attempt, attempts)
            time.sleep(delay * attempt)
    raise AssertionError("unreachable")  # pragma: no cover


def _lock_for(key: str) -> threading.Lock:
    with _global_lock:
        return _locks.setdefault(key, threading.Lock())


CONNECTIVITY_PROBES = ("https://www.ecb.europa.eu", "https://www.usda.gov", "https://www.google.com")


def is_online(timeout: float = 6.0) -> bool:
    for url in CONNECTIVITY_PROBES:
        try:
            httpx.head(url, timeout=timeout, follow_redirects=False)
            return True
        except httpx.HTTPError:
            continue
    return False


def run_collector(key: str, *, trigger: str = "manual", force: bool = False, client: httpx.Client | None = None,
                  downloads: Answers | None = None) -> dict:
    collector = get_collector(key)
    if collector is None:
        raise KeyError(key)
    lock = _lock_for(key)
    if not lock.acquire(blocking=False):
        return {"source": key, "status": "already_running"}
    try:
        with _write_lock:
            return _run(collector, trigger=trigger, force=force, client=client, downloads=downloads)
    finally:
        lock.release()


def _open_run(collector: Collector, trigger: str) -> tuple[int, int] | None:
    """Create the CollectionRun row. Returns (source_id, run_id), or None if the source is disabled."""
    with session_scope() as session:
        source = session.scalars(select(Source).where(Source.key == collector.key)).one()
        if not source.enabled:
            return None
        run = CollectionRun(source_id=source.id, status=RunStatus.RUNNING.value, trigger=trigger, started_at=utcnow())
        session.add(run)
        session.flush()
        return source.id, run.id


def _finish_run(run_id: int, status: RunStatus, error: str | None, counters: RunCounters) -> None:
    with session_scope() as session:
        run = session.get(CollectionRun, run_id)
        source = session.get(Source, run.source_id)
        now = utcnow()
        run.finished_at = now
        run.status = status.value
        run.items_seen = counters.seen
        run.items_new = counters.new
        run.items_revised = counters.revised
        run.warnings = counters.warnings or None
        run.error = error
        source.last_run_at = now
        source.last_run_status = status.value
        if status in (RunStatus.SUCCESS, RunStatus.PARTIAL, RunStatus.NO_CHANGE):
            source.last_success_at = now
        if counters.new or counters.revised:
            source.last_new_data_at = now
        if counters.newest_published and (source.latest_published_at is None or counters.newest_published > source.latest_published_at):
            source.latest_published_at = counters.newest_published
        # The "latest period" only moves forward: a run that touched older periods only (a
        # re-released year, one dataset of several) must not make the source look older.
        if counters.newest_period_start:
            if source.latest_period_start is None or counters.newest_period_start >= source.latest_period_start:
                source.latest_period_start = counters.newest_period_start
                source.latest_period_label = counters.newest_period_label
        elif counters.newest_period_label and source.latest_period_start is None:
            source.latest_period_label = counters.newest_period_label  # collectors that only set a label


def _run(collector: Collector, *, trigger: str, force: bool, client: httpx.Client | None, downloads: Answers | None) -> dict:
    settings = get_settings()
    opened = _retry_if_locked(lambda: _open_run(collector, trigger), f"starting {collector.key}")
    if opened is None:
        return {"source": collector.key, "status": RunStatus.SKIPPED.value, "error": "disabled"}
    source_id, run_id = opened

    status, error = RunStatus.SUCCESS, None
    ctx: CollectContext | None = None
    try:
        with session_scope() as session:
            source = session.get(Source, source_id)
            ctx = CollectContext(session, source, settings=settings, client=client, force=force, downloads=downloads)
            try:
                if collector.requires_key and not collector.key_optional and not collector.key_value(settings):
                    raise MissingKey(f"API key not configured ({collector.requires_key.upper()})")
                collector.collect(ctx)
                counters = ctx.counters
                if counters.warnings:
                    status = RunStatus.PARTIAL
                elif counters.new == 0 and counters.revised == 0:
                    status = RunStatus.NO_CHANGE
            except MissingKey as exc:
                session.rollback()
                status, error = RunStatus.SKIPPED, str(exc)
            except Offline as exc:
                session.rollback()
                if is_online():
                    # The PC is online, so this host specifically is unreachable (DNS name gone,
                    # TLS certificate rejected, connection refused): a failure of the source.
                    status, error = RunStatus.FAILED, f"Host unreachable while the internet connection works: {exc}"
                else:
                    status, error = RunStatus.OFFLINE, str(exc)
            except CollectorError as exc:
                session.rollback()
                status, error = RunStatus.FAILED, str(exc)
            except Exception as exc:  # noqa: BLE001 - a broken parser must not kill the app
                session.rollback()
                status, error = RunStatus.FAILED, f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=6)}"
                log.exception("Collector %s crashed", collector.key)
            finally:
                ctx.close()
    except Exception as exc:  # noqa: BLE001 - e.g. the final commit failed ("database is locked")
        log.exception("Collector %s: could not save the last batch", collector.key)
        status, error = RunStatus.FAILED, f"{type(exc).__name__} while saving the data: {exc}"
    counters = ctx.counters if ctx is not None else RunCounters()
    if status in (RunStatus.FAILED, RunStatus.OFFLINE, RunStatus.SKIPPED):
        # anything not checkpointed was rolled back: counts and freshness too
        counters.restore_committed()

    _retry_if_locked(lambda: _finish_run(run_id, status, error, counters), f"recording the {collector.key} run")

    result = {
        "source": collector.key, "status": status.value, "new": counters.new, "revised": counters.revised,
        "seen": counters.seen, "warnings": counters.warnings, "error": error,
    }
    log.info("collector %s -> %s (new=%s revised=%s)", collector.key, status.value, counters.new, counters.revised)
    return result


# --------------------------------------------------------------------------- which source comes next
class LastRead(NamedTuple):
    attempt: datetime | None      # when it was last asked, also if the app was closed half-way
    ended: datetime | None        # when it was last read to the end, whatever the result
    failures: int = 0             # how many times it failed in the last day, if the last time it did


def last_reads(days: int = 30) -> dict[str, LastRead]:
    """Every enabled source that is read automatically and when it last was (nothing in `days` = never).
    Runs that found no internet connection do not count: the source was not asked anything."""
    now = utcnow()
    automatic = {c.key for c in all_collectors()}         # not the offers typed by hand
    to_the_end = or_(CollectionRun.error.is_(None), CollectionRun.error != INTERRUPTED_ERROR)
    failed = and_(to_the_end, CollectionRun.status == RunStatus.FAILED.value)
    recent = and_(CollectionRun.source_id == Source.id, CollectionRun.status != RunStatus.OFFLINE.value,
                  CollectionRun.started_at >= now - timedelta(days=days))
    with session_scope() as session:
        rows = session.execute(
            select(Source.key, func.max(CollectionRun.started_at), func.max(case((to_the_end, CollectionRun.finished_at))),
                   func.max(case((failed, CollectionRun.finished_at))),
                   func.count(case((and_(failed, CollectionRun.started_at >= now - timedelta(days=1)), 1))))
            .outerjoin(CollectionRun, recent).where(Source.enabled.is_(True)).group_by(Source.id))
        return {key: LastRead(attempt, end, failures if end and end == failed_at else 0)
                for key, attempt, end, failed_at, failures in rows if key in automatic}


def coverage(hours: int = 24) -> dict:
    """How many of the enabled sources were read to the end in the last `hours`."""
    since = utcnow() - timedelta(hours=hours)
    ended = [r.ended for r in last_reads().values()]
    return {"read": sum(1 for e in ended if e and e >= since), "sources": len(ended), "hours": hours}


def waiting_order(keys: list[str] | None = None, reads: dict[str, LastRead] | None = None) -> list[str]:
    """The enabled sources (or those of `keys`) in the order a collection reads them: exchange rates
    first (prices are converted with them), then the source left alone for longest.

    An attempt cut short by closing the app counts: the next collection goes on from there, and a slow
    source interrupted every time cannot keep the others waiting. (With the fixed order used until
    December 2026, whoever opened the app for a few minutes a day read the same first fifty sources
    every time and never the news, at the end of the list.)"""
    reads = last_reads() if reads is None else reads
    batch = [c for c in all_collectors() if c.key in reads and (keys is None or c.key in keys)]
    batch.sort(key=lambda c: (c.category != "fx", reads[c.key].attempt or datetime.min))     # stable: ties as registered
    return [c.key for c in batch]


class _FeedDownloads:
    """The news feeds of a collection, downloaded side by side while the other sources are read.

    Reading a feed is mostly waiting for its site, and there are about a hundred sites. Each site is
    asked one thing at a time, with the usual pause (the Google News searches are all one site); up to
    `WORKERS` different sites at once. The threads never touch the database and do not keep the
    program alive when it is closed."""

    WORKERS = 8
    MAX_REFUSALS = 3              # refusals in a row (HTTP 429/503): the site is not asked again this time
    MAX_WAIT_S = 300              # a site that sends its answer drop by drop does not hold up the others
    QUIET_WAIT_S = 10             # ... nor does each of its other feeds, once nothing has arrived for that long

    def __init__(self, keys: list[str]):
        feeds = [c for k in keys if (c := get_collector(k)) is not None and c.download_url]
        self.urls = {c.key: c.download_url for c in feeds}
        self._arrived: queue.SimpleQueue[tuple[str, Future]] = queue.SimpleQueue()
        self._sites: queue.SimpleQueue[list[Collector]] = queue.SimpleQueue()
        sites: dict[str, list[Collector]] = {}
        for c in feeds:
            sites.setdefault(urlsplit(c.download_url).netloc, []).append(c)
        for site in sorted(sites.values(), key=len, reverse=True):      # the one with most feeds takes longest
            self._sites.put(site)
        for _ in range(min(self.WORKERS, len(sites))):
            threading.Thread(target=self._work, name="paladex-feeds", daemon=True).start()

    def _work(self) -> None:
        with new_client(get_settings()) as client:
            while True:
                try:
                    site = self._sites.get_nowait()
                except queue.Empty:
                    return
                last_hit: dict[str, float] = {}
                refusals = 0
                for feed in site:
                    answer: Future = Future()
                    try:
                        if refusals >= self.MAX_REFUSALS:
                            raise CollectorError(f"{urlsplit(feed.download_url).netloc} refuses more requests for now; "
                                                 "asked again at the next update")
                        resp = feed.download(client, last_hit)
                        refusals = refusals + 1 if resp.status_code in (429, 503) else 0
                        answer.set_result(resp)
                    except Exception as exc:  # noqa: BLE001 - raised again where the feed is read
                        answer.set_exception(exc)
                    self._arrived.put((feed.key, answer))

    def in_turn(self, keys: list[str]) -> Iterator[tuple[str, Answers | None]]:
        """Each source with its downloaded answer: feeds as they arrive, the others one by one meanwhile."""
        others = [k for k in keys if k not in self.urls]
        missing = [k for k in keys if k in self.urls]
        patience = self.MAX_WAIT_S
        while others or missing:
            try:
                key, answer = self._arrived.get(block=not others, timeout=patience)
                patience = self.MAX_WAIT_S
            except queue.Empty:
                if others:
                    yield others.pop(0), None
                    continue
                key, answer = missing[0], Future()
                answer.set_exception(CollectorError(f"No complete answer in {self.MAX_WAIT_S // 60} minutes"))
                patience = self.QUIET_WAIT_S
            if key in missing:
                missing.remove(key)
                yield key, {self.urls[key]: answer.result}


def record_offline(keys: list[str], trigger: str) -> list[dict]:
    """No internet connection: nothing was read, and the app says so. Disabled sources are left alone."""
    now = utcnow()
    with _write_lock, session_scope() as session:
        sources = {s.key: s for s in session.scalars(select(Source).where(Source.key.in_(keys), Source.enabled.is_(True)))}
        for src in sources.values():
            session.add(CollectionRun(source_id=src.id, status=RunStatus.OFFLINE.value, trigger=trigger,
                                      started_at=now, finished_at=now, error="No internet connection"))
            src.last_run_at = now
            src.last_run_status = RunStatus.OFFLINE.value
    return [{"source": k, "status": RunStatus.OFFLINE.value} for k in keys if k in sources]


def run_all(*, trigger: str = "manual", force: bool = False, keys: list[str] | None = None,
            on_progress: Callable[[int, int, str | None], None] | None = None,
            on_result: Callable[[dict], None] | None = None) -> list[dict]:
    """Read every enabled source, or those of `keys`, in `waiting_order`, the news feeds side by side
    (`_FeedDownloads`), and update what depends on them (`post_collection_hooks`).

    `on_progress(done, total, key)` is called before each source and once at the end (key None);
    `on_result` with each source's result."""
    batch = waiting_order(keys)
    if keys:
        # Asked for by name although switched off: `run_collector` answers "disabled".
        batch += [c.key for c in all_collectors() if c.key in keys and c.key not in batch]
    if not is_online():
        return record_offline(batch, trigger)
    results: list[dict] = []
    hooks_at = time.monotonic()
    for key, answers in _FeedDownloads(batch).in_turn(batch):
        if on_progress:
            on_progress(len(results), len(batch), key)
        try:
            res = run_collector(key, trigger=trigger, force=force, downloads=answers)
        except Exception as exc:  # noqa: BLE001 - one source never stops the others
            log.exception("Collector %s: not run", key)
            res = {"source": key, "status": RunStatus.FAILED.value, "error": repr(exc)}
        results.append(res)
        if on_result:
            on_result(res)
        if time.monotonic() - hooks_at >= HOOKS_EVERY_S:
            post_collection_hooks()
            hooks_at = time.monotonic()
    post_collection_hooks()
    if on_progress:
        on_progress(len(results), len(batch), None)
    return results


def post_collection_hooks() -> None:
    """Things to recompute after new data: FX backfill, data quality, alerts, AI enrichment.
    Each hook is independent: one failing (e.g. "database is locked") never skips the others."""
    from ..services import fx

    # The database-wide passes write many rows in one transaction: serialised with collectors.
    with _write_lock:
        try:
            with session_scope() as session:
                fx.backfill_normalised_prices(session)
        except Exception:
            log.exception("FX backfill failed")
        try:
            from ..services import quality

            with session_scope() as session:
                quality.run_checks(session)
        except ImportError:
            pass
        except Exception:  # pragma: no cover
            log.exception("quality checks failed")
        try:
            from ..services import alerts

            with session_scope() as session:
                alerts.evaluate_all(session)
        except ImportError:
            pass
        except Exception:  # pragma: no cover
            log.exception("alert evaluation failed")
        try:
            from ..db import refresh_planner_stats

            refresh_planner_stats()      # query-planner statistics follow the new data (speed only)
        except Exception:  # pragma: no cover
            log.exception("planner statistics failed")
    # AI enrichment waits on the LLM provider between short per-batch commits: it runs outside
    # the lock so it never holds collectors back for minutes (its commits wait busy_timeout).
    try:
        from ..services import ai_enrich

        with session_scope() as session:
            ai_enrich.enrich_news(session)  # no-op when no AI provider is configured
    except ImportError:
        pass
    except Exception:  # pragma: no cover
        log.exception("AI news enrichment failed")
    # Without an AI provider: Italian headlines by machine translation (labelled as such), within
    # the free service's daily allowance. Same place and reason as above: it waits on a web service.
    try:
        from ..services import title_translate

        with session_scope() as session:
            title_translate.translate_pending(session)
    except Exception:  # pragma: no cover
        log.exception("headline translation failed")
    from ..api import memo

    memo.warm_in_background()      # in the server: rebuild the shared aggregates for the new data


def fail_interrupted_runs() -> int:
    """At start-up: runs still marked 'running' were interrupted (app closed, crash, or the
    database stayed locked). Record them as failed so they do not stay 'running' forever."""
    with session_scope() as session:
        res = session.execute(
            update(CollectionRun)
            .where(CollectionRun.status == RunStatus.RUNNING.value)
            .values(status=RunStatus.FAILED.value, error=INTERRUPTED_ERROR, finished_at=utcnow())
        )
        n = res.rowcount or 0
    if n:
        log.info("marked %s interrupted collection run(s) as failed", n)
    return n

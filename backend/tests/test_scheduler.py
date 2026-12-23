"""Which sources are read, when and in which order: what is due, short sessions, no internet."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta

import httpx
import pytest
import respx
from sqlalchemy import select

from paladex import config, scheduler
from paladex.api import meta
from paladex.collectors import base, news_feeds, runner
from paladex.collectors.base import Collector
from paladex.enums import Reliability, SourceKind
from paladex.models import CollectionRun, NewsArticle, RawDocument, Source, utcnow

FEED = """<?xml version="1.0"?><rss version="2.0"><channel><title>{host}</title><link>https://{host}</link>
<item><title>Honey harvest report from {host}</title><link>https://{host}/a</link>
<description>Beekeepers and honey prices.</description><pubDate>{date}</pubDate></item></channel></rss>"""


def _collector(key: str, schedule: dict | None = None, category: str = "prices", log: list | None = None) -> Collector:
    def collect(self, ctx):
        if log is not None:
            log.append(self.key)
        ctx.counters.count("unchanged")

    attrs = {"key": key, "name": key, "publisher": "Test", "homepage": "https://example.org", "kind": SourceKind.API,
             "reliability": Reliability.OFFICIAL, "category": category, "collect": collect,
             "schedule": schedule or {"trigger": "cron", "year": 2099}}          # its own turn never comes in a test
    return type(f"T_{key}", (Collector,), attrs)()


def _feed(host: str, family: str = "rss", n: int = 1):
    spec = news_feeds.FeedSpec(key=f"t_{host}_{n}", name=host, publisher=host, url=f"https://{host}/feed/{n}", language="en",
                               reliability=Reliability.TRADE_PRESS, country=None, homepage=f"https://{host}", family=family)
    return news_feeds._make_collector(spec)()


@pytest.fixture()
def registry(db, monkeypatch):
    """Replace the registered sources by these; `off` = keys switched off by the owner."""
    def use(*collectors: Collector, off: tuple[str, ...] = ()) -> None:
        by_key = {c.key: c for c in collectors}
        for src in db.scalars(select(Source)):
            src.enabled = False
        for c in collectors:
            db.add(Source(key=c.key, name=c.key, kind="api", reliability="official", category=c.category,
                          enabled=c.key not in off))
        db.commit()
        monkeypatch.setattr(runner, "all_collectors", lambda: list(collectors))
        for module in (runner, scheduler):
            monkeypatch.setattr(module, "get_collector", by_key.get)
        monkeypatch.setattr(runner, "is_online", lambda *a, **k: True)
        monkeypatch.setattr(runner, "post_collection_hooks", lambda: None)
        monkeypatch.setattr(base.time, "sleep", lambda *_: None)
    return use


def _read(db, key: str, hours_ago: float, status: str = "success", error: str | None = None) -> None:
    at = utcnow() - timedelta(hours=hours_ago)
    src = db.scalars(select(Source).where(Source.key == key)).one()
    db.add(CollectionRun(source_id=src.id, status=status, error=error, trigger="test", started_at=at, finished_at=at))
    src.last_run_at = at
    db.commit()


# ------------------------------------------------------------------------------- what is due
@pytest.mark.parametrize("schedule, ended, now, due", [
    # every 3 hours at :07 (Europe/Rome = UTC+1 in December)
    ({"trigger": "cron", "hour": "*/3", "minute": 7}, datetime(2026, 12, 23, 8, 10), datetime(2026, 12, 23, 11, 0), False),
    ({"trigger": "cron", "hour": "*/3", "minute": 7}, datetime(2026, 12, 23, 8, 10), datetime(2026, 12, 23, 11, 8), True),
    # weekly, on Sunday morning: the computer was off that night, or asleep over the weekend
    ({"trigger": "cron", "day_of_week": "sun", "hour": 5, "minute": 40}, datetime(2026, 12, 20, 1, 0), datetime(2026, 12, 20, 9, 0), True),
    ({"trigger": "cron", "day_of_week": "sun", "hour": 5, "minute": 40}, datetime(2026, 12, 21, 1, 0), datetime(2026, 12, 21, 9, 0), False),
    # weekly, but not read since yesterday: read again whatever its schedule
    ({"trigger": "cron", "day_of_week": "sun", "hour": 5, "minute": 40}, datetime(2026, 12, 21, 9, 0), datetime(2026, 12, 22, 8, 0), True),
    ({"trigger": "interval", "hours": 2}, datetime(2026, 12, 23, 8, 0), datetime(2026, 12, 23, 9, 59), False),
    ({"trigger": "interval", "hours": 2}, datetime(2026, 12, 23, 8, 0), datetime(2026, 12, 23, 10, 0), True),
    ({"trigger": "cron", "hour": 3}, None, datetime(2026, 12, 23, 10, 0), True),       # never read
])
def test_is_due(schedule, ended, now, due):
    assert scheduler.is_due(_collector("t", schedule), runner.LastRead(ended, ended), now) is due


def test_a_source_that_failed_is_asked_again_an_hour_later_once(db, registry):
    registry(*(_collector(k) for k in ("t_just_failed", "t_failed", "t_twice", "t_recovered", "t_cut_short", "t_ok")))
    _read(db, "t_just_failed", 0.5, "failed", "HTTP 429")
    _read(db, "t_failed", 1.1, "failed", "HTTP 503")
    _read(db, "t_twice", 3, "failed", "HTTP 403")
    _read(db, "t_twice", 1.9, "failed", "HTTP 403")
    _read(db, "t_recovered", 3, "failed", "HTTP 503")
    _read(db, "t_recovered", 2, "no_change")
    _read(db, "t_cut_short", 30)
    _read(db, "t_cut_short", 2, "failed", runner.INTERRUPTED_ERROR)      # not the source's fault: still due
    _read(db, "t_ok", 2)
    _read(db, "t_failed", 0.2, "offline", "No internet connection")      # the source was not asked anything
    assert scheduler.sources_due() == ["t_cut_short", "t_failed"]
    assert {k: r.failures for k, r in runner.last_reads().items() if r.failures} == {"t_just_failed": 1, "t_failed": 1, "t_twice": 2}


def test_every_registered_schedule_is_valid():
    from paladex.collectors.registry import all_collectors

    now = datetime(2026, 12, 23, 13, 0)
    for c in all_collectors():
        old = now - timedelta(hours=13)
        assert scheduler.is_due(c, runner.LastRead(now, now), now) is False, c.key
        assert scheduler.is_due(c, runner.LastRead(old, old), now) is True, c.key


def test_sources_due_are_the_longest_waiting_first(db, registry):
    registry(_collector("t_a"), _collector("t_b"), _collector("t_c"), _collector("t_fx", category="fx"),
             _collector("t_new"), _collector("t_off"), off=("t_off",))
    _read(db, "t_a", 30)
    _read(db, "t_b", 200)
    _read(db, "t_c", 1)
    _read(db, "t_fx", 20)
    # exchange rates, then the one never read, then by waiting time; t_c was read an hour ago; t_off is off
    assert scheduler.sources_due() == ["t_fx", "t_new", "t_b", "t_a"]


def test_an_interrupted_collection_goes_on_from_where_it_stopped(db, registry):
    """The app is closed while `t_slow` is being read: at the next start the sources behind it come first,
    and `t_slow`, still due, last. No internet connection is not an attempt."""
    registry(*(_collector(k) for k in ("t_first", "t_slow", "t_x", "t_y")))
    for key, hours in (("t_first", 30), ("t_slow", 29), ("t_x", 28), ("t_y", 27)):
        _read(db, key, hours)
    _read(db, "t_first", 0.2)
    slow = db.scalars(select(Source).where(Source.key == "t_slow")).one()
    db.add(CollectionRun(source_id=slow.id, status="running", trigger="startup", started_at=utcnow() - timedelta(minutes=5)))
    _read(db, "t_x", 0.1, status="offline", error="No internet connection")
    assert runner.fail_interrupted_runs() == 1
    assert scheduler.sources_due() == ["t_x", "t_y", "t_slow"]


def test_short_sessions_reach_every_source(db, registry, monkeypatch):
    """December 2026: with a fixed order, whoever opened the app for a few minutes a day read the same
    first sources every time. Now four short sessions read all twelve."""
    log: list[str] = []
    keys = [f"t_{i:02d}" for i in range(12)]
    registry(*(_collector(k, log=log) for k in keys))
    day = [utcnow()]
    monkeypatch.setattr(runner, "utcnow", lambda: day[0])

    class Closed(BaseException):
        pass

    def close_after_three(done, total, key):
        day[0] += timedelta(minutes=1)
        if done == 3:
            raise Closed

    for _ in range(4):
        with pytest.raises(Closed):
            runner.run_all(keys=scheduler.sources_due(day[0]), on_progress=close_after_three)
        day[0] += timedelta(days=1)
    assert sorted(log) == keys


# ------------------------------------------------------------------------------- the background job
def test_start_reads_what_is_due_and_looks_again(db, registry, monkeypatch):
    registry(_collector("t_old"), _collector("t_recent"), _collector("t_new_source"))
    _read(db, "t_old", 30)
    _read(db, "t_recent", 1)
    monkeypatch.setenv("PALADEX_SCHEDULER_ENABLED", "true")
    config.get_settings.cache_clear()
    started: list = []
    asked = threading.Event()

    def start_collection(keys=None, force=False, trigger="manual"):
        started.append((keys, trigger))
        asked.set()
        return True

    monkeypatch.setattr(meta, "start_collection", start_collection)
    try:
        sched = scheduler.start()
        assert sched is not None and asked.wait(10)
        assert {j.id for j in sched.get_jobs()} >= {"sources", "briefing"}
        assert sched.get_job("sources").misfire_grace_time is None      # a look missed while asleep happens on waking
    finally:
        scheduler.shutdown()
        config.get_settings.cache_clear()
    assert started == [(["t_new_source", "t_old"], "startup")]


def test_without_internet_nothing_is_lost(db, registry, monkeypatch, session_factory):
    registry(_collector("t_a"), _collector("t_b"))
    _read(db, "t_a", 30)
    started: list = []
    monkeypatch.setattr(meta, "start_collection", lambda keys=None, trigger="", **k: started.append(keys) or True)
    monkeypatch.setattr(scheduler, "_offline_noted", False)
    monkeypatch.setattr(runner, "is_online", lambda *a, **k: False)
    for _ in range(3):
        scheduler._look("schedule")
    with session_factory() as s:       # said once, not at every look
        assert [r.status for r in s.scalars(select(CollectionRun).where(CollectionRun.status == "offline"))] == ["offline"] * 2
        assert {x.last_run_status for x in s.scalars(select(Source).where(Source.key.in_(["t_a", "t_b"])))} == {"offline"}
    assert not started
    monkeypatch.setattr(runner, "is_online", lambda *a, **k: True)      # the connection is back
    scheduler._look("schedule")
    assert started == [["t_b", "t_a"]]


# ------------------------------------------------------------------------------- a collection
def test_feeds_are_downloaded_side_by_side_and_stored(db, registry, session_factory):
    """Eight feeds that answer only when all eight have been asked: one after the other they would never end."""
    hosts = [f"bees{i}.example" for i in range(8)]
    together = threading.Barrier(8, timeout=20)
    registry(_collector("t_official"), *(_feed(h) for h in hosts))
    date = f"{utcnow() - timedelta(days=1):%a, %d %b %Y %H:%M:%S} GMT"

    def answer(request):
        together.wait()
        return httpx.Response(200, text=FEED.format(host=request.url.host, date=date), headers={"content-type": "text/xml"})

    seen: list = []
    with respx.mock:
        respx.route(path__startswith="/feed/").mock(side_effect=answer)
        results = runner.run_all(on_progress=lambda done, total, key: seen.append((done, total)))
    assert {r["source"]: r["status"] for r in results} == {"t_official": "no_change", **{f"t_{h}_1": "success" for h in hosts}}
    assert seen[0] == (0, 9) and seen[-1] == (9, 9)
    with session_factory() as s:
        assert len(s.scalars(select(NewsArticle)).all()) == 8
    assert runner.coverage() == {"read": 9, "sources": 9, "hours": 24}


def test_the_counter_leaves_out_what_is_not_downloaded(db):
    """The offers typed by hand and the demonstration data have a row among the sources too."""
    from paladex.collectors.registry import all_collectors

    assert runner.coverage() == {"read": 0, "sources": sum(c.default_enabled for c in all_collectors()), "hours": 24}


def test_a_site_that_refuses_is_not_asked_again_and_the_others_go_on(db, registry):
    registry(*(_feed("refuses.example", n=i) for i in range(6)), _feed("works.example"), _collector("t_official"))
    asked: list[str] = []

    def answer(request):
        asked.append(request.url.host)
        if request.url.host == "refuses.example":
            return httpx.Response(429)
        return httpx.Response(200, text=FEED.format(host=request.url.host, date="Tue, 22 Dec 2026 10:00:00 GMT"))

    with respx.mock:
        respx.route(path__startswith="/feed/").mock(side_effect=answer)
        results = {r["source"]: r for r in runner.run_all()}
    refused = [results[f"t_refuses.example_{i}"] for i in range(6)]
    assert [r["status"] for r in refused] == ["failed"] * 6
    assert "HTTP 429" in refused[0]["error"] and "asked again at the next update" in refused[5]["error"]
    assert asked.count("refuses.example") == 3 * 3                       # three feeds, each with its two retries
    assert results["t_works.example_1"]["status"] == "success" and results["t_official"]["status"] == "no_change"


def test_only_the_last_copy_of_a_feed_is_kept_and_every_official_document(db, registry, session_factory):
    class Official(Collector):
        key, name, publisher, homepage = "t_official", "Official", "Test", "https://official.example"
        kind, reliability, category, schedule = SourceKind.API, Reliability.OFFICIAL, "prices", {"trigger": "cron", "year": 2099}

        def collect(self, ctx):
            ctx.fetch("https://official.example/feed/list.xml")

    registry(_feed("news.example"), Official())
    raw = config.get_settings().raw_dir
    for day in range(20, 23):
        with respx.mock:
            respx.route(path__startswith="/feed/").mock(return_value=httpx.Response(
                200, text=FEED.format(host="news.example", date=f"Tue, {day} Dec 2026 10:00:00 GMT"),
                headers={"content-type": "text/xml"}))
            assert {r["status"] for r in runner.run_all()} <= {"success", "no_change"}
    with session_factory() as s:
        docs = s.execute(select(Source.key, RawDocument.path, RawDocument.content_hash).join(Source)).all()
    assert len([d for d in docs if d[0] == "t_official"]) == 3 == len(list((raw / "t_official").iterdir()))
    (feed,) = [d for d in docs if d[0] == "t_news.example_1"]
    (copy,) = (raw / "t_news.example_1").iterdir()
    assert raw / feed[1] == copy and "22 Dec 2026" in copy.read_text()


def test_a_feed_that_never_ends_does_not_block_the_collection(db, registry, monkeypatch):
    registry(*(_feed("endless.example", n=i) for i in range(1, 21)), _collector("t_official"))
    monkeypatch.setattr(runner._FeedDownloads, "MAX_WAIT_S", 0.5)
    monkeypatch.setattr(runner._FeedDownloads, "QUIET_WAIT_S", 0.01)     # its other feeds are not waited for one by one
    release = threading.Event()

    def answer(request):
        release.wait(20)
        return httpx.Response(200)

    with respx.mock(assert_all_called=False) as mock:
        mock.route(host="endless.example").mock(side_effect=answer)
        began = time.monotonic()
        results = {r["source"]: r for r in runner.run_all()}
        release.set()
    assert time.monotonic() - began < 5
    assert results.pop("t_official")["status"] == "no_change" and len(results) == 20
    assert all(r["status"] == "failed" and "No complete answer" in r["error"] for r in results.values())


def test_google_searches_keep_their_pause(monkeypatch):
    pauses: list[float] = []
    monkeypatch.setattr(news_feeds.time, "sleep", pauses.append)
    monkeypatch.setattr(news_feeds, "_google_last", None)
    feeds = [_feed("news.google.com", family="google_news", n=i) for i in range(3)]
    with respx.mock, httpx.Client() as client:
        respx.route(host="news.google.com").mock(return_value=httpx.Response(200))
        last_hit: dict = {}
        for f in feeds:
            f.download(client, last_hit)
    assert len([p for p in pauses if p > base.MIN_INTERVAL_PER_HOST]) == 2 and max(pauses) <= news_feeds.GOOGLE_MIN_GAP_S


def test_conversions_and_alerts_follow_during_a_long_collection(db, registry, monkeypatch):
    registry(*(_collector(f"t_{i}") for i in range(5)))
    hooks: list[int] = []
    monkeypatch.setattr(runner, "post_collection_hooks", lambda: hooks.append(1))
    runner.run_all()
    assert len(hooks) == 1                                               # a short one: once, at the end
    monkeypatch.setattr(runner, "HOOKS_EVERY_S", 0)
    runner.run_all()
    assert len(hooks) == 1 + 5 + 1


def test_progress_is_public_and_a_second_collection_is_refused(db, registry, api):
    going, go = threading.Event(), threading.Event()

    class Slow(Collector):
        key, name, publisher, homepage = "t_slow", "t_slow", "Test", "https://example.org"
        kind, reliability, category = SourceKind.API, Reliability.OFFICIAL, "prices"

        def collect(self, ctx):
            going.set()
            assert go.wait(20)

    registry(_collector("t_a"), Slow())
    assert api.post("/api/collect", json={}).json()["started"] is True
    assert going.wait(20)
    st = api.get("/api/collect/status").json()
    assert (st["running"], st["done"], st["total"], st["current"]) == (True, 1, 2, "t_slow")
    assert st["coverage"] == {"read": 1, "sources": 2, "hours": 24}
    assert api.post("/api/collect", json={}).json()["started"] is False
    go.set()
    for _ in range(200):
        st = api.get("/api/collect/status").json()
        if not st["running"]:
            break
        threading.Event().wait(0.02)            # time.sleep is switched off by `registry`
    assert (st["running"], st["done"], st["current"]) == (False, 2, None) and st["coverage"]["read"] == 2
    assert st["finished_at"] > st["started_at"]           # tells an open page that there is something new


def test_the_page_is_always_checked_with_the_server_so_an_update_shows_at_once(db, tmp_path, monkeypatch):
    """index.html names the script files of the current build: a browser must ask for it at every
    visit (no-cache), or it goes on showing the previous version after an update."""
    from fastapi.testclient import TestClient

    from paladex.main import create_app

    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>Paladex</title>", encoding="utf-8")
    (tmp_path / "assets" / "index-abc123.js").write_text("console.log(1)", encoding="utf-8")
    monkeypatch.setenv("PALADEX_FRONTEND_DIST", str(tmp_path))
    config.get_settings.cache_clear()
    try:
        client = TestClient(create_app(start_scheduler=False), base_url="http://127.0.0.1:8765")
        for path in ("/", "/prezzi", "/paesi/DEU"):
            r = client.get(path)
            assert r.status_code == 200 and "Paladex" in r.text and r.headers["cache-control"] == "no-cache", path
        assert client.get("/assets/index-abc123.js").status_code == 200
    finally:
        config.get_settings.cache_clear()

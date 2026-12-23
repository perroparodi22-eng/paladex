"""The pages come before the update (pages_first.py), and the totals they share while one is running (api/memo.py)."""
from __future__ import annotations

import sqlite3
import threading
import time

import pytest

from paladex import pages_first
from paladex.api import memo
from paladex.config import get_settings
from paladex.pages_first import make_way, page_request, step_by_step


def background(seen: list[int], n: int) -> threading.Thread:
    def work():
        for i in step_by_step(range(n)):
            seen.append(i)

    t = threading.Thread(target=work, daemon=True)
    t.start()
    return t


def test_background_work_waits_while_a_page_is_prepared_and_then_goes_on():
    seen: list[int] = []
    with page_request():
        with page_request():            # two requests of one page
            t = background(seen, 3)
            time.sleep(0.05)
        time.sleep(0.05)
        assert seen == [] and t.is_alive()          # the other one is still being answered
    t.join(2)
    assert seen == [0, 1, 2]


def test_a_request_that_takes_long_does_not_stop_the_update(monkeypatch):
    monkeypatch.setattr(pages_first, "LONGEST_WAIT_S", 0.1)
    seen: list[int] = []
    with page_request():
        started = time.monotonic()
        background(seen, 500).join(5)               # waits for the first step only
        assert len(seen) == 500 and 0.05 < time.monotonic() - started < 2


def test_a_page_that_runs_such_a_step_itself_does_not_wait_for_itself(api, db):
    started = time.monotonic()
    with page_request():
        assert list(step_by_step(range(3))) == [0, 1, 2]
    # The bell of the first page: on a new computer it creates the example alerts and evaluates them.
    assert api.get("/api/alerts/unread-count").status_code == 200
    assert api.get("/api/alerts/rules").json()["rules"]
    assert time.monotonic() - started < 5


def test_every_page_request_counts_and_an_error_does_not_leave_it_open(api, monkeypatch):
    begun: list[bool] = []
    monkeypatch.setattr(pages_first, "page_request", lambda real=page_request: (begun.append(True), real())[1])
    assert api.get("/api/health").status_code == 200
    assert api.get("/api/no-such-thing").status_code in (200, 404)
    assert len(begun) == 2
    api.post("/api/quotes/calculate", json={})      # a change is no page request: it may need the update's lock
    api.get("/")
    assert len(begun) == 2
    with pytest.raises(ValueError), page_request():
        raise ValueError
    started = time.monotonic()
    make_way()
    assert time.monotonic() - started < 0.05


@pytest.fixture()
def total(db):
    """How often a shared total is built, and a way to change the database as an update does (another connection)."""
    built: list[int] = []

    def ask() -> int:
        return memo.cached(db, "test.total", (), lambda: (built.append(1), len(built))[1])

    def commit() -> None:
        with sqlite3.connect(get_settings().db_path) as conn:
            conn.execute("UPDATE sources SET last_run_at = datetime('now', ?)", (f"-{len(built)} seconds",))

    memo.clear()
    db.commit()
    return ask, commit


def test_totals_are_built_once_a_minute_while_an_update_is_running(total, monkeypatch):
    ask, commit = total
    clock = [1000.0]
    monkeypatch.setattr(memo.time, "monotonic", lambda: clock[0])
    assert ask() == 1
    commit()
    assert ask() == 2                                # no update: every change counts at once
    with memo.update_running():
        commit()
        assert ask() == 2
        clock[0] += memo.LOOK_EVERY_S + 1
        assert ask() == 3
        commit()
        assert ask() == 3
        memo.warm_in_background()                    # the update itself says when a round of new data is in
        assert ask() == 4
        commit()
        assert ask() == 4
    assert ask() == 5                                # the update is over: the newest data
    assert ask() == 5


def test_what_a_person_changes_shows_at_once_during_an_update(total, api):
    ask, commit = total
    with memo.update_running():
        assert ask() == 1
        commit()
        assert ask() == 1
        source = api.get("/api/sources").json()["sources"][0]["key"]
        assert api.put(f"/api/sources/{source}", json={"enabled": False}).status_code == 200
        assert ask() == 2
        assert ask() == 2


def test_the_first_update_waits_for_the_first_warm_up(monkeypatch):
    monkeypatch.setitem(memo._warm, "enabled", False)
    memo.wait_until_ready(5)                         # the command line and the tests: nothing to wait for
    monkeypatch.setitem(memo._warm, "enabled", True)
    monkeypatch.setattr(memo, "_ready", threading.Event())
    order: list[str] = []
    monkeypatch.setattr("paladex.scheduler.sources_due", lambda: order.append("look") or [])
    from paladex import scheduler

    look = threading.Thread(target=scheduler._look, args=("startup",), daemon=True)
    look.start()
    time.sleep(0.05)
    order.append("pages ready")
    memo._ready.set()
    look.join(2)
    assert order == ["pages ready", "look"]

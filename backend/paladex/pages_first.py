"""The pages come before the update.

Pages and background work (collections, checks, warm-up) share one program, and Python lets only one
thread work at a time: a page that reads a hundred thousand rows had to win its turn back at nearly
every row, so while the update read a PDF the first page took ten seconds or more instead of one or
two, right when the owner opens the program. Now the background work calls `make_way()` between its
small steps and waits while a page is being prepared. A request older than `LONGEST_WAIT_S` no longer
holds it up, so the update always gets to its end; a page that runs such a step itself does not wait.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TypeVar

T = TypeVar("T")
LONGEST_WAIT_S = 10.0

_lock = threading.Lock()
_started: dict[int, float] = {}         # the page requests being answered: id -> when each began
_quiet = threading.Event()              # set: no page is being prepared
_quiet.set()
_is_page = ContextVar("is_page", default=False)     # whether this very thread is answering a page request


@contextmanager
def page_request() -> Iterator[None]:
    """Around the preparation of an answer the interface is waiting for."""
    token = object()
    with _lock:
        _started[id(token)] = time.monotonic()
        _quiet.clear()
    before = _is_page.set(True)
    try:
        yield
    finally:
        _is_page.reset(before)
        with _lock:
            del _started[id(token)]
            if not _started:
                _quiet.set()


def make_way() -> None:
    """Called by background work between its small steps: returns at once unless a page is being prepared."""
    while not _quiet.is_set() and not _is_page.get():
        with _lock:
            newest = max(_started.values(), default=0.0)
        if time.monotonic() - newest > LONGEST_WAIT_S:
            return
        _quiet.wait(0.05)


def step_by_step(items: Iterable[T]) -> Iterator[T]:
    """The items of a long loop (the pages of a PDF, thousands of rows), making way before each."""
    for item in items:
        make_way()
        yield item


class PagesFirst:
    """ASGI middleware: every GET to the API is a page request."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "GET" and scope["path"].startswith("/api"):
            with page_request():
                await self.app(scope, receive, send)
        else:
            await self.app(scope, receive, send)

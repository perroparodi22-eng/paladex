"""Collector framework.

A collector is a small class that knows ONE source. It declares metadata (shown on the
"Fonti" page and used for staleness checks) and implements `collect(ctx)`. All network
access goes through `ctx.fetch()` (polite, cached on disk, recorded as RawDocument) and all
writes go through the `ctx.add_*` helpers, which enforce provenance and the append-only
revision rules.

Writing a collector:

    class MyCollector(Collector):
        key = "my_source"
        name = "My source"
        ...
        def collect(self, ctx: CollectContext) -> None:
            doc = ctx.fetch("https://example.org/data.json")
            if doc.unchanged and not ctx.force:
                return                                  # same bytes as last time
            for row in doc.json():
                ctx.add_price(...)
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit, urlunsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings, get_settings
from ..enums import DataStatus, PriceType, Reliability, SourceKind
from ..models import (
    AppSetting,
    PriceObservation,
    ProductionStat,
    RawDocument,
    RegulationItem,
    Report,
    Source,
    TradeFlowObservation,
    WeatherObservation,
    utcnow,
)
from ..pages_first import make_way
from ..services import fx, ingest

log = logging.getLogger(__name__)


class CollectorError(Exception):
    """Raised for an unrecoverable problem with a source (bad format, HTTP 4xx...)."""


class MissingKey(CollectorError):
    """The collector needs an API key that is not configured."""


class Offline(CollectorError):
    """No internet connection (or the host is unreachable)."""


@dataclass
class FetchResult:
    url: str
    status_code: int
    content: bytes
    content_type: str | None
    raw_document_id: int
    unchanged: bool                 # identical bytes already stored for this source
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def text(self) -> str:
        for enc in ("utf-8", "cp1252", "latin-1"):
            try:
                return self.content.decode(enc)
            except UnicodeDecodeError:
                continue
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.text)


@dataclass
class RunCounters:
    seen: int = 0
    new: int = 0
    revised: int = 0
    warnings: list[str] = field(default_factory=list)
    newest_published: date | None = None
    newest_period_label: str | None = None
    newest_period_start: date | None = None
    committed_new: int = 0
    committed_revised: int = 0
    # Freshness of what the last checkpoint really committed: rows rolled back after it must
    # not make the source look newer than the database is.
    committed_newest_published: date | None = None
    committed_newest_period_label: str | None = None
    committed_newest_period_start: date | None = None

    def count(self, outcome: str) -> None:
        self.seen += 1
        if outcome == "new":
            self.new += 1
        elif outcome == "revised":
            self.revised += 1

    def mark_committed(self) -> None:
        """Called after a successful commit (`CollectContext.checkpoint`)."""
        self.committed_new = self.new
        self.committed_revised = self.revised
        self.committed_newest_published = self.newest_published
        self.committed_newest_period_label = self.newest_period_label
        self.committed_newest_period_start = self.newest_period_start

    def restore_committed(self) -> None:
        """After a rollback: forget the counts and freshness of everything not checkpointed."""
        self.new = self.committed_new
        self.revised = self.committed_revised
        self.newest_published = self.committed_newest_published
        self.newest_period_label = self.committed_newest_period_label
        self.newest_period_start = self.committed_newest_period_start


# A home router's name service can fail for a few seconds at a time, and the operating system then
# keeps answering "not found" from memory for about 5 seconds (seen on the owner's PC on 10 Nov
# 2026: ten sources failed in one round with "getaddrinfo failed" while the connection worked;
# each host answered again within 5-10 seconds). A failed look-up is therefore tried again after a
# pause longer than that memory, a few times, before the source is reported unreachable.
DNS_RETRIES = 4
DNS_RETRY_WAIT_S = 6.0
_DNS_ERROR_TEXT = ("getaddrinfo failed", "name or service not known", "temporary failure in name resolution",
                   "nodename nor servname provided", "no address associated with hostname")


def is_dns_failure(exc: BaseException) -> bool:
    """True when a connection error is a failed name look-up (nothing was sent to the host)."""
    import socket

    seen = 0
    cur: BaseException | None = exc
    while cur is not None and seen < 6:
        if isinstance(cur, socket.gaierror) or any(t in str(cur).lower() for t in _DNS_ERROR_TEXT):
            return True
        cur = cur.__cause__ or cur.__context__
        seen += 1
    return False


# Minimum seconds between two requests to the same host (politeness / rate limits).
MIN_INTERVAL_PER_HOST = 1.5


def new_client(settings: Settings) -> httpx.Client:
    return httpx.Client(timeout=settings.http_timeout_seconds, follow_redirects=True,
                        headers={"User-Agent": settings.user_agent, "Accept-Language": "en,it;q=0.8"})


def _wait_for_host(last_hit: dict[str, float], host: str, min_interval: float) -> None:
    last = last_hit.get(host)
    if last is not None:
        wait = min_interval - (time.monotonic() - last)
        if wait > 0:
            time.sleep(wait)


def polite_request(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    last_hit: dict[str, float],
    min_interval: float = MIN_INTERVAL_PER_HOST,
    params: dict | None = None,
    headers: dict | None = None,
    json_body: Any = None,
    retries: int = 2,
    timeout: float | None = None,
) -> httpx.Response:
    """One HTTP request as every source makes it: a pause between two requests to the same host
    (`last_hit`: when each host was asked last), a few retries, and `Offline` / `CollectorError` when
    the host does not answer. The caller checks the status code. No database access."""
    host = urlparse(url).netloc
    _wait_for_host(last_hit, host, min_interval)
    limit = {} if timeout is None else {"timeout": timeout}
    attempt = 0
    dns_failures = 0
    while True:
        attempt += 1
        try:
            resp = client.request(method, url, params=params, headers=headers, json=json_body, **limit)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            if is_dns_failure(exc) and dns_failures < DNS_RETRIES:
                # The host's address could not be looked up: no request was sent, so this does
                # not count against `retries` (also for callers that pass retries=0 to protect
                # a rate limit). See DNS_RETRIES.
                dns_failures += 1
                attempt -= 1
                time.sleep(DNS_RETRY_WAIT_S)
                continue
            if attempt > retries:
                raise Offline(f"Cannot reach {host}: {exc}") from exc
            time.sleep(2 * attempt)
            continue
        except httpx.TimeoutException as exc:
            if attempt > retries:
                raise CollectorError(f"Timeout fetching {url}") from exc
            time.sleep(2 * attempt)
            continue
        finally:
            last_hit[host] = time.monotonic()
        if resp.status_code in (429, 502, 503, 504) and attempt <= retries:
            retry_after = resp.headers.get("Retry-After")
            delay = float(retry_after) if retry_after and retry_after.isdigit() else 5 * attempt
            time.sleep(min(delay, 60))
            continue
        return resp


class CollectContext:
    """Everything a collector needs: db session, polite HTTP, provenance-aware writers."""

    MIN_INTERVAL_PER_HOST = MIN_INTERVAL_PER_HOST      # a collector may raise it for its own run

    def __init__(
        self,
        session: Session,
        source: Source,
        settings: Settings | None = None,
        client: httpx.Client | None = None,
        force: bool = False,
        downloads: dict[str, Callable[[], httpx.Response]] | None = None,
    ):
        """`downloads`: answers already asked for (URL -> a function that returns the answer or raises
        what went wrong), used by `fetch` in place of a new request. See `runner.run_all`."""
        self.session = session
        self.source = source
        self.settings = settings or get_settings()
        self.force = force
        self.counters = RunCounters()
        self.downloads = dict(downloads or {})
        self._own_client = client is None
        self.client = client or new_client(self.settings)
        self._last_hit: dict[str, float] = {}

    # ------------------------------------------------------------------ http
    def fetch(
        self,
        url: str,
        *,
        params: dict | None = None,
        headers: dict | None = None,
        title: str | None = None,
        published_at: date | None = None,
        retries: int = 2,
        accept_status: tuple[int, ...] = (200,),
        store: bool = True,
        method: str = "GET",
        json_body: Any = None,
        timeout: float | None = None,
    ) -> FetchResult:
        """Polite HTTP request (GET by default). `method="POST"` with `json_body` is for
        search APIs that only accept a JSON body (e.g. RASFF Window). `timeout`: seconds to wait
        for a slow service (default: the `http_timeout_seconds` setting)."""
        ready = self.downloads.pop(url, None) if method == "GET" and params is None else None
        resp = ready() if ready is not None else polite_request(
            self.client, method, url, last_hit=self._last_hit, min_interval=self.MIN_INTERVAL_PER_HOST,
            params=params, headers=headers, json_body=json_body, retries=retries, timeout=timeout)
        # API keys passed as query parameters (e.g. NASS `key=`) never reach the database or
        # error messages shown in the UI.
        safe_url = redact_url(str(resp.request.url))
        if resp.status_code not in accept_status:
            raise CollectorError(f"HTTP {resp.status_code} for {safe_url}")
        content = resp.content
        ctype = resp.headers.get("content-type")
        raw_id, unchanged = (0, False)
        if store:
            raw_id, unchanged = self._store_raw(safe_url, content, ctype, title, published_at)
        return FetchResult(
            url=safe_url,
            status_code=resp.status_code,
            content=content,
            content_type=ctype,
            raw_document_id=raw_id,
            unchanged=unchanged,
            headers=dict(resp.headers),
        )

    # -------------------------------------------------- public low-level helpers
    def store_raw(self, url: str, content: bytes, content_type: str | None = None, title: str | None = None,
                  published_at: date | None = None) -> tuple[int, bool]:
        """Archive bytes obtained without `fetch` (streamed downloads, POST answers, extracts).
        Returns (raw_document_id, unchanged)."""
        return self._store_raw(redact_url(url), content, content_type, title, published_at)

    def wait_for_host(self, host: str) -> None:
        """Respect MIN_INTERVAL_PER_HOST for requests made outside `fetch`."""
        _wait_for_host(self._last_hit, host, self.MIN_INTERVAL_PER_HOST)

    def mark_host(self, host: str) -> None:
        self._last_hit[host] = time.monotonic()

    def _store_raw(self, url, content, ctype, title, published_at) -> tuple[int, bool]:
        h = hashlib.sha256(content).hexdigest()
        existing = self.session.scalars(
            select(RawDocument).where(RawDocument.source_id == self.source.id, RawDocument.content_hash == h)
        ).first()
        if existing:
            return existing.id, True
        ext = _guess_ext(url, ctype)
        # A news feed differs at every reading and its articles are in the database: only its last copy
        # is kept (a hundred feeds twice a day would fill gigabytes a year). All the rest is an archive.
        news = self.source.category == "news"
        rel = Path(self.source.key) / (f"latest{ext}" if news else f"{utcnow():%Y%m%d-%H%M%S}-{h[:12]}{ext}")
        dest = self.settings.raw_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            dest.write_bytes(content)
        except OSError as exc:              # the old copy may be open in another program
            if not news:
                raise
            log.warning("[%s] the copy of the feed was not saved: %s", self.source.key, exc)
        doc = self.session.scalars(
            select(RawDocument).where(RawDocument.source_id == self.source.id, RawDocument.path == str(rel))).first()
        if doc is None:
            doc = RawDocument(source_id=self.source.id, path=str(rel))
            self.session.add(doc)
        doc.url, doc.content_hash, doc.content_type = url[:1000], h, (ctype or "")[:100]
        doc.size_bytes, doc.fetched_at = len(content), utcnow()
        doc.title, doc.published_at = (title or "")[:500] or None, published_at
        self.session.flush()
        return doc.id, False

    # -------------------------------------------------------------- helpers
    def checkpoint(self) -> None:
        """Commit what has been collected so far (use between independent batches so a
        late failure does not discard earlier, valid data)."""
        self.session.commit()
        self.counters.mark_committed()

    def note(self, msg: str) -> None:
        """Worth finding in the log, but nothing is missing: the run stays complete (unlike `warn`)."""
        log.info("[%s] %s", self.source.key, msg)

    def warn(self, msg: str) -> None:
        """Something that should have been read was not: the run ends as "partial" and shows `msg`."""
        log.warning("[%s] %s", self.source.key, msg)
        if len(self.counters.warnings) < 50:
            self.counters.warnings.append(msg[:500])

    # What a source remembers between two runs (not observations): the last file version read, the
    # quirks already reported... Stored next to the data, so it commits and rolls back with it.
    def _state_row(self) -> tuple[str, AppSetting | None]:
        key = f"collector_state:{self.source.key}"
        return key, self.session.get(AppSetting, key)

    def load_state(self) -> dict:
        _, row = self._state_row()
        return copy.deepcopy(row.value) if row is not None and isinstance(row.value, dict) else {}

    def save_state(self, state: dict) -> None:
        key, row = self._state_row()
        value = copy.deepcopy(state)                # a new object, so SQLAlchemy sees the JSON change
        if row is None:
            self.session.add(AppSetting(key=key, value=value))
        else:
            row.value = value
        self.session.flush()

    def warn_once(self, state: dict, token: str, message: str) -> None:
        """`warn` the first time `token` is met (remembered in `state`), then only log: something that
        does not change by itself (a sum that does not add up in the publisher's own file, a partner
        without a country code) must not mark every run as incomplete."""
        warned = state.setdefault("warned", [])
        if token in warned:
            self.note(message)
            return
        warned.append(token)
        self.warn(message)

    def has_rows(self, model: type) -> bool:
        """Whether this source already has observations of `model` (current or superseded)."""
        return self.session.scalar(select(model.id).where(model.source_id == self.source.id).limit(1)) is not None

    def _track_period(self, published_at: date | None, period_label: str | None, period_start: date | None) -> None:
        c = self.counters
        if published_at and (c.newest_published is None or published_at > c.newest_published):
            c.newest_published = published_at
        if period_start and (c.newest_period_start is None or period_start > c.newest_period_start):
            c.newest_period_start = period_start
            c.newest_period_label = period_label

    def _common(self, kw: dict) -> dict:
        make_way()          # every row stored passes here: a page being opened comes first
        kw.setdefault("reliability", self.source.reliability)
        kw.setdefault("data_status", DataStatus.PUBLISHED.value)
        for k in ("reliability", "data_status"):
            if hasattr(kw[k], "value"):
                kw[k] = kw[k].value
        return kw

    # -------------------------------------------------------------- writers
    def add_price(
        self,
        *,
        series_key: str,
        price_type: PriceType | str,
        variety: str,
        price_value: float,
        currency: str,
        unit: str,
        period_start: date,
        period_end: date,
        period_label: str,
        frequency: str,
        price_low: float | None = None,
        price_high: float | None = None,
        **kw,
    ) -> PriceObservation:
        """Record a price. `price_value` is in `currency` per `unit` (kg, lb, t, 100kg...)."""
        kw = self._common(kw)
        pt = price_type.value if hasattr(price_type, "value") else price_type
        outcome, row = ingest.record(
            self.session, PriceObservation, source_id=self.source.id, series_key=f"{pt}|{series_key}",
            price_type=pt, variety=variety, price_value=price_value, price_low=price_low, price_high=price_high,
            currency=currency.upper(), unit=unit, price_per_kg=round(ingest.per_kg(price_value, unit), 6),
            period_start=period_start, period_end=period_end, period_label=period_label, frequency=frequency, **kw,
        )
        if outcome != "unchanged" or row.usd_per_kg is None:
            fx.normalise_price(self.session, row)
        self.counters.count(outcome)
        self._track_period(kw.get("published_at"), period_label, period_start)
        return row

    def add_trade(
        self,
        *,
        series_key: str,
        reporter_iso3: str,
        partner_iso3: str,
        flow: str,
        currency: str,
        period_start: date,
        period_end: date,
        period_label: str,
        frequency: str,
        net_weight_kg: float | None = None,
        value: float | None = None,
        **kw,
    ) -> TradeFlowObservation:
        kw = self._common(kw)
        uv = round(value / net_weight_kg, 4) if value and net_weight_kg else None
        outcome, row = ingest.record(
            self.session, TradeFlowObservation, source_id=self.source.id, series_key=series_key,
            reporter_iso3=reporter_iso3, partner_iso3=partner_iso3, flow=flow, currency=currency.upper(),
            net_weight_kg=net_weight_kg, value=value, unit_value_per_kg=uv,
            period_start=period_start, period_end=period_end, period_label=period_label, frequency=frequency, **kw,
        )
        if outcome != "unchanged" or (row.value is not None and row.usd_value is None):
            fx.normalise_trade(self.session, row)
        self.counters.count(outcome)
        self._track_period(kw.get("published_at"), period_label, period_start)
        return row

    def add_production(
        self, *, series_key: str, country_iso3: str, metric: str, value: float, unit: str,
        period_start: date, period_end: date, period_label: str, frequency: str = "A", **kw,
    ) -> ProductionStat:
        kw = self._common(kw)
        outcome, row = ingest.record(
            self.session, ProductionStat, source_id=self.source.id, series_key=series_key,
            country_iso3=country_iso3, metric=metric, value=value, unit=unit,
            period_start=period_start, period_end=period_end, period_label=period_label, frequency=frequency, **kw,
        )
        self.counters.count(outcome)
        self._track_period(kw.get("published_at"), period_label, period_start)
        return row

    def retire(self, model: type, series_key: str) -> bool:
        """Withdraw the current observation of `series_key` (the key exactly as stored, e.g. with the
        price-type prefix `add_price` adds) when the source no longer publishes it. Values are never
        changed (see `ingest.retire`); the change counts as a revision. The caller says why (warn)."""
        if not ingest.retire(self.session, model, source_id=self.source.id, series_key=series_key):
            return False
        self.counters.revised += 1
        return True

    def add_weather(self, *, series_key: str, region_key: str, country_iso3: str, period_start: date,
                    period_end: date, period_label: str, frequency: str = "M", **kw) -> WeatherObservation:
        kw = self._common(kw)
        outcome, row = ingest.record(
            self.session, WeatherObservation, source_id=self.source.id, series_key=series_key,
            region_key=region_key, country_iso3=country_iso3, period_start=period_start, period_end=period_end,
            period_label=period_label, frequency=frequency, **kw,
        )
        self.counters.count(outcome)
        return row

    def add_report(self, *, report_key: str, title: str, url: str, published_at: date | None = None,
                   period_label: str | None = None, raw_document_id: int | None = None,
                   narrative: str | None = None) -> tuple[Report, bool]:
        """Register an official report release. Returns (report, is_new)."""
        existing = self.session.scalars(
            select(Report).where(Report.source_id == self.source.id, Report.report_key == report_key)
        ).first()
        if existing:
            if narrative and not existing.narrative:
                existing.narrative = narrative
            if raw_document_id and not existing.raw_document_id:
                existing.raw_document_id = raw_document_id
            return existing, False
        r = Report(
            source_id=self.source.id, report_key=report_key, title=title[:500], url=url, published_at=published_at,
            period_label=period_label, raw_document_id=raw_document_id or None, narrative=narrative,
        )
        self.session.add(r)
        self.session.flush()
        self.counters.count("new")
        self._track_period(published_at, None, None)
        return r, True

    def add_regulation(self, *, reference: str, jurisdiction: str, doc_type: str, title: str, url: str,
                       published_at: date | None = None, **kw) -> tuple[RegulationItem, bool]:
        existing = self.session.scalars(
            select(RegulationItem).where(RegulationItem.source_id == self.source.id, RegulationItem.reference == reference)
        ).first()
        if existing:
            self.counters.count("unchanged")
            return existing, False
        r = RegulationItem(source_id=self.source.id, reference=reference, jurisdiction=jurisdiction,
                           doc_type=doc_type, title=title[:1000], url=url, published_at=published_at, **kw)
        self.session.add(r)
        self.session.flush()
        self.counters.count("new")
        self._track_period(published_at, None, None)
        return r, True

    def add_news(self, **kw):
        """Store a news item (dedup, tagging and relevance handled by services.news)."""
        from ..services import news as news_service

        make_way()
        article, outcome = news_service.ingest_article(self.session, self.source, **kw)
        self.counters.count(outcome)
        if article is not None and article.published_at:
            self._track_period(article.published_at.date(), None, None)
        return article

    def close(self) -> None:
        if self._own_client:
            self.client.close()


class Collector(ABC):
    """Base class. Subclasses set the metadata attributes and implement `collect`."""

    key: str
    name: str                           # Italian (the default interface language)
    name_en: str = ""                   # official English name, shown in English ("" = `name`)
    publisher: str
    homepage: str
    kind: SourceKind
    reliability: Reliability
    category: str                       # prices | trade | production | news | regulation | weather | fx | reports
    country_iso3: str | None = None
    language: str | None = None
    # Publication rhythm shown on the Sources page: Italian (the default UI language) and English.
    expected_update: str = ""
    expected_update_en: str = ""
    expected_max_age_days: int | None = None
    terms_note: str = ""
    requires_key: str | None = None     # name of the Settings attribute holding the key
    key_optional: bool = False          # True if the collector works (reduced) without the key
    # False for sources whose terms make them opt-in (e.g. personal-use-only feeds): the user
    # can switch them on from the Sources page after reading the terms note.
    default_enabled: bool = True
    # APScheduler trigger: {"trigger": "cron", "hour": 6, "minute": 30} or {"trigger": "interval", "hours": 3}
    schedule: dict = {"trigger": "interval", "hours": 12}
    # Lower runs first in "collect all" (FX must precede prices so conversions work).
    order: int = 50

    @classmethod
    def source_spec(cls) -> dict:
        return {
            "key": cls.key, "name": cls.name, "name_en": cls.name_en or None, "publisher": cls.publisher,
            "homepage": cls.homepage,
            "kind": cls.kind, "reliability": cls.reliability, "category": cls.category,
            "country_iso3": cls.country_iso3, "language": cls.language, "expected_update": cls.expected_update,
            "expected_update_en": cls.expected_update_en,
            "expected_max_age_days": cls.expected_max_age_days, "terms_note": cls.terms_note,
            "requires_key": cls.requires_key, "enabled": cls.default_enabled,
        }

    def key_value(self, settings: Settings) -> str | None:
        return getattr(settings, self.requires_key) if self.requires_key else None

    @abstractmethod
    def collect(self, ctx: CollectContext) -> None:
        ...

    # The address, for a source that is a single file (a news feed): a collection downloads such
    # sources side by side with `download`, and `collect` finds the answer ready (`runner.run_all`).
    download_url: str | None = None

    def download(self, client: httpx.Client, last_hit: dict[str, float]) -> httpx.Response:
        """The file at `download_url`. Runs beside other sources: no database access."""
        return polite_request(client, "GET", self.download_url, last_hit=last_hit)


# Query parameters whose values are secrets (API keys / tokens).
_SECRET_QUERY_PARAMS = {"key", "api_key", "apikey", "api-key", "subscription-key", "token", "access_token"}


def redact_url(url: str) -> str:
    """Return `url` with secret query-parameter values replaced by "REDACTED".

    URLs without such parameters are returned unchanged (byte for byte)."""
    parts = urlsplit(url)
    if not parts.query:
        return url
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    if not any(k.lower() in _SECRET_QUERY_PARAMS for k, _ in pairs):
        return url
    pairs = [(k, "REDACTED" if k.lower() in _SECRET_QUERY_PARAMS else v) for k, v in pairs]
    return urlunsplit(parts._replace(query=urlencode(pairs)))


class _RedactSecretsFilter(logging.Filter):
    """httpx logs every request URL, query string included, at INFO ('HTTP Request: GET ...').
    Keys sent as query parameters (e.g. NASS `key=`) are redacted before any handler sees them."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and record.args:
            record.args = tuple(redact_url(str(a)) if isinstance(a, httpx.URL) else a for a in record.args)
        return True


logging.getLogger("httpx").addFilter(_RedactSecretsFilter())


def _guess_ext(url: str, ctype: str | None) -> str:
    ctype = (ctype or "").lower()
    path = urlparse(url).path.lower()
    for ext in (".pdf", ".xlsx", ".xls", ".csv", ".json", ".xml", ".zip", ".html", ".txt"):
        if path.endswith(ext):
            return ext
    if "pdf" in ctype:
        return ".pdf"
    if "json" in ctype:
        return ".json"
    if "xml" in ctype or "rss" in ctype or "atom" in ctype:
        return ".xml"
    if "csv" in ctype:
        return ".csv"
    if "spreadsheet" in ctype or "excel" in ctype:
        return ".xlsx"
    if "zip" in ctype:
        return ".zip"
    if "html" in ctype:
        return ".html"
    return ".bin"


def month_bounds(year: int, month: int) -> tuple[date, date]:
    import calendar

    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def year_bounds(year: int) -> tuple[date, date]:
    return date(year, 1, 1), date(year, 12, 31)


def parse_date(value: str | None) -> date | None:
    if not value:
        return None
    from dateutil import parser as dparser

    try:
        return dparser.parse(value, dayfirst=False).date()
    except (ValueError, OverflowError):
        return None

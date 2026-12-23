"""Price intelligence API: grouping, conversion, aggregation, demo filtering, discrepancies,
period-on-period changes with gaps, comparison window and CSV export."""
from __future__ import annotations

import csv
import io
from datetime import date, timedelta

import pytest
from sqlalchemy import select

from paladex.api import prices as prices_api
from paladex.api.common import set_setting
from paladex.collectors.base import month_bounds, year_bounds
from paladex.models import PriceObservation, Source
from paladex.services import ingest

TODAY = date.today()


def _ym(months_back: int) -> str:
    """Label of the month `months_back` months before the current one."""
    idx = TODAY.year * 12 + TODAY.month - 1 - months_back
    return f"{idx // 12}-{idx % 12 + 1:02d}"


@pytest.fixture()
def sources(db):
    a = Source(key="t_usda", name="Test USDA honey report", publisher="USDA AMS (test)", kind="pdf",
               reliability="official", category="prices", expected_max_age_days=40)
    b = Source(key="t_onm", name="Test Osservatorio", publisher="Osservatorio (test)", kind="pdf",
               reliability="industry", category="prices")
    db.add_all([a, b])
    db.flush()
    return a, b


def add_price(db, src, *, period: str, value: float, origin="ARG", variety="polyflora", price_type="wholesale_bulk",
              market="USA", currency="USD", unit="kg", low=None, high=None, color=None, per_kg=None, usd="auto",
              eur="auto", published="auto", demo=False, terms=None, freq="M", source_url=None, variety_raw=None,
              volume=None, organic=False):
    """`period`: 'YYYY-MM' (month), 'YYYY' (year, use freq='A') or 'YYYY-Www' (ISO week, use freq='W')."""
    if len(period) == 4:
        start, end = year_bounds(int(period))
    elif "-W" in period:
        start = date.fromisocalendar(int(period[:4]), int(period[6:]), 1)
        end = start + timedelta(days=6)
    else:
        start, end = month_bounds(int(period[:4]), int(period[5:7]))
    per_kg = per_kg if per_kg is not None else ingest.per_kg(value, unit)
    if usd == "auto":
        usd = per_kg if currency == "USD" else per_kg * 1.1
    if eur == "auto":
        eur = per_kg if currency == "EUR" else per_kg / 1.1
    _, row = ingest.record(
        db, PriceObservation, source_id=src.id, is_demo=demo,
        series_key=f"{price_type}|{origin}|{variety}|{color}|{organic}|{market}|{terms}|{freq}|{period}",
        price_type=price_type, origin_iso3=origin, origin_label=origin, market_iso3=market, variety=variety,
        variety_raw=variety_raw or variety, color_grade=color, organic=organic, terms=terms, price_value=value,
        price_low=low, volume_kg=volume,
        price_high=high, currency=currency, unit=unit, price_per_kg=per_kg, usd_per_kg=usd, eur_per_kg=eur,
        period_start=start, period_end=end, period_label=period, frequency=freq,
        published_at=end if published == "auto" else published, source_url=source_url,
        data_status="demo" if demo else "published", reliability="demo" if demo else src.reliability,
    )
    return row


# ---------------------------------------------------------------------------


def test_series_requires_single_price_type_and_groups_lines(api, db, sources):
    usda, onm = sources
    for p, v in (("2026-07", 3.0), ("2026-08", 3.1)):
        add_price(db, usda, period=p, value=v, color="white")
        add_price(db, usda, period=p, value=v - 0.4, color="light amber")
        add_price(db, usda, period=p, value=2.4, origin="UKR", variety="sunflower")
        add_price(db, onm, period=p, value=v + 0.1, market="ITA", currency="EUR")
        add_price(db, usda, period=p, value=1.9, price_type="producer", origin="USA")
    db.commit()

    assert api.get("/api/prices/series").status_code == 422          # never mixes types
    assert api.get("/api/prices/series?price_type=nonsense").status_code == 422

    d = api.get("/api/prices/series?price_type=wholesale_bulk").json()
    keys = {(s["source"]["key"], s["origin_iso3"], s["market_iso3"], s["variety"], s["color_grade"]) for s in d["series"]}
    assert keys == {
        ("t_usda", "ARG", "USA", "polyflora", "white"),
        ("t_usda", "ARG", "USA", "polyflora", "light amber"),
        ("t_usda", "UKR", "USA", "sunflower", None),
        ("t_onm", "ARG", "ITA", "polyflora", None),
    }
    assert all(s["price_type"] == "wholesale_bulk" for s in d["series"])
    assert all(len(s["points"]) == 2 and s["n_points"] == 2 for s in d["series"])
    # priority-country ordering puts Argentina before Ukraine; ids are stable and unique
    assert d["series"][-1]["origin_iso3"] == "UKR"
    assert len({s["id"] for s in d["series"]}) == 4
    ids_again = {s["id"] for s in api.get("/api/prices/series?price_type=wholesale_bulk").json()["series"]}
    assert ids_again == {s["id"] for s in d["series"]}
    # provenance at series and point level
    s0 = d["series"][0]
    assert s0["source"]["name"] and s0["published_at"] and s0["collected_at"] and s0["freshness"]["status"]
    pt = s0["points"][0]
    for k in ("period_label", "period_start", "value", "low", "high", "original", "published_at", "collected_at",
              "source_url", "data_status", "is_demo"):
        assert k in pt
    assert {x["key"] for x in d["sources"]} == {"t_usda", "t_onm"}

    # filters: origin list (repeat or comma), source, colour "not specified"
    d = api.get("/api/prices/series?price_type=wholesale_bulk&origin=UKR&origin=ARG&source=t_onm").json()
    assert [s["source"]["key"] for s in d["series"]] == ["t_onm"]
    d = api.get("/api/prices/series?price_type=wholesale_bulk&origin=ARG,UKR&color_grade=_none").json()
    assert {s["origin_iso3"] for s in d["series"]} == {"ARG", "UKR"} and all(s["color_grade"] is None for s in d["series"])

    prod = api.get("/api/prices/series?price_type=producer").json()
    assert [s["origin_iso3"] for s in prod["series"]] == ["USA"]


def test_currency_conversion_uses_stored_per_kg_fields(api, db, sources):
    usda, onm = sources
    # Published per POUND in USD. Stored normalised values are what the API must use: the EUR
    # figure is deliberately not equal to any FX rate the API could compute itself.
    add_price(db, usda, period="2026-09", value=2.0, low=1.8, high=2.2, unit="lb", per_kg=4.40925, usd=4.40925, eur=4.0)
    # A USD row whose EUR conversion is missing (no FX rate at ingest): EUR value must be null.
    add_price(db, usda, period="2026-09", value=3.0, origin="UKR", variety="sunflower", eur=None)
    # A EUR row: EUR view uses price_per_kg; USD view uses the stored usd_per_kg.
    add_price(db, onm, period="2026-09", value=500.0, unit="100kg", market="ITA", currency="EUR", usd=5.55)
    db.commit()

    def by_origin(currency, **extra):
        d = api.get("/api/prices/series", params={"price_type": "wholesale_bulk", "currency": currency, **extra}).json()
        return {(s["origin_iso3"], s["market_iso3"]): s for s in d["series"]}, d

    eur, meta = by_origin("EUR")
    assert meta["currency"] == "EUR" and meta["unit"] == "kg"
    p = eur[("ARG", "USA")]["points"][0]
    assert p["value"] == 4.0 and p["low"] == pytest.approx(3.6) and p["high"] == pytest.approx(4.4)
    assert p["original"] == {"value": 2.0, "low": 1.8, "high": 2.2, "currency": "USD", "unit": "lb"}
    assert eur[("ARG", "ITA")]["points"][0]["value"] == 5.0          # 500 EUR / 100 kg
    missing = eur[("UKR", "USA")]
    assert missing["points"][0]["value"] is None and missing["points"][0]["original"]["value"] == 3.0
    assert missing["fx_missing_points"] == 1

    usd, _ = by_origin("USD")
    assert usd[("ARG", "USA")]["points"][0]["value"] == pytest.approx(4.40925, abs=1e-4)   # 4 decimals
    assert usd[("ARG", "ITA")]["points"][0]["value"] == 5.55
    assert usd[("UKR", "USA")]["points"][0]["value"] == 3.0

    orig, meta = by_origin("original")
    assert meta["currency"] == "original"
    assert orig[("ARG", "ITA")]["currency"] == "EUR" and orig[("ARG", "ITA")]["points"][0]["value"] == 5.0
    assert orig[("ARG", "USA")]["currency"] == "USD"

    assert api.get("/api/prices/series?price_type=wholesale_bulk&currency=GBP").status_code == 422


def test_quarterly_and_annual_aggregation_never_fills_gaps(api, db, sources):
    usda, _ = sources
    for p, v in (("2025-11", 9.0), ("2026-01", 1.0), ("2026-02", 2.0), ("2026-04", 4.0)):   # March missing
        add_price(db, usda, period=p, value=v, low=v - 0.5, high=v + 0.5)
    db.commit()

    q = api.get("/api/prices/series?price_type=wholesale_bulk&freq=Q").json()["series"][0]
    pts = {p["period_label"]: p for p in q["points"]}
    assert list(pts) == ["2025-Q4", "2026-Q1", "2026-Q2"]
    assert pts["2026-Q1"]["value"] == 1.5 and pts["2026-Q1"]["n_points"] == 2 and pts["2026-Q1"]["expected_points"] == 3
    assert pts["2026-Q1"]["periods"] == ["2026-01", "2026-02"]
    assert pts["2026-Q1"]["low"] == 1.0 and pts["2026-Q1"]["high"] == 2.0
    assert pts["2026-Q2"]["value"] == 4.0 and pts["2026-Q2"]["n_points"] == 1
    assert pts["2026-Q1"]["period_start"] == "2026-01-01" and pts["2026-Q1"]["period_end"] == "2026-03-31"
    assert q["freq"] == "Q" and q["native_frequency"] == "M"

    a = api.get("/api/prices/series?price_type=wholesale_bulk&freq=A").json()["series"][0]
    pts = {p["period_label"]: p for p in a["points"]}
    assert pts["2026"]["value"] == pytest.approx(7 / 3, abs=1e-4)
    assert pts["2026"]["n_points"] == 3 and pts["2026"]["expected_points"] == 12
    assert pts["2025"]["value"] == 9.0 and pts["2025"]["n_points"] == 1

    # monthly: one point per month that exists, nothing for March
    m = api.get("/api/prices/series?price_type=wholesale_bulk&freq=M").json()["series"][0]
    assert [p["period_label"] for p in m["points"]] == ["2025-11", "2026-01", "2026-02", "2026-04"]

    # 'from' is widened to the start of the quarter so the first bucket is complete
    d = api.get("/api/prices/series?price_type=wholesale_bulk&freq=Q&from=2026-02").json()
    assert d["from"] == "2026-01-01"
    assert d["series"][0]["points"][0]["period_label"] == "2026-Q1" and d["series"][0]["points"][0]["n_points"] == 2

    # an annual-only series is never split into months
    add_price(db, usda, period="2024-01", value=2.0, origin="CHN", price_type="producer", freq="A")
    db.commit()
    pr = api.get("/api/prices/series?price_type=producer&freq=M").json()["series"][0]
    assert pr["freq"] == "A" and [p["period_label"] for p in pr["points"]] == ["2024"]
    assert api.get("/api/prices/series?price_type=wholesale_bulk&freq=W").status_code == 422


def test_demo_rows_hidden_unless_enabled(api, db, sources):
    usda, _ = sources
    demo_src = db.scalars(select(Source).where(Source.key == "demo")).one()
    add_price(db, usda, period="2026-09", value=3.0)
    add_price(db, demo_src, period="2026-09", value=9.0, demo=True)       # would be a >10% "discrepancy"
    db.commit()

    d = api.get("/api/prices/series?price_type=wholesale_bulk").json()
    assert [s["source"]["key"] for s in d["series"]] == ["t_usda"]
    assert api.get("/api/prices/facets").json()["demo_rows"] == 0
    assert api.get("/api/prices/observations").json()["total"] == 1
    assert all(r["is_demo"] is False for r in api.get("/api/prices/latest?price_type=wholesale_bulk").json()["rows"])

    set_setting(db, "show_demo", True)
    db.commit()
    d = api.get("/api/prices/series?price_type=wholesale_bulk").json()
    demo = [s for s in d["series"] if s["is_demo"]]
    assert len(d["series"]) == 2 and len(demo) == 1
    assert demo[0]["data_status"] == "demo" and demo[0]["points"][0]["is_demo"] is True
    assert api.get("/api/prices/facets").json()["demo_rows"] == 1
    # demo values are never compared with real ones
    assert d["discrepancies"] == []


def test_discrepancy_detection(api, db, sources):
    usda, onm = sources
    add_price(db, usda, period="2026-09", value=3.00, source_url="https://example.org/usda.pdf")
    add_price(db, onm, period="2026-09", value=3.50)                 # +16.7 % -> flagged
    add_price(db, usda, period="2026-08", value=3.00)
    add_price(db, onm, period="2026-08", value=3.20)                 # +6.7 % -> fine
    add_price(db, onm, period="2026-09", value=9.00, market="ITA")   # other market: not comparable
    add_price(db, onm, period="2026-09", value=9.00, variety="acacia")
    db.commit()

    d = api.get("/api/prices/discrepancies").json()
    assert d["threshold_pct"] == 10 and d["total"] == 1
    item = d["items"][0]
    assert (item["origin_iso3"], item["variety"], item["market_iso3"], item["period_label"]) == ("ARG", "polyflora", "USA", "2026-09")
    assert item["spread_pct"] == pytest.approx(16.7, abs=0.05)
    assert [e["source"]["key"] for e in item["entries"]] == ["t_usda", "t_onm"]      # both shown, none hidden
    assert item["entries"][0]["source_url"] == "https://example.org/usda.pdf"

    s = api.get("/api/prices/series?price_type=wholesale_bulk").json()
    assert len(s["discrepancies"]) == 1
    # filtering to one source removes the comparison
    assert api.get("/api/prices/series?price_type=wholesale_bulk&source=t_usda").json()["discrepancies"] == []
    assert api.get("/api/prices/discrepancies?price_type=producer").json()["total"] == 0


def test_honeys_a_source_names_apart_are_never_averaged_or_compared(api, db, sources):
    """23 Dec 2026: Cuneo's 'Rododendro' (8.00) and 'Millefiori di Alta Montagna' (7.25), both of the kind
    "other", were shown as one honey at 7.625, a price nobody published, and Siena's 'Miele (selezionati)' was
    listed as disagreeing with it. A kind that does not say which honey it is goes with the source's own name."""
    usda, onm = sources
    p = _ym(1)
    ita = dict(period=p, origin="ITA", market="ITA", currency="EUR", variety="other")
    add_price(db, usda, value=8.0, variety_raw="Rododendro", **ita)
    add_price(db, usda, value=7.25, variety_raw="Millefiori di Alta Montagna", terms="", **ita)
    add_price(db, onm, value=6.0, variety_raw="Miele (selezionati)", **ita)
    # one honey written in two ways is still one honey, and so are two names of a kind that says enough
    for ym, raw in ((_ym(3), "Honeydew"), (_ym(2), "Honey Dew")):
        add_price(db, usda, period=ym, value=4.0, variety="honeydew", variety_raw=raw)
    add_price(db, usda, period=p, value=3.0, variety_raw="Mixed Flower", terms="drums")
    add_price(db, usda, period=p, value=3.2, variety_raw="Polyfloral", terms="drums", color="white", market="USA")
    db.query(PriceObservation).filter(PriceObservation.terms == "").update({"terms": None})
    db.commit()

    series = api.get("/api/prices/series?price_type=wholesale_bulk&currency=EUR&origin=ITA").json()["series"]
    assert sorted((s["variety_raw"], s["points"][-1]["value"]) for s in series) == [
        (["Miele (selezionati)"], 6.0), (["Millefiori di Alta Montagna"], 7.25), (["Rododendro"], 8.0)]
    latest = api.get("/api/prices/latest?price_type=wholesale_bulk&currency=EUR").json()["rows"]
    assert sorted(r["latest"]["value"] for r in latest if r["origin_iso3"] == "ITA") == [6.0, 7.25, 8.0]
    dew = [r for r in latest if r["variety"] == "honeydew"]
    assert len(dew) == 1 and dew[0]["previous"]["period_label"] == _ym(3)
    assert len({r["series_id"] for r in latest}) == len(latest)
    country = api.get("/api/countries/ITA").json()["prices"]["groups"][0]["rows"]
    assert sorted((r["variety_raw"], r["price_value"]) for r in country) == [
        ("Miele (selezionati)", 6.0), ("Millefiori di Alta Montagna", 7.25), ("Rododendro", 8.0)]
    bar = next(b for b in api.get("/api/prices/compare?price_type=wholesale_bulk&currency=EUR").json()["bars"] if b["key"] == "ITA")
    assert {(c["variety_raw"][0], c["value"]) for c in bar["components"]} == {
        ("Miele (selezionati)", 6.0), ("Millefiori di Alta Montagna", 7.25), ("Rododendro", 8.0)}
    assert api.get("/api/prices/discrepancies").json()["total"] == 0
    # the same honey from two sources is compared, and called by its name
    add_price(db, onm, value=6.4, variety_raw="Miele - Rododendro", **{**ita, "terms": "x"})
    db.commit()
    items = api.get("/api/prices/discrepancies").json()["items"]
    assert [(d["variety"], d["variety_raw"], d["min"], d["max"]) for d in items] == [("other", "Rododendro", 7.04, 8.8)]


def test_latest_changes_respect_gaps_and_staleness(api, db, sources):
    usda, _ = sources
    # ARG: latest month, the month before is MISSING, one year earlier exists
    add_price(db, usda, period=_ym(1), value=3.3)
    add_price(db, usda, period=_ym(3), value=3.0)
    add_price(db, usda, period=_ym(13), value=3.0)
    # UKR: previous month exists, no year-ago value
    add_price(db, usda, period=_ym(1), value=2.2, origin="UKR", variety="sunflower")
    add_price(db, usda, period=_ym(2), value=2.0, origin="UKR", variety="sunflower")
    # BRA: last published long ago -> stale against the source's 40-day rhythm
    add_price(db, usda, period=_ym(8), value=4.0, origin="BRA")
    db.commit()

    rows = {r["origin_iso3"]: r for r in api.get("/api/prices/latest?price_type=wholesale_bulk").json()["rows"]}
    arg = rows["ARG"]
    assert arg["period_label"] == _ym(1)
    assert arg["previous"] is None and arg["change_prev_pct"] is None          # never extrapolated over a gap
    assert arg["year_ago"]["period_label"] == _ym(13) and arg["change_yoy_pct"] == pytest.approx(10.0)
    ukr = rows["UKR"]
    assert ukr["change_prev_pct"] == pytest.approx(10.0) and ukr["year_ago"] is None and ukr["change_yoy_pct"] is None
    assert arg["is_stale"] is False and arg["freshness"]["basis"] == "source"
    assert rows["BRA"]["is_stale"] is True and rows["BRA"]["freshness"]["status"] == "stale"
    # 'from' does not hide the year-ago comparison
    r2 = api.get(f"/api/prices/latest?price_type=wholesale_bulk&origin=ARG&from={_ym(2)}").json()["rows"][0]
    assert r2["change_yoy_pct"] == pytest.approx(10.0)
    # quarterly view compares quarters
    q = api.get("/api/prices/latest?price_type=wholesale_bulk&freq=Q&origin=UKR").json()["rows"][0]
    assert q["freq"] == "Q" and q["latest"]["n_points"] >= 1


def test_latest_names_the_missing_comparison_and_the_source_gap(api, db, sources):
    # USDA, Nov 2026: no report between Sep 2025 and Aug 2026. Each month is stored with its own
    # series_key (the month in it); the comparison follows the figure's identity instead: same
    # source, type, origin, variety, colour grade, market and terms.
    usda, onm = sources
    terms = "bulk honey, paid to importers, duty paid, containers included"
    add_price(db, usda, period=_ym(1), value=3.9, color="white", terms=terms)
    add_price(db, usda, period=_ym(14), value=3.3, color="white", terms=terms)            # newest earlier report
    add_price(db, usda, period=_ym(14), value=9.9, color="white", terms="other terms")    # never mixed in
    add_price(db, onm, period=_ym(2), value=5.0, origin="ITA", market="ITA", currency="EUR")   # another source
    add_price(db, usda, period=_ym(1), value=2.2, origin="UKR", variety="sunflower")
    db.commit()

    rows = api.get("/api/prices/latest?price_type=wholesale_bulk&origin=ARG&origin=UKR").json()["rows"]
    arg = next(r for r in rows if r["origin_iso3"] == "ARG" and r["terms"] == terms)
    assert arg["previous"] is None and arg["year_ago"] is None
    assert arg["missing"]["previous"] == {"period_label": _ym(2), "source_has_period": False}
    assert arg["missing"]["year_ago"] == {"period_label": _ym(13), "source_has_period": False}
    assert arg["earlier"]["period_label"] == _ym(14) and arg["earlier"]["value"] == pytest.approx(3.3)
    assert arg["change_earlier_pct"] == pytest.approx(18.18, abs=0.01)
    assert next(r for r in rows if r["origin_iso3"] == "UKR")["earlier"] is None

    # the source did publish the month before (for another origin), just not this figure
    add_price(db, usda, period=_ym(2), value=2.0, origin="BRA", variety="clover")
    db.commit()
    ukr = api.get("/api/prices/latest?price_type=wholesale_bulk&origin=UKR").json()["rows"][0]
    assert ukr["missing"]["previous"] == {"period_label": _ym(2), "source_has_period": True}

    # an exact comparison leaves nothing missing
    add_price(db, usda, period=_ym(2), value=3.8, color="white", terms=terms)
    add_price(db, usda, period=_ym(13), value=3.0, color="white", terms=terms)
    db.commit()
    arg = next(r for r in api.get("/api/prices/latest?price_type=wholesale_bulk&origin=ARG").json()["rows"] if r["terms"] == terms)
    assert arg["missing"] == {"previous": None, "year_ago": None}
    assert arg["previous"]["period_label"] == _ym(2) and arg["earlier"]["period_label"] == _ym(2)


def test_a_point_of_one_stored_row_names_it_for_corrections(api, db, sources):
    # The interface offers "Segnala o correggi" on a figure that is one stored row (POST
    # /api/corrections needs its id); an average of several quotations names none.
    usda, _ = sources
    one = add_price(db, usda, period=_ym(1), value=3.0)
    add_price(db, usda, period=_ym(1), value=2.0, origin="UKR", variety="sunflower")
    add_price(db, usda, period=_ym(1), value=2.4, origin="UKR", variety="sunflower", terms="second quote")
    db.commit()
    rows = {(r["origin_iso3"], r["terms"]): r for r in api.get("/api/prices/latest?price_type=wholesale_bulk").json()["rows"]}
    assert rows[("ARG", None)]["latest"]["row_id"] == one.id
    weekly = add_price(db, usda, period="2026-W40", value=2.0, origin="BRA", freq="W")
    add_price(db, usda, period="2026-W41", value=2.2, origin="BRA", freq="W")
    db.commit()
    bra = next(r for r in api.get("/api/prices/latest?price_type=wholesale_bulk&origin=BRA").json()["rows"])
    assert bra["latest"]["row_id"] is None and weekly.id       # a month of two weekly quotes


def test_compare_uses_each_series_latest_point_in_window(api, db, sources):
    usda, _ = sources
    add_price(db, usda, period="2026-10", value=3.0)
    add_price(db, usda, period="2026-09", value=2.0, variety="clover")
    add_price(db, usda, period="2026-10", value=4.0, variety="clover", color="white", source_url="https://x/clover")
    add_price(db, usda, period="2026-08", value=2.5, origin="UKR", variety="sunflower")
    add_price(db, usda, period="2026-05", value=5.0, origin="SRB", variety="acacia")   # outside 3-month window
    db.commit()

    d = api.get("/api/prices/compare?price_type=wholesale_bulk&by=origin").json()
    assert d["anchor_period"] == "2026-10" and d["window_from"] == "2026-08-01" and d["window_to"] == "2026-10-31"
    bars = {b["key"]: b for b in d["bars"]}
    assert set(bars) == {"ARG", "UKR"}
    # ARG = mean of three series' latest points: polyflora 3.0 (Oct), clover 2.0 (Sep), clover/white 4.0 (Oct)
    assert bars["ARG"]["value"] == pytest.approx(3.0) and bars["ARG"]["n_series"] == 3
    assert bars["ARG"]["mixed_periods"] is True and bars["ARG"]["period_labels"] == ["2026-09", "2026-10"]
    assert bars["UKR"]["period_label"] == "2026-08"                       # each bar states its own period
    assert [e["key"] for e in d["excluded"]] == ["SRB"] and d["excluded"][0]["last_period"] == "2026-05"
    assert d["bars"][0]["value"] >= d["bars"][-1]["value"]

    d = api.get("/api/prices/compare?price_type=wholesale_bulk&by=origin&window=6").json()
    assert {b["key"] for b in d["bars"]} == {"ARG", "UKR", "SRB"}
    d = api.get("/api/prices/compare?price_type=wholesale_bulk&by=variety&period=2026-09").json()
    v = {b["key"]: b for b in d["bars"]}
    assert d["anchor_period"] == "2026-09" and v["clover"]["value"] == 2.0 and v["clover"]["period_label"] == "2026-09"
    assert "acacia" not in v
    assert api.get("/api/prices/compare?price_type=wholesale_bulk&by=colour").status_code == 422
    empty = api.get("/api/prices/compare?price_type=retail").json()
    assert empty["bars"] == [] and empty["anchor_period"] is None


def test_observations_pagination_and_csv(api, db, sources):
    usda, _ = sources
    for i, p in enumerate(("2026-07", "2026-08", "2026-09")):
        add_price(db, usda, period=p, value=1.5 + i, low=1.4 + i, high=1.6 + i, unit="lb", color="extra light amber",
                  source_url="https://example.org/report.pdf", variety_raw="=HYPERLINK(\"x\")")
    demo_src = db.scalars(select(Source).where(Source.key == "demo")).one()
    add_price(db, demo_src, period="2026-09", value=7.0, demo=True)
    set_setting(db, "show_demo", True)
    db.commit()

    d = api.get("/api/prices/observations?price_type=wholesale_bulk&page_size=2").json()
    assert d["total"] == 4 and d["pages"] == 2 and len(d["rows"]) == 2
    assert d["rows"][0]["period_label"] == "2026-09"
    r = d["rows"][0]
    for k in ("source", "source_url", "published_at", "collected_at", "data_status", "reliability", "currency",
              "unit", "price_value", "price_per_kg", "revision", "is_demo"):
        assert k in r
    assert api.get("/api/prices/observations?page=2&page_size=2").json()["rows"][0]["period_label"] in ("2026-08", "2026-09")

    res = api.get("/api/prices/observations?price_type=wholesale_bulk&format=csv&lang=it")
    assert res.status_code == 200 and res.headers["content-type"].startswith("text/csv")
    assert "attachment" in res.headers["content-disposition"] and ".csv" in res.headers["content-disposition"]
    raw = res.content
    assert raw.startswith(b"\xef\xbb\xbf")                                    # UTF-8 BOM for Excel
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig")), delimiter=";"))
    header = rows[0]
    assert header[0] == "Periodo" and "Fonte" in header and "Documento originale" in header and "Varietà" in header
    assert len(rows) == 5
    rec = dict(zip(header, rows[1]))
    real = [dict(zip(header, x)) for x in rows[1:] if dict(zip(header, x))["Fonte"] == "Test USDA honey report"]
    sep_row = next(x for x in real if x["Periodo"] == "2026-09")
    assert sep_row["Prezzo (come pubblicato)"] == "3,5" and sep_row["Unità di misura"] == "lb"   # decimal comma
    assert sep_row["Tipo di prezzo"] == "Prezzo all'ingrosso (sfuso)" and sep_row["Origine"] == "Argentina"
    assert sep_row["Varietà"] == "Millefiori" and sep_row["Documento originale"] == "https://example.org/report.pdf"
    assert sep_row["Varietà (testo della fonte)"].startswith("'=")          # spreadsheet formula neutralised
    assert sep_row["Dato dimostrativo"] == "No"
    assert any(dict(zip(header, x))["Dato dimostrativo"].startswith("SÌ") for x in rows[1:])
    assert rec["Periodo"] == "2026-09"

    en = api.get("/api/prices/observations?format=csv&lang=en&origin=ARG&source=t_usda").content.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(en)))
    assert rows[0][0] == "Period" and "Original document" in rows[0]
    assert dict(zip(rows[0], rows[1]))["Price (as published)"] == "3.5"
    assert api.get("/api/prices/observations?format=xml").status_code == 422


def test_facets_only_offer_what_has_data(api, db, sources):
    usda, onm = sources
    add_price(db, usda, period="2026-09", value=3.0, origin="VNM", color="light amber")
    add_price(db, usda, period="2026-09", value=3.0, origin="ARG", color="white")
    add_price(db, usda, period="2026-09", value=3.0, origin="MLT", variety="acacia")
    add_price(db, onm, period="2026-09", value=4.0, origin="ARG", market="ITA", currency="EUR")
    add_price(db, usda, period="2025-01", value=1.0, origin="USA", price_type="producer", freq="A")
    db.commit()

    f = api.get("/api/prices/facets?price_type=wholesale_bulk").json()
    assert f["total"] == 4
    pt = {p["key"]: p["count"] for p in f["price_types"]}
    assert pt["wholesale_bulk"] == 4 and pt["producer"] == 1 and pt["retail"] == 0
    origins = [o["key"] for o in f["origins"]]
    assert origins[0] == "ARG" and "USA" not in origins
    assert origins.index("VNM") < origins.index("MLT")                     # priority countries first
    assert {c["key"] for c in f["currencies"]} == {"USD", "EUR"}
    assert {s["key"] for s in f["sources"]} == {"t_usda", "t_onm"}
    assert {c["key"] for c in f["color_grades"]} == {"light amber", "white", "_none"}
    assert f["period"] == {"min": "2026-09-01", "max": "2026-09-30"}

    # a facet ignores its own filter but honours the others
    f2 = api.get("/api/prices/facets?price_type=wholesale_bulk&variety=acacia").json()
    assert [o["key"] for o in f2["origins"]] == ["MLT"]
    assert {v["key"] for v in f2["varieties"]} == {"polyflora", "acacia"}
    f3 = api.get("/api/prices/facets?price_type=wholesale_bulk&source=t_onm").json()
    assert [m["key"] for m in f3["markets"]] == ["ITA"]

    assert api.get("/api/prices/facets?from=2026-13").status_code == 422


def test_empty_database_degrades_gracefully(api):
    assert api.get("/api/prices/facets").json()["total"] == 0
    s = api.get("/api/prices/series?price_type=wholesale_bulk").json()
    assert s["series"] == [] and s["discrepancies"] == [] and s["sources"] == []
    assert api.get("/api/prices/latest?price_type=import_unit_value").json()["rows"] == []
    assert api.get("/api/prices/observations").json() == {"total": 0, "page": 1, "page_size": 25, "pages": 1, "rows": []}
    assert api.get("/api/prices/discrepancies").json()["items"] == []
    csv_body = api.get("/api/prices/observations?format=csv&lang=it").content
    assert csv_body.startswith(b"\xef\xbb\xbfPeriodo;")


# ---------------------------------------------------------------------------
# Regression tests: series identity, weighting, like-for-like comparisons, bounded loading
# ---------------------------------------------------------------------------

GATS_TERMS = "US customs value / net kg (imports for consumption; excludes freight, insurance & duty)"


def make_src(db, key: str, reliability: str = "official") -> Source:
    s = Source(key=key, name=f"Test {key}", publisher=f"Publisher {key}", kind="api", reliability=reliability,
               category="prices", expected_max_age_days=60)
    db.add(s)
    db.flush()
    return s


def test_annual_and_monthly_rows_of_one_pair_are_separate_series(api, db):
    """UN Comtrade publishes an annual AND monthly unit value for one pair: never one series."""
    comtrade = make_src(db, "t_comtrade")
    uv = {"price_type": "import_unit_value", "origin": "ARG", "market": "USA", "variety": "unspecified",
          "terms": "CIF customs value / net weight"}
    add_price(db, comtrade, period="2025", value=3.0, freq="A", **uv)
    add_price(db, comtrade, period="2026-07", value=4.0, **uv)
    add_price(db, comtrade, period="2026-08", value=4.2, **uv)
    db.commit()

    d = api.get("/api/prices/series?price_type=import_unit_value&freq=M").json()
    by_nat = {s["native_frequency"]: s for s in d["series"]}
    assert len(d["series"]) == 2 and set(by_nat) == {"A", "M"}
    monthly, annual = by_nat["M"], by_nat["A"]
    assert monthly["freq"] == "M" and [p["period_label"] for p in monthly["points"]] == ["2026-07", "2026-08"]
    assert annual["freq"] == "A" and [(p["period_label"], p["value"]) for p in annual["points"]] == [("2025", 3.0)]
    assert monthly["id"] != annual["id"]

    # at freq=A the monthly series is a partial year, flagged as such, never blended with the annual row
    a = {s["native_frequency"]: s for s in api.get("/api/prices/series?price_type=import_unit_value&freq=A").json()["series"]}
    p26 = a["M"]["points"][0]
    assert p26["period_label"] == "2026" and p26["n_points"] == 2 and p26["expected_points"] == 12
    assert p26["value"] == pytest.approx(4.1)

    rows = {r["native_frequency"]: r for r in api.get("/api/prices/latest?price_type=import_unit_value").json()["rows"]}
    assert rows["M"]["period_label"] == "2026-08" and rows["M"]["change_prev_pct"] == pytest.approx(5.0)
    assert rows["A"]["period_label"] == "2025"

    c = api.get("/api/prices/compare?price_type=import_unit_value&by=origin").json()
    assert c["anchor_period"] == "2026-08"
    assert [(b["key"], b["value"], b["n_series"]) for b in c["bars"]] == [("ARG", 4.2, 1)]
    assert c["bars"][0]["components"][0]["series_id"] == monthly["id"]
    assert [(e["series_id"], e["last_period"], e["reason"]) for e in c["excluded"]] == [(annual["id"], "2025", "no_point_in_window")]


def test_weekly_rows_count_in_their_thursday_month_and_unit_values_are_volume_weighted(api, db):
    taxud, comext = make_src(db, "t_taxud"), make_src(db, "t_comext")
    uv = {"price_type": "import_unit_value", "origin": "ARG", "market": "ITA", "variety": "unspecified",
          "currency": "EUR", "terms": "CIF"}
    # ISO week 36/2026 runs 31 Aug - 6 Sep: it belongs to September (its Thursday is 3 Sep)
    for week, tonnes, v in ((36, 400, 3.2), (37, 20, 4.5), (38, 300, 3.1), (39, 2, 6.0)):
        add_price(db, taxud, period=f"2026-W{week:02d}", value=v, volume=tonnes * 1000, freq="W", **uv)
    # monthly customs unit values of another source; quarter must be weighted by each month's volume
    for month, tonnes, v in (("2026-07", 100, 3.0), ("2026-08", 900, 4.0), ("2026-09", 600, 3.2)):
        add_price(db, comext, period=month, value=v, volume=tonnes * 1000, **uv)
    # a unit value without a declared volume falls back to a simple average
    for week, v in ((37, 2.0), (38, 3.0)):
        add_price(db, taxud, period=f"2026-W{week:02d}", value=v, freq="W", **{**uv, "origin": "UKR"})
    db.commit()

    d = api.get("/api/prices/series?price_type=import_unit_value&currency=EUR&source=t_taxud&small=true").json()
    s = {x["origin_iso3"]: x for x in d["series"]}
    arg = s["ARG"]
    assert [p["period_label"] for p in arg["points"]] == ["2026-09"]           # W36 is not in August
    sep = arg["points"][0]
    assert sep["value"] == pytest.approx(2312 / 722, abs=1e-4)                  # value / weight, not 4.53
    assert sep["weighting"] == "volume" and sep["volume_kg"] == 722_000 and sep["n_points"] == 4
    assert arg["weighting"] == "volume" and d["weighting"] == "volume_for_unit_values"
    ukr = s["UKR"]["points"][0]
    assert ukr["weighting"] == "simple" and ukr["value"] == pytest.approx(2.5) and ukr["volume_kg"] is None

    q = api.get("/api/prices/series?price_type=import_unit_value&currency=EUR&source=t_comext&freq=Q&small=true").json()
    q3 = q["series"][0]["points"][0]
    assert q3["period_label"] == "2026-Q3" and q3["weighting"] == "volume"
    assert q3["value"] == pytest.approx(5820 / 1600, abs=1e-4)                  # not the simple 3.4

    # Comext 3.20 vs TAXUD September 3.20 (weighted): no discrepancy (the simple mean said 4.53)
    disc = api.get("/api/prices/discrepancies?price_type=import_unit_value&currency=EUR").json()
    assert disc["total"] == 0

    # compare's "latest" anchor follows the same rule: with data up to week 36 the newest month is September
    c = api.get("/api/prices/compare?price_type=import_unit_value&currency=EUR&source=t_taxud&to=2026-09-06").json()
    assert c["anchor_period"] == "2026-09" and any(b["key"] == "ARG" for b in c["bars"])


def test_discrepancies_compare_one_like_for_like_line_per_source(api, db):
    gats, comtrade = make_src(db, "t_gats"), make_src(db, "t_comtrade")
    uv = {"price_type": "import_unit_value", "origin": "ARG", "market": "USA", "variety": "unspecified",
          "period": "2026-08"}
    add_price(db, gats, value=2.90, volume=1_000_000, terms=f"{GATS_TERMS}, HS 0409 total",
              variety_raw="HS 0409 natural honey (all lines)", **uv)
    add_price(db, gats, value=3.10, volume=400_000, color="white", terms=f"{GATS_TERMS}, HTS 0409000035", **uv)
    add_price(db, gats, value=2.70, volume=500_000, color="light amber", terms=f"{GATS_TERMS}, HTS 0409000045", **uv)
    add_price(db, gats, value=4.50, volume=100_000, color="white", organic=True, terms=f"{GATS_TERMS}, HTS 0409000005", **uv)
    add_price(db, gats, value=3.40, volume=100_000, terms=f"{GATS_TERMS}, HTS 0409000056", **uv)   # uncoloured sub-line
    add_price(db, comtrade, value=2.95, volume=1_000_000, terms="CIF customs value / net weight", **uv)
    db.commit()

    d = api.get("/api/prices/discrepancies").json()
    assert d["total"] == 0                     # total 2.90 vs 2.95; the old blended GATS mean 3.32 said +12.6%

    # a second source publishing the same white line (USDA ACE, HTS 0409000035) at 3.50 is compared with
    # GATS' white line (3.10) only
    add_price(db, comtrade, value=3.50, volume=50_000, color="white",
              terms="US customs value / net kg (CBP ACE; excludes freight, insurance & duty), HTS 0409000035", **uv)
    db.commit()
    d = api.get("/api/prices/discrepancies").json()
    assert d["total"] == 1
    item = d["items"][0]
    assert (item["color_grade"], item["organic"], item["market_iso3"]) == ("white", False, "USA")
    assert [(e["source"]["key"], e["value"]) for e in item["entries"]] == [("t_gats", 3.1), ("t_comtrade", 3.5)]
    assert item["entries"][0]["terms"] == [f"{GATS_TERMS}, HTS 0409000035"]

    # within the uncoloured group GATS contributes its total line; its sub-line is listed apart
    s = api.get("/api/prices/series?price_type=import_unit_value").json()
    assert len(s["discrepancies"]) == 1
    prices_api_rows = prices_api.find_discrepancies(db, list(db.scalars(select(PriceObservation))), "USD", threshold=0.0)
    unc = next(i for i in prices_api_rows if i["color_grade"] is None)
    g = next(e for e in unc["entries"] if e["source"]["key"] == "t_gats")
    assert g["value"] == 2.9 and g["terms"] == [f"{GATS_TERMS}, HS 0409 total"]
    assert [o["value"] for o in g["other_lines"]] == [3.4]


def test_discrepancies_never_compare_an_hts_line_with_the_heading_total(api, db):
    """Review 2026-11-05: half the listed discrepancies (155 of 322) put the USDA report's retail-packed line
    (HTS 0409000010: 'Comb honey and honey packaged for retail sale', 8.38 USD/kg) against the Census
    HS 0409 total (2.45 USD/kg) as if they were the same thing. A line is compared only with the same line."""
    census, ams, comtrade = make_src(db, "t_census"), make_src(db, "t_ams"), make_src(db, "t_comtrade")
    uv = {"price_type": "import_unit_value", "origin": "ARG", "market": "USA", "variety": "unspecified",
          "period": "2025-05"}
    add_price(db, census, value=2.445, volume=5_457_986, terms=f"{GATS_TERMS}, HS 0409 total",
              variety_raw="HS 0409 natural honey (all lines)", **uv)
    add_price(db, ams, value=8.3842, volume=16_664,
              terms="US customs value / net kg (CBP ACE; excludes freight, insurance & duty), HTS 0409000010", **uv)
    db.commit()
    assert api.get("/api/prices/discrepancies").json()["total"] == 0
    # two heading totals are still compared
    add_price(db, comtrade, value=2.95, volume=6_000_000, terms="CIF customs value / net weight", **uv)
    db.commit()
    d = api.get("/api/prices/discrepancies").json()
    assert d["total"] == 1
    assert [e["source"]["key"] for e in d["items"][0]["entries"]] == ["t_census", "t_comtrade"]
    assert prices_api.customs_line("US customs value / net kg (CBP ACE), HTS 0409000010") == "0409000010"
    assert prices_api.customs_line(f"{GATS_TERMS}, HS 0409 total") is None


def test_compare_keeps_markets_apart_and_never_averages_aggregates_or_sub_lines(api, db):
    gats, comtrade, comext = make_src(db, "t_gats"), make_src(db, "t_comtrade"), make_src(db, "t_comext")
    uv = {"price_type": "import_unit_value", "origin": "ARG", "variety": "unspecified", "period": "2026-08"}
    add_price(db, gats, value=2.90, volume=1_000_000, terms=f"{GATS_TERMS}, HS 0409 total",
              variety_raw="HS 0409 natural honey (all lines)", **uv)
    add_price(db, gats, value=3.10, volume=400_000, color="white", terms=f"{GATS_TERMS}, HTS 0409000035", **uv)
    add_price(db, gats, value=2.70, volume=500_000, color="light amber", terms=f"{GATS_TERMS}, HTS 0409000045", **uv)
    add_price(db, gats, value=4.50, volume=100_000, color="white", organic=True, terms=f"{GATS_TERMS}, HTS 0409000005", **uv)
    add_price(db, comtrade, value=2.95, volume=900_000, terms="CIF customs value / net weight", **uv)
    for market, v in (("EU27", 3.5), ("ITA", 3.6), ("DEU", 3.4)):     # EUR; stored USD = x 1.1
        add_price(db, comext, value=v, market=market, currency="EUR", volume=200_000, terms="CIF", **uv)
    db.commit()

    d = api.get("/api/prices/compare?price_type=import_unit_value&by=origin").json()
    bars = {b["market_iso3"]: b for b in d["bars"]}
    assert set(bars) == {"USA", "ITA", "DEU"} and all(b["key"] == "ARG" for b in d["bars"])
    assert len({b["id"] for b in d["bars"]}) == 3
    usa = bars["USA"]
    # GATS HS 0409 total + Comtrade only: the HTS-10 lines of the same total are not averaged in
    assert usa["n_series"] == 2 and usa["value"] == pytest.approx(2.925)
    assert {(c["source"]["key"], c["market_iso3"]) for c in usa["components"]} == {("t_gats", "USA"), ("t_comtrade", "USA")}
    assert all(c["terms"] for c in usa["components"]) and usa["mixed_terms"] is True
    assert bars["ITA"]["value"] == pytest.approx(3.96) and bars["DEU"]["value"] == pytest.approx(3.74)
    reasons = {(e["market_iso3"], e["reason"]) for e in d["excluded"]}
    assert ("EU27", "aggregate_of_shown_markets") in reasons
    sub = [e for e in d["excluded"] if e["reason"] == "component_of_total"]
    assert len(sub) == 3 and all(e["source"]["key"] == "t_gats" for e in sub)

    # without member-state bars the EU27 bar is legitimate and is shown on its own
    d = api.get("/api/prices/compare?price_type=import_unit_value&by=origin&market=EU27&market=USA").json()
    assert {b["market_iso3"] for b in d["bars"]} == {"USA", "EU27"}


def test_compare_keeps_one_of_census_and_gats_which_publish_the_same_statistics(api, db):
    """us_census_trade and usda_fas_gats store the same Census import unit value (both as 'HS 0409
    total' lines): a bar must not count the same imports twice (trade_official.py docstring)."""
    def src(key: str) -> Source:
        return db.scalars(select(Source).where(Source.key == key)).first() or make_src(db, key)

    census, gats = src("us_census_trade"), src("usda_fas_gats")
    uv = {"price_type": "import_unit_value", "market": "USA", "variety": "unspecified",
          "variety_raw": "HS 0409 natural honey (all lines)", "terms": f"{GATS_TERMS}, HS 0409 total"}
    add_price(db, census, period="2026-08", value=4.0, origin="ARG", volume=1_000_000, **uv)
    add_price(db, gats, period="2026-08", value=4.0, origin="ARG", volume=1_000_000, **uv)
    add_price(db, census, period="2026-08", value=2.0, origin="IND", volume=500_000, **uv)   # GATS: requested partners only
    db.commit()

    d = api.get("/api/prices/compare?price_type=import_unit_value&by=variety").json()
    usa = next(b for b in d["bars"] if b["market_iso3"] == "USA")
    assert usa["value"] == pytest.approx(3.0) and usa["n_series"] == 2          # not 3.33 over 3 series
    assert {(c["origin_iso3"], c["source"]["key"]) for c in usa["components"]} == \
        {("ARG", "us_census_trade"), ("IND", "us_census_trade")}
    same = [e for e in d["excluded"] if e["reason"] == "same_underlying_data"]
    assert [(e["origin_iso3"], e["source"]["key"], e["last_period"]) for e in same] == [("ARG", "usda_fas_gats", "2026-08")]

    d = api.get("/api/prices/compare?price_type=import_unit_value&by=origin").json()
    arg = next(b for b in d["bars"] if b["key"] == "ARG")
    assert arg["n_series"] == 1 and [s["key"] for s in arg["sources"]] == ["us_census_trade"]

    # GATS already has the next month: its newer figure is kept, never averaged with Census' older one
    add_price(db, gats, period="2026-09", value=4.4, origin="ARG", volume=900_000, **uv)
    db.commit()
    d = api.get("/api/prices/compare?price_type=import_unit_value&by=origin").json()
    arg = next(b for b in d["bars"] if b["key"] == "ARG")
    assert (arg["n_series"], arg["value"], arg["period_label"], arg["mixed_periods"]) == (1, 4.4, "2026-09", False)
    assert [s["key"] for s in arg["sources"]] == ["usda_fas_gats"]
    assert {(e["origin_iso3"], e["source"]["key"]) for e in d["excluded"] if e["reason"] == "same_underlying_data"} == \
        {("ARG", "us_census_trade")}
    assert next(b for b in d["bars"] if b["key"] == "IND")["sources"][0]["key"] == "us_census_trade"   # no GATS copy


def test_compare_never_averages_demo_with_real_series(api, db, sources):
    usda, _ = sources
    demo_src = db.scalars(select(Source).where(Source.key == "demo")).one()
    set_setting(db, "show_demo", True)
    add_price(db, usda, period="2026-09", value=3.0)
    add_price(db, demo_src, period="2026-09", value=3.5, demo=True)
    db.commit()

    d = api.get("/api/prices/compare?price_type=wholesale_bulk&by=origin").json()
    arg = sorted((b for b in d["bars"] if b["key"] == "ARG"), key=lambda b: b["is_demo"])
    assert [(b["is_demo"], b["value"], b["n_series"]) for b in arg] == [(False, 3.0, 1), (True, 3.5, 1)]
    for b in d["bars"]:
        assert {c["is_demo"] for c in b["components"]} == {b["is_demo"]}
    assert arg[0]["id"] != arg[1]["id"]


def test_latest_and_compare_only_load_the_stretch_they_need(api, db, monkeypatch):
    """Hundreds of series with years of history: same answers, a fraction of the rows."""
    src = make_src(db, "t_bulk")
    origins = ["ARG", "UKR", "CHN", "BRA", "VNM", "IND", "MEX", "URY", "TUR", "HUN", "ROU", "ESP"]
    varieties = ["polyflora", "acacia", "sunflower", "clover", "eucalyptus", "chestnut", "linden", "rapeseed",
                 "honeydew", "orange_blossom", "buckwheat", "lavender", "dandelion", "manuka", "other", "unspecified",
                 "organic_polyflora"]
    rows = []

    def obs(origin, variety, y, m, v):
        s, e = month_bounds(y, m)
        return PriceObservation(
            source_id=src.id, series_key=f"{origin}|{variety}|{y}-{m:02d}", value_hash="x", price_type="wholesale_bulk",
            origin_iso3=origin, origin_label=origin, market_iso3="USA", variety=variety, price_value=v, currency="USD",
            unit="kg", price_per_kg=v, usd_per_kg=v, eur_per_kg=v / 1.1, period_start=s, period_end=e,
            period_label=f"{y}-{m:02d}", frequency="M", published_at=e, data_status="published", reliability="official")

    for i, (o, v) in enumerate((o, v) for o in origins for v in varieties):      # 204 series, 2021-01 .. 2026-08
        for idx in range(2021 * 12, 2026 * 12 + 8):
            y, m = divmod(idx, 12)
            rows.append(obs(o, v, y, m + 1, round(2 + (i % 7) * 0.1 + (idx % 13) * 0.01, 4)))
    for idx in range(2020 * 12, 2022 * 12 + 3):                                  # last seen 2022-03
        y, m = divmod(idx, 12)
        rows.append(obs("SRB", "acacia", y, m + 1, 5.0 + (idx % 5) * 0.1))
    db.add_all(rows)
    db.commit()
    total = len(rows)

    # reference: the unbounded computation over every row
    every = list(db.scalars(select(PriceObservation)))
    ref_m = {s["id"]: s for s in prices_api.build_series(db, every, "USD", "M")}
    ref_a = {s["id"]: s for s in prices_api.build_series(db, every, "USD", "A")}

    seen: list[int] = []
    real = prices_api.build_series

    def spy(db_, rows_, *a, **kw):
        seen.append(len(rows_))
        return real(db_, rows_, *a, **kw)

    monkeypatch.setattr(prices_api, "build_series", spy)

    def check_latest(freq, ref):
        res = api.get(f"/api/prices/latest?price_type=wholesale_bulk&freq={freq}").json()["rows"]
        assert len(res) == len(ref) == 205
        for r in res:
            s = ref[r["series_id"]]
            pts = {p["period_label"]: p for p in s["points"]}
            last = s["points"][-1]
            prev = pts.get(prices_api.shift_label(last["period_label"], s["freq"], -1))
            ya = pts.get(prices_api.shift_label(last["period_label"], s["freq"], -prices_api.PERIODS_PER_YEAR[s["freq"]]))
            assert (r["period_label"], r["latest"]["value"], r["latest"]["n_points"]) == (
                last["period_label"], last["value"], last["n_points"])
            assert (r["previous"] or {}).get("value") == (prev or {}).get("value")
            assert (r["year_ago"] or {}).get("value") == (ya or {}).get("value")
        return {r["origin_iso3"]: r for r in res}

    by_origin = check_latest("M", ref_m)
    assert seen[-1] < total / 2                     # bounded per series, not the whole history
    srb = by_origin["SRB"]
    assert srb["period_label"] == "2022-03" and srb["is_stale"] is True and srb["year_ago"]["period_label"] == "2021-03"
    check_latest("A", ref_a)
    assert seen[-1] < total / 2

    c = api.get("/api/prices/compare?price_type=wholesale_bulk&by=origin").json()
    assert seen[-1] <= 204 * 4                      # only the window's rows
    assert c["anchor_period"] == "2026-08" and c["window_from"] == "2026-06-01"
    expect: dict[str, list[float]] = {}
    for s in ref_m.values():
        in_win = [p for p in s["points"] if "2026-06-01" <= p["period_start"] <= "2026-08-31"]
        if in_win:
            expect.setdefault(s["origin_iso3"], []).append(in_win[-1]["value"])
    assert {b["key"]: (b["n_series"], b["value"]) for b in c["bars"]} == {
        k: (len(v), round(sum(v) / len(v), 4)) for k, v in expect.items()}
    assert [(e["key"], e["last_period"], e["reason"]) for e in c["excluded"]] == [("SRB", "2022-03", "no_point_in_window")]


def test_small_customs_consignments_are_not_shown_as_bulk_prices(api):
    """A 2 t customs consignment (e.g. Chinese honey into Italy at 9.80 EUR/kg) is not a bulk price:
    hidden from series/latest by default, shown only with ?small=true."""
    from datetime import date

    from sqlalchemy import select

    from paladex.db import session_scope
    from paladex.models import PriceObservation, Source
    from paladex.services import ingest

    with session_scope() as s:
        src = s.scalars(select(Source).where(Source.key == "eurostat_comext")).one()
        common = dict(source_id=src.id, price_type="import_unit_value", origin_iso3="CHN", market_iso3="ITA",
                      variety="unspecified", currency="EUR", unit="kg", frequency="M",
                      data_status="provisional", reliability="official")
        for label, value, vol in (("2026-07", 1.67, 23_000.0), ("2026-08", 9.80, 2_300.0)):
            y, m = map(int, label.split("-"))
            ingest.record(s, PriceObservation, series_key=f"t|{label}", price_value=value, price_per_kg=value,
                          eur_per_kg=value, volume_kg=vol, period_start=date(y, m, 1), period_end=date(y, m, 28),
                          period_label=label, **common)
    base = "/api/prices/latest?price_type=import_unit_value&origin=CHN&currency=EUR"
    latest = api.get(base).json()
    rows = latest["rows"]
    assert rows, latest
    assert [r["latest"]["period_label"] for r in rows] == ["2026-07"]       # the 2.3 t August lot is hidden
    shown = api.get(base + "&small=true").json()["rows"]
    assert [r["latest"]["period_label"] for r in shown] == ["2026-08"]      # shown on request


def test_partial_periods_are_never_shown_as_full_ones(api, db):
    """Review 2026-11-05: one weekly quote (CCIAA Siena, week 45) became 'November 2026', and freq=A turned
    January-August 2026 into '2026', both without saying so. A month of weekly quotes expects the weeks whose
    Thursday falls in it; a year expects 12 months; fewer is flagged `partial`."""
    siena, cuneo = make_src(db, "t_siena"), make_src(db, "t_cuneo")
    q = {"origin": "ITA", "market": "ITA", "variety": "polyflora", "currency": "EUR"}
    add_price(db, siena, period="2026-W45", value=6.5, freq="W", **q)                 # Thu 5 Nov: November
    for w in (40, 41, 42, 43, 44):                                                   # Thursdays of October 2026
        add_price(db, siena, period=f"2026-W{w}", value=6.4, freq="W", **q)
    for m in range(1, 13):
        add_price(db, cuneo, period=f"2025-{m:02d}", value=5.0, **q)
    for m in range(1, 9):
        add_price(db, cuneo, period=f"2026-{m:02d}", value=5.2, **q)
    db.commit()
    s = api.get("/api/prices/series?price_type=wholesale_bulk&currency=EUR&freq=M").json()
    weekly = next(x for x in s["series"] if x["source"]["key"] == "t_siena")
    pts = {p["period_label"]: p for p in weekly["points"]}
    assert (pts["2026-11"]["n_points"], pts["2026-11"]["expected_points"], pts["2026-11"]["partial"]) == (1, 4, True)
    assert (pts["2026-10"]["n_points"], pts["2026-10"]["expected_points"], pts["2026-10"]["partial"]) == (5, 5, False)
    latest = api.get("/api/prices/latest?price_type=wholesale_bulk&currency=EUR").json()
    w = next(r for r in latest["rows"] if r["source"]["key"] == "t_siena")
    assert w["latest"]["partial"] is True and w["previous"]["partial"] is False
    a = api.get("/api/prices/series?price_type=wholesale_bulk&currency=EUR&freq=A").json()
    years = {p["period_label"]: p for x in a["series"] if x["source"]["key"] == "t_cuneo" for p in x["points"]}
    assert (years["2026"]["n_points"], years["2026"]["partial"]) == (8, True) and years["2025"]["partial"] is False


def test_country_prices_leave_out_small_lots(api, db):
    """Review 2026-11-05: the country page listed Chile -> US at 8.48 USD/kg on a 1.16 t lot, which the price
    pages hide (10 t rule)."""
    census = make_src(db, "t_census")
    uv = {"price_type": "import_unit_value", "origin": "CHL", "market": "USA", "variety": "unspecified",
          "terms": f"{GATS_TERMS}, HS 0409 total"}
    add_price(db, census, period="2026-09", value=8.48, volume=1_160, **uv)
    add_price(db, census, period="2026-08", value=3.10, volume=250_000, **uv)
    db.commit()
    groups = api.get("/api/countries/CHL").json()["prices"]["groups"]
    rows = [r for g in groups for r in g["rows"]]
    assert [(r["period_label"], r["price_per_kg"]) for r in rows] == [("2026-08", 3.1)]

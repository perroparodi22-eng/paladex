"""Honey news country by country for the countries that had no news source (16 Nov 2026) or one that
brought nothing (23 Dec 2026): one Google News search each, kept only when the item is about the country."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from paladex.collectors import news_feeds
from paladex.collectors.news_feeds import FEEDS, GOOGLE_WORLD_FEEDS, WORLD_NEWS_COUNTRIES, feed_spec
from paladex.models import NewsArticle, Source, utcnow
from paladex.reference.countries import countries
from paladex.services import news as ns


def _rss(*items: str) -> bytes:
    return ("<?xml version=\"1.0\" encoding=\"UTF-8\"?><rss version=\"2.0\"><channel><title>g</title>"
            + "".join(items) + "</channel></rss>").encode("utf-8")


def _item(title: str, outlet: str, n: int, site: str = "") -> str:
    when = (utcnow() - timedelta(days=n)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    return (f"<item><title>{title} - {outlet}</title><link>https://news.google.com/rss/articles/CBW{n}x</link>"
            f"<pubDate>{when}</pubDate><source url=\"{site or f'https://o{n}.example'}\">{outlet}</source></item>")


def test_every_country_without_a_news_source_gets_one_search_switched_on(db):
    assert len(GOOGLE_WORLD_FEEDS) == len(WORLD_NEWS_COUNTRIES) == 81
    known = {c["iso3"] for c in countries() if c["region"]}        # the countries with a page
    rows = {s.key: s for s in db.scalars(select(Source).where(Source.category == "news"))}
    for f in GOOGLE_WORLD_FEEDS:
        assert f.country in known and f.key == f"news_google_{f.country.lower()}_honey"
        assert f.family == "google_news" and f.require_country and not f.home_tag and f.country_words
        assert all(w == ns.fold(w) and '"' not in w for w in f.country_words), f.country_words
        assert f.url.startswith("https://news.google.com/rss/search?q=intitle%3A") and "when%3A1y" in f.url
        assert "titolare" in f.terms_note and f.name_en and f.language in {"en", "es", "fr", "pt", "ro"}
        assert rows[f.key].enabled is True and rows[f.key].country_iso3 == f.country
    # one news source at least for every country that has a page
    with_news = {f.country for f in FEEDS if f.country}
    assert known - with_news == set()
    assert len({f.key for f in FEEDS}) == len(FEEDS)
    # words that are also something else are left out: the US state, a first name
    assert "georgia" not in feed_spec("news_google_geo_honey").country_words
    assert "jordan" not in feed_spec("news_google_jor_honey").country_words


def test_a_world_search_keeps_the_items_about_its_country(db, run_with_routes):
    spec = feed_spec("news_google_jam_honey")
    body = _rss(
        _item("Jamaican honey exports to Canada rise", "Caribbean Business", 2),                      # named by its adjective
        _item("Portland bee farmers lose big after failed April honey flow", "Jamaica Observer", 3),   # a paper of the country
        _item("Bees starving in disastrous year for French honey", "Jamaica Gleaner", 4),             # about France
        _item("$1 billion Honey Bun expansion targets export growth", "Jamaica Gleaner", 5),          # a bakery
        _item("Honey Jamaica Suppliers, Trade & Prices | Market Overview 2026", "Tridge", 6),         # a directory page
        _item("Honey production in peril after the storm", "The Daily Planet", 7),                    # names no country
        _item("Big increase in Jamaican honey production expected", "Radio Jamaica News", 800),       # too old
    )
    res = run_with_routes(spec.key, {spec.url: (200, body, "application/rss+xml")})
    assert res["new"] == 2, res
    titles = {a.title: a for a in db.scalars(select(NewsArticle))}
    assert set(titles) == {"Jamaican honey exports to Canada rise",
                           "Portland bee farmers lose big after failed April honey flow"}
    assert all("JAM" in a.countries for a in titles.values())
    assert titles["Portland bee farmers lose big after failed April honey flow"].publisher == "Jamaica Observer"


def test_a_spanish_and_a_french_search_tag_their_country(db, run_with_routes):
    cu = feed_spec("news_google_cub_honey")
    body = _rss(_item("Empresa cubana impulsa productos derivados de la miel en el mercado chino", "CGTN Español", 12),
                _item("Luna de miel en La Habana: los mejores hoteles de Cuba", "Viajes Hoy", 13))
    assert run_with_routes(cu.key, {cu.url: (200, body, "application/rss+xml")})["new"] == 1
    cd = feed_spec("news_google_cod_honey")
    body = _rss(_item("Hausse de 11 % du prix de cinq litres de miel pur à Kinshasa", "ACP", 22),
                _item("Lune de miel à Kinshasa pour le couple présidentiel", "Actu People", 23))
    assert run_with_routes(cd.key, {cd.url: (200, body, "application/rss+xml")})["new"] == 1
    by_lang = {a.language: a for a in db.scalars(select(NewsArticle))}
    assert "CUB" in by_lang["es"].countries and "COD" in by_lang["fr"].countries


def test_the_outlet_s_web_address_says_which_country_it_is_from(db, run_with_routes):
    """Real headlines of 23 Dec 2026: most New Zealand papers do not name their own country, and a search
    in Serbian also finds the papers of Montenegro."""
    nz = feed_spec("news_google_nzl_honey")
    body = _rss(
        _item("Honey prices sweeten the deal for beekeepers in Central Otago", "ODT", 40, "https://www.odt.co.nz"),
        _item("Honey prices sweeten the deal for beekeepers", "Some Blog", 41, "https://blog.example.com"),
        _item("Bees starving in disastrous year for French honey", "RNZ", 42, "https://www.rnz.co.nz"),
        _item("Woolworths pulls Airborne Manuka Honey from shelves", "Yahoo News Australia", 21, "https://au.news.yahoo.com"))
    assert run_with_routes(nz.key, {nz.url: (200, body, "application/rss+xml")})["new"] == 2
    rs = feed_spec("news_google_rs_med")
    body = _rss(
        _item("Pogon „Naš med” nudi od 4,8 do 5 evra za kilogram bagremovog meda", "Energetski Portal", 20,
              "https://energetskiportal.rs"),
        _item("Pčelari Dnevnom centru darovali med", "Radio televizija Nikšić", 75, "https://rtnk.me"),
        _item("Industrijski med sve veći problem za pčelare", "A1 TV Novi Pazar", 78, "https://a1tv.net"))
    assert run_with_routes(rs.key, {rs.url: (200, body, "application/rss+xml")})["new"] == 3
    by_publisher = {a.publisher: a for a in db.scalars(select(NewsArticle))}
    assert {p: a.countries for p, a in by_publisher.items()} == {
        "ODT": ["NZL"], "Yahoo News Australia": ["NZL"], "Energetski Portal": ["SRB"],
        "Radio televizija Nikšić": ["MNE"], "A1 TV Novi Pazar": ["SRB"]}


def test_outlet_country_reads_the_domain():
    found = {u: news_feeds._outlet_country(u) for u in (
        "https://www.rnz.co.nz", "https://jurnal.md", "https://www.bbc.co.uk", "https://eltiempo.com.co", "https://dan.co.me",
        "https://www.nezavisne.com", "https://x.co", "https://news.tv", "https://agri.eu", "https://localhost", "", None)}
    assert list(found.values()) == ["NZL", "MDA", "GBR", "COL", "MNE"] + [None] * 7


def test_the_national_press_prices_harvests_and_frauds_are_recognised():
    """Real headlines of 23 Dec 2026 in the languages searched since that day."""
    for lang, title, topic in (
            ("bg", "Мед се изкупува за 1,80–2,15 евро/кг при себестойност 2,80–3,10 евро/кг", "prices"),
            ("sr", "Pogon „Naš med” nudi od 4,8 do 5 evra za kilogram bagremovog meda", "prices"),
            ("sr", "Pogon \"Naš med\" otkupljuje nove količine, evo i po kojoj ceni", "prices"),
            ("sk", "Medu môže byť budúci rok menej a ceny môžu stúpnuť", "prices"),
            ("ro", "Criză profundă în apicultură: prăbușirea prețurilor la miere", "prices"),
            ("sk", "Včely hynú vo veľkom, produkcia medu výrazne klesne", "production"),
            ("ro", "Producția de miere crește, iar Japonia investește în dezvoltarea sectorului", "production"),
            ("lt", "Bitininkai pradėjo medkopį: derlius menkas, rinką spaudžia klastotės", "adulteration"),
            ("bg", "Климатът и фалшивият мед – двоен натиск върху пчеларството", "adulteration"),
            ("sr", "Pčelari otkrili kako da prepoznate lažni med", "adulteration"),
            ("no", "Norges Birøkterlag om honningjuks: – Ingen liker å bli lurt", "adulteration"),
            ("ro", "Republica Moldova va exporta 700 de tone de miere în Italia până în aprilie 2027", "trade"),
            ("bg", "Износът на гръцки мед скочи с 10.5%, България е в топ 5 пазари", "trade")):
        found = ns.analyse(title, language=lang)
        assert found.is_honey and topic in found.topics, (title, found.topics)


def test_bulgarian_copper_is_not_honey():
    """"Мед" is both: a mining or metal-market story counts only when it names bees or beekeepers."""
    for title in ("12 сондажни машини вече проучват новото находище на злато и мед край Челопеч",
                  "\"Елаците-Мед\" планира мащабни инвестиции и добив на 190 млн. тона руди до 2041 г.",
                  "Цена на медта днес и инвестиране в мед: фючърси"):
        assert not ns.is_honey_related(title, language="bg"), title
    for title in ("Мед има, но реализация на пазара - не: Защо са недоволни производителите",
                  "Пчелари алармират: рудник край кошерите застрашава добива на мед"):
        assert ns.is_honey_related(title, language="bg"), title


def test_mentions_matches_whole_words_without_accents_or_case():
    assert ns.mentions("Omani honey, turmeric exhibition opens in Salalah", ("oman", "omani"))
    assert ns.mentions("Miel: la República Dominicana exporta más", ("republica dominicana",))
    assert not ns.mentions("Romanian honey exports", ("oman", "omani"))
    assert not ns.mentions(None, ("oman",)) and not ns.mentions("Oman", ())


def test_not_honey_news_flavoured_drinks_a_bakery_a_tomb_and_a_honeymoon():
    for title, lang in (("Sunmai stops selling honey beer in glass bottles in Taiwan after price protest", "en"),
                        ("Coca-Cola Cambodia brews local pride with Jasmine Lychee Honey Tea", "en"),
                        ("Fuse Tea Launches a New Flavor: Green Tea with Lemon and Honey in Uzbekistan", "en"),
                        ("McDonald's summer menu: new hot honey, ranch and Korean BBQ dips", "en"),
                        ("Honey Bun profit falls four-fifths despite higher sales", "en"),
                        ("Scientists found 3,000-year-old honey in Egyptian tombs, and it was still edible", "en"),
                        ("Hondureño tomó \"miel del amor\" y muere en hospital de Danlí", "es"),
                        ("Lua de mel em Luanda: os melhores hotéis", "pt"),
                        ("Lune de miel à Dakar", "fr"),
                        ("Des lunes de miel, suivies de coups, de menaces et d'appels fantômes", "fr"),
                        ("Mel Lisboa dá vida a Rita Lee nos palcos de Lisboa", "pt")):
        assert not ns.is_honey_related(title, language=lang), title
    for title, lang in (("Tea farmers in Kenya turn to honey production", "en"),
                        ("Oman's honey production tops 934,000 kgs in 2025", "en"),
                        ("Miel en Tunisie : jusqu'à 150 dinars le kilo", "fr"),
                        ("Mel de Angola chega ao mercado europeu", "pt")):
        assert ns.is_honey_related(title, language=lang), title
    assert ns.is_shop_listing("Honey in Saudi Arabia Trade", "The Observatory of Economic Complexity")
    assert ns.is_shop_listing("Honey Malawi Suppliers, Trade & Prices | Market Overview 2026", "Tridge")
    assert not ns.is_shop_listing("Oman honey output nears one million kilogrammes", "Oman Observer")


def test_google_searches_are_spaced_out(monkeypatch):
    clock = {"t": 1000.0}
    waits: list[float] = []

    def sleep(seconds):
        waits.append(round(seconds, 2))
        clock["t"] += seconds

    monkeypatch.setattr(news_feeds.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(news_feeds.time, "sleep", sleep)
    monkeypatch.setattr(news_feeds, "_google_last", None)
    news_feeds._google_pause()                 # the first search goes at once
    clock["t"] += 1.0
    news_feeds._google_pause()                 # one second later: waits for the rest of the gap
    clock["t"] += news_feeds.GOOGLE_MIN_GAP_S + 5
    news_feeds._google_pause()                 # long after: no wait
    assert waits == [news_feeds.GOOGLE_MIN_GAP_S - 1.0]

"""What a news search returns that is not news: adverts and price lists, things that are only called
honey, old stories dated the day their newspaper moved its archive. Every headline is a real answer of
the searches of 23 Dec 2026."""
from __future__ import annotations

from datetime import datetime, timedelta
from email.utils import format_datetime

import pytest
from sqlalchemy import select

from paladex.collectors.news_feeds import feed_spec
from paladex.models import (
    AlertEvent,
    AlertRule,
    AppSetting,
    NewsArticle,
    Source,
    utcnow,
)
from paladex.services import news as ns

GOOGLE = "https://news.google.com/rss/articles/"
MOVED = datetime(2026, 6, 4, 7)          # the day Uganda's Daily Monitor moved its archive


def _source(db, key: str) -> Source:
    return db.scalars(select(Source).where(Source.key == key)).one()


def _store(db, source: str, title: str, outlet: str, n: int, *, lang: str = "en", when: datetime | None = None,
           url: str | None = None, dup: NewsArticle | None = None, countries: list | None = None) -> NewsArticle:
    """An article as an earlier version stored it (no filter)."""
    a = NewsArticle(source_id=_source(db, source).id, url=url or f"{GOOGLE}CBW{n}", canonical_url=url or f"{GOOGLE}CBW{n}",
                    title=title, title_norm=ns.normalise_title(title), publisher=outlet, language=lang,
                    published_at=when or utcnow() - timedelta(days=n), collected_at=utcnow(), countries=countries,
                    relevance_score=40, duplicate_of_id=dup.id if dup else None, duplicate_count=0, is_demo=False)
    if dup:
        dup.duplicate_count += 1
    db.add(a)
    db.flush()
    return a


@pytest.mark.parametrize("title,outlet", [
    ("NAS MED MED CVETNI 250G cene", "Eponuda.com"),
    ("Med i pčelinji proizvodi prodaja (03-4030749)", "Oglasi.rs"),
    ("Suncokretov med", "Halo Oglasi"),
    ("Vrcaljka za med", "KupujemProdajem"),
    ("IgE specifična antitela na med (f247) cena u gradu Vršac – uporedite laboratorije", "medicena.rs"),
    ("Dr sci. med. Violeta Pavlović — Bolnica Colić, Beograd", "Aesthetic Serbia"),
    ('Aluminijumske felne BORBET MED 17" 5 x 112', "www.polovniautomobili.com"),
    ("Balea Kremasti gel za tuširanje med i mleko, 50 ml", "dm Srbija"),
])
def test_serbian_adverts_price_lists_and_clinics_are_not_news(title, outlet):
    assert ns.is_honey_related(title, language="sr") and ns.is_shop_listing(title, outlet, "sr")


@pytest.mark.parametrize("title", [
    "Pogon „Naš med” nudi od 4,8 do 5 evra za kilogram bagremovog meda",
    "Pogon Naš med traži dodatne količine meda po ceni većoj od tržišne",
    'Pogon "Naš med" otkupljuje nove količine, evo i po kojoj ceni',
    "Srpski med krenuo put Kine, izvoz povećava cenu za 50 odsto",
    "Koliko košta med na severu Bačke: Razlika između otkupne i maloprodajne cene",
    "Subotički pčelari prodaju med za pomoć Bariču",
    "Pčelinje zajednice pred zimom: Na šta pčelari treba da obrate pažnju",
    "Цена меда расте, пчелари задовољни",
])
def test_serbian_stories_stay(title):
    assert ns.is_honey_related(title, language="sr") and not ns.is_shop_listing(title, "Agroklub.rs", "sr")


@pytest.mark.parametrize("title,outlet,lang", [
    ("Guerlain KissKiss Honey-Infused Intense Lipstick Thailand", "Care to Beauty", "en"),
    ("Buy Healthy & Happy Dry Mango Thai Honey Signature 1 kg", "Thrifty Foods", "en"),
    ("Thai Longan Blossom Honey, 250 g | Chiang Mai", "The Honey Colony", "en"),
    ("LONGAN CIDER WITH HONEY DRINK", "ค้นหาผลิตภัณฑ์ฮาลาลไทย", "en"),
    ("ส่งออกน้ำผึ้ง", "Postjung.com", "th"),
    ("Ethiopia's Honey Market Report 2026 - Prices, Size, Forecast, and Companies", "IndexBox", "en"),
    ("GALERIE: Bude letos více medu? Včelaři dobré zprávy nemají | FOTO 4", "Blesk.cz", "cs"),
    ("Včelaři bojují s nebezpečným škůdcem. Platí na něj vykuřování – fotogalerie", "Hradecká Drbna", "cs"),
])
def test_products_market_studies_and_photo_galleries_are_not_news(title, outlet, lang):
    assert ns.is_shop_listing(title, outlet, lang)


@pytest.mark.parametrize("title,outlet,lang", [
    ("Kenya moves to unlock honey export markets as production falls short", "Daily Nation", "en"),
    ("Cena medu na Slovensku rastie, včelári hlásia slabý rok", "Pravda", "sk"),
    ("Republica Moldova va exporta 700 de tone de miere în Italia", "Agrobiznes", "ro"),
    ("Tanzania eyes export growth as honey production increases", "The Citizen", "en"),
    ("Consumers buy less honey as prices climb 20 per cent", "RNZ", "en"),
])
def test_stories_of_other_countries_stay(title, outlet, lang):
    assert ns.is_honey_related(title, language=lang) and not ns.is_shop_listing(title, outlet, lang)


def test_things_only_called_honey():
    for title, lang in (("Elevating the status of the honey banana region.", "en"),
                        ("[Photo] Taiwanese honey apples \"take root\" in the orchards of Cam Lac.", "en"),
                        ("Chinese Honey kumquat break into the Middle East amid rising demand", "en"),
                        ("Thai Golden Honey longan builds a niche as a sweeter, crunchier variety", "en"),
                        ("WhistlePig's Newest Boss Hog Finishes Rye Whiskey With Egyptian Black Honey", "en"),
                        ("Taiwan's Honey Hope Honesty Enterprise Sees Record Quarter", "en"),
                        ("Judite Canha Fernandes vence Prémio Oceanos 2026 com “O Mel sem Abelhas”", "pt"),
                        ("น้ำผึ้ง ณัฐริกา เปิดใจนุ่งชุดว่ายน้ำ เล่านาทีผายปอดหนูในตลาดจตุจักร", "th")):
        assert not ns.is_honey_related(title, language=lang), title
    for title, lang in (("Why Ireland's Native Black Honey Bee Matters", "en"),           # a bee, not molasses
                        ("Longan honey exports from Thailand rise", "en"),
                        ("Banana pests, disease affect honey production in Ankole", "en"),
                        ("ราคาน้ำผึ้งไทยส่งออกปรับขึ้น", "th")):
        assert ns.is_honey_related(title, language=lang), title


def test_pollen_is_not_poland():
    for title in ("La apicultura, más allá de la miel: el polen toma fuerza para diversificar la producción",
                  "Panetones con cacao, miel y polen serán protagonistas en feria navideña",
                  "Polen de abeja: beneficios y precios"):
        assert "POL" not in ns.tag_countries(title), title
    for title in ("Honig aus Polen wird teurer", "Honey Madness Cup i Kraków, Polen", "Miel polonesa: Polonia exporta más",
                  "Miele polacco in Italia"):
        assert "POL" in ns.tag_countries(title), title


def test_the_day_an_archive_moved_is_not_the_date_of_its_stories():
    other = datetime(2026, 6, 12, 7)
    # known moves: one story is enough
    assert ns.archive_moves([("The Citizen", datetime(2026, 6, 6, 7)), ("The Citizen", other)]) == {
        ("The Citizen", datetime(2026, 6, 6, 7))}
    # unknown ones: many stories of a paper at the same instant; the four of a monthly issue are fine
    issue = [("Apiarist's Advocate", datetime(2026, 8, 1, 7))] * 4
    assert ns.archive_moves(issue) == set()
    assert ns.archive_moves(issue + [("Some Herald", other)] * 6) == {("Some Herald", other)}
    assert ns.archive_moves([(None, other)] * 9 + [("Some Herald", None)] * 9) == set()     # nothing to compare


def _rss(lang: str, *items: tuple[str, str, datetime]) -> bytes:
    body = "".join(
        f"<item><title>{t} - {outlet}</title><link>{GOOGLE}CBX{lang}{i}</link><pubDate>"
        f"{format_datetime(when).replace('-0000', 'GMT')}</pubDate><source url=\"https://o{i}.example\">{outlet}</source></item>"
        for i, (t, outlet, when) in enumerate(items))
    return (f"<?xml version=\"1.0\" encoding=\"UTF-8\"?><rss version=\"2.0\"><channel><title>g</title>"
            f"<language>{lang}</language>{body}</channel></rss>").encode()


def test_a_search_leaves_out_adverts_and_redated_stories(db, run_with_routes):
    now = utcnow().replace(microsecond=0)
    rs = feed_spec("news_google_rs_med")
    body = _rss("sr", ("Pogon „Naš med” nudi od 4,8 do 5 evra za kilogram bagremovog meda", "Energetski Portal", now - timedelta(days=20)),
                ("Bagremov med", "Halo Oglasi", now - timedelta(days=3)), ("Med Petrović", "Maslina.rs", now - timedelta(days=5)))
    assert run_with_routes(rs.key, {rs.url: (200, body, "application/rss+xml")})["new"] == 1
    ug = feed_spec("news_google_uga_honey")
    old = now - timedelta(days=60)
    body = _rss("en", ("Uganda honey exports to the EU resume", "New Vision", now - timedelta(days=9)),
                *((t, "The Herald", old) for t in (
                    "Uganda produces 4,000 metric tonnes of honey per annum", "Fake honey killing Uganda's market",
                    "Uganda's honey sector growing despite challenges", "Uganda honey producers shun EU over conditions",
                    "Uganda: Lango region to hold first honey expo", "Uganda honey factory nears completion")))
    assert run_with_routes(ug.key, {ug.url: (200, body, "application/rss+xml")})["new"] == 1
    assert {a.title for a in db.scalars(select(NewsArticle))} == {
        "Pogon „Naš med” nudi od 4,8 do 5 evra za kilogram bagremovog meda", "Uganda honey exports to the EU resume"}


# 23 Dec 2026: the headline that mattered most to an Italian importer that week was three points short of the
# first page, where "Turkey exports honey…" and "a teacher in Vietnam turns to bees" were
MOLDOVA = "Republica Moldova va exporta 700 de tone de miere în Italia până în aprilie 2027"


def test_a_deal_with_italy_counts_like_one_with_an_origin_of_interest():
    def score(title, lang="en", **kw):
        return ns.analyse(title, language=lang, **kw).score
    assert score(MOLDOVA, "ro") == score("Moldova will export 700 tonnes of honey to Turkey") >= 60
    # the feed's own country is enough for the other side, not for the market
    assert score("Apicultorii vor exporta 700 de tone de miere în Italia", "ro", home_country="MDA") >= 60
    assert score("Esporteremo 700 tonnellate di miele", "it", home_country="ITA") < 60
    assert score("Esportazioni di miele: la Moldavia cresce", "it", home_country="ITA") < 60
    # Italy alone, or Italy named in a story that is not about trade, count as before
    assert score("Il miele italiano: esportazioni in crescita", "it") == score("Exports of honey are growing") + 5
    assert score("Italian and Moldovan beekeepers meet at the honey festival") < 60


def test_stored_headlines_are_judged_again_once(db):
    db.execute(AppSetting.__table__.delete().where(AppSetting.key == ns.RULES_SETTING))
    good = _store(db, "news_google_uga_honey", "Uganda honey exports to the EU resume", "New Vision", 1)
    advert = _store(db, "news_google_rs_med", "Bagremov med", "Halo Oglasi", 2, lang="sr")
    old = _store(db, "news_google_uga_honey", "Bees will give honey and money", "Daily Monitor", 3, when=MOVED)
    # the same old story in two papers that dated it properly: the first of them takes its place
    second = _store(db, "news_google_ken_honey", "Bees give honey and money", "The Standard", 4, dup=old)
    third = _store(db, "news_google_tza_honey", "Bees will give honey, money", "The Star", 5, dup=old)
    # an old story counted as a copy of a good one
    copy = _store(db, "news_google_uga_honey", "Uganda honey exports to EU resume", "Daily Monitor", 6, when=MOVED, dup=good)
    # what a newspaper publishes itself is not touched, whatever its title
    direct = _store(db, "news_bee_culture", "Honey bananas", "Bee Culture", 7, url="https://beeculture.example/x")
    pollen = _store(db, "news_ar_infocampo_miel", "La miel y el polen toman fuerza", "Infocampo", 8, lang="es",
                    url="https://infocampo.example/x", countries=["POL", "ARG"])
    # stored with the score of an earlier rule
    deal = _store(db, "news_google_mda_honey", MOLDOVA, "AGRO TV Moldova", 10, lang="ro", countries=["MDA", "ITA"])
    rule = AlertRule(name="Notizie", alert_type="news", params={})
    db.add(rule)
    db.flush()
    for a in (good, advert):
        db.add(AlertEvent(rule_id=rule.id, dedup_key=f"news:{a.id}", title_it=a.title, title_en=a.title, ref_type="news", ref_id=a.id))
    db.flush()
    gone = {advert.id, old.id, copy.id}

    assert ns.recheck_stored(db) == 3
    db.expire_all()
    left = {a.id: a for a in db.scalars(select(NewsArticle))}
    assert set(left) == {good.id, second.id, third.id, direct.id, pollen.id, deal.id} and not gone & set(left)
    assert (left[deal.id].relevance_score, left[deal.id].topics) == (72, ["trade"])
    assert left[deal.id].relevance_reason == "topics=trade; markets=ITA; bulk"
    assert (left[second.id].duplicate_of_id, left[second.id].duplicate_count) == (None, 1)
    assert left[third.id].duplicate_of_id == second.id
    assert left[good.id].duplicate_count == 0
    assert left[pollen.id].countries == ["ARG"] and "origins=ARG" in left[pollen.id].relevance_reason
    assert [e.ref_id for e in db.scalars(select(AlertEvent))] == [good.id]

    # judged once per version of the rules, not at every start
    later = _store(db, "news_google_rs_med", "Lipov med", "Halo Oglasi", 9, lang="sr")
    assert ns.recheck_stored(db) == 0 and db.get(NewsArticle, later.id) is not None


def test_a_story_in_chinese_about_other_countries_is_not_china_s(db):
    """23 Dec 2026: 13 of the 26 stories from the search in Chinese were the news of Chile, New Zealand, Myanmar..."""
    def countries(title: str, home: str = "CHN", lang: str = "zh") -> list[str]:
        return ns.analyse(title, language=lang, home_country=home).countries

    assert countries("厄尔尼诺威胁智利蜜蜂：死亡率上升，蜂蜜生产令人担忧") == ["CHL"]
    assert countries("日本成最大买家 缅甸蜂蜜出口市场格局披露") == ["JPN", "MMR"]
    assert countries("阿根廷蜂蜜企业盛赞中国进博会组织水平 看好对华出口") == ["ARG", "CHN"]
    assert countries("橙香飘海外，独山蜂蜜脐橙拓宽外销路") == ["CHN"]                # names no country: home news
    # in a language of one country the paper's own stays: its market is what the story is about
    assert countries("Miód z Ukrainy zalewa rynek", "POL", "pl") == ["UKR", "POL"]

    wrong = _store(db, "news_google_cn_fengmi", "新西兰全国召回三批次麦卢卡蜂蜜", "SKYKIWI", 1, lang="zh")
    wrong.countries = ["NZL", "CHN"]
    right = _store(db, "news_pl_agronews_miod", "Miód z Ukrainy zalewa rynek", "Farmer.pl", 2, lang="pl")
    right.countries = ["UKR", "POL"]
    db.commit()
    ns.recheck_stored(db, force=True)
    assert (wrong.countries, right.countries) == (["NZL"], ["UKR", "POL"])

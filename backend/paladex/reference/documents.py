"""What an official document is called, who issued it and where it stands, in Italian and in English.

The interface shows the same kinds and issuers, capitalised: `doc.*` and `issuer.*` in
frontend/src/i18n/common.ts (tests/test_documents.py compares the two lists)."""
from __future__ import annotations

from .countries import country_name, lookup_iso3

# Every kind the readers give: `eu_doc_type` and `fr_doc_type` (collectors/regulation.py), `doc_type_for`
# (collectors/official_watchers.py), the food alerts of collectors/eu.py; and import alerts.
DOC_TYPES: dict[str, tuple[str, str]] = {
    "regulation": ("regolamento", "regulation"),
    "directive": ("direttiva", "directive"),
    "decision": ("decisione", "decision"),
    "recommendation": ("raccomandazione", "recommendation"),
    "act": ("atto", "act"),
    "agreement": ("accordo", "agreement"),
    "proposal": ("proposta della Commissione", "Commission proposal"),
    "antidumping": ("antidumping", "anti-dumping"),
    "tariff": ("dazi (atto presidenziale)", "tariffs (presidential document)"),
    "rule": ("norma definitiva", "final rule"),
    "proposed_rule": ("proposta di norma", "proposed rule"),
    "notice": ("avviso", "notice"),
    "food_safety_notification": ("allerta alimentare RASFF", "RASFF food alert"),
    "import_alert": ("allerta all'importazione", "import alert"),
    "residue_alert": ("allerta residui", "residue alert"),
    "export_rule": ("regola per l'esportazione", "export rule"),
    "price_floor": ("prezzo minimo all'esportazione", "minimum export price"),
}
# `jurisdiction` is a country's two-letter code or EU. Short names; the other countries go by their own.
ISSUERS: dict[str, tuple[str, str]] = {"EU": ("UE", "EU"), "US": ("USA", "US")}

STATUSES: dict[str, tuple[str, str]] = {
    "in_force": ("in vigore", "in force"),
    "no_longer_in_force": ("non più in vigore", "no longer in force"),
    "corrigendum": ("rettifica", "corrigendum"),
    "proposed": ("proposta", "proposed"),
    "final": ("definitiva", "final"),
    # RASFF: the kind of notification, then the risk ("border rejection / serious")
    "alert": ("allerta", "alert"),
    "info (attention)": ("informazione per attenzione", "information for attention"),
    "info (follow-up)": ("informazione per follow-up", "information for follow-up"),
    "border rejection": ("respingimento alla frontiera", "border rejection"),
    "serious": ("rischio grave", "serious risk"),
    "potentially serious": ("rischio potenzialmente grave", "potentially serious risk"),
    "potential risk": ("rischio potenziale", "potential risk"),
    "not serious": ("rischio non grave", "risk not serious"),
    "no risk": ("nessun rischio", "no risk"),
    "undecided": ("rischio da valutare", "risk undecided"),
}


def _name(names: dict[str, tuple[str, str]], key: str, lang: str) -> str:
    return names[key][lang != "it"] if key in names else key.replace("_", " ")


def doc_type_name(kind: str, lang: str) -> str:
    return _name(DOC_TYPES, kind, lang)


def status_name(status: str, lang: str) -> str:
    return ", ".join(_name(STATUSES, part, lang) for part in status.split(" / "))


def issuer_name(code: str, lang: str) -> str:
    iso3 = None if code in ISSUERS else lookup_iso3(code)
    return country_name(iso3, lang) if iso3 else _name(ISSUERS, code, lang)

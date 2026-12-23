"""Every kind of official document has a name in Italian and English, the same in the interface as in the
alerts and the assistant (23 Dec 2026: the regulations page had no name for three kinds, the assistant for five)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from paladex.collectors import official_watchers, regulation
from paladex.reference.documents import DOC_TYPES, ISSUERS, doc_type_name, issuer_name, status_name

COMMON_TS = Path(__file__).resolve().parents[2] / "frontend" / "src" / "i18n" / "common.ts"


def interface_names(prefix: str) -> dict[str, tuple[str, ...]]:
    """`doc.act` -> ("Atto", "Act"): the Italian text, then the English one."""
    names: dict[str, tuple[str, ...]] = {}
    for key, text in re.findall(rf"^    '{prefix}\.(\w+)': '(.*)',$", COMMON_TS.read_text("utf-8"), re.M):
        names[key] = (*names.get(key, ()), text.replace("’", "'"))
    return names


def test_every_kind_the_readers_give_has_a_name():
    given = {"food_safety_notification", "tariff", "antidumping", *regulation._FR_TYPE_TO_DOC_TYPE.values()}
    for celex in ("32026R0001", "32026L0001", "32026D2543", "32026H0001", "32026X0001", "22026D0001", "22026A0001", "52026PC0001"):
        given.add(regulation.eu_doc_type(regulation.parse_celex(celex)))
    given |= {official_watchers.doc_type_for(topics, normative=law)
              for topics in ([], ["mep"], ["eu_listing"], ["residues"], ["export"]) for law in (True, False)}
    assert given <= DOC_TYPES.keys()


def test_the_interface_uses_the_same_names():
    def capitalised(names: dict) -> dict:
        return {k: tuple(n[0].upper() + n[1:] for n in both) for k, both in names.items()}

    assert interface_names("doc") == capitalised(DOC_TYPES)
    assert interface_names("issuer") == ISSUERS


@pytest.mark.parametrize("code, it, en", [("EU", "UE", "EU"), ("US", "USA", "US"), ("BR", "Brasile", "Brazil"), ("??", "??", "??")])
def test_who_issued_it(code, it, en):
    assert (issuer_name(code, "it"), issuer_name(code, "en")) == (it, en)


@pytest.mark.parametrize("status, it, en", [
    ("in_force", "in vigore", "in force"),
    ("border rejection / serious", "respingimento alla frontiera, rischio grave", "border rejection, serious risk"),
    ("info (follow-up) / undecided", "informazione per follow-up, rischio da valutare", "information for follow-up, risk undecided"),
])
def test_where_it_stands(status, it, en):
    assert (status_name(status, "it"), status_name(status, "en")) == (it, en)


def test_a_word_never_seen_before_is_still_readable():
    assert doc_type_name("new_kind", "it") == "new kind"
    assert status_name("new_state / serious", "it") == "new state, rischio grave"

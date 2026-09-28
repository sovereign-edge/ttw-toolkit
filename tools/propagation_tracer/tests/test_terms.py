"""Term storage, OpenCC pairing, Wikidata parsing from fixture JSON, entity maps and
cross-language relevance. No network."""

from __future__ import annotations

from pathlib import Path

import pytest
from ttw_trace.claims import Claim, Entity
from ttw_trace.core import MIGRATIONS
from ttw_trace.crosslang import assess_crosslang, forms_for, with_outlets
from ttw_trace.terms import TermStore, script_fits
from ttw_trace.wikidata import (
    Wikidata,
    entities_url,
    parse_entities,
    parse_search,
    search_url,
)

from ttw_core import store
from ttw_core.testing import json_response, make_fetcher

FIXTURES = Path(__file__).parent / "fixtures"
CNN = "https://www.cnn.com/2026/09/18/politics/us-military-ai-false-intelligence-china-ship"


def fx(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


@pytest.fixture
def terms(tmp_path):
    conn = store.connect(tmp_path / "ttw.db")
    store.migrate(conn, [MIGRATIONS])
    conn.execute(
        "INSERT INTO trace_cases(slug, origin_url, created_at) VALUES ('c', ?, '2026-09-27T00:00:00Z')",
        (CNN,),
    )
    conn.commit()
    yield TermStore(conn, "trace_terms", 1)
    conn.close()


def test_add_list_remove_and_validation(terms):
    row, created = terms.add("ru", "  китайское   судно ", entity="chinese ship")
    assert created and row["term"] == "китайское судно" and row["lang"] == "ru"
    assert row["approved"] == 1 and row["source"] == "manual" and row["entity"] == "chinese ship"
    again, created = terms.add("ru", "китайское судно")
    assert not created and again["id"] == row["id"]
    sug, _ = terms.add("ru", "Пентагон", source="wikidata", wikidata_id="Q11209")
    assert sug["approved"] == 0 and sug["wikidata_id"] == "Q11209"
    assert [r["term"] for r in terms.list(lang="ru")] == ["китайское судно", "Пентагон"]
    assert terms.approved("ru") == ["китайское судно"]
    assert terms.approve(sug["id"])["approved"] == 1
    removed = terms.remove(sug["id"])
    assert removed["approved"] == 0 and removed["removed_at"]
    assert [r["term"] for r in terms.list(lang="ru")] == ["китайское судно"]
    assert len(terms.list(lang="ru", include_removed=True)) == 2  # the rejection is kept
    assert terms.counts()["ru"] == {"approved": 1, "pending": 0, "removed": 1}
    # a manual add of a removed term brings it back
    back, created = terms.add("ru", "Пентагон")
    assert not created and back["approved"] == 1 and back["removed_at"] is None
    for bad in (("", "x"), ("ru", " "), ("ru", "中国船只"), ("zh-Hans", "судно")):
        with pytest.raises(ValueError):
            terms.add(*bad)
    with pytest.raises(ValueError):
        terms.add("ru", "судно", source="guess")
    with pytest.raises(ValueError):
        terms.add("ru", "судно", kind="rumour")
    with pytest.raises(LookupError):
        terms.approve(999)
    with pytest.raises(ValueError):
        TermStore(terms.conn, "captures", 1)
    assert script_fits("zh-Hant", "CNN") and script_fits("ru", "CNN") and script_fits("en", "x")


def test_language_aliases_are_normalised(terms):
    assert terms.add("zh-CN", "核材料")[0]["lang"] == "zh-Hans"
    assert terms.add("zh-TW", "特種作戰司令部")[0]["lang"] == "zh-Hant"
    assert terms.add("zh", "登船")[0]["lang"] == "zh-Hans"


def test_opencc_pairing(terms):
    row, _ = terms.add("zh-Hans", "中国船只", entity="chinese ship")
    hant = terms.list(lang="zh-Hant")
    assert [(r["term"], r["source"], r["approved"], r["entity"]) for r in hant] == [
        ("中國船隻", "opencc", 1, "chinese ship")
    ]
    assert "converted from zh-Hans term" in hant[0]["note"]
    # Taiwan vocabulary: two Traditional forms for one Simplified term
    terms.add("zh-Hans", "人工智能")
    assert {"人工智能", "人工智慧"} <= set(terms.approved("zh-Hant"))
    # and the reverse direction
    terms.add("zh-Hant", "特種作戰司令部")
    assert "特种作战司令部" in terms.approved("zh-Hans")
    # a term identical in both scripts is stored once per language
    terms.add("zh-Hans", "登船")
    assert terms.approved("zh-Hant").count("登船") == 1
    # a suggestion is paired only when approved
    sug, _ = terms.add("zh-Hans", "五角大楼", source="wikidata", wikidata_id="Q11209")
    assert "五角大樓" not in [r["term"] for r in terms.list(lang="zh-Hant")]
    terms.approve(sug["id"])
    paired = [r for r in terms.list(lang="zh-Hant") if r["term"] == "五角大樓"]
    assert paired and paired[0]["wikidata_id"] == "Q11209" and paired[0]["source"] == "opencc"
    m = terms.entity_map()
    assert m["chinese ship"] == {"zh-Hans": ["中国船只"], "zh-Hant": ["中國船隻"]}
    assert set(m["人工智能"]["zh-Hant"]) == {"人工智能", "人工智慧"}


def test_wikidata_parsing_from_fixtures():
    items, err = parse_search(fx("wikidata_search_pentagon.json"))
    assert err is None and [i.id for i in items] == ["Q18435290", "Q11209", "Q11208"]
    assert items[0].description.startswith("inner city of Brussels")  # the wrong match is first
    assert items[1].match == "Pentagon"
    assert parse_search(fx("wikidata_search_empty.json")) == ([], None)
    assert parse_search(b"<html>")[1] == "response is not JSON"
    assert parse_search(fx("wikidata_error.json"))[1].startswith("ratelimited:")
    found, err = parse_entities(fx("wikidata_entities.json"))
    assert err is None and [x.id for x in found] == ["Q18435290", "Q11209", "Q148"]
    dod = found[1]
    assert dod.english == "United States Department of Defense"
    assert dod.forms["ru"] == ["Министерство обороны США", "Пентагон", "Минобороны США"]
    assert dod.forms["zh-Hans"] == ["美国国防部", "五角大楼"]
    assert dod.forms["zh-Hant"] == ["美國國防部", "五角大廈"]
    china = found[2]
    # a plain zh label is filed by the script its characters decide; the other script
    # follows from OpenCC pairing once a person approves the term
    assert china.forms["zh-Hans"] == ["中华人民共和国", "中国", "大陆"]
    assert "zh-Hant" not in china.forms and china.forms["ru"] == ["Китай", "КНР"]
    assert "wbsearchentities" in search_url("pentagon") and "search=pentagon" in search_url(
        "pentagon"
    )
    assert "ids=Q1%7CQ2" in entities_url(["Q1", "Q2"]) and "zh-hant" in entities_url(["Q1"])


def _claims() -> list[Claim]:
    def ent(label, text, norm):
        return Entity(label=label, text=text, norm=norm)

    return [
        Claim(
            1,
            "The Pentagon and China.",
            [ent("ORG", "Pentagon", "pentagon"), ent("GPE", "China", "china")],
        ),
        Claim(
            2,
            "China again, four sources.",
            [ent("GPE", "Chinese", "china"), ent("CARDINAL", "four", "4")],
        ),
        Claim(3, "Zzzz.", [ent("ORG", "Zzzz", "zzzz")]),
    ]


def test_suggest_from_aliases_and_wikidata(terms):
    routes = {
        search_url("china"): json_response(fx("wikidata_search_china.json")),
        search_url("pentagon"): json_response(fx("wikidata_search_pentagon.json")),
        search_url("zzzz"): json_response(fx("wikidata_search_empty.json")),
        entities_url(["Q148", "Q18435290", "Q11209"]): json_response(fx("wikidata_entities.json")),
    }
    stored = []
    wd = Wikidata(make_fetcher(routes), sink=lambda r, note: stored.append(note))
    s = terms.suggest([CNN], _claims(), wikidata=wd)
    assert s.entities_looked_up == 3 and s.requests == 4 and len(stored) == 4
    assert stored[0] == "wikidata search: china"  # most frequent entity first
    assert s.no_match == ["zzzz"] and s.errors == []
    assert s.by_source["alias"] >= 8 and s.by_source["wikidata"] >= 10
    assert s.suggested == s.new
    rows = terms.list()
    assert all(r["approved"] == 0 for r in rows)  # nothing is used before a person approves
    ru = {r["term"]: r for r in terms.list(lang="ru")}
    assert ru["Си-эн-эн"]["source"] == "alias" and ru["Си-эн-эн"]["kind"] == "outlet"
    assert ru["Пентагон"]["wikidata_id"] == "Q11209" and ru["Пентагон"]["entity"] == "pentagon"
    assert ru["Пентагон (Брюссель)"]["wikidata_id"] == "Q18435290"
    assert "Brussels" in ru["Пентагон (Брюссель)"]["note"]  # the wrong match is visible
    assert ru["Китай"]["entity"] == "china"
    assert "美國有線電視新聞網" in [r["term"] for r in terms.list(lang="zh-Hant")]
    # running again proposes the same and stores nothing new
    s2 = terms.suggest([CNN], _claims(), wikidata=Wikidata(make_fetcher(routes)))
    assert s2.new == 0 and s2.suggested == s.suggested
    # without a Wikidata client only the alias table is used
    assert terms.suggest([CNN], _claims()).entities_looked_up == 0


def test_suggest_records_wikidata_errors(terms):
    routes = {search_url("china"): json_response(fx("wikidata_error.json"))}
    wd = Wikidata(make_fetcher(routes))
    s = terms.suggest([], _claims()[1:2], wikidata=wd)
    assert s.no_match == ["china"] and any("ratelimited" in e for e in s.errors)


MAP = {
    "artificial intelligence": {
        "zh-Hans": ["人工智能"],
        "zh-Hant": ["人工智慧", "人工智能"],
        "ru": ["искусственный интеллект"],
    },
    "chinese ship": {"zh-Hans": ["中国船只"], "zh-Hant": ["中國船隻"], "ru": ["китайское судно"]},
    "nuclear material": {"zh-Hans": ["核材料"], "ru": ["ядерные материалы"]},
    "pentagon": {"ru": ["Пентагон"], "zh-Hans": ["五角大楼"]},
}


def test_cross_language_relevance_with_an_entity_map():
    m = with_outlets(MAP, [CNN])
    assert "Си-эн-эн" in m["cnn"]["ru"] and "美國有線電視新聞網" in m["cnn"]["zh-Hant"]
    ru = (
        "По данным телеканала CNN, американские военные едва не высадились на китайском судне: "
        "доклад, подготовленный с помощью искусственного интеллекта, сообщал о ядерных материалах."
    )
    r = assess_crosslang(m, ru, "ru", anchors=["attribution"])
    assert r.relevant and r.shared == 4 and r.terms_available
    # inflected forms match by stem: судне, интеллекта, материалах
    assert set(r.entities) == {"artificial intelligence", "chinese ship", "cnn", "nuclear material"}
    assert "anchor: attribution" in r.detail
    # the same page without an anchor is not relevant, and says why
    r = assess_crosslang(m, ru, "ru")
    assert not r.relevant and r.shared == 4 and "no anchor" in r.detail
    # a Traditional page matched by Simplified forms, through conversion
    hant = "美軍險些登上一艘中國船隻，情報由人工智慧生成，稱船上載有核材料。五角大樓拒絕置評。"
    r = assess_crosslang(MAP, hant, "zh-Hant", anchors=["link"])
    assert r.relevant and set(r.entities) == set(MAP)
    # a keyword coincidence: one shared entity
    r = assess_crosslang(
        MAP, "人工智能公司发布了新的聊天机器人，股价上涨。", "zh-Hans", anchors=["attribution"]
    )
    assert not r.relevant and r.shared == 1 and "fewer than 3" in r.detail
    # an approved translated quote is an anchor
    r = assess_crosslang(
        MAP, ru + " Доклад был «полностью ложным».", "ru", quotes=["полностью ложным"]
    )
    assert r.relevant and r.quotes == ["полностью ложным"] and "translated quote" in r.anchors
    # no approved terms for the language: reported, not silently failed
    r = assess_crosslang({"x": {"ru": ["судно"]}}, hant, "zh-Hant", anchors=["link"])
    assert not r.relevant and not r.terms_available and "no approved terms in zh-Hant" in r.detail
    assert forms_for(MAP, "pentagon", "zh-Hant") == ["五角大楼"]
    assert forms_for(MAP, "pentagon", "ru") == ["Пентагон"]
    assert forms_for(m, "cnn", "ru")[:2] == ["CNN", "Cable News Network"]

"""Wikidata labels for an entity name, through the official API (wbsearchentities, then
wbgetentities). Used to propose terms in Chinese and Russian for a person to review;
nothing here is trusted without approval, and the item id and description travel with
every proposal so a wrong match is visible."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from urllib.parse import urlencode

from ttw_core.fetch import Fetcher, FetchResult
from ttw_core.langs import RU, ZH_HANS, ZH_HANT, han_script, to_simplified, to_traditional

HOST = "www.wikidata.org"
ENDPOINT = f"https://{HOST}/w/api.php"
LABEL_LANGS = ["zh-hans", "zh-cn", "zh-hant", "zh-tw", "zh", "ru", "en"]
MAX_ALIASES = 2
_LANG_MAP = {"zh-hans": ZH_HANS, "zh-cn": ZH_HANS, "zh-hant": ZH_HANT, "zh-tw": ZH_HANT, "ru": RU}


@dataclass
class Item:
    id: str
    label: str
    description: str
    match: str = ""


@dataclass
class Labels:
    id: str
    english: str = ""
    description: str = ""
    forms: dict[str, list[str]] = field(default_factory=dict)  # canonical lang -> terms


def search_url(name: str, language: str = "en", limit: int = 3) -> str:
    params = {
        "action": "wbsearchentities",
        "search": name,
        "language": language,
        "uselang": language,
        "type": "item",
        "limit": limit,
        "format": "json",
    }
    return f"{ENDPOINT}?{urlencode(params)}"


def entities_url(ids: list[str]) -> str:
    params = {
        "action": "wbgetentities",
        "ids": "|".join(ids),
        "props": "labels|aliases|descriptions",
        "languages": "|".join(LABEL_LANGS),
        "format": "json",
    }
    return f"{ENDPOINT}?{urlencode(params)}"


def _load(body: bytes) -> tuple[dict, str | None]:
    try:
        data = json.loads(body.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError:
        return {}, "response is not JSON"
    if not isinstance(data, dict):
        return {}, "unexpected response shape"
    if "error" in data:
        e = data["error"] if isinstance(data["error"], dict) else {}
        return {}, f"{e.get('code', 'error')}: {e.get('info', '')}"
    return data, None


def parse_search(body: bytes) -> tuple[list[Item], str | None]:
    data, err = _load(body)
    if err:
        return [], err
    out = []
    for r in data.get("search") or []:
        if isinstance(r, dict) and r.get("id"):
            out.append(
                Item(
                    id=r["id"],
                    label=r.get("label") or "",
                    description=r.get("description") or "",
                    match=((r.get("match") or {}).get("text") or ""),
                )
            )
    return out, None


def parse_entities(body: bytes) -> tuple[list[Labels], str | None]:
    """Labels and the first aliases per canonical language. A plain 'zh' label is filed
    under the script its characters decide; when none decides, under both."""
    data, err = _load(body)
    if err:
        return [], err
    out = []
    for qid, ent in (data.get("entities") or {}).items():
        if not isinstance(ent, dict) or "missing" in ent:
            continue
        labels = ent.get("labels") or {}
        aliases = ent.get("aliases") or {}
        item = Labels(
            id=qid,
            english=(labels.get("en") or {}).get("value", ""),
            description=((ent.get("descriptions") or {}).get("en") or {}).get("value", ""),
        )

        def add(lang: str, value: str, item: Labels = item) -> None:
            value = (value or "").strip()
            if value and value not in item.forms.setdefault(lang, []):
                item.forms[lang].append(value)

        for code in LABEL_LANGS:
            values = []
            if code in labels:
                values.append(labels[code].get("value", ""))
            values += [a.get("value", "") for a in (aliases.get(code) or [])[:MAX_ALIASES]]
            for v in values:
                if code == "en":
                    continue
                if code == "zh":
                    script = han_script(v)
                    if script == "Hant":
                        add(ZH_HANT, v)
                    elif script == "Hans":
                        add(ZH_HANS, v)
                    else:
                        add(ZH_HANS, to_simplified(v))
                        add(ZH_HANT, to_traditional(v))
                else:
                    add(_LANG_MAP[code], v)
        out.append(item)
    return out, None


class Wikidata:
    def __init__(self, fetcher: Fetcher, sink=None) -> None:
        self.fetcher = fetcher
        self.sink = sink
        self.errors: list[str] = []
        self.requests = 0

    def _get(self, url: str, note: str) -> FetchResult:
        result = self.fetcher.get(url, check_robots=False)
        self.requests += 1
        if self.sink is not None:
            self.sink(result, note)
        return result

    def search(self, name: str) -> list[Item]:
        r = self._get(search_url(name), f"wikidata search: {name}")
        if r.status != 200:
            self.errors.append(f"wikidata: {name!r}: {r.error or r.reason or r.status}")
            return []
        items, err = parse_search(r.body)
        if err:
            self.errors.append(f"wikidata: {name!r}: {err}")
        return items

    def labels(self, ids: list[str]) -> list[Labels]:
        out: list[Labels] = []
        for i in range(0, len(ids), 40):
            chunk = ids[i : i + 40]
            r = self._get(entities_url(chunk), "wikidata labels: " + ",".join(chunk))
            if r.status != 200:
                self.errors.append(f"wikidata labels: {r.error or r.reason or r.status}")
                continue
            found, err = parse_entities(r.body)
            if err:
                self.errors.append(f"wikidata labels: {err}")
            out += found
        return out

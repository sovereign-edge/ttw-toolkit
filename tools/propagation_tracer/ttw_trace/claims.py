"""Deterministic claim extraction with spaCy (en_core_web_sm, zh_core_web_sm).

A claim is a sentence of the origin text that carries at least one entity of a useful
label or a quoted span. Entities are stored with their label, surface text and a
normalised form so that pickups can be matched without an LLM.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from functools import lru_cache

USEFUL_LABELS = {
    "ORG",
    "GPE",
    "LOC",
    "NORP",
    "PERSON",
    "DATE",
    "CARDINAL",
    "QUANTITY",
    "MONEY",
    "FAC",
    "PRODUCT",
    "EVENT",
}

# Straight and curly double quotes, and the Chinese corner brackets.
QUOTE_PATTERNS = [
    re.compile(r'"([^"\n]{2,}?)"'),
    re.compile(r"“([^”\n]{2,}?)”"),
    re.compile(r"「([^」\n]{2,}?)」"),
    re.compile(r"『([^』\n]{2,}?)』"),
]

_MODEL_BY_LANG = {"en": "en_core_web_sm", "zh": "zh_core_web_sm"}

# Alias table: normalised surface form -> canonical form. Kept small on purpose; it
# is a research aid, not a knowledge base. Cross-script entries let a Chinese pickup's
# 美国 match the origin's "US" without translation.
ALIASES: dict[str, str] = {
    "us": "united states",
    "u.s.": "united states",
    "u.s": "united states",
    "usa": "united states",
    "america": "united states",
    "american": "united states",
    "americans": "united states",
    "美国": "united states",
    "美國": "united states",
    "美方": "united states",
    "prc": "china",
    "people's republic of china": "china",
    "chinese": "china",
    "中国": "china",
    "中國": "china",
    "中方": "china",
    "uk": "united kingdom",
    "u.k.": "united kingdom",
    "britain": "united kingdom",
    "british": "united kingdom",
    "pentagon": "pentagon",
    "department of defense": "pentagon",
    "defense department": "pentagon",
    "dod": "pentagon",
    "五角大楼": "pentagon",
    "五角大廈": "pentagon",
    "socpac": "us special operations command pacific",
    "special operations command pacific": "us special operations command pacific",
    "us special operations command pacific": "us special operations command pacific",
    "indo-pacific command": "us indo-pacific command",
    "indopacom": "us indo-pacific command",
    "us indo-pacific command": "us indo-pacific command",
    "ai": "artificial intelligence",
    "人工智能": "artificial intelligence",
    "人工智慧": "artificial intelligence",
    "cnn": "cnn",
    "美国有线电视新闻网": "cnn",
    "美國有線電視新聞網": "cnn",
    "iran": "iran",
    "伊朗": "iran",
    "美军": "us military",
    "美軍": "us military",
    "us military": "us military",
}

_NUMBER_WORDS = {
    "zero": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
    "eleven": "11",
    "twelve": "12",
    "thirteen": "13",
    "fourteen": "14",
    "fifteen": "15",
    "sixteen": "16",
    "seventeen": "17",
    "eighteen": "18",
    "nineteen": "19",
    "twenty": "20",
    "thirty": "30",
    "forty": "40",
    "fifty": "50",
    "hundred": "100",
    "thousand": "1000",
}

_STRIP_EDGES = re.compile(r"^[\s\"'“”‘’「」(),.;:]+|[\s\"'“”‘’「」(),.;:]+$")
_WS = re.compile(r"\s+")


@dataclass
class Entity:
    label: str
    text: str
    norm: str
    start: int = -1

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Sentence:
    text: str
    entities: list[Entity] = field(default_factory=list)

    @property
    def norms(self) -> set[str]:
        return {e.norm for e in self.entities}


@dataclass
class Claim:
    claim_id: int
    text: str
    entities: list[Entity]

    @property
    def norms(self) -> set[str]:
        return {e.norm for e in self.entities}

    def entities_json(self) -> str:
        return json.dumps([e.to_dict() for e in self.entities], ensure_ascii=False)

    @classmethod
    def from_row(cls, row) -> Claim:
        ents = [Entity(**d) for d in json.loads(row["entities_json"])]
        return cls(claim_id=row["claim_id"], text=row["text"], entities=ents)


def base_lang(lang: str | None) -> str:
    """'zh-TW' -> 'zh', 'en-GB' -> 'en', None -> 'en'."""
    if not lang:
        return "en"
    return lang.split("-")[0].split("_")[0].lower()


def model_for(lang: str | None) -> str:
    return _MODEL_BY_LANG.get(base_lang(lang), _MODEL_BY_LANG["en"])


@lru_cache(maxsize=4)
def load_nlp(model: str):
    import spacy

    nlp = spacy.load(model)
    if "sentencizer" not in nlp.pipe_names:
        # The rule-based sentencizer runs first so sentence boundaries are reproducible
        # and independent of parser weights; the parser respects preset boundaries.
        nlp.add_pipe("sentencizer", first=True)
    return nlp


def normalise(text: str, label: str | None = None) -> str:
    """Lowercase, trim quotes and punctuation, drop a leading 'the', apply number words
    and the alias table. QUOTE spans keep their wording apart from case and spacing."""
    t = _WS.sub(" ", text.replace(" ", " ")).strip().lower()
    if label == "QUOTE":
        return _quote_norm(t)
    t = _STRIP_EDGES.sub("", t)
    if t.startswith("the "):
        t = t[4:]
    if t.endswith("'s") or t.endswith("’s"):
        t = t[:-2]
    t = t.replace("’", "'")
    t = _STRIP_EDGES.sub("", t)
    if label in ("CARDINAL", "QUANTITY", "MONEY"):
        t = " ".join(_NUMBER_WORDS.get(w, w) for w in t.split(" "))
    return ALIASES.get(t, t)


def _quote_norm(t: str) -> str:
    t = t.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    return _STRIP_EDGES.sub("", t).rstrip("!?.,;:").strip()


def normalise_text_for_quotes(text: str) -> str:
    """The origin text in the same normal form as QUOTE entities, for substring checks."""
    t = _WS.sub(" ", text.replace(" ", " ")).lower()
    return t.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")


def quoted_spans(text: str) -> list[tuple[int, str]]:
    spans: list[tuple[int, str]] = []
    for rx in QUOTE_PATTERNS:
        for m in rx.finditer(text):
            spans.append((m.start(1), m.group(1).strip()))
    spans.sort()
    return spans


def analyse(text: str, lang: str | None = "en") -> list[Sentence]:
    """Split text into sentences and attach entities (spaCy NER plus quoted spans)."""
    nlp = load_nlp(model_for(lang))
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    out: list[Sentence] = []
    for doc in nlp.pipe(lines):
        for sent in doc.sents:
            s_text = sent.text.strip()
            if len(s_text) < 2:
                continue
            ents = [
                Entity(
                    label=e.label_,
                    text=e.text.strip(),
                    norm=normalise(e.text, e.label_),
                    start=e.start_char - sent.start_char,
                )
                for e in sent.ents
                if e.label_ in USEFUL_LABELS and e.text.strip()
            ]
            for pos, q in quoted_spans(s_text):
                ents.append(Entity(label="QUOTE", text=q, norm=normalise(q, "QUOTE"), start=pos))
            ents.sort(key=lambda e: e.start)
            out.append(Sentence(text=s_text, entities=ents))
    return out


def extract_claims(text: str, lang: str | None = "en") -> list[Claim]:
    """Sentences that carry at least one useful entity or a quoted span, numbered from 1."""
    claims: list[Claim] = []
    for s in analyse(text, lang):
        if s.entities:
            claims.append(Claim(claim_id=len(claims) + 1, text=s.text, entities=s.entities))
    return claims

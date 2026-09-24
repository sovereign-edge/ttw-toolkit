"""Confirmation of citations from captured HTML and text, and the chain they form.

Four kinds, in order of certainty: link (an href to the target), headline (the target's
headline quoted), attribution (an attribution sentence naming the target's outlet),
retell (no attribution, but the page carries the origin's story: relevance gate plus
MinHash similarity or shared verbatim runs). A page that passes none is excluded with
a reason. Generations follow the edges: an origin is 0, a page citing it is 1, a page
citing only a generation-1 page is 2.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

from lxml import html as lxml_html
from ttw_trace.similarity import minhash, shingles, similarity

from ttw_cite.patterns import find_attribution, headline_in, squash
from ttw_cite.urls import bare_key, normalise

KIND_LINK = "link"
KIND_HEADLINE = "headline"
KIND_ATTRIBUTION = "attribution"
KIND_RETELL = "retell"
KINDS = (KIND_LINK, KIND_HEADLINE, KIND_ATTRIBUTION, KIND_RETELL)
CONFIDENCE = {KIND_LINK: 1.0, KIND_HEADLINE: 0.9, KIND_ATTRIBUTION: 0.8, KIND_RETELL: 0.5}
RETELL_MIN_SIMILARITY = 0.3
RETELL_MIN_RUNS = 3
RETELL_RUN_WORDS = 6


@dataclass
class Target:
    """Something a page can cite: an origin or another candidate."""

    kind: str  # origin | candidate
    id: int
    url: str
    outlet_names: list[str] = field(default_factory=list)
    headline: str | None = None
    text: str = ""
    url_norm: str = ""
    key: str = ""

    def __post_init__(self) -> None:
        self.url_norm = self.url_norm or normalise(self.url)
        self.key = self.key or bare_key(self.url)


@dataclass
class Edge:
    target_kind: str
    target_id: int
    kind: str
    evidence: str
    confidence: float


def parse_html(raw: bytes | str):
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    if not raw.strip():
        return None
    try:
        return lxml_html.fromstring(raw)
    except Exception:
        return None


def page_title(tree) -> str | None:
    if tree is None:
        return None
    for xp in ('//meta[@property="og:title"]/@content', "//title/text()"):
        vals = tree.xpath(xp)
        if vals and squash(str(vals[0])):
            return squash(str(vals[0]))
    return None


def find_links(raw_html: bytes | str, page_url: str, targets: list[Target]) -> list[Edge]:
    """One link edge per target whose URL (or an archive wrapper of it) the page links
    to. Evidence: the href as written and the anchor text."""
    tree = parse_html(raw_html)
    edges: list[Edge] = []
    if tree is None:
        return edges
    found: set[tuple[str, int]] = set()
    self_norm = normalise(page_url)
    for a in tree.xpath("//a[@href]"):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        absolute = urljoin(page_url, href)
        if urlsplit(absolute).scheme not in ("http", "https"):
            continue
        n = normalise(absolute)
        low = absolute.lower()
        if n == self_norm:
            continue
        for t in targets:
            if (t.kind, t.id) in found:
                continue
            if n == t.url_norm or (t.key and t.key in low):
                anchor = " ".join(a.text_content().split())[:160]
                found.add((t.kind, t.id))
                edges.append(
                    Edge(
                        t.kind,
                        t.id,
                        KIND_LINK,
                        f"href {href[:300]}" + (f" (anchor: {anchor})" if anchor else ""),
                        CONFIDENCE[KIND_LINK],
                    )
                )
    return edges


def find_urls_in_text(text: str, page_url: str, targets: list[Target]) -> list[Edge]:
    """A target URL written out in the text (a 'Source:' line) counts as a link."""
    low = (text or "").lower()
    self_key = bare_key(page_url)
    edges = []
    for t in targets:
        if t.key and t.key != self_key and t.key in low:
            pos = low.find(t.key)
            snippet = squash(text[max(0, pos - 60) : pos + len(t.key) + 20])
            edges.append(
                Edge(t.kind, t.id, KIND_LINK, f"URL in text: {snippet}", CONFIDENCE[KIND_LINK])
            )
    return edges


def find_headlines(text: str, title: str | None, targets: list[Target]) -> list[Edge]:
    """The target's headline quoted verbatim or with at least 80 percent of its content
    words in order, in the text or in the page title."""
    edges = []
    for t in targets:
        if not t.headline:
            continue
        m = headline_in(t.headline, text)
        if m is None and title:
            m = headline_in(t.headline, title)
        if m is not None:
            how = (
                "verbatim"
                if m.verbatim
                else f"{int(m.share * 100)} percent of content words in order"
            )
            edges.append(
                Edge(
                    t.kind,
                    t.id,
                    KIND_HEADLINE,
                    f"{how}: {m.sentence[:300]}",
                    CONFIDENCE[KIND_HEADLINE],
                )
            )
    return edges


def find_attributions(text: str, targets: list[Target], page_url: str = "") -> list[Edge]:
    """An attribution sentence naming the target outlet. When several targets share an
    outlet name (two candidates from the same site) only the first one listed gets the
    edge; the caller lists origins first, then candidates by first-seen time."""
    edges = []
    used_names: set[str] = set()
    page_names = set()
    if page_url:
        from ttw_cite.outlets import aliases_for

        page_names = {n.lower() for n in aliases_for(page_url)}
    for t in targets:
        names = [
            n for n in t.outlet_names if n.lower() not in used_names and n.lower() not in page_names
        ]
        if not names:
            continue
        m = find_attribution(text, names)
        if m is not None:
            used_names.update(n.lower() for n in names)
            edges.append(
                Edge(
                    t.kind,
                    t.id,
                    KIND_ATTRIBUTION,
                    f"{m.matched}: {m.sentence[:300]}",
                    CONFIDENCE[KIND_ATTRIBUTION],
                )
            )
    return edges


@dataclass
class RetellResult:
    target: Target | None
    similarity: float
    runs: int
    detail: str


def find_retell(
    text: str,
    signature: list[int] | None,
    candidates: list[tuple[Target, list[int] | None]],
) -> RetellResult:
    """The most similar confirmed page (origin or citer) when the MinHash similarity
    reaches RETELL_MIN_SIMILARITY or at least RETELL_MIN_RUNS verbatim 6-word runs are
    shared. The relevance gate is the caller's, so it can report its own detail."""
    my_runs = shingles(text, RETELL_RUN_WORDS) if text else set()
    best: Target | None = None
    best_sim, best_runs = 0.0, 0
    for target, sig in candidates:
        sim = similarity(signature, sig)
        runs = len(my_runs & shingles(target.text, RETELL_RUN_WORDS)) if target.text else 0
        if (sim, runs) > (best_sim, best_runs):
            best, best_sim, best_runs = target, sim, runs
    if best is not None and (best_sim >= RETELL_MIN_SIMILARITY or best_runs >= RETELL_MIN_RUNS):
        return RetellResult(
            best,
            round(best_sim, 3),
            best_runs,
            f"estimated Jaccard {best_sim:.2f} and {best_runs} shared verbatim 6-word runs with "
            f"{best.kind} {best.id} ({best.url})",
        )
    return RetellResult(
        None,
        round(best_sim, 3),
        best_runs,
        f"best similarity {best_sim:.2f}, {best_runs} shared 6-word runs"
        + (f" (with {best.kind} {best.id})" if best else ""),
    )


def signature(text: str) -> list[int] | None:
    return minhash(text) if text else None


def compute_generations(
    edges_by_candidate: dict[int, list[tuple[str, int]]], origin_ids: set[int]
) -> tuple[dict[int, int | None], set[int]]:
    """Generation per candidate: 1 + the smallest generation among its targets, computed
    until stable. Candidates whose targets never reach an origin are orphans (None)."""
    gen: dict[int, int | None] = {c: None for c in edges_by_candidate}
    changed = True
    while changed:
        changed = False
        for c, targets in edges_by_candidate.items():
            best: int | None = None
            for kind, tid in targets:
                if kind == "origin" and tid in origin_ids:
                    g: int | None = 0
                elif kind == "candidate" and tid != c:
                    g = gen.get(tid)
                else:
                    continue
                if g is not None and (best is None or g < best):
                    best = g
            new = None if best is None else best + 1
            if new is not None and (gen[c] is None or new < gen[c]):
                gen[c] = new
                changed = True
    orphans = {c for c, targets in edges_by_candidate.items() if targets and gen[c] is None}
    return gen, orphans


_WS = re.compile(r"\s+")


def clip(text: str | None, limit: int = 240) -> str:
    if not text:
        return ""
    text = _WS.sub(" ", text).strip()
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."

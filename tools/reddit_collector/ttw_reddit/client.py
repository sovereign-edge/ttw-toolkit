"""Reddit access behind a small interface: PrawClient (live) and FixtureClient (offline).

Both return plain dataclasses carrying the fields of the data model plus the raw dict
as received, so the collector never touches praw objects directly. Every client owns a
RequestCounter; the collector sets its cap, and a request past the cap raises
RequestCapReached instead of being sent.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from ttw_core.timeutil import parse_dt

REGISTER_URL = "https://www.reddit.com/prefs/apps"
REQUIRED_VARS = ("REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET", "REDDIT_USER_AGENT")
OPTIONAL_VARS = ("REDDIT_RESEARCH_USERNAME", "REDDIT_RESEARCH_PASSWORD")
DEFAULT_REQUEST_CAP = 500

SKIP_AUTHORS = frozenset({"[deleted]", "[removed]", "AutoModerator"})

_ID_RE = re.compile(r"^(?:t3_)?([a-z0-9]{2,12})$", re.IGNORECASE)
_URL_RE = re.compile(r"/comments/([a-z0-9]{2,12})(?:/|$|\?)", re.IGNORECASE)
_SHORT_RE = re.compile(r"^(?:https?://)?redd\.it/([a-z0-9]{2,12})/?$", re.IGNORECASE)


class RequestCapReached(RuntimeError):
    """Raised before a request would exceed the per-run cap."""

    def __init__(self, cap: int, count: int) -> None:
        super().__init__(f"request cap reached ({count} of {cap} requests used this run)")
        self.cap = cap
        self.count = count


class CredentialsMissing(RuntimeError):
    """Raised by network commands when no client can be built from the environment."""


class RequestCounter:
    def __init__(self, cap: int | None = DEFAULT_REQUEST_CAP) -> None:
        self.cap = cap
        self.count = 0

    def hit(self, n: int = 1) -> None:
        if self.cap is not None and self.count + n > self.cap:
            raise RequestCapReached(self.cap, self.count)
        self.count += n

    @property
    def remaining(self) -> int | None:
        return None if self.cap is None else max(self.cap - self.count, 0)


@dataclass
class SubmissionData:
    id: str
    subreddit: str
    title: str
    author: str | None
    created_utc: float
    url: str | None
    permalink: str
    selftext: str
    is_self: bool
    score: int | None
    upvote_ratio: float | None
    num_comments: int | None
    raw: dict = field(default_factory=dict)

    @property
    def fullname(self) -> str:
        return f"t3_{self.id}"

    @property
    def absolute_url(self) -> str:
        return f"https://www.reddit.com{self.permalink}"


@dataclass
class CommentData:
    id: str
    post_id: str
    parent_id: str
    author: str | None
    created_utc: float
    body: str
    depth: int
    score: int | None
    raw: dict = field(default_factory=dict)


class RedditClient(Protocol):
    counter: RequestCounter

    def describe(self) -> str: ...

    def search(
        self, query: str, subreddits: list[str], time_filter: str, limit: int
    ) -> Iterable[SubmissionData]: ...

    def submission(self, id_or_url: str) -> SubmissionData: ...

    def comments(self, submission_id: str, depth: str | int = "all") -> Iterable[CommentData]: ...

    def request_url(self, kind: str, target: str) -> str: ...

    def headers(self) -> dict[str, list[str]]: ...


# helpers ---------------------------------------------------------------------------


def resolve_id(url_or_id: str) -> str:
    """Post id from a bare id, a t3_ fullname, a redd.it link, a permalink or a full URL."""
    text = url_or_id.strip()
    m = _SHORT_RE.match(text)
    if m:
        return m.group(1).lower()
    m = _URL_RE.search(text)
    if m:
        return m.group(1).lower()
    m = _ID_RE.match(text)
    if m and "/" not in text and "." not in text:
        return m.group(1).lower()
    raise ValueError(f"not a Reddit post id or URL: {url_or_id!r}")


def normalise_subreddit(name: str) -> str:
    name = name.strip()
    for prefix in ("https://www.reddit.com/", "https://reddit.com/", "/"):
        name = name.removeprefix(prefix)
    name = name.removeprefix("r/").strip("/")
    return name


def time_filter_for(since_seconds: int) -> str:
    """Coarsest Reddit time_filter that covers the window; the caller filters precisely."""
    if since_seconds <= 3600:
        return "hour"
    if since_seconds <= 86400:
        return "day"
    if since_seconds <= 7 * 86400:
        return "week"
    if since_seconds <= 31 * 86400:
        return "month"
    if since_seconds <= 366 * 86400:
        return "year"
    return "all"


def query_terms(query: str) -> list[str]:
    """Split a Reddit-style query into phrases (quoted) and words, lower-cased."""
    terms = [m.group(1) or m.group(2) for m in re.finditer(r'"([^"]+)"|(\S+)', query)]
    return [t.strip().lower() for t in terms if t.strip()]


def to_jsonable(value: Any) -> Any:
    """Turn a praw attribute value into something json.dumps accepts."""
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items() if not str(k).startswith("_")}
    if isinstance(value, list | tuple | set):
        return [to_jsonable(v) for v in value]
    for attr in ("name", "display_name"):
        # Redditor and Subreddit objects serialise as their name
        name = getattr(value, attr, None)
        if isinstance(name, str):
            return name
    return str(value)


def public_dict(obj: Any) -> dict:
    """The underlying attribute dict of a praw object without private members."""
    src = vars(obj) if not isinstance(obj, dict) else obj
    return {k: to_jsonable(v) for k, v in src.items() if not str(k).startswith("_")}


def submission_from_dict(d: dict) -> SubmissionData:
    author = d.get("author")
    return SubmissionData(
        id=str(d["id"]),
        subreddit=str(d.get("subreddit") or ""),
        title=str(d.get("title") or ""),
        author=None if author in (None, "") else str(author),
        created_utc=float(d.get("created_utc") or 0),
        url=d.get("url"),
        permalink=str(d.get("permalink") or f"/comments/{d['id']}/"),
        selftext=str(d.get("selftext") or ""),
        is_self=bool(d.get("is_self", False)),
        score=_int_or_none(d.get("score")),
        upvote_ratio=_float_or_none(d.get("upvote_ratio")),
        num_comments=_int_or_none(d.get("num_comments")),
        raw=d,
    )


def comment_from_dict(d: dict, post_id: str) -> CommentData:
    author = d.get("author")
    return CommentData(
        id=str(d["id"]),
        post_id=post_id,
        parent_id=str(d.get("parent_id") or f"t3_{post_id}"),
        author=None if author in (None, "") else str(author),
        created_utc=float(d.get("created_utc") or 0),
        body=str(d.get("body") or ""),
        depth=int(d.get("depth") or 0),
        score=_int_or_none(d.get("score")),
        raw=d,
    )


def _int_or_none(v: Any) -> int | None:
    try:
        return None if v is None else int(v)
    except (TypeError, ValueError):
        return None


def _float_or_none(v: Any) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _depth_ok(depth: str | int, value: int) -> bool:
    return depth == "all" or value <= int(depth)


# fixture client ----------------------------------------------------------------------


# The fixture threads carry fixed September 2026 timestamps. Fixture mode runs on this
# clock unless one is injected, so "--since 7d" keeps finding them after that week.
FIXTURE_NOW = datetime(2026, 9, 23, 12, 0, 0, tzinfo=UTC)


class FixtureClient:
    """Serve submissions from JSON files: <id>.json, <id>.2.json, <id>.3.json are snapshots.

    Each successive submission() call for an id advances to the next snapshot and stays
    on the last one, so a tracked thread shows changing scores across runs. A search
    matches every quoted phrase and word against title plus selftext, honours the
    subreddit list and the time filter, and returns results by score descending.
    Requests are counted as one per search, one per submission, one per comment fetch.
    """

    _TIME_WINDOWS = {
        "hour": 3600,
        "day": 86400,
        "week": 7 * 86400,
        "month": 31 * 86400,
        "year": 366 * 86400,
    }

    def __init__(
        self,
        directory: Path | str,
        counter: RequestCounter | None = None,
        now: Callable[[], datetime] | None = None,
        snapshot: int | None = None,
    ) -> None:
        self.directory = Path(directory)
        if not self.directory.is_dir():
            raise FileNotFoundError(f"fixture directory not found: {self.directory}")
        self.counter = counter or RequestCounter()
        self._now = now or (lambda: FIXTURE_NOW)
        self._pinned = snapshot
        self._snapshots: dict[str, list[Path]] = {}
        self._fetches: dict[str, int] = {}
        self._current: dict[str, int] = {}
        for path in sorted(self.directory.glob("*.json")):
            stem = path.name[: -len(".json")]
            post_id, _, n = stem.partition(".")
            if n and not n.isdigit():
                continue
            self._snapshots.setdefault(post_id.lower(), []).append(path)
        for paths in self._snapshots.values():
            paths.sort(key=lambda p: int(p.name.split(".")[1]) if p.name.count(".") == 2 else 1)

    def now(self) -> datetime:
        """The clock this client filters on; a collector in fixture mode shares it."""
        return self._now()

    def describe(self) -> str:
        return f"fixture client: {self.directory} ({len(self._snapshots)} submissions)"

    def request_url(self, kind: str, target: str) -> str:
        return f"fixture://{self.directory.name}/{target}"

    def headers(self) -> dict[str, list[str]]:
        return {"x-ttw-source": ["fixture"]}

    # snapshots ---------------------------------------------------------------------

    def _index(self, post_id: str) -> int:
        n = len(self._snapshots[post_id])
        if self._pinned is not None:
            return min(self._pinned, n - 1)
        return self._current.get(post_id, 0)

    def _doc(self, post_id: str) -> dict:
        path = self._snapshots[post_id][self._index(post_id)]
        return json.loads(path.read_text(encoding="utf-8"))

    def snapshot_path(self, post_id: str) -> Path:
        return self._snapshots[post_id.lower()][self._index(post_id.lower())]

    def prime(self, fetch_counts: dict[str, int]) -> None:
        """Set how many times each post was already fetched (by earlier processes).

        The CLI calls this with the number of thread captures in the database so that
        the Nth fetch of a post returns the Nth snapshot across separate invocations.
        """
        for post_id, n in fetch_counts.items():
            post_id = post_id.lower()
            if post_id in self._snapshots:
                self._fetches[post_id] = max(self._fetches.get(post_id, 0), int(n))

    def _advance(self, post_id: str) -> None:
        fetches = self._fetches.get(post_id, 0)
        n = len(self._snapshots[post_id])
        self._current[post_id] = min(fetches, n - 1)
        self._fetches[post_id] = fetches + 1

    # interface ---------------------------------------------------------------------

    def search(
        self, query: str, subreddits: list[str], time_filter: str, limit: int
    ) -> Iterator[SubmissionData]:
        self.counter.hit()
        terms = query_terms(query)
        subs = {normalise_subreddit(s).lower() for s in subreddits}
        window = self._TIME_WINDOWS.get(time_filter)
        cutoff = (self._now() - timedelta(seconds=window)).timestamp() if window else None
        found: list[SubmissionData] = []
        for post_id in self._snapshots:
            sub = submission_from_dict(self._doc(post_id)["submission"])
            haystack = f"{sub.title}\n{sub.selftext}".lower()
            if not all(t in haystack for t in terms):
                continue
            if subs and sub.subreddit.lower() not in subs:
                continue
            if cutoff is not None and sub.created_utc < cutoff:
                continue
            found.append(sub)
        found.sort(key=lambda s: (-(s.score or 0), s.created_utc, s.id))
        yield from found[:limit]

    def submission(self, id_or_url: str) -> SubmissionData:
        post_id = resolve_id(id_or_url)
        if post_id not in self._snapshots:
            raise LookupError(f"no fixture for submission {post_id}")
        self.counter.hit()
        self._advance(post_id)
        return submission_from_dict(self._doc(post_id)["submission"])

    def comments(self, submission_id: str, depth: str | int = "all") -> Iterator[CommentData]:
        post_id = resolve_id(submission_id)
        if post_id not in self._snapshots:
            raise LookupError(f"no fixture for submission {post_id}")
        self.counter.hit()
        for d in self._doc(post_id).get("comments", []):
            c = comment_from_dict(d, post_id)
            if _depth_ok(depth, c.depth):
                yield c


# praw client -------------------------------------------------------------------------


def _counting_requestor_class(counter: RequestCounter):
    import prawcore

    from ttw_core.offline import Offline, offline

    class CountingRequestor(prawcore.Requestor):
        """prawcore's Requestor with the per-run cap applied before every HTTP request.

        This counts real HTTP requests, including token refreshes, so it is a slightly
        conservative reading of the cap.
        """

        def request(self, *args, **kwargs):
            if offline():
                raise Offline("reddit.com")
            counter.hit()
            return super().request(*args, **kwargs)

    return CountingRequestor


class PrawClient:
    def __init__(self, reddit: Any, counter: RequestCounter | None = None) -> None:
        self.reddit = reddit
        self.counter = counter or RequestCounter()

    @classmethod
    def from_env(cls, request_cap: int | None = DEFAULT_REQUEST_CAP) -> PrawClient:
        present, reason = credentials_status()
        if not present:
            raise CredentialsMissing(reason)
        import praw

        counter = RequestCounter(request_cap)
        kwargs: dict[str, Any] = {
            "client_id": os.environ["REDDIT_CLIENT_ID"],
            "client_secret": os.environ["REDDIT_CLIENT_SECRET"],
            "user_agent": os.environ["REDDIT_USER_AGENT"],
            "requestor_class": _counting_requestor_class(counter),
            "check_for_async": False,
        }
        username = os.environ.get("REDDIT_RESEARCH_USERNAME")
        password = os.environ.get("REDDIT_RESEARCH_PASSWORD")
        if username and password:
            kwargs["username"] = username
            kwargs["password"] = password
        reddit = praw.Reddit(**kwargs)
        reddit.read_only = True
        return cls(reddit, counter)

    def describe(self) -> str:
        mode = "read-only" if getattr(self.reddit, "read_only", True) else "authenticated"
        return f"praw client ({mode}), cap {self.counter.cap}"

    def request_url(self, kind: str, target: str) -> str:
        if kind == "search":
            return f"https://oauth.reddit.com/r/{target}/search"
        return f"https://oauth.reddit.com/comments/{target}"

    def headers(self) -> dict[str, list[str]]:
        try:
            limits = self.reddit.auth.limits
        except Exception:  # pragma: no cover - depends on praw internals
            return {}
        return {f"x-ratelimit-{k}": [str(v)] for k, v in limits.items() if v is not None}

    def search(
        self, query: str, subreddits: list[str], time_filter: str, limit: int
    ) -> Iterator[SubmissionData]:
        subs = [normalise_subreddit(s) for s in subreddits] or ["all"]
        listing = self.reddit.subreddit("+".join(subs)).search(
            query, sort="top", time_filter=time_filter, limit=limit
        )
        for sub in listing:
            yield submission_from_dict(public_dict(sub))

    def submission(self, id_or_url: str) -> SubmissionData:
        sub = self.reddit.submission(id=resolve_id(id_or_url))
        sub._fetch()
        return submission_from_dict(public_dict(sub))

    def comments(self, submission_id: str, depth: str | int = "all") -> Iterator[CommentData]:
        from praw.models import Comment

        post_id = resolve_id(submission_id)
        sub = self.reddit.submission(id=post_id)
        sub.comment_sort = "top"
        # limit=None expands every "load more" link; each expansion is one request and
        # is counted against the cap like any other.
        sub.comments.replace_more(limit=None)
        for c in sub.comments.list():
            if not isinstance(c, Comment):
                continue
            d = public_dict(c)
            d.setdefault("depth", getattr(c, "depth", 0))
            data = comment_from_dict(d, post_id)
            if _depth_ok(depth, data.depth):
                yield data


# environment -------------------------------------------------------------------------


def credentials_status(env: dict[str, str] | None = None) -> tuple[bool, str]:
    env = os.environ if env is None else env
    missing = [v for v in REQUIRED_VARS if not env.get(v)]
    if missing:
        return False, (
            f"Reddit credentials missing: set {', '.join(missing)} "
            f"(register a script app under a dedicated research account at {REGISTER_URL}; "
            f"{' and '.join(OPTIONAL_VARS)} are only needed if read access requires login)."
        )
    return True, "Reddit credentials present in the environment."


def from_env(request_cap: int | None = DEFAULT_REQUEST_CAP) -> tuple[PrawClient | None, str]:
    """Build a PrawClient from the environment, or (None, reason) when variables are missing."""
    present, reason = credentials_status()
    if not present:
        return None, reason
    return PrawClient.from_env(request_cap), reason


def created_iso(epoch: float) -> str:
    dt = parse_dt(epoch)
    assert dt is not None
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

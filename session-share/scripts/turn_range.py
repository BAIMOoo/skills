"""Split a session into question/answer turns and slice it to a chosen range.

A turn starts at a user message and runs until the next user message. People
describe ranges in their own words ("from 帮我设计限流器 to 修复XXX"), so a range
endpoint may be a turn number, words quoted from that question (or its answer),
`first` / `last`, and a whole range may be a calendar day.
"""

from __future__ import annotations

import dataclasses
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from functools import cached_property
from typing import Any

from models import SessionDocument

# Timezone for turn times and --date. None means this machine's local time; a
# remote export sets it to the requesting machine's UTC offset.
LOCAL_TZ: tzinfo | None = None

MATCH_THRESHOLD = 0.6
AMBIGUITY_MARGIN = 0.05
# Words with the filler removed ("从X开始" -> "X") count a little less than the
# words as typed, so a turn holding all of "游戏开始" beats one holding "游戏".
CLEANED_WEIGHT = 0.94
# Fuzzy question matches top out here, so the turn that contains the user's
# words verbatim (1.0, or CLEANED_WEIGHT without the filler) wins over one that
# merely has the same letters in order ("orcashare" vs "orca-session-share").
FUZZY_CEILING = 0.88
EXCERPT_CHARS = 80

_ANCHOR_MAX = 40
_QUESTION_WINDOW = 400
_ANSWER_CHARS = 20000

_FIRST_WORDS = {"first", "start", "begin", "开头", "最开始", "第一轮", "第一个"}
_LAST_WORDS = {"last", "latest", "end", "最后", "最新", "末尾", "结尾", "最后一轮", "最后一个"}
_TODAY_WORDS = {"today", "今天", "今日"}
_YESTERDAY_WORDS = {"yesterday", "昨天", "昨日"}
_NUMBER_RE = re.compile(r"^(?:#|第)?\s*(-?\d+)\s*(?:轮|个|问|条)?$")
_ANCHOR_PREFIXES = ("自从", "直到", "截止到", "从", "由", "到")
_ANCHOR_SUFFIXES = (
    "那个问题", "这个问题", "的部分", "这一段", "那一段", "这段", "那段", "那里", "这里",
    "那个", "这个", "那轮", "这轮", "开始", "为止", "之后", "以后", "结束", "部分",
)

_FENCE_LINE_RE = re.compile(r"^\s*(?:`{3,}|~{3,}).*$", re.MULTILINE)
_ITEM_BADGE_RE = re.compile(r"\[\[orca-item:\d+\|([^\]]*)\]\]")
_VISUAL_TOKEN_RE = re.compile(r"\[\[orca-visual:[^\]]*\]\]")
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MD_SYMBOLS_RE = re.compile(r"[#>*`~|]+|(?<!\w)_+|_+(?!\w)")


class RangeError(ValueError):
    """A range that cannot be resolved; `payload` carries candidates for the agent."""

    def __init__(self, message: str, *, candidates: list[dict[str, Any]] | None = None) -> None:
        self.candidates = candidates or []
        if self.candidates:
            listed = "; ".join(f"#{c['index']} {c['question']}" for c in self.candidates)
            message = f"{message} Candidates: {listed}"
        super().__init__(message)
        self.payload = {"needsRange": True, "candidates": self.candidates}


@dataclass
class Turn:
    """One question and everything up to the next question."""

    index: int  # 1-based
    start: int  # first item index in doc.items (inclusive)
    end: int  # last item index (exclusive)
    question: str
    answer: str
    started_at: int
    anchor_id: str  # item_id of the question (or of the first item)
    item_ids: frozenset[str] = field(default_factory=frozenset)
    q_norm: str = ""
    a_norm: str = ""

    @cached_property
    def q_bigrams(self) -> set[str]:
        return _bigrams(self.q_norm)

    @cached_property
    def a_bigrams(self) -> set[str]:
        return _bigrams(self.a_norm)


def plain_text(md: str) -> str:
    """Flatten markdown into one line of readable text."""
    s = _FENCE_LINE_RE.sub(" ", md or "")
    s = _ITEM_BADGE_RE.sub(r"\1", s)
    s = _VISUAL_TOKEN_RE.sub(" ", s)
    s = _IMAGE_RE.sub(lambda m: f" [图片{': ' + m.group(1) if m.group(1) else ''}] ", s)
    s = _LINK_RE.sub(r"\1", s)
    s = _MD_SYMBOLS_RE.sub(" ", s)
    return " ".join(s.split())


def _clip(text: str, limit: int = EXCERPT_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _norm(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text or "").lower()
    return "".join(ch for ch in folded if ch.isalnum())


def _bigrams(text: str) -> set[str]:
    if len(text) < 2:
        return {text} if text else set()
    return {text[i : i + 2] for i in range(len(text) - 1)}


def _lcs_len(a: str, b: str) -> int:
    if not a or not b:
        return 0
    prev = [0] * (len(b) + 1)
    for ca in a:
        cur = [0] * (len(b) + 1)
        for j, cb in enumerate(b, 1):
            cur[j] = prev[j - 1] + 1 if ca == cb else max(prev[j], cur[j - 1])
        prev = cur
    return prev[-1]


def _clean_anchor(raw: str) -> str:
    """Drop filler such as 从…开始 / 到…这段 while keeping at least two characters."""
    anchor = _norm(raw)
    changed = True
    while changed and anchor:
        changed = False
        for prefix in _ANCHOR_PREFIXES:
            if anchor.startswith(prefix) and len(anchor) - len(prefix) >= 2:
                anchor = anchor[len(prefix) :]
                changed = True
        for suffix in _ANCHOR_SUFFIXES:
            if anchor.endswith(suffix) and len(anchor) - len(suffix) >= 2:
                anchor = anchor[: -len(suffix)]
                changed = True
    return anchor


def _anchor_forms(raw: str) -> list[tuple[str, float]]:
    """The words as typed, then without filler; each with the weight of its hits."""
    forms: list[tuple[str, float]] = []
    for form, weight in ((_norm(raw), 1.0), (_clean_anchor(raw), CLEANED_WEIGHT)):
        if form and all(form != seen for seen, _ in forms):
            forms.append((form, weight))
    return forms


def _format_time(ms: int, fmt: str = "%m-%d %H:%M") -> str:
    if not ms:
        return ""
    try:
        return datetime.fromtimestamp(ms / 1000.0, tz=LOCAL_TZ).strftime(fmt)
    except (OverflowError, OSError, ValueError):
        return ""


def _turn_date(turn: Turn) -> date | None:
    if not turn.started_at:
        return None
    try:
        return datetime.fromtimestamp(turn.started_at / 1000.0, tz=LOCAL_TZ).date()
    except (OverflowError, OSError, ValueError):
        return None


def build_turns(doc: SessionDocument) -> list[Turn]:
    """Group items into turns; items before the first question join turn 1."""
    items = doc.items
    if not items:
        return []
    starts = [i for i, it in enumerate(items) if it.kind == "message" and it.role == "user"]
    if not starts:
        starts = [0]
    starts[0] = 0

    turns: list[Turn] = []
    for n, start in enumerate(starts):
        end = starts[n + 1] if n + 1 < len(starts) else len(items)
        chunk = items[start:end]
        q_item = next((it for it in chunk if it.kind == "message" and it.role == "user"), None)
        question = plain_text(q_item.text) if q_item else ""
        answer = plain_text(
            "\n".join(it.text for it in chunk if it.kind == "message" and it.role == "assistant")
        )
        started_at = (q_item.observed_at if q_item else 0) or next(
            (it.observed_at for it in chunk if it.observed_at), 0
        )
        turns.append(
            Turn(
                index=n + 1,
                start=start,
                end=end,
                question=question,
                answer=answer,
                started_at=started_at,
                anchor_id=(q_item or chunk[0]).item_id,
                item_ids=frozenset(it.item_id for it in chunk),
                q_norm=_norm(question),
                a_norm=_norm(answer[:_ANSWER_CHARS]),
            )
        )
    return turns


def turn_row(turn: Turn) -> dict[str, Any]:
    return {
        "index": turn.index,
        "time": _format_time(turn.started_at),
        "question": _clip(turn.question) or "(no question text)",
        "answer": _clip(turn.answer),
    }


def _score(anchor: str, turn: Turn) -> tuple[float, str]:
    """Score how well an anchor names this turn; question text outranks answer text."""
    if anchor in turn.q_norm:
        return 1.0, "question"
    anchor_bigrams = _bigrams(anchor)
    q_score = 0.0
    q_cover = len(anchor_bigrams & turn.q_bigrams) / len(anchor_bigrams)
    if q_cover >= 0.3:
        head = anchor[:_ANCHOR_MAX]
        lcs_cover = _lcs_len(head, turn.q_norm[:_QUESTION_WINDOW]) / len(head)
        q_score = FUZZY_CEILING * (0.5 * q_cover + 0.5 * lcs_cover)
    a_score = 0.0
    if turn.a_norm:
        if anchor in turn.a_norm:
            a_score = 0.85
        else:
            a_cover = len(anchor_bigrams & turn.a_bigrams) / len(anchor_bigrams)
            if a_cover >= 0.8:
                a_score = 0.7 * a_cover
    if q_score >= a_score:
        return q_score, "question"
    return a_score, "answer"


def find_turns(turns: list[Turn], text: str, *, limit: int = 5) -> list[dict[str, Any]]:
    """Rank turns by how well `text` names them (best first)."""
    anchors = _anchor_forms(text)
    if not anchors:
        return []
    scored = []
    for turn in turns:
        score, where = 0.0, "question"
        for anchor, weight in anchors:
            hit, place = _score(anchor, turn)
            if hit * weight > score:
                score, where = hit * weight, place
        if score > 0:
            scored.append((score, where, turn))
    scored.sort(key=lambda row: (-row[0], row[2].index))
    return [
        {**turn_row(turn), "score": round(score, 2), "matchedIn": where}
        for score, where, turn in scored[:limit]
    ]


def _endpoint_options(turns: list[Turn], raw: str) -> list[int]:
    """Plausible turn numbers for one endpoint, best tier only."""
    value = str(raw).strip()
    low = value.lower()
    total = len(turns)
    if low in _LAST_WORDS:
        return [total]
    if low in _FIRST_WORDS:
        return [1]
    number = _NUMBER_RE.match(value)
    if number:
        n = int(number.group(1))
        if n < 0:
            n = total + 1 + n
        if not 1 <= n <= total:
            raise RangeError(f"Turn {value} does not exist; this session has {total} turns.")
        return [n]
    if not _anchor_forms(value):
        raise RangeError(f"Cannot locate a turn from {value!r}; quote words from the question instead.")
    matches = find_turns(turns, value, limit=8)
    good = [m for m in matches if m["score"] >= MATCH_THRESHOLD]
    if not good:
        raise RangeError(f"No turn matches {value!r}.", candidates=matches[:5])
    best = good[0]["score"]
    return [m["index"] for m in good if best - m["score"] <= AMBIGUITY_MARGIN]


def _turn_containing(turns: list[Turn], item_id: str) -> int | None:
    for turn in turns:
        if item_id in turn.item_ids:
            return turn.index
    return None


def _date_range(turns: list[Turn], raw: str, now: datetime | None) -> tuple[int, int, date]:
    low = str(raw).strip().lower()
    today = (now or datetime.now(LOCAL_TZ)).date()
    if low in _TODAY_WORDS:
        target = today
    elif low in _YESTERDAY_WORDS:
        target = today - timedelta(days=1)
    else:
        try:
            target = date.fromisoformat(str(raw).strip())
        except ValueError as exc:
            raise RangeError(f"Unrecognized date {raw!r}; use today, yesterday, or YYYY-MM-DD.") from exc
    hits = [t.index for t in turns if _turn_date(t) == target]
    if not hits:
        days: dict[str, int] = {}
        for t in turns:
            d = _turn_date(t)
            if d:
                days[d.isoformat()] = days.get(d.isoformat(), 0) + 1
        listed = ", ".join(f"{d} ({n} turns)" for d, n in days.items()) or "none"
        raise RangeError(f"No turns on {target.isoformat()}. Days in this session: {listed}.")
    return min(hits), max(hits), target


def select_range(
    turns: list[Turn],
    spec: dict[str, Any] | None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Resolve a range spec into {"start", "end", "openEnd"} (1-based, inclusive).

    Spec keys: `all`, `date`, `from`, `to` (numbers, words, first/last), or the
    stored form `fromItemId` / `toItemId` / `toLast` written by `stable_spec`.
    An empty spec means the whole session.
    """
    total = len(turns)
    if total == 0:
        raise RangeError("This session has no turns to export.")
    spec = dict(spec or {})
    if not spec or spec.get("all"):
        if len(spec) > 1:
            raise RangeError("--all cannot be combined with other range options.")
        return {"start": 1, "end": total, "openEnd": True}

    if spec.get("fromItemId") or spec.get("toItemId") or spec.get("toLast"):
        start = _turn_containing(turns, str(spec.get("fromItemId"))) if spec.get("fromItemId") else 1
        if start is None:
            raise RangeError("The saved range start no longer exists in this session; choose the range again.")
        if spec.get("toLast"):
            end = total
        else:
            end = _turn_containing(turns, str(spec.get("toItemId"))) if spec.get("toItemId") else total
            if end is None:
                raise RangeError("The saved range end no longer exists in this session; choose the range again.")
        if start > end:
            raise RangeError("The saved range now starts after it ends; choose the range again.")
        return {"start": start, "end": end, "openEnd": bool(spec.get("toLast"))}

    if spec.get("date"):
        if spec.get("from") or spec.get("to"):
            raise RangeError("--date cannot be combined with --from/--to.")
        start, end, day = _date_range(turns, spec["date"], now)
        return {"start": start, "end": end, "openEnd": False, "date": day.isoformat()}

    raw_from, raw_to = spec.get("from"), spec.get("to")
    from_opts = _endpoint_options(turns, raw_from) if raw_from not in (None, "") else [1]
    to_opts = _endpoint_options(turns, raw_to) if raw_to not in (None, "") else [total]
    pairs = sorted({(f, t) for f in from_opts for t in to_opts if f <= t})
    if not pairs:
        raise RangeError(
            "The start comes after the end.",
            candidates=[turn_row(turns[i - 1]) for i in sorted(set(from_opts + to_opts))],
        )
    if len(pairs) > 1:
        ambiguous = sorted({f for f, _ in pairs}) if len({f for f, _ in pairs}) > 1 else sorted({t for _, t in pairs})
        raise RangeError(
            "The description matches several turns; ask which one is meant.",
            candidates=[turn_row(turns[i - 1]) for i in ambiguous],
        )
    start, end = pairs[0]
    open_end = str(raw_to or "").strip().lower() in _LAST_WORDS
    return {"start": start, "end": end, "openEnd": open_end}


def describe_range(turns: list[Turn], selection: dict[str, Any]) -> dict[str, Any]:
    """Summary the agent can read back to the user in words."""
    first, last = turns[selection["start"] - 1], turns[selection["end"] - 1]
    return {
        "from": first.index,
        "to": last.index,
        "count": last.index - first.index + 1,
        "total": len(turns),
        "wholeSession": first.index == 1 and last.index == len(turns),
        "fromQuestion": _clip(first.question),
        "toQuestion": _clip(last.question),
        "fromTime": _format_time(first.started_at, "%Y-%m-%d %H:%M"),
        "toTime": _format_time(last.started_at, "%Y-%m-%d %H:%M"),
        **({"date": selection["date"]} if selection.get("date") else {}),
    }


def stable_spec(turns: list[Turn], selection: dict[str, Any]) -> dict[str, Any]:
    """Range spec for `update`: fixed endpoints become item IDs, so the same turns
    come back; `all`, `toLast`, and a day keep picking up new turns that fit."""
    if selection.get("date"):
        return {"date": selection["date"]}
    start, end = selection["start"], selection["end"]
    if start == 1 and end == len(turns) and selection.get("openEnd"):
        return {"all": True}
    spec: dict[str, Any] = {"fromItemId": turns[start - 1].anchor_id}
    if selection.get("openEnd"):
        spec["toLast"] = True
    else:
        spec["toItemId"] = turns[end - 1].anchor_id
    return spec


def apply_range(doc: SessionDocument, turns: list[Turn], selection: dict[str, Any]) -> SessionDocument:
    """Keep only the selected turns; assets and visuals follow the kept items."""
    first, last = turns[selection["start"] - 1], turns[selection["end"] - 1]
    items = list(doc.items[first.start : last.end])
    while items and items[0].kind == "context-clear":
        items.pop(0)
    while items and items[-1].kind == "context-clear":
        items.pop()
    used_assets = {img.asset_id for it in items for img in it.images}
    used_visuals = {vis.visual_id for it in items for vis in it.visuals}
    updated_at = doc.updated_at
    if last.index < len(turns):
        stamps = [it.observed_at for it in items if it.observed_at]
        if stamps:
            updated_at = max(stamps)
    return dataclasses.replace(
        doc,
        items=items,
        assets=[a for a in doc.assets if a.asset_id in used_assets],
        visuals=[v for v in doc.visuals if v.visual_id in used_visuals],
        updated_at=updated_at,
    )


def slice_session(
    doc: SessionDocument,
    spec: dict[str, Any] | None,
    *,
    now: datetime | None = None,
) -> tuple[SessionDocument, dict[str, Any]]:
    """Resolve `spec` against `doc` and return (sliced doc, range info)."""
    turns = build_turns(doc)
    selection = select_range(turns, spec, now=now)
    info = {"summary": describe_range(turns, selection), "spec": stable_spec(turns, selection)}
    return apply_range(doc, turns, selection), info

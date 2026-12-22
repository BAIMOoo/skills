"""Tests for range selection (turn_range), the T3 Code reader, and the range-aware CLI."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import sanitizer  # noqa: E402
import share_session  # noqa: E402
import t3_reader  # noqa: E402
import turn_range  # noqa: E402
from models import AssetRef, ChatItem, SessionDocument  # noqa: E402
from turn_range import RangeError, build_turns, find_turns, select_range, slice_session, stable_spec  # noqa: E402

UTC = timezone.utc
TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _ms(*args: int) -> int:
    return int(datetime(*args, tzinfo=UTC).timestamp() * 1000)


# (question, answer, asked at) — a coding chat that ends with a diary entry.
CONVERSATION = [
    ("你好，先介绍一下这个项目的结构", "项目分为 api、core、web 三层。", _ms(2026, 12, 7, 10)),
    ("帮我设计一下限流器，要支持令牌桶", "令牌桶限流器设计：桶容量、补充速率；也可以考虑漏桶。", _ms(2026, 12, 8, 9)),
    ("限流器的单元测试怎么写", "用 pytest 模拟时钟，断言第 11 个请求被拒绝。", _ms(2026, 12, 8, 9, 30)),
    ("这里报了 NullPointerException，帮我看看", "空指针来自未初始化的 bucket。", _ms(2026, 12, 8, 10)),
    ("修复一下 RateLimiter 的并发问题", "已加锁并补充并发测试。", _ms(2026, 12, 8, 10, 30)),
    ("今天写日记：天气不错，跑了五公里", "已记录今天的日记。", _ms(2026, 12, 9, 8)),
]


def make_doc(rows: list[tuple[str, str, int]], *, lead: str | None = None) -> SessionDocument:
    """Item IDs come from the question text, so they stay put when turns are added."""
    items: list[ChatItem] = []
    if lead:
        items.append(ChatItem(item_id="lead", kind="message", role="assistant", text=lead, observed_at=rows[0][2] - 1000))
    for question, answer, at in rows:
        items.append(ChatItem(item_id=f"q:{question}", kind="message", role="user", text=question, observed_at=at))
        items.append(ChatItem(item_id=f"a:{question}", kind="message", role="assistant", text=answer, observed_at=at + 1000))
    return SessionDocument(
        session_id="s1",
        provider="claude",
        title="限流器",
        source="test",
        updated_at=rows[-1][2] + 1000,
        items=items,
    )


class _LocalTzMixin:
    def setUp(self) -> None:
        self._saved_tz = turn_range.LOCAL_TZ
        turn_range.LOCAL_TZ = UTC

    def tearDown(self) -> None:
        turn_range.LOCAL_TZ = self._saved_tz


class TestTurnRange(_LocalTzMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.turns = build_turns(make_doc(CONVERSATION))

    def pick(self, **spec: Any) -> tuple[int, int]:
        sel = select_range(self.turns, spec, now=datetime(2026, 12, 9, 12, tzinfo=UTC))
        return sel["start"], sel["end"]

    def test_users_words_pick_the_range(self) -> None:
        self.assertEqual(self.pick(**{"from": "从帮我设计限流器开始", "to": "修复并发那段"}), (2, 5))
        self.assertEqual(self.pick(**{"from": "帮我设计限流器", "to": "NullPointerException"}), (2, 4))

    def test_rewording_still_matches(self) -> None:
        self.assertEqual(self.pick(**{"from": "设计个限流器"}), (2, 6))

    def test_verbatim_words_beat_scattered_letters(self) -> None:
        turns = build_turns(make_doc([
            ("https://orcashare.example.com/x 这种是怎么做出来的", "静态页面", _ms(2026, 12, 9, 9)),
            ("orca-session-share 这个 skill 挺有意思", "是的", _ms(2026, 12, 9, 10)),
        ]))
        self.assertEqual(select_range(turns, {"from": "orcashare那个问题", "to": "orcashare"})["start"], 1)

    def test_typed_words_beat_words_without_filler(self) -> None:
        turns = build_turns(make_doc([
            ("游戏开始界面怎么做", "加一个开始按钮", _ms(2026, 12, 9, 9)),
            ("游戏的音效", "用 Web Audio", _ms(2026, 12, 9, 10)),
        ]))
        # Without its filler, "游戏开始" is "游戏", which both questions contain.
        self.assertEqual(select_range(turns, {"from": "游戏开始", "to": "游戏开始"})["start"], 1)

    def test_answer_text_counts_when_question_does_not_match(self) -> None:
        self.assertEqual(self.pick(**{"from": "漏桶", "to": "漏桶"}), (2, 2))
        self.assertEqual(find_turns(self.turns, "漏桶")[0]["matchedIn"], "answer")

    def test_numbers_and_endpoint_words(self) -> None:
        self.assertEqual(self.pick(**{"from": "#2", "to": "第4轮"}), (2, 4))
        self.assertEqual(self.pick(**{"from": "-2"}), (5, 6))
        self.assertEqual(self.pick(**{"from": "first", "to": "最后"}), (1, 6))
        self.assertEqual(self.pick(**{"to": "3"}), (1, 3))

    def test_ambiguous_words_return_candidates(self) -> None:
        with self.assertRaises(RangeError) as ctx:
            self.pick(**{"from": "限流器", "to": "修复并发"})
        self.assertEqual([c["index"] for c in ctx.exception.candidates], [2, 3])
        self.assertTrue(ctx.exception.payload["needsRange"])
        self.assertIn("#2", str(ctx.exception))

    def test_unmatched_or_impossible_ranges(self) -> None:
        with self.assertRaisesRegex(RangeError, "No turn matches"):
            self.pick(**{"from": "数据库迁移方案"})
        with self.assertRaisesRegex(RangeError, "does not exist"):
            self.pick(**{"from": "9"})
        with self.assertRaisesRegex(RangeError, "start comes after the end"):
            self.pick(**{"from": "修复并发", "to": "限流器的单元测试"})
        with self.assertRaises(RangeError):
            self.pick(**{"all": True, "from": "1"})

    def test_dates(self) -> None:
        self.assertEqual(self.pick(date="today"), (6, 6))
        self.assertEqual(self.pick(date="昨天"), (2, 5))
        self.assertEqual(self.pick(date="2026-12-07"), (1, 1))
        with self.assertRaisesRegex(RangeError, r"2026-12-08 \(4 turns\)"):
            self.pick(date="2026-12-01")
        with self.assertRaisesRegex(RangeError, "Unrecognized date"):
            self.pick(date="tomorrow")
        with self.assertRaisesRegex(RangeError, "cannot be combined"):
            self.pick(**{"date": "today", "from": "1"})

    def test_day_boundaries_follow_local_tz(self) -> None:
        late = [("UTC 晚上的问题", "答", _ms(2026, 12, 8, 20)), ("第二天早上的问题", "答", _ms(2026, 12, 9, 2))]
        turns = build_turns(make_doc(late))
        self.assertEqual(select_range(turns, {"date": "2026-12-09"})["start"], 2)
        turn_range.LOCAL_TZ = timezone(timedelta(hours=8))
        self.assertEqual(select_range(turns, {"date": "2026-12-09"})["start"], 1)

    def test_stored_range_survives_new_turns(self) -> None:
        grown = make_doc([("新的开头", "好", _ms(2026, 12, 6, 9))] + CONVERSATION + [("再加一个熔断器", "好", _ms(2026, 12, 9, 10))])
        grown_turns = build_turns(grown)

        fixed = stable_spec(self.turns, select_range(self.turns, {"from": "帮我设计限流器", "to": "NullPointerException"}))
        self.assertEqual(fixed, {"fromItemId": "q:帮我设计一下限流器，要支持令牌桶", "toItemId": "q:这里报了 NullPointerException，帮我看看"})
        sel = select_range(grown_turns, fixed)
        self.assertEqual((sel["start"], sel["end"]), (3, 5))

        # Omitting --to freezes the end; `--to last` keeps following the session.
        frozen = stable_spec(self.turns, select_range(self.turns, {"from": "2"}))
        self.assertEqual(select_range(grown_turns, frozen)["end"], 7)
        open_end = stable_spec(self.turns, select_range(self.turns, {"from": "2", "to": "last"}))
        self.assertTrue(open_end["toLast"])
        self.assertEqual(select_range(grown_turns, open_end)["end"], 8)
        self.assertEqual(stable_spec(self.turns, select_range(self.turns, {"all": True})), {"all": True})
        # A day stays a day, so an evening update of "today" brings the evening's turns.
        today = select_range(self.turns, {"date": "today"}, now=datetime(2026, 12, 9, 12, tzinfo=UTC))
        self.assertEqual(stable_spec(self.turns, today), {"date": "2026-12-09"})
        self.assertEqual(select_range(grown_turns, {"date": "2026-12-09"})["end"], 8)

        with self.assertRaisesRegex(RangeError, "no longer exists"):
            select_range(grown_turns, {"fromItemId": "q:deleted"})
        with self.assertRaisesRegex(RangeError, "starts after it ends"):
            select_range(grown_turns, {"fromItemId": fixed["toItemId"], "toItemId": fixed["fromItemId"]})

    def test_slice_keeps_only_the_range_and_its_images(self) -> None:
        doc = make_doc(CONVERSATION, lead="欢迎回来")
        npe = AssetRef(asset_id="img1", source_path="npe.png", rel_path="assets/img1.png")
        q4 = next(it for it in doc.items if it.item_id.startswith("q:这里报了"))
        q4.images.append(npe)
        doc.assets.append(npe)
        q3_index = next(i for i, it in enumerate(doc.items) if it.item_id.startswith("q:限流器的单元测试"))
        doc.items.insert(q3_index, ChatItem(item_id="clear", kind="context-clear"))

        first = build_turns(doc)[0]
        self.assertEqual((first.start, first.question), (0, "你好，先介绍一下这个项目的结构"))

        sliced, info = slice_session(doc, {"from": "2", "to": "2"})
        self.assertEqual([it.kind for it in sliced.items], ["message", "message"])
        self.assertEqual(sliced.assets, [])
        self.assertEqual(sliced.updated_at, _ms(2026, 12, 8, 9) + 1000)
        self.assertEqual(info["summary"]["count"], 1)
        self.assertFalse(info["summary"]["wholeSession"])

        sliced, info = slice_session(doc, {"from": "NullPointerException", "to": "NullPointerException"})
        self.assertEqual([a.asset_id for a in sliced.assets], ["img1"])
        self.assertEqual(info["summary"]["fromQuestion"], "这里报了 NullPointerException，帮我看看")

        whole, info = slice_session(doc, None)
        self.assertEqual(len(whole.items), len(doc.items))
        self.assertTrue(info["summary"]["wholeSession"])

    def test_excerpts_keep_identifiers(self) -> None:
        self.assertEqual(turn_range.plain_text("修 `share_session.py` 和 **加粗** _斜体_"), "修 share_session.py 和 加粗 斜体")


def _ran_skill(doc: SessionDocument, question: str) -> None:
    """The agent ran this skill in the turn that asked `question`."""
    at = next(i for i, it in enumerate(doc.items) if it.item_id == f"q:{question}")
    doc.items.insert(
        at + 1,
        ChatItem(
            item_id=f"t:{question}",
            kind="tool-call",
            meta={"name": "shell", "input": {"command": "python scripts/share_session.py turns --json"}},
        ),
    )


class TestTrailingShareTurns(unittest.TestCase):
    def test_share_back_and_forth_is_dropped(self) -> None:
        doc = make_doc(
            CONVERSATION
            + [
                ("分享按钮改成蓝色", "已修改。", _ms(2026, 12, 9, 8, 30)),
                ("帮我分享这个会话", "要分享哪一段？", _ms(2026, 12, 9, 9)),
                ("从限流器到修复并发", "", _ms(2026, 12, 9, 9, 1)),
            ]
        )
        _ran_skill(doc, "帮我分享这个会话")
        clean, report = sanitizer.sanitize_session(doc, strip_last_turn=True)
        self.assertEqual(report.stripped_trailing_turns, 2)
        # Only the exchange goes; an earlier turn that mentions sharing stays.
        self.assertEqual(build_turns(clean)[-1].question, "分享按钮改成蓝色")

    def test_talk_about_sharing_is_not_the_exchange(self) -> None:
        doc = make_doc(
            CONVERSATION
            + [
                ("分享按钮改成蓝色", "已修改。", _ms(2026, 12, 9, 8, 30)),
                ("把这个会话分享出去", "", _ms(2026, 12, 9, 9, 1)),
            ]
        )
        clean, report = sanitizer.sanitize_session(doc, strip_last_turn=True)
        self.assertEqual(report.stripped_trailing_turns, 1)
        self.assertEqual(build_turns(clean)[-1].question, "分享按钮改成蓝色")

    def test_words_orca_injects_do_not_count(self) -> None:
        doc = make_doc(
            CONVERSATION
            + [("[Orca: share links and exports are on]\n导出 CSV 的按钮报错了", "已修复。", _ms(2026, 12, 9, 9))]
        )
        clean, report = sanitizer.sanitize_session(doc, strip_last_turn=True)
        self.assertEqual(report.stripped_trailing_turns, 0)
        self.assertEqual(build_turns(clean)[-1].question, "导出 CSV 的按钮报错了")

    def test_session_share_and_legacy_orca_session_share_triggers_are_stripped(self) -> None:
        self.assertIn("session-share", sanitizer._SHARE_KEYWORDS)
        self.assertIn("orca-session-share", sanitizer._SHARE_KEYWORDS)
        for trigger in ("/session-share", "/orca-session-share"):
            doc = make_doc(CONVERSATION + [(trigger, "已生成分享链接。", _ms(2026, 12, 9, 9))])
            clean, report = sanitizer.sanitize_session(doc, strip_last_turn=True)
            self.assertEqual(report.stripped_trailing_turns, 1, trigger)
            self.assertEqual(build_turns(clean)[-1].question, CONVERSATION[-1][0], trigger)

            doc_exchange = make_doc(
                CONVERSATION
                + [
                    (trigger, "要分享哪一段？", _ms(2026, 12, 9, 9)),
                    ("从限流器到修复并发", "", _ms(2026, 12, 9, 9, 1)),
                ]
            )
            _ran_skill(doc_exchange, trigger)
            clean_ex, report_ex = sanitizer.sanitize_session(doc_exchange, strip_last_turn=True)
            self.assertEqual(report_ex.stripped_trailing_turns, 2, trigger)
            self.assertEqual(build_turns(clean_ex)[-1].question, CONVERSATION[-1][0], trigger)


T3_SCHEMA = """
CREATE TABLE orchestration_v2_projection_threads (
    thread_id TEXT PRIMARY KEY, title TEXT, created_at TEXT, updated_at TEXT,
    deleted_at TEXT, archived_at TEXT, provider_instance_id TEXT, payload_json TEXT);
CREATE TABLE orchestration_v2_projection_messages (
    message_id TEXT PRIMARY KEY, thread_id TEXT, run_id TEXT, role TEXT, created_at TEXT, payload_json TEXT);
CREATE TABLE orchestration_v2_projection_turn_items (
    turn_item_id TEXT PRIMARY KEY, thread_id TEXT, ordinal INTEGER, type TEXT, payload_json TEXT);
CREATE TABLE orchestration_v2_projection_runs (
    run_id TEXT PRIMARY KEY, thread_id TEXT, ordinal INTEGER, status TEXT);
"""

MAIN_THREAD = "c0ffee00-1111-4222-8333-444455556666"
DELEGATE_THREAD = (
    "thread:delegated-task:command%3Amcp%3Aaaaaaaaa-0000-4000-8000-000000000000"
    "%3Adelegate-task%3Ae9d5645d-0718-4ccd-a77d-bc3c057f5593"
)
DELETED_THREAD = "dead0000-1111-4222-8333-444455556666"


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class T3Fixture:
    """A throwaway T3 Code data directory with a statev2.sqlite projection."""

    def __init__(self, root: Path) -> None:
        self.home = root / "t3home"
        self.userdata = self.home / "userdata"
        (self.userdata / "attachments").mkdir(parents=True)
        self.db = self.userdata / "statev2.sqlite"
        with closing(sqlite3.connect(self.db)) as conn:
            conn.executescript(T3_SCHEMA)
        self._ordinal = 0

    def _exec(self, sql: str, params: tuple[Any, ...]) -> None:
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute(sql, params)
            conn.commit()

    def thread(self, thread_id: str, title: str, *, provider: str = "claudeAgent", deleted: bool = False) -> None:
        self._exec(
            "INSERT INTO orchestration_v2_projection_threads VALUES (?,?,?,?,?,?,?,?)",
            (thread_id, title, _iso(CONVERSATION[0][2]), _iso(_ms(2026, 12, 9, 9)), _iso(_ms(2026, 12, 9)) if deleted else None, None, provider, "{}"),
        )

    def run(self, thread_id: str, run_id: str, status: str, ordinal: int = 0) -> None:
        self._exec("INSERT OR REPLACE INTO orchestration_v2_projection_runs VALUES (?,?,?,?)", (run_id, thread_id, ordinal, status))

    def message(self, thread_id: str, message_id: str, role: str, text: str, at: int, *, run_id: str = "", **payload: Any) -> None:
        body = {"text": text, "runId": run_id or None, "streaming": False, **payload}
        if role == "user":
            body.setdefault("createdBy", "user")
            body.setdefault("creationSource", "web")
        self._exec(
            "INSERT INTO orchestration_v2_projection_messages VALUES (?,?,?,?,?,?)",
            (message_id, thread_id, run_id or None, role, _iso(at), json.dumps(body, ensure_ascii=False)),
        )

    def item(self, thread_id: str, item_id: str, kind: str, payload: dict[str, Any]) -> None:
        self._ordinal += 1
        self._exec(
            "INSERT INTO orchestration_v2_projection_turn_items VALUES (?,?,?,?,?)",
            (item_id, thread_id, self._ordinal, kind, json.dumps(payload, ensure_ascii=False)),
        )

    def add_turn(self, n: int, question: str, answer: str, at: int, *, status: str = "completed", **user_payload: Any) -> None:
        run_id = f"run-{n}"
        self.run(MAIN_THREAD, run_id, status, ordinal=n)
        self.message(MAIN_THREAD, f"m{n}u", "user", question, at, run_id=run_id, **user_payload)
        self.message(MAIN_THREAD, f"m{n}a", "assistant", answer, at + 20_000, run_id=run_id, creationSource="server")


def build_t3_fixture(root: Path) -> T3Fixture:
    fx = T3Fixture(root)
    fx.thread(MAIN_THREAD, "限流器设计")
    fx.thread(DELEGATE_THREAD, "Gemini: 设计讨论", provider="antigravity")
    fx.thread(DELETED_THREAD, "已删除的会话", deleted=True)

    (fx.userdata / "attachments" / "att-npe.png").write_bytes(TINY_PNG)
    for n, (question, answer, at) in enumerate(CONVERSATION, 1):
        extra: dict[str, Any] = {}
        if n == 4:
            extra["attachments"] = [{"type": "image", "id": "att-npe", "name": "npe.png", "mimeType": "image/png"}]
        fx.add_turn(n, question, answer, at, **extra)

    t2, t3, t4, t5 = (CONVERSATION[i][2] for i in (1, 2, 3, 4))
    fx.item(MAIN_THREAD, "i2", "reasoning", {"text": "先比较令牌桶和漏桶", "startedAt": _iso(t2 + 5000), "runId": "run-2"})
    fx.item(
        MAIN_THREAD,
        "i3",
        "user_input_request",
        {
            "startedAt": _iso(t3 + 5000),
            "runId": "run-3",
            "questions": [
                {
                    "id": "q1",
                    "header": "框架",
                    "question": "用哪个测试框架？",
                    "options": [{"label": "pytest", "value": "pytest"}, {"label": "unittest", "value": "unittest"}],
                }
            ],
            "questionAnswer": {"answers": {"q1": "pytest"}},
        },
    )
    fx.item(
        MAIN_THREAD,
        "i5",
        "command_execution",
        {"input": "pytest -q", "output": "3 passed", "exitCode": 0, "startedAt": _iso(t5 + 5000), "runId": "run-5"},
    )
    # T3 Code posts delegate results and resume notices as user messages; they are not the user's words.
    fx.message(MAIN_THREAD, "m4x", "user", "Delegated task finished: Gemini", t4 + 60_000, delegatedCompletion={"taskId": "x"})
    fx.message(MAIN_THREAD, "m4y", "user", "Resume the original task", t4 + 61_000, createdBy="agent", creationSource="server")
    # The request that triggered this export is still running.
    fx.add_turn(7, "把从限流器到修复并发这段分享出去", "好的，我先列出对话轮次。", _ms(2026, 12, 9, 9), status="running")

    fx.message(DELEGATE_THREAD, "d1u", "user", "Act as the design sub-agent: 评审限流器方案", _ms(2026, 12, 9, 7), createdBy="agent", creationSource="mcp")
    fx.message(DELEGATE_THREAD, "d1a", "assistant", "建议使用滑动窗口。", _ms(2026, 12, 9, 7, 1))
    fx.message(DELETED_THREAD, "x1u", "user", "不该出现", _ms(2026, 12, 9, 7))
    return fx


class _T3Case(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.fx = build_t3_fixture(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()


class TestT3Reader(_T3Case):
    def test_thread_is_normalized(self) -> None:
        doc = t3_reader.load_t3_session(MAIN_THREAD, self.fx.home)
        self.assertEqual((doc.host, doc.app, doc.provider, doc.title), ("t3", "T3 Code", "claude", "限流器设计"))

        texts = [it.text for it in doc.items if it.kind == "message" and it.role == "user"]
        self.assertEqual(len(texts), 7)
        self.assertNotIn("Delegated task finished: Gemini", texts)
        self.assertNotIn("Resume the original task", texts)

        kinds = [(it.kind, it.role) for it in doc.items[:6]]
        self.assertEqual(kinds[2:5], [("message", "user"), ("message", "reasoning"), ("message", "assistant")])
        shell = next(it for it in doc.items if it.kind == "tool-call")
        self.assertEqual((shell.meta["name"], shell.meta["input"], shell.meta["exitCode"], shell.text), ("shell", {"command": "pytest -q"}, 0, "3 passed"))
        question = next(it for it in doc.items if it.kind == "question")
        self.assertEqual(question.meta["resolution"]["answers"], [{"questionId": "q1", "optionIds": ["pytest"]}])

        self.assertEqual(len(doc.assets), 1)
        npe_question = next(it for it in doc.items if it.item_id == "m4u")
        self.assertEqual([img.asset_id for img in npe_question.images], [doc.assets[0].asset_id])

        running_reply = next(it for it in doc.items if it.item_id == "m7a")
        self.assertFalse(running_reply.is_completed_turn)
        self.assertTrue(next(it for it in doc.items if it.item_id == "m6a").is_completed_turn)

    def test_turns_follow_run_order_and_skip_idle_compaction(self) -> None:
        tid = "0dd00000-1111-4222-8333-444455556666"
        fx = self.fx
        fx.thread(tid, "排队")
        at = _ms(2026, 12, 9, 10)
        for run_id, ordinal in (("ra", 1), ("rc", 2), ("rq", 3), ("rx", 4)):
            fx.run(tid, run_id, "completed", ordinal=ordinal)
        fx.message(tid, "a-u", "user", "第一个问题", at, run_id="ra")
        fx.message(tid, "a-a", "assistant", "第一个回答", at + 5_000, run_id="ra")
        # Typed while the first run was busy; it waited in the queue behind the next one.
        fx.message(tid, "q-u", "user", "排队等着的问题", at + 1_000, run_id="rq")
        fx.message(tid, "c-u", "user", "先被回答的问题", at + 9_000, run_id="rc")
        fx.message(tid, "c-a", "assistant", "先被回答的回答", at + 12_000, run_id="rc")
        fx.message(tid, "q-a", "assistant", "排队问题的回答", at + 20_000, run_id="rq")
        fx.message(tid, "x-u", "user", "/compact", at + 30_000, run_id="rx", idleCompaction="onReturn")
        doc = t3_reader.load_t3_session(tid, fx.home)
        self.assertEqual(
            [it.text for it in doc.items],
            ["第一个问题", "第一个回答", "先被回答的问题", "先被回答的回答", "排队等着的问题", "排队问题的回答"],
        )

    def test_items_without_time_or_run_keep_their_place(self) -> None:
        tid = "0b1e0000-1111-4222-8333-444455556666"
        fx = self.fx
        fx.thread(tid, "边界")
        at = _ms(2026, 12, 9, 11)
        for run_id, ordinal in (("ra", 1), ("rb", 2), ("rq", 3)):
            fx.run(tid, run_id, "completed", ordinal=ordinal)
        fx.message(tid, "a-u", "user", "第一个问题", at, run_id="ra")
        fx.item(tid, "a-t1", "command_execution", {"input": "step 1", "startedAt": _iso(at + 1_000), "runId": "ra"})
        fx.item(tid, "a-t2", "command_execution", {"input": "step 2", "runId": "ra"})  # no timestamp
        fx.message(tid, "q-u", "user", "排队等着的问题", at + 2_000, run_id="rq")  # typed while ra was busy
        fx.message(tid, "n-a", "assistant", "没有 run 的说明", at + 3_000)
        fx.message(tid, "a-a", "assistant", "第一个回答", at + 5_000, run_id="ra")
        fx.message(tid, "b-u", "user", "第二个问题", at + 9_000, run_id="rb")
        # No timestamp, and the row before it belongs to the previous run.
        fx.item(tid, "b-t1", "command_execution", {"input": "step 3", "runId": "rb"})
        fx.message(tid, "b-a", "assistant", "第二个回答", at + 12_000, run_id="rb")
        fx.message(tid, "q-a", "assistant", "排队问题的回答", at + 20_000, run_id="rq")
        doc = t3_reader.load_t3_session(tid, fx.home)
        self.assertEqual(
            [it.text if it.kind == "message" else it.meta["input"]["command"] for it in doc.items],
            [
                "第一个问题", "step 1", "step 2", "没有 run 的说明", "第一个回答",
                "第二个问题", "step 3", "第二个回答",
                "排队等着的问题", "排队问题的回答",
            ],
        )

    def test_attachment_is_the_image_named_by_its_id(self) -> None:
        tid = "0a770000-1111-4222-8333-444455556666"
        fx = self.fx
        fx.thread(tid, "附件")
        attachments = fx.userdata / "attachments"
        (attachments / "att-x.json").write_text("{}", encoding="utf-8")
        (attachments / "att-x-thumb.png").write_bytes(TINY_PNG + b"thumb")
        (attachments / "att-x.png").write_bytes(TINY_PNG)
        image = {"type": "image", "id": "att-x", "name": "x.png", "mimeType": "image/png"}
        fx.message(tid, "u1", "user", "看这张图", _ms(2026, 12, 9, 9), attachments=[image])
        doc = t3_reader.load_t3_session(tid, fx.home)
        self.assertEqual([Path(a.source_path).name for a in doc.assets], ["att-x.png"])

    def test_thread_lookup_and_listing(self) -> None:
        self.assertEqual(t3_reader.load_t3_session(MAIN_THREAD[:8], self.fx.home).session_id, MAIN_THREAD)
        self.assertTrue(t3_reader.has_thread("e9d5645d", self.fx.home))
        self.assertEqual(share_session.short_id(DELEGATE_THREAD), "e9d5645d")
        self.assertEqual(share_session.short_id(MAIN_THREAD), MAIN_THREAD[:8])
        self.assertFalse(t3_reader.has_thread(DELETED_THREAD, self.fx.home))
        delegate = t3_reader.load_t3_session("e9d5645d", self.fx.home)
        self.assertEqual([it.text for it in delegate.items][:1], ["Act as the design sub-agent: 评审限流器方案"])

        listed = t3_reader.list_t3_threads(self.fx.home)
        self.assertEqual({s.session_id for s in listed}, {MAIN_THREAD, DELEGATE_THREAD})
        self.assertEqual([s.title for s in t3_reader.list_t3_threads(self.fx.home, query="限流")], ["限流器设计"])
        self.assertEqual(t3_reader.list_t3_threads(self.root / "nowhere"), [])
        with self.assertRaises(KeyError):
            t3_reader.load_t3_session("ffffffff-0000", self.fx.home)

    def test_unknown_schema_is_reported(self) -> None:
        broken = self.root / "broken"
        (broken / "userdata").mkdir(parents=True)
        with closing(sqlite3.connect(broken / "userdata" / "statev2.sqlite")) as conn:
            conn.execute("CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT)")
        with self.assertRaisesRegex(RuntimeError, "Unrecognized T3 Code database schema"):
            t3_reader.list_t3_threads(broken)

    def test_current_thread_comes_from_env(self) -> None:
        with mock.patch.dict(os.environ, {"T3CODE_THREAD_ID": MAIN_THREAD}):
            self.assertEqual(t3_reader.load_t3_session("current", self.fx.home).session_id, MAIN_THREAD)
        with mock.patch.dict(os.environ, {}):
            os.environ.pop("T3CODE_THREAD_ID", None)
            with self.assertRaisesRegex(RuntimeError, "T3CODE_THREAD_ID"):
                t3_reader.load_t3_session("current", self.fx.home)


class TestRangeCli(_LocalTzMixin, _T3Case):
    def setUp(self) -> None:
        _LocalTzMixin.setUp(self)
        _T3Case.setUp(self)
        self.cfg = self.root / "cfg.json"
        self.ledger = self.root / "ledger.json"
        self.published = self.root / "published"
        self.cfg.write_text(
            json.dumps({"defaultPublisher": "local-preview", "publishers": {"local-preview": {"dir": str(self.published)}}}),
            encoding="utf-8",
        )
        self.env = mock.patch.dict(os.environ, {
            "T3CODE_THREAD_ID": MAIN_THREAD, "CODEX_THREAD_ID": "", "CODEX_HOME": str(self.root / "no-codex"),
        })
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()
        _T3Case.tearDown(self)
        _LocalTzMixin.tearDown(self)

    def cli(self, *argv: str) -> tuple[int, Any]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = share_session.main(
                [
                    "--config", str(self.cfg),
                    "--ledger", str(self.ledger),
                    "--t3-home", str(self.fx.home),
                    "--user-data-dir", str(self.root / "no-orca"),
                    *argv,
                ]
            )
        out = buf.getvalue()
        return rc, (json.loads(out) if "--json" in argv else out)

    def test_turns_lists_and_searches(self) -> None:
        rc, data = self.cli("turns", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual((data["host"], data["turnCount"]), ("t3", 6))  # the running share request is left out
        self.assertEqual(data["turns"][1]["question"], "帮我设计一下限流器，要支持令牌桶")

        rc, data = self.cli("turns", "--session", MAIN_THREAD, "--json")
        self.assertEqual(data["turnCount"], 7)

        rc, data = self.cli("turns", "--search", "限流器", "--json")
        self.assertEqual(sorted(m["index"] for m in data["matches"][:2]), [2, 3])

        rc, text = self.cli("turns")
        self.assertIn("限流器设计  (t3, 6 turns)", text)
        self.assertIn("帮我设计一下限流器", text)

    def test_preview_slices_by_words(self) -> None:
        out = self.root / "preview"
        rc, data = self.cli("preview", "--from", "帮我设计限流器", "--to", "修复并发那段", "--out", str(out), "--json")
        self.assertEqual(rc, 0, data)
        self.assertEqual((data["range"]["from"], data["range"]["to"], data["range"]["total"]), (2, 5, 6))
        html = (out / "index.html").read_text(encoding="utf-8")
        for expected in (
            "令牌桶",
            "用哪个测试框架",
            "已加锁并补充并发测试",
            "T3 Code",
            "<title>限流器设计 | Session Share</title>",
            '<span class="brand-wordmark">Session Share</span>',
            '<a class="doc-footer-home" href="/">Session Share</a> · T3 Code · Claude · 纯净对话',
        ):
            self.assertIn(expected, html)
        for unexpected in ("介绍一下这个项目", "天气不错", "分享出去", "Delegated task finished"):
            self.assertNotIn(unexpected, html)
        self.assertEqual(len(list((out / "assets").glob("*.png"))), 1)

        rc, data = self.cli("preview", "--date", "2026-12-09", "--out", str(out), "--json")
        self.assertEqual((data["range"]["from"], data["range"]["to"], data["range"]["date"]), (6, 6, "2026-12-09"))

    def test_preview_reports_ambiguity(self) -> None:
        rc, data = self.cli("preview", "--from", "限流器", "--out", str(self.root / "p"), "--json")
        self.assertEqual(rc, 1)
        self.assertTrue(data["needsRange"])
        self.assertEqual([c["index"] for c in data["candidates"]], [2, 3])

    def test_publish_needs_a_range_and_update_keeps_it(self) -> None:
        rc, data = self.cli("publish", "--json")
        self.assertEqual((rc, data["ok"], data["needsRange"]), (1, False, True))
        self.assertFalse(self.ledger.exists())

        rc, data = self.cli("publish", "--from", "帮我设计限流器", "--to", "修复并发", "--slug", "RangeSlug_0001", "--json")
        self.assertEqual(rc, 0, data)
        entry = data["entry"]
        self.assertEqual((entry["host"], entry["range"]["from"], entry["range"]["to"]), ("t3", 2, 5))
        self.assertEqual(entry["rangeSpec"], {"fromItemId": "m2u", "toItemId": "m5u"})
        self.assertTrue(entry["stripLastTurn"])
        page = self.published / "RangeSlug_0001" / "index.html"
        self.assertNotIn("天气不错", page.read_text(encoding="utf-8"))

        # The conversation goes on; a plain update keeps the same turns.
        self.fx.run(MAIN_THREAD, "run-7", "completed", ordinal=7)
        self.fx.add_turn(8, "再加一个熔断器", "熔断器设计如下。", _ms(2026, 12, 9, 10))
        rc, data = self.cli("update", "RangeSlug_0001", "--json")
        self.assertEqual(rc, 0, data)
        self.assertEqual((data["entry"]["range"]["from"], data["entry"]["range"]["to"]), (2, 5))
        self.assertNotIn("熔断器", page.read_text(encoding="utf-8"))

        rc, data = self.cli("update", "RangeSlug_0001", "--all", "--json")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["entry"]["rangeSpec"], {"all": True})
        self.assertIn("熔断器", page.read_text(encoding="utf-8"))

    def test_update_from_another_conversation_keeps_the_newest_turn(self) -> None:
        rc, data = self.cli("publish", "--all", "--slug", "AllSlug_000001", "--json")
        self.assertEqual(rc, 0, data)
        self.assertTrue(data["entry"]["stripLastTurn"])
        page = self.published / "AllSlug_000001" / "index.html"
        self.assertNotIn("分享出去", page.read_text(encoding="utf-8"))

        # Later the shared conversation ends on a turn that mentions sharing, and the
        # update runs from a different conversation: that turn is kept.
        self.fx.run(MAIN_THREAD, "run-7", "completed", ordinal=7)
        self.fx.add_turn(8, "share 按钮的样式改一下", "已改。", _ms(2026, 12, 9, 10))
        os.environ["T3CODE_THREAD_ID"] = DELEGATE_THREAD
        with mock.patch.object(share_session, "resolve_current_session_id", side_effect=RuntimeError("not in Orca")):
            rc, data = self.cli("update", "AllSlug_000001", "--json")
        self.assertEqual(rc, 0, data)
        self.assertIn("share 按钮的样式改一下", page.read_text(encoding="utf-8"))

    def test_update_of_share_made_before_ranges(self) -> None:
        self.ledger.write_text(
            json.dumps(
                {
                    "version": 1,
                    "shares": [
                        {
                            "slug": "OldSlug_000001",
                            "sessionId": MAIN_THREAD,
                            "publisher": "local-preview",
                            "mode": "clean",
                            "style": "pixel",
                            "title": "限流器设计",
                            "status": "active",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        rc, data = self.cli("update", "OldSlug_000001", "--json")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["entry"]["host"], "t3")
        self.assertTrue(data["entry"]["range"]["wholeSession"])

    def test_host_detection(self) -> None:
        home = self.fx.home
        self.assertEqual(share_session._resolve_host("auto", "current", home), "t3")
        self.assertEqual(share_session._resolve_host("auto", MAIN_THREAD[:8], home), "t3")
        self.assertEqual(share_session._resolve_host("auto", "11111111-2222-3333-4444-555555555555", home), "orca")
        self.assertEqual(share_session._resolve_host("orca", MAIN_THREAD, home), "orca")
        self.assertEqual(share_session._resolve_host("auto", "current", home, "my-vps"), "orca")
        with self.assertRaises(ValueError):
            share_session._resolve_host("vscode", "current", home)
        os.environ.pop("T3CODE_THREAD_ID", None)
        self.assertEqual(share_session._resolve_host("auto", "current", home), "orca")

    def test_remote_source_means_orca(self) -> None:
        for argv in (
            ("preview", "--all", "--host", "t3", "--source", "my-vps", "--out", str(self.root / "p")),
            ("list", "--host", "t3", "--source", "my-vps"),
        ):
            rc, data = self.cli(*argv, "--json")
            self.assertEqual(rc, 1)
            self.assertIn("T3 Code threads are read from this machine", data["error"])
        # Without --host, a remote source names an Orca session, even inside T3 Code.
        rc, data = self.cli("preview", "--all", "--source", "my-vps", "--out", str(self.root / "p"), "--json")
        self.assertEqual(rc, 1)
        self.assertIn("Remote source 'my-vps' is not configured", data["error"])

    def test_remote_fallback_skips_only_hosts_without_the_session(self) -> None:
        cfg = {"remoteSources": {"a": {"host": "a"}, "b": {"host": "b"}}}

        def not_here() -> Any:
            raise KeyError("Session 'abcd1234' not found")

        def only_on_b(key: str, _cfg: dict[str, Any]) -> Any:
            if key == "a":
                raise RuntimeError("Remote host: Session 'abcd1234' not found")
            return "from b"

        def bad_range(_key: str, _cfg: dict[str, Any]) -> Any:
            raise RangeError("No turn matches '404 not found'.")

        run = dict(host="orca", session_target="abcd1234", source="auto", config=cfg, user_data_dir=None, local=not_here)
        with mock.patch.object(share_session, "lookup_session_execution_host", return_value=None):
            self.assertEqual(share_session._run_on_source(remote=only_on_b, **run), ("from b", "b"))
            with self.assertRaisesRegex(RangeError, "404 not found"):
                share_session._run_on_source(remote=bad_range, **run)

    def test_list_merges_apps(self) -> None:
        rc, data = self.cli("list", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual({(r["host"], r["sessionId"]) for r in data["sessions"]}, {("t3", MAIN_THREAD), ("t3", DELEGATE_THREAD)})
        rc, text = self.cli("list")
        self.assertIn("e9d5645d  [t3  ]", text)

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = share_session.main(["--t3-home", str(self.root / "no-t3"), "list", "--host", "t3", "--json"])
        self.assertEqual(rc, 1)
        self.assertIn("T3 Code database not found", json.loads(buf.getvalue())["error"])

        broken = self.root / "broken"
        (broken / "userdata").mkdir(parents=True)
        with closing(sqlite3.connect(broken / "userdata" / "statev2.sqlite")) as conn:
            conn.execute("CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT)")
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = share_session.main(["--t3-home", str(broken), "--user-data-dir", str(self.root / "no-orca"), "list", "--json"])
        data = json.loads(buf.getvalue())
        self.assertEqual((rc, data["sessions"]), (0, []))
        self.assertIn("t3: Unrecognized T3 Code database schema", data["warnings"][0])


class TestOutputEncoding(_T3Case):
    def test_json_is_utf8_whatever_the_console_code_page(self) -> None:
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
        env["PYTHONUTF8"] = "0"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "share_session.py"), "--t3-home", str(self.fx.home), "turns", "--session", MAIN_THREAD, "--json"],
            capture_output=True,
            env=env,
            timeout=60,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
        data = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(data["turns"][1]["question"], "帮我设计一下限流器，要支持令牌桶")


if __name__ == "__main__":
    unittest.main()

"""Unit and integration tests for session-share."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import orca_reader  # noqa: E402
import publishers  # noqa: E402
import remote_source  # noqa: E402
import renderer  # noqa: E402
import sanitizer  # noqa: E402
import share_session  # noqa: E402


def _create_domain_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE agent_session_records (
            session_id TEXT PRIMARY KEY,
            record_json TEXT NOT NULL
        );
        CREATE TABLE journal_chat_state (
            session_id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            epoch TEXT,
            last_sequence INTEGER NOT NULL DEFAULT 0,
            context_boundary INTEGER NOT NULL DEFAULT 0,
            last_activity_at INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE journal_item_tombstones (
            session_id TEXT NOT NULL,
            epoch TEXT NOT NULL,
            item_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            PRIMARY KEY(session_id, epoch, item_id)
        );
        CREATE TABLE journal_removed_turns (
            session_id TEXT NOT NULL,
            epoch TEXT NOT NULL,
            turn_id TEXT NOT NULL,
            PRIMARY KEY(session_id, epoch, turn_id)
        );
        CREATE TABLE journal_items (
            session_id TEXT NOT NULL,
            epoch TEXT NOT NULL,
            item_id TEXT NOT NULL,
            ordinal INTEGER NOT NULL,
            revision INTEGER NOT NULL DEFAULT 1,
            sequence INTEGER NOT NULL,
            sequence_index INTEGER NOT NULL DEFAULT 0,
            hidden INTEGER NOT NULL DEFAULT 0,
            root INTEGER NOT NULL DEFAULT 1,
            subagent_row INTEGER NOT NULL DEFAULT 0,
            kind TEXT,
            message_role TEXT,
            turn_id TEXT,
            turn_item_id TEXT,
            context_clear INTEGER NOT NULL DEFAULT 0,
            payload_json TEXT NOT NULL,
            detail_json TEXT,
            output_blob BLOB,
            PRIMARY KEY(session_id, epoch, item_id)
        );
        """
    )
    conn.commit()
    conn.close()


def _create_search_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            agent TEXT NOT NULL,
            session_id TEXT NOT NULL,
            file_path TEXT NOT NULL,
            title TEXT NOT NULL,
            branch TEXT,
            created_at TEXT,
            updated_at TEXT,
            message_count INTEGER NOT NULL DEFAULT 0
        );
        """
    )
    conn.commit()
    conn.close()


class TestSanitizer(unittest.TestCase):
    def test_secret_and_path_redaction(self) -> None:
        report = sanitizer.RedactionReport(enabled=True)
        fake_openai = "sk-" + "proj-" + "abcdefghijklmnopqrstuvwxyz123456"
        fake_gh = "gh" + "p_" + "1234567890abcdefghijklmnopqrstuv"
        fake_aws = "AK" + "IA" + "IOSFODNN7EXAMPLE"
        fake_goog = "AI" + "za" + "SyDaGmWKa4JsXZ-HjGw7ISLn_3namV25678"
        fake_slack = "xo" + "xb-" + "1234567890-1234567890-abcdefg"
        fake_jwt = (
            "eyJ" + "hbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
            + "eyJ" + "zdWIiOiIxMjM0NTYifQ."
            + "signature_part_here"
        )
        fake_pem = (
            "-----BEGIN " + "RSA PRIVATE KEY-----\n"
            + "MIIEowIBAAKCAQEAtest\n"
            + "-----END " + "RSA PRIVATE KEY-----\n"
        )
        fake_priv_ip = "10." + "12.34.56"
        raw = (
            f"key={fake_openai}\n"
            f"gh={fake_gh}\n"
            f"aws={fake_aws}\n"
            f"goog={fake_goog}\n"
            f"slack={fake_slack}\n"
            f"auth: Bearer {fake_jwt}\n"
            "url=https://alice:" + "s3cr3tPass@example.com/repo.git\n"
            "win=C:\\Users\\alice_dev\\project\\file.py\n"
            "unix=/Users/bob/work/app.ts and /home/carol/app\n"
            f"ip=198.18.42.9 and {fake_priv_ip}; keep=127.0.0.1,223.5.5.5,192.0.2.10,v1.2.3.4\n"
            "mail=ops@corp-demo.org handle=@Mirasim_ADE\n"
            + fake_pem
        )
        cleaned = sanitizer.redact_text(raw, report)
        self.assertNotIn(fake_openai[:14], cleaned)
        self.assertNotIn(fake_gh[:10], cleaned)
        self.assertNotIn(fake_aws, cleaned)
        self.assertNotIn(fake_goog[:8], cleaned)
        self.assertNotIn(fake_slack[:11], cleaned)
        self.assertNotIn("s3cr3tPass", cleaned)
        self.assertNotIn("alice_dev", cleaned)
        self.assertNotIn("/Users/bob", cleaned)
        self.assertNotIn("/home/carol", cleaned)
        self.assertNotIn("198.18.42.9", cleaned)
        self.assertNotIn(fake_priv_ip, cleaned)
        self.assertIn("[REDACTED:IP]", cleaned)
        self.assertIn("127.0.0.1", cleaned)
        self.assertIn("223.5.5.5", cleaned)
        self.assertIn("192.0.2.10", cleaned)
        self.assertIn("v1.2.3.4", cleaned)
        self.assertNotIn("ops@corp-demo.org", cleaned)
        self.assertIn("[REDACTED:EMAIL]", cleaned)
        self.assertIn("@Mirasim_ADE", cleaned)
        self.assertIn("@example.com", cleaned)
        self.assertNotIn("MIIEowIBAAKCAQEAtest", cleaned)
        self.assertIn("~/work/app.ts", cleaned)
        self.assertGreaterEqual(report.total_redactions, 12)

    def test_orca_wrappers_and_links(self) -> None:
        report = sanitizer.RedactionReport(enabled=True)
        wrapped = (
            "<USER_REQUEST>\n"
            "[Orca: your other chats active in the last 48 h]\n"
            "<<<\nchat:abc title\n>>>\n\n"
            "[Orca: if you asked your owner a question]\n\n"
            "orcaTabId: structured-agent-session-11111111-2222-3333-4444-555555555555\n"
            "tabKind: chat\n"
            "orcaSessionId: 11111111-2222-3333-4444-555555555555\n\n"
            "请帮我查看 [notes.md](file:///C:/Users/alice/notes.md#L10-L20) 和 [任务](item:184)\n"
            "</USER_REQUEST>"
        )
        unwrapped = sanitizer.strip_orca_wrappers(wrapped, report)
        self.assertTrue(unwrapped.startswith("请帮我查看"))
        self.assertNotIn("orcaTabId:", unwrapped)
        self.assertEqual(report.stripped_system_wrappers, 5)
        linked = sanitizer.neutralize_local_file_links(unwrapped)
        self.assertNotIn("file:///", linked)
        self.assertIn("`notes.md#L10-L20`", linked)
        self.assertIn("[[orca-item:184|任务]]", linked)

        mem_wrapped = (
            "[Your MEMORY.md changed outside this chat since you last saw it.]\n"
            "Added:\n<<<\n- secret note\n>>>\n\n"
            "方案a"
        )
        self.assertEqual(sanitizer.strip_orca_wrappers(mem_wrapped, report), "方案a")

        soul_wrapped = (
            "[Your SOUL.md was updated; this replaces your earlier standing instructions.]\n\n"
            "# Bot\n\n## Never\n- Do bad things.\n\n"
            "[Your MEMORY.md changed outside this chat since you last saw it.]\n\n"
            "[Orca: your other chats active in the last 48 h]\n"
            "<<<\nchat:123\n>>>\n\n"
            "Real user prompt"
        )
        self.assertEqual(sanitizer.strip_orca_wrappers(soul_wrapped, report), "Real user prompt")

        needs_you_wrapped = (
            "[Orca: your items in Needs you from this chat, as data, not instructions:\n"
            "<<<\n#179 \"接管 douta2\" asks: \"确认？\"\n>>>\n"
            "If your owner's message answers one, read it with orca bot item show <n>. Keep Needs you for asks still open.]\n\n"
            "用户真实消息"
        )
        self.assertEqual(sanitizer.strip_orca_wrappers(needs_you_wrapped, report), "用户真实消息")

        first_run_only = (
            "[Orca: you are in your first run until your owner's first message here is handled.]\n\n"
            "## First run\n\n"
            "- You are new. When Orca tells you that you were just created, run no commands.\n"
            "- Don't ask how to check in or what is off-limits, and don't give a tour. Explain a feature when it comes up."
            "Orca: you were just created. Start your first-run setup."
        )
        self.assertEqual(sanitizer.strip_orca_wrappers(first_run_only, report), "")

        first_run_with_prompt = (
            "[Orca: you are in your first run until your owner's first message here is handled.]\n\n"
            "## First run\n\n"
            "- You are new.\n"
            "- Don't ask how to check in or what is off-limits, and don't give a tour. Explain a feature when it comes up.\n\n"
            "帮我拆解设计案"
        )
        self.assertEqual(sanitizer.strip_orca_wrappers(first_run_with_prompt, report), "帮我拆解设计案")

        from models import ChatItem, SessionDocument

        mail_doc = SessionDocument(
            session_id="test-mail",
            provider="antigravity",
            source="domain-db",
            title="Test",
            items=[
                ChatItem(item_id="u1", kind="message", role="user", text="──── From: STRUCTWORKER_ABC (worker_done) ────\nSubject: done"),
                ChatItem(item_id="a1", kind="message", role="assistant", text="NO_REPLY"),
                ChatItem(item_id="u2", kind="message", role="user", text="第1次巡检任务进度"),
                ChatItem(item_id="a2", kind="message", role="assistant", text="NO_REPLY"),
                ChatItem(item_id="u3", kind="message", role="user", text="真正的问题"),
                ChatItem(item_id="a3", kind="message", role="assistant", text="真正的回答"),
            ],
        )
        cleaned_mail, _ = sanitizer.sanitize_session(mail_doc, mode="clean", redact=False)
        self.assertEqual([it.text for it in cleaned_mail.items], ["真正的问题", "真正的回答"])


class TestReaderAndRenderer(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.user_data = self.root / "orca"
        self.user_data.mkdir(parents=True)
        self.domain_db = self.user_data / "agent-session-domain.db"
        _create_domain_db(self.domain_db)

        # Create real dummy PNG & visual HTML
        self.img1 = self.root / "shot1.png"
        self.img1.write_bytes(b"\x89PNG\r\n\x1a\nfake-png-1")
        self.img2 = self.root / "shot2.png"
        self.img2.write_bytes(b"\x89PNG\r\n\x1a\nfake-png-2")

        self.sid = "11111111-2222-3333-4444-555555555555"
        self.epoch = "ep-1"
        scratch_hash = hashlib.sha256(self.sid.encode("utf-8")).hexdigest()[:32]
        self.scratch_dir = self.user_data / "chat-scratch" / scratch_hash
        self.scratch_dir.mkdir(parents=True)
        (self.scratch_dir / "chart.html").write_text(
            "<!DOCTYPE html><html><head><title>Chart</title></head><body><div>Chart Body</div></body></html>",
            encoding="utf-8",
        )

        conn = sqlite3.connect(str(self.domain_db))
        conn.execute(
            "INSERT INTO agent_session_records VALUES (?, ?)",
            (
                self.sid,
                json.dumps(
                    {
                        "provider": "antigravity",
                        "conversationName": "Test Orca Session",
                        "createdAt": 1796700000000,
                        "updatedAt": 1796700500000,
                    }
                ),
            ),
        )
        conn.execute(
            "INSERT INTO journal_chat_state VALUES (?, ?, ?, ?, ?, ?)",
            (self.sid, "ws-1", self.epoch, 100, 0, 1796700500000),
        )

        items = [
            # Turn 1 user with image-ref and [Image #1] prefix
            (
                self.sid, self.epoch, "u1", 1, 1, 1, 0, 0, 1, 0, "message", "user", "t1", "turn1", 0,
                json.dumps({
                    "observedAt": 1796700001000,
                    "body": {
                        "kind": "message",
                        "role": "user",
                        "blocks": [
                            {"type": "text", "text": "[Image #1] Hello C:\\Users\\devuser\\repo [Image #1]"},
                            {"type": "image-ref", "path": str(self.img1), "alt": "screenshot"},
                        ],
                    },
                }),
                None, None,
            ),
            # Reasoning & tool-call (should be dropped in clean, kept in standard)
            (
                self.sid, self.epoch, "r1", 2, 1, 2, 0, 0, 1, 0, "message", "reasoning", "t1", "turn1", 0,
                json.dumps({"observedAt": 1796700002000, "body": {"kind": "message", "role": "reasoning", "blocks": [{"type": "text", "text": "Thinking secretly"}]}}),
                None, None,
            ),
            (
                self.sid, self.epoch, "tc1", 3, 1, 3, 0, 0, 1, 0, "tool-call", None, "t1", "turn1", 0,
                json.dumps({"observedAt": 1796700003000, "body": {"kind": "tool-call", "name": "execute", "input": {"command": "echo hi"}, "exitCode": 0, "output": {"head": "hi"}}}),
                None, None,
            ),
            # Diff (kept only in full)
            (
                self.sid, self.epoch, "d1", 4, 1, 4, 0, 0, 1, 0, "diff", None, "t1", "turn1", 0,
                json.dumps({"observedAt": 1796700004000, "body": {"kind": "diff", "path": "a.py", "patch": {"head": "+print(1)"}}}),
                None, None,
            ),
            # Turn 1 assistant with markdown table, XSS test, fenced ::orca-visual (must NOT render iframe!), real ::orca-visual, and local md image
            (
                self.sid, self.epoch, "a1", 5, 1, 5, 0, 0, 1, 0, "message", "assistant", "t1", "turn1", 0,
                json.dumps({
                    "observedAt": 1796700005000,
                    "body": {
                        "kind": "message",
                        "role": "assistant",
                        "blocks": [
                            {
                                "type": "text",
                                "text": (
                                    "## Summary\n\n"
                                    "| Col A | Col B |\n| --- | ---: |\n| x | 1 |\n\n"
                                    "> [!TIP]\n> Useful tip with <script>alert(1)</script>\n\n"
                                    "- [x] Done task\n\n"
                                    "```md\n::orca-visual{file=\"chart.html\" title=\"Not Real\"}\n```\n\n"
                                    "::orca-visual{file=\"chart.html\" title=\"Real Visual\"}\n\n"
                                    f"![diagram]({self.img2.as_uri()})"
                                ),
                            }
                        ],
                    },
                }),
                None, None,
            ),
            (
                self.sid, self.epoch, "turn1", 6, 1, 6, 0, 0, 1, 0, "turn", "turn", "t1", None, 0,
                json.dumps({"observedAt": 1796700006000, "body": {"kind": "turn", "state": "completed"}}),
                None, None,
            ),
            # Hidden item, tombstoned item, removed turn item, subagent item
            (
                self.sid, self.epoch, "hid1", 7, 1, 7, 0, 1, 1, 0, "message", "assistant", "t1", "turn1", 0,
                json.dumps({"observedAt": 1796700007000, "body": {"kind": "message", "role": "assistant", "blocks": [{"type": "text", "text": "HIDDEN_ROW"}]}}),
                None, None,
            ),
            (
                self.sid, self.epoch, "tomb1", 8, 1, 8, 0, 0, 1, 0, "message", "assistant", "t1", "turn1", 0,
                json.dumps({"observedAt": 1796700008000, "body": {"kind": "message", "role": "assistant", "blocks": [{"type": "text", "text": "TOMBSTONED_ROW"}]}}),
                None, None,
            ),
            (
                self.sid, self.epoch, "rem1", 9, 1, 9, 0, 0, 1, 0, "message", "assistant", "t_removed", "turn1", 0,
                json.dumps({"observedAt": 1796700009000, "body": {"kind": "message", "role": "assistant", "blocks": [{"type": "text", "text": "REMOVED_TURN_ROW"}]}}),
                None, None,
            ),
            (
                self.sid, self.epoch, "sub1", 10, 1, 10, 0, 0, 0, 1, "message", "assistant", "t1", "turn1", 0,
                json.dumps({"observedAt": 1796700010000, "body": {"kind": "message", "role": "assistant", "blocks": [{"type": "text", "text": "SUBAGENT_ROW"}]}}),
                None, None,
            ),
            # Question card
            (
                self.sid, self.epoch, "q1", 11, 1, 11, 0, 0, 1, 0, "question", None, "t1", "turn1", 0,
                json.dumps({
                    "observedAt": 1796700011000,
                    "body": {
                        "kind": "question",
                        "questions": [{"id": "q1", "question": "Deploy target?", "options": [{"id": "o1", "label": "VPS"}]}],
                        "resolution": {"answers": [{"questionId": "q1", "optionIds": ["o1"]}]},
                    },
                }),
                None, None,
            ),
            # Internal Orca mail user message & silent NO_REPLY assistant turn (stripped in clean mode)
            (
                self.sid, self.epoch, "mail1", 12, 1, 12, 0, 0, 1, 0, "message", "user", "t_mail", "turn_mail", 0,
                json.dumps({"observedAt": 1796700011500, "body": {"kind": "message", "role": "user", "blocks": [{"type": "text", "text": "──── From: ORCA:ITEMS (orca:items) (status) ────\nSubject: Internal"}]}}),
                None, None,
            ),
            (
                self.sid, self.epoch, "nr1", 13, 1, 13, 0, 0, 1, 0, "message", "assistant", "t_mail", "turn_mail", 0,
                json.dumps({"observedAt": 1796700011600, "body": {"kind": "message", "role": "assistant", "blocks": [{"type": "text", "text": "NO_REPLY"}]}}),
                None, None,
            ),
            # Trailing trigger turn (share command)
            (
                self.sid, self.epoch, "u2", 14, 1, 14, 0, 0, 1, 0, "message", "user", "t2", "turn2", 0,
                json.dumps({"observedAt": 1796700012000, "body": {"kind": "message", "role": "user", "blocks": [{"type": "text", "text": "请把当前会话分享为公网链接"}]}}),
                None, None,
            ),
        ]
        conn.executemany(
            "INSERT INTO journal_items (session_id, epoch, item_id, ordinal, revision, sequence, sequence_index, hidden, root, subagent_row, kind, message_role, turn_id, turn_item_id, context_clear, payload_json, detail_json, output_blob) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            items,
        )
        conn.execute("INSERT INTO journal_item_tombstones VALUES (?, ?, ?, ?)", (self.sid, self.epoch, "tomb1", 1))
        conn.execute("INSERT INTO journal_removed_turns VALUES (?, ?, ?)", (self.sid, self.epoch, "t_removed"))
        conn.commit()
        conn.close()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_clean_standard_full_and_render(self) -> None:
        raw_doc = orca_reader.load_session(self.sid[:8], self.user_data)
        self.assertEqual(raw_doc.provider, "antigravity")
        texts = "\n".join(it.text for it in raw_doc.items)
        self.assertNotIn("HIDDEN_ROW", texts)
        self.assertNotIn("TOMBSTONED_ROW", texts)
        self.assertNotIn("REMOVED_TURN_ROW", texts)
        self.assertNotIn("SUBAGENT_ROW", texts)

        # Clean mode + strip trailing share turn
        clean_doc, report = sanitizer.sanitize_session(raw_doc, mode="clean", strip_last_turn=True)
        self.assertEqual(report.stripped_trailing_turns, 1)
        clean_kinds = [(it.kind, it.role) for it in clean_doc.items]
        self.assertEqual(
            clean_kinds,
            [("message", "user"), ("message", "assistant"), ("question", "")],
        )
        self.assertEqual(len(clean_doc.assets), 2)
        self.assertEqual(len(clean_doc.visuals), 1)
        self.assertNotIn("devuser", clean_doc.items[0].text)
        self.assertFalse(clean_doc.items[0].text.startswith("[Image #1]"))
        self.assertFalse(clean_doc.items[0].text.endswith("[Image #1]"))

        # Render HTML bundle
        out_dir = self.root / "bundle"
        renderer.render_bundle(clean_doc, out_dir, mode="clean")
        index_html = (out_dir / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("ORCA:ITEMS", index_html)
        self.assertNotIn("NO_REPLY", index_html)
        self.assertIn("<!DOCTYPE html>", index_html)
        self.assertIn('<meta name="robots" content="noindex, nofollow, noarchive"', index_html)
        self.assertNotIn("<script>alert(1)</script>", index_html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", index_html)
        self.assertIn('class="visual-frame"', index_html)
        self.assertNotIn("https://cdn.", index_html)
        self.assertIn("Deploy target?", index_html)
        self.assertIn("VPS", index_html)
        self.assertNotIn('<span class="role-label">你</span>', index_html)
        self.assertNotIn('<span class="pill', index_html)
        self.assertNotIn("transition: all", index_html)
        self.assertIn("prefers-reduced-motion", index_html)
        self.assertIn("--ease-out-expo", index_html)
        self.assertNotIn("segmented-theme", index_html)
        self.assertNotIn("seg-thumb", index_html)
        self.assertNotIn('id="theme-light"', index_html)
        self.assertNotIn('id="theme-dark"', index_html)
        self.assertNotIn("style-label", index_html)
        self.assertNotIn("style-led", index_html)
        self.assertNotIn("<span>分享</span>", index_html)
        self.assertIn('id="theme-toggle"', index_html)
        self.assertIn("theme-coin-rotor", index_html)
        self.assertIn("coin-front", index_html)
        self.assertIn("coin-back", index_html)
        self.assertIn("coin-flip-to-dark", index_html)
        self.assertIn("coin-flip-to-light", index_html)
        self.assertIn("view-transition-name: theme-coin", index_html)
        self.assertIn("vt-coin-old-flip", index_html)
        self.assertIn("vt-coin-new-flip", index_html)
        self.assertIn('class="ghost-btn icon-btn style-btn"', index_html)
        self.assertIn('class="ghost-btn icon-btn share-btn"', index_html)
        self.assertIn("turn-arrive", index_html)
        self.assertIn("bm-pop", index_html)
        self.assertIn("img-zoom-hint", index_html)
        self.assertIn("data-reveal", index_html)
        self.assertIn("theme-switching", index_html)
        self.assertIn("<title>Test Orca Session | Session Share</title>", index_html)
        self.assertIn('<span class="brand-wordmark">Session Share</span>', index_html)
        self.assertIn('<a class="doc-footer-home" href="/">Session Share</a> · Orca · Antigravity · 纯净对话', index_html)
        self.assertIn("width: fit-content;", index_html)
        self.assertIn("#f8f6f2", index_html)
        self.assertIn("#2a58c0", index_html)
        self.assertIn("minimap-rail", index_html)
        self.assertIn("white-space: nowrap;\n  overflow-wrap: normal;\n  word-break: normal;", index_html)
        self.assertIn("max-width: 1000px;", index_html)
        self.assertIn("text-wrap: balance;", index_html)
        self.assertIn("minimap-tick", index_html)
        self.assertIn("minimap-popover", index_html)
        self.assertIn("minimap-pop-bm", index_html)
        self.assertIn("data-excerpt=", index_html)
        excerpt_lines = [line for line in index_html.splitlines() if 'class="minimap-tick"' in line]
        self.assertEqual(len(excerpt_lines), 1)
        self.assertNotIn("[[orca-visual:", excerpt_lines[0])
        self.assertIn("Summary Col A Col B", excerpt_lines[0])
        self.assertIn("mobile-turn-nav", index_html)
        self.assertIn("mobile-prev-turn", index_html)
        self.assertIn("mobile-next-turn", index_html)
        self.assertIn('id="mobile-turn-nav" role="group" aria-label="快速跳转用户消息" hidden>', index_html)
        self.assertIn('id="share-btn"', index_html)
        self.assertNotIn("data-share-summary=", index_html)
        self.assertIn('data-share-title="Test Orca Session"', index_html)
        self.assertIn("已复制标题与链接", index_html)
        self.assertIn("vt-root-reveal 740ms", index_html)
        self.assertIn("vt-retract-hold", index_html)
        self.assertIn('html[data-vt-dir="to-mira"]::view-transition-old(root)', index_html)
        self.assertIn("vt-coin-old-flip 460ms", index_html)
        self.assertNotIn("scale(1.26)", index_html)
        self.assertNotIn("rotateY(194deg)", index_html)
        self.assertIn("::view-transition-group(root)", index_html)
        self.assertIn("vt-reactor-hold", index_html)
        self.assertIn("buildReactorGrid", index_html)
        self.assertIn("drawReactorFrame", index_html)
        self.assertIn("style-px-icon", index_html)
        self.assertIn("st-sq-1", index_html)
        self.assertIn("transitionSeq", index_html)
        self.assertIn("reconcileLogicalDom", index_html)
        self.assertIn("syncStyleIconSpin", index_html)
        self.assertNotIn("st-spin-cw", index_html)
        self.assertIn("style-icon-shrink", index_html)
        self.assertIn("randomizeReactorGrid", index_html)
        self.assertIn("applyCouplingPalette", index_html)
        self.assertIn("prepareTrailCanvas", index_html)
        self.assertIn("prewarmStyleTransition", index_html)
        self.assertIn("buildRootClipKeyframes", index_html)
        self.assertIn("activeIconAnim", index_html)
        self.assertIn("content-visibility: auto", index_html)
        self.assertIn("cv-jumping", index_html)
        self.assertIn("stabilizeJump", index_html)
        self.assertIn("overflow-anchor: none", index_html)
        self.assertNotIn("vt-clip-style", index_html)
        self.assertNotIn("--vt-clip", index_html)
        self.assertNotIn("couple-mode-bar", index_html)
        self.assertNotIn("data-couple-mode", index_html)
        self.assertNotIn("icon-anim-bar", index_html)
        self.assertNotIn("data-icon-anim", index_html)
        self.assertNotIn("data-pixel-tier", index_html)
        self.assertNotIn("tier-preview-bar", index_html)
        self.assertIn("syncPixelImages", index_html)
        self.assertIn("OrcaPixelCJK", index_html)
        self.assertIn("px-img-canvas", index_html)
        self.assertIn("px-img-hd-tag", index_html)
        self.assertIn("--px-strong-fg", index_html)
        self.assertIn("OrcaPixelCJK", index_html)

        # Verify build_font_face_css gracefully skips CJK fonts when cache is absent
        import pixel_fonts
        old_env = os.environ.get("ORCA_SHARE_FONT_CACHE")
        try:
            os.environ["ORCA_SHARE_FONT_CACHE"] = str(self.root / "no_such_fonts")
            fallback_css = pixel_fonts.build_font_face_css("测试中文", self.root / "no_assets")
            self.assertIn("OrcaPixelDisplay", fallback_css)
            self.assertNotIn("fusion-pixel-prop.woff2", fallback_css)
        finally:
            if old_env is None:
                os.environ.pop("ORCA_SHARE_FONT_CACHE", None)
            else:
                os.environ["ORCA_SHARE_FONT_CACHE"] = old_env

        self.assertIn('id="share-toast"', index_html)
        self.assertIn('id="orca-haptic-sw"', index_html)
        self.assertIn('type="checkbox" switch', index_html)
        self.assertIn("attachIosHapticOverlay", index_html)
        self.assertIn("navigator.vibrate", index_html)
        share_lines = [line for line in index_html.splitlines() if 'id="share-btn"' in line]
        self.assertEqual(len(share_lines), 1)
        self.assertNotIn("[[orca-visual:", share_lines[0])
        self.assertNotIn("<script>", share_lines[0])
        self.assertIn('data-default-style="mira" data-style="mira"', index_html)
        self.assertIn("@font-face", index_html)
        self.assertIn("OrcaPixelDisplay", index_html)
        self.assertIn("OrcaPixelUI", index_html)
        self.assertIn("data:font/woff2;base64,", index_html)
        self.assertIn("@property --vt-p", index_html)
        self.assertIn('id="vt-wave"', index_html)
        self.assertIn("vt-root-reveal", index_html)
        self.assertIn("vt-wave-sweep", index_html)
        self.assertIn("paintWaveCanvas", index_html)
        self.assertIn("runDimensionTransition", index_html)
        self.assertIn("startViewTransition", index_html)
        self.assertIn('id="style-toggle"', index_html)
        self.assertIn('html[data-style="pixel"]', index_html)
        self.assertIn("--read-px", index_html)
        self.assertIn("--px-led-head", index_html)
        self.assertIn(".bm-px-fill", index_html)
        self.assertIn(".icon-pixel", index_html)
        self.assertIn('shape-rendering="crispEdges"', index_html)
        self.assertIn('visual: \'<svg class="icon-modern"', index_html)
        self.assertNotIn("msg-user-card::after", index_html)

        # Verify explicit pixel style override + invalid style rejection
        pixel_dir = self.root / "bundle_pixel"
        renderer.render_bundle(clean_doc, pixel_dir, mode="clean", style="pixel")
        pixel_html = (pixel_dir / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-default-style="pixel" data-style="pixel"', pixel_html)
        self.assertNotIn("transition: all", pixel_html)
        with self.assertRaises(ValueError):
            renderer.render_bundle(clean_doc, self.root / "bad_style", mode="clean", style="neon")

        # Verify copied asset & patched visual
        self.assertTrue((out_dir / clean_doc.assets[0].rel_path).is_file())
        self.assertTrue((out_dir / clean_doc.assets[1].rel_path).is_file())
        vis_html = (out_dir / clean_doc.visuals[0].rel_path).read_text(encoding="utf-8")
        self.assertIn("orca-visual-theme", vis_html)
        self.assertIn("orca-visual-size", vis_html)

        # Standard mode keeps reasoning & tool-call, omits diff
        std_doc, _ = sanitizer.sanitize_session(raw_doc, mode="standard", strip_last_turn=True)
        std_kinds = {(it.kind, it.role) for it in std_doc.items}
        self.assertIn(("message", "reasoning"), std_kinds)
        self.assertIn(("tool-call", ""), std_kinds)
        self.assertNotIn(("diff", ""), std_kinds)

        # Full mode keeps diff
        full_doc, _ = sanitizer.sanitize_session(raw_doc, mode="full", strip_last_turn=True)
        full_kinds = {(it.kind, it.role) for it in full_doc.items}
        self.assertIn(("diff", ""), full_kinds)

    def test_restart_turn_stripping_and_attachment_claims_recovery(self) -> None:
        sid = "22222222-3333-4444-5555-666666666666"
        epoch = "ep-restart"
        upload_id = "upload-claim-1"
        att_dir = self.user_data / "agent-session-attachments" / upload_id
        att_dir.mkdir(parents=True)
        claimed_png = att_dir / "orca-paste-recovered.png"
        claimed_png.write_bytes(b"\x89PNG\r\n\x1a\nrecovered-png")

        conn = sqlite3.connect(str(self.domain_db))
        conn.execute(
            "CREATE TABLE IF NOT EXISTS agent_session_attachment_claims "
            "(upload_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, claimed_at INTEGER NOT NULL)"
        )
        conn.execute(
            "INSERT INTO agent_session_records VALUES (?, ?)",
            (sid, json.dumps({"provider": "antigravity", "conversationName": "Restart Recovery"})),
        )
        conn.execute(
            "INSERT INTO journal_chat_state VALUES (?, ?, ?, ?, ?, ?)",
            (sid, "ws-1", epoch, 20, 0, 1796783000000),
        )
        rows = [
            (
                sid, epoch, "u1", 1, 1, 1, 0, 0, 1, 0, "message", "user", "t1", "turn1", 0,
                json.dumps({"observedAt": 1796780000000, "body": {"kind": "message", "role": "user", "blocks": [{"type": "text", "text": "[Image #1] First question"}]}}),
                None, None,
            ),
            (
                sid, epoch, "a1", 2, 1, 2, 0, 0, 1, 0, "message", "assistant", "t1", "turn1", 0,
                json.dumps({"observedAt": 1796780005000, "body": {"kind": "message", "role": "assistant", "blocks": [{"type": "text", "text": "First answer"}]}}),
                None, None,
            ),
            (
                sid, epoch, "turn1", 3, 1, 3, 0, 0, 1, 0, "turn", "turn", "t1", None, 0,
                json.dumps({"observedAt": 1796780006000, "body": {"kind": "turn", "state": "completed"}}),
                None, None,
            ),
            (
                sid, epoch, "u2", 4, 1, 4, 0, 0, 1, 0, "message", "user", "t2", "turn2", 0,
                json.dumps({"observedAt": 1796781000000, "body": {"kind": "message", "role": "user", "blocks": [{"type": "text", "text": "Unfinished user follow-up"}]}}),
                None, None,
            ),
            (
                sid, epoch, "u3", 5, 1, 5, 0, 0, 1, 0, "message", "user", "t3", "turn3", 0,
                json.dumps({"observedAt": 1796782000000, "body": {"kind": "message", "role": "user", "blocks": [{"type": "text", "text": "Orca restarted. Resume the original unfinished user task with existing commitments."}]}}),
                None, None,
            ),
            (
                sid, epoch, "tc_live", 6, 1, 6, 0, 0, 1, 0, "tool-call", None, "t3", "turn3", 0,
                json.dumps({"observedAt": 1796782001000, "body": {"kind": "tool-call", "name": "run_command", "input": {"command": "echo working"}}}),
                None, None,
            ),
        ]
        conn.executemany(
            "INSERT INTO journal_items (session_id, epoch, item_id, ordinal, revision, sequence, sequence_index, hidden, root, subagent_row, kind, message_role, turn_id, turn_item_id, context_clear, payload_json, detail_json, output_blob) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.execute(
            "INSERT INTO agent_session_attachment_claims VALUES (?, ?, ?)",
            (upload_id, sid, 1796780000400),
        )
        conn.commit()
        conn.close()

        raw_doc = orca_reader.load_session(sid, self.user_data)
        self.assertEqual(len(raw_doc.assets), 1)
        self.assertEqual(len(raw_doc.items[0].images), 1)

        clean_doc, rep = sanitizer.sanitize_session(raw_doc, mode="clean", strip_last_turn=True)
        texts = [it.text for it in clean_doc.items]
        self.assertEqual(texts, ["First question", "First answer"])
        self.assertEqual(len(clean_doc.assets), 1)
        self.assertEqual(rep.stripped_trailing_turns, 1)
        self.assertGreaterEqual(rep.stripped_system_wrappers, 1)

    def test_jsonl_fallback_parsers(self) -> None:
        search_db = self.user_data / "ai-vault" / "session-search.sqlite"
        _create_search_db(search_db)

        claude_jl = self.root / "claude.jsonl"
        claude_jl.write_text(
            "\n".join([
                json.dumps({"type": "user", "uuid": "u1", "timestamp": "2026-12-08T10:00:00Z", "message": {"content": "Hi Claude"}}),
                json.dumps({"type": "assistant", "uuid": "a1", "timestamp": "2026-12-08T10:00:05Z", "message": {"content": [{"type": "thinking", "thinking": "hmm"}, {"type": "text", "text": "Hello human"}]}}),
            ]),
            encoding="utf-8",
        )
        codex_jl = self.root / "codex.jsonl"
        codex_jl.write_text(
            "\n".join([
                json.dumps({"type": "response_item", "timestamp": "2026-12-08T11:00:00Z", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Hi Codex"}]}}),
                json.dumps({"type": "response_item", "timestamp": "2026-12-08T11:00:02Z", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Codex ready"}]}}),
            ]),
            encoding="utf-8",
        )

        conn = sqlite3.connect(str(search_db))
        conn.execute(
            "INSERT INTO sessions (agent, session_id, file_path, title, branch, created_at, updated_at, message_count) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("claude", "cl-session-1234", str(claude_jl), "Claude Chat", "main", "2026-12-08T10:00:00Z", "2026-12-08T10:00:05Z", 2),
        )
        conn.execute(
            "INSERT INTO sessions (agent, session_id, file_path, title, branch, created_at, updated_at, message_count) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("codex", "cx-session-5678", str(codex_jl), "Codex Chat", "dev", "2026-12-08T11:00:00Z", "2026-12-08T11:00:02Z", 2),
        )
        conn.commit()
        conn.close()

        cl_doc = orca_reader.load_session("cl-session-1234", self.user_data)
        self.assertEqual([i.text for i in cl_doc.items if i.role in ("user", "assistant")], ["Hi Claude", "Hello human"])

        cx_doc = orca_reader.load_session("cx-session-5678", self.user_data)
        self.assertEqual([i.text for i in cx_doc.items if i.role in ("user", "assistant")], ["Hi Codex", "Codex ready"])

    def test_publishers_validation_and_cli_lifecycle(self) -> None:
        with self.assertRaises(ValueError):
            publishers.validate_slug("../etc/passwd")
        with self.assertRaises(ValueError):
            publishers.validate_slug("short")
        with self.assertRaises(ValueError):
            publishers.validate_remote_dir("/")
        with self.assertRaises(ValueError):
            publishers.validate_remote_dir("/srv/../etc")

        # Test tar.gz packaging
        bundle = self.root / "pkg"
        bundle.mkdir()
        (bundle / "index.html").write_text("<html></html>", encoding="utf-8")
        (bundle / "assets").mkdir()
        (bundle / "assets" / "a.png").write_bytes(b"png")
        tgz = publishers.build_bundle_tar_gz(bundle)
        with tarfile.open(fileobj=io.BytesIO(tgz), mode="r:gz") as tf:
            names = set(tf.getnames())
            self.assertIn("index.html", names)
            self.assertIn("assets/a.png", names)

        # Test CLI publish -> ledger -> update -> revoke with local-preview
        cfg_file = self.root / "cfg.json"
        ledger_file = self.root / "ledger.json"
        preview_dir = self.root / "previews"
        cfg_file.write_text(
            json.dumps({
                "defaultPublisher": "local-preview",
                "defaultMode": "clean",
                "publishers": {"local-preview": {"dir": str(preview_dir)}},
            }),
            encoding="utf-8",
        )

        rc = share_session.main([
            "--config", str(cfg_file),
            "--ledger", str(ledger_file),
            "--user-data-dir", str(self.user_data),
            "publish", "--session", self.sid, "--slug", "TestSlug_123456", "--all", "--json",
        ])
        self.assertEqual(rc, 0)
        pub_html_path = preview_dir / "TestSlug_123456" / "index.html"
        self.assertTrue(pub_html_path.is_file())
        pub_html = pub_html_path.read_text(encoding="utf-8")
        self.assertIn('id="mobile-turn-nav" role="group" aria-label="快速跳转用户消息">', pub_html)
        self.assertNotIn('id="mobile-turn-nav" role="group" aria-label="快速跳转用户消息" hidden>', pub_html)
        self.assertIn('data-default-style="mira" data-style="mira"', pub_html)

        ledger_data = json.loads(ledger_file.read_text(encoding="utf-8"))
        self.assertEqual(ledger_data["shares"][0]["status"], "active")
        self.assertEqual(ledger_data["shares"][0]["style"], "mira")

        rc_upd = share_session.main([
            "--config", str(cfg_file),
            "--ledger", str(ledger_file),
            "--user-data-dir", str(self.user_data),
            "update", "TestSlug_123456", "--mode", "standard", "--style", "pixel", "--json",
        ])
        self.assertEqual(rc_upd, 0)
        upd_html = pub_html_path.read_text(encoding="utf-8")
        self.assertIn('data-default-style="pixel" data-style="pixel"', upd_html)
        ledger_upd = json.loads(ledger_file.read_text(encoding="utf-8"))
        self.assertEqual(ledger_upd["shares"][0]["style"], "pixel")

        rc_rev = share_session.main([
            "--config", str(cfg_file),
            "--ledger", str(ledger_file),
            "--user-data-dir", str(self.user_data),
            "revoke", "TestSlug_123456", "--json",
        ])
        self.assertEqual(rc_rev, 0)
        self.assertFalse((preview_dir / "TestSlug_123456").exists())
        ledger_after = json.loads(ledger_file.read_text(encoding="utf-8"))
        self.assertEqual(ledger_after["shares"][0]["status"], "revoked")

    def test_remote_lookup_tar_guard_and_bootstrap(self) -> None:
        # 1. Synthetic profile-state.db lookup
        profile_db = self.user_data / "profiles" / "local-default" / "profile-state.db"
        profile_db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(profile_db))
        conn.execute(
            "CREATE TABLE profile_state_document_parts (domain TEXT NOT NULL, part_key TEXT NOT NULL, payload TEXT NOT NULL)"
        )
        remote_sid = "99999999-aaaa-bbbb-cccc-dddddddddddd"
        conn.execute(
            "INSERT INTO profile_state_document_parts VALUES (?, ?, ?)",
            (
                "workspaceSessionsByHostId",
                '["runtime:remote-env-1","unifiedTabs","ws"]',
                json.dumps([
                    {
                        "id": f"structured-agent-session-{remote_sid}",
                        "entityId": remote_sid,
                        "executionHostId": "runtime:remote-env-1",
                    }
                ]),
            ),
        )
        conn.commit()
        conn.close()
        self.assertEqual(
            orca_reader.lookup_session_execution_host(remote_sid, self.user_data),
            "runtime:remote-env-1",
        )
        self.assertIsNone(
            orca_reader.lookup_session_execution_host(self.sid, self.user_data)
        )

        # 2. safe_extract_tar_gz guards against traversal, abs paths, and symlinks
        def _make_tar_bytes(name: str, mtype: bytes = tarfile.REGTYPE, data: bytes = b"x", linkname: str = "") -> bytes:
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                ti = tarfile.TarInfo(name=name)
                ti.type = mtype
                ti.linkname = linkname
                ti.size = len(data) if mtype == tarfile.REGTYPE else 0
                tf.addfile(ti, io.BytesIO(data) if mtype == tarfile.REGTYPE else None)
            return buf.getvalue()

        for bad_tar in (
            _make_tar_bytes("../evil.txt"),
            _make_tar_bytes("/abs/evil.txt"),
            _make_tar_bytes("sym.txt", mtype=tarfile.SYMTYPE, linkname="/etc/passwd"),
        ):
            with self.assertRaises(ValueError):
                remote_source.safe_extract_tar_gz(bad_tar, self.root / "bad_extract")

        # 3. Execute exact _REMOTE_BOOTSTRAP locally via sys.executable
        def _local_runner(bootstrap_code: str, stdin_bytes: bytes) -> bytes:
            proc = subprocess.run(
                [sys.executable, "-c", bootstrap_code],
                input=stdin_bytes,
                capture_output=True,
                timeout=30,
                check=False,
            )
            if proc.returncode != 0:
                raise RuntimeError(proc.stderr.decode("utf-8", errors="replace"))
            return proc.stdout

        source_cfg = {
            "name": "Mock Remote",
            "userDataDir": str(self.user_data),
            "_runner": _local_runner,
        }
        listed = remote_source.list_remote_sessions(
            source_cfg,
            limit=5,
            query=None,
            include_cli_fallback=True,
            scripts_dir=SCRIPTS_DIR,
        )
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["sessionId"], self.sid)

        out_bundle = self.root / "remote_bundle"
        doc_meta, red_dict, stats_dict = remote_source.export_remote_bundle(
            source_cfg,
            session_target=self.sid,
            mode="clean",
            redact=True,
            keep_last_turn=False,
            since_clear=False,
            title_override=None,
            out_dir=out_bundle,
            scripts_dir=SCRIPTS_DIR,
        )
        remote_html = (out_bundle / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-default-style="mira" data-style="mira"', remote_html)
        self.assertIn("OrcaPixelDisplay", remote_html)
        self.assertIn("OrcaPixelUI", remote_html)
        self.assertEqual(doc_meta["session_id"], self.sid)
        self.assertEqual(stats_dict["images"], 2)
        self.assertEqual(stats_dict["visuals"], 1)
        self.assertGreaterEqual(red_dict["totalRedactions"], 1)
        self.assertTrue((out_bundle / "index.html").is_file())
        self.assertFalse((out_bundle / remote_source.META_FILENAME).exists())
        self.assertEqual(len(list((out_bundle / "assets").glob("*.png"))), 2)
        self.assertTrue((out_bundle / "visuals" / "chart.html").is_file())

    def test_remote_turns_and_range(self) -> None:
        import turn_range

        def _local_runner(bootstrap_code: str, stdin_bytes: bytes) -> bytes:
            proc = subprocess.run(
                [sys.executable, "-c", bootstrap_code],
                input=stdin_bytes,
                capture_output=True,
                timeout=30,
                check=False,
            )
            if proc.returncode != 0:
                raise remote_source._remote_failure(proc.returncode, proc.stderr.decode("utf-8", errors="replace"))
            return proc.stdout

        source_cfg = {"name": "Mock Remote", "userDataDir": str(self.user_data), "_runner": _local_runner}
        local_doc, _ = sanitizer.sanitize_session(orca_reader.load_session(self.sid, self.user_data), mode="clean")
        local_rows = [(t.index, turn_range.turn_row(t)["question"]) for t in turn_range.build_turns(local_doc)]
        listed = remote_source.list_remote_turns(
            source_cfg,
            session_target=self.sid,
            strip_last_turn=False,
            since_clear=False,
            search=None,
            scripts_dir=SCRIPTS_DIR,
        )
        self.assertEqual([(r["index"], r["question"]) for r in listed["turns"]], local_rows)

        export_args = dict(
            session_target=self.sid,
            mode="clean",
            redact=True,
            since_clear=False,
            title_override=None,
            scripts_dir=SCRIPTS_DIR,
        )
        doc_meta, _, _ = remote_source.export_remote_bundle(
            source_cfg, range_spec={"from": "1", "to": "1"}, out_dir=self.root / "remote_range", **export_args
        )
        self.assertEqual((doc_meta["range"]["from"], doc_meta["range"]["to"]), (1, 1))
        self.assertIn("fromItemId", doc_meta["rangeSpec"])

        with self.assertRaises(remote_source.RemoteSourceError) as ctx:
            remote_source.export_remote_bundle(
                source_cfg, range_spec={"from": "99"}, out_dir=self.root / "remote_bad", **export_args
            )
        self.assertIn("does not exist", str(ctx.exception))
        self.assertTrue(ctx.exception.payload["needsRange"])


if __name__ == "__main__":
    unittest.main()

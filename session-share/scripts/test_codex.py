"""Local rollout and CLI regression tests, without touching a user's sessions or publisher."""
import base64
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import codex_reader
import share_session

THREAD = "019c1223-1234-7000-8000-0123456789ab"
PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/w8AAwMCAO+s/7sAAAAASUVORK5CYII="
GIF = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=="


class TestCodex(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = self.root / "test.json"
        self.config.write_text(json.dumps({"defaultPublisher": "local-preview",
            "publishers": {"local-preview": {"dir": str(self.root / "published")}}}), encoding="utf8")
        self.log = self.root / "sessions" / "2026" / "05" / "01" / f"rollout-2026-05-01T03-00-00-{THREAD}.jsonl"
        self.log.parent.mkdir(parents=True)
        env = patch.dict(os.environ, {"CODEX_HOME": str(self.root), "CODEX_THREAD_ID": THREAD, "T3CODE_THREAD_ID": ""})
        env.start()
        self.addCleanup(env.stop)
        fonts = patch("renderer.build_font_face_css", return_value="")
        fonts.start()
        self.addCleanup(fonts.stop)
        self.record("session_meta", id=THREAD, cwd=str(self.root), base_instructions="DO_NOT_EXPORT")

    def record(self, kind, **payload):
        row = {"timestamp": "2026-05-01T11:00:00Z", "type": kind, "payload": payload}
        with self.log.open("a", encoding="utf8") as out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")

    def message(self, role, text, *images, **kw):
        parts = [{"type": "input_text" if role == "user" else "output_text", "text": text}]
        parts.extend({"type": "input_image", "image_url": s} for s in images)
        self.record("response_item", type="message", role=role, content=parts, **kw)

    def cli(self, *argv, rc=0):
        out = io.StringIO()
        with redirect_stdout(out):
            status = share_session.main(["--config", str(self.config), "--ledger", str(self.root / "ledger.json"),
                "--t3-home", str(self.root / "no-t3"), "--user-data-dir", str(self.root / "no-orca"), *argv, "--json"])
        self.assertEqual(status, rc, out.getvalue())
        return json.loads(out.getvalue())

    def populate(self):
        self.record("event_msg", type="task_started", turn_id="a")
        self.message("user", "<environment_context>DO_NOT_EXPORT</environment_context>")
        self.message("developer", "DO_NOT_EXPORT")
        self.message("user", "# Files mentioned by the user:\nDO_NOT_EXPORT\n## My request:\n看下海边", PNG)
        self.record("event_msg", type="user_message", message="看下海边")
        self.message("user", "<skill>DO_NOT_EXPORT</skill>")
        self.message("assistant", "查找海岛", phase="commentary")
        self.record("event_msg", type="item_completed", item={"type": "AgentMessage", "content": [
            {"type": "text", "text": "查找海岛"}]})
        self.record("event_msg", type="item_completed", item={"type": "CommandExecution",
            "status": "completed", "command": ["DO_NOT_EXPORT"], "aggregated_output": "DO_NOT_EXPORT"})
        self.record("response_item", type="reasoning", text="DO_NOT_EXPORT")
        self.message("assistant", "DO_NOT_EXPORT", channel="analysis")
        self.record("event_msg", type="item_completed", item={"type": "ImageView","path": "file:///tmp/view.png"})
        self.record("response_item", type="custom_tool_call_output", output=[
            {"type": "input_text", "text": "DO_NOT_EXPORT"}, {"type": "input_image", "image_url": GIF}])
        self.message("assistant", "位置 ![局部](/tmp/view.png)", phase="final_answer")
        self.record("event_msg", type="task_complete", turn_id="a", duration_ms=85000)
        self.record("event_msg", type="task_started", turn_id="b")
        self.message("user", "其他问题")
        self.message("assistant", "文字 jane@mail.invalid")
        self.record("event_msg", type="task_complete", turn_id="b")
        self.record("event_msg", type="task_started", turn_id="c")
        self.message("user", "[$session-share](C:/Users/test/skills/session-share/SKILL.md)")
        self.message("assistant", "正在分享", phase="commentary")

    def test_current_search_and_trigger(self):
        self.populate()
        (self.root / "session_index.jsonl").write_text(json.dumps({"id":THREAD,"thread_name":"手动改名"}),encoding="utf8")
        found = self.cli("list", "--host", "codex", "--search", "海边")["sessions"]
        self.assertEqual([s["sessionId"] for s in found], [THREAD])
        self.assertEqual(self.cli("turns")["turnCount"], 2)
        self.assertEqual(self.cli("turns", "--keep-last-turn")["turnCount"], 3)
        self.assertEqual(self.cli("turns","--session",THREAD[:8])["host"],"codex")
        self.assertEqual(self.cli("turns","--search","其他问题")["matches"][0]["index"],2)
        self.cli("turns", "--host", "codex", "--source", "remote", rc=1)

    def test_activity_images_and_allowlist(self):
        self.populate()
        for mode in ("standard", "full", "clean"):
            out = self.cli("preview", "--from", "海边", "--to", "1", "--mode", mode, "--out",str(self.root/mode))
            page = Path(out["indexPath"]).read_text(encoding="utf8")
            self.assertEqual(out["stats"]["assistantTurns"], 2)
            self.assertEqual(out["stats"]["images"],2)
            self.assertEqual(out["stats"]["reasoningBlocks"],0)
            self.assertEqual("已查看 1 张图像" in page,mode!="clean")
            self.assertIn('class="inline-img chat-img"',page)
            for hide in ("DO_NOT_EXPORT","其他问题","/tmp/view.png","正在分享",THREAD,"<skill>"):
                self.assertNotIn(hide,page)
            self.assertEqual(len(list((self.root/mode/"assets").iterdir())),2)

    def test_scoped_title_and_images(self):
        self.populate()
        out = self.cli("preview","--from","2","--to","2","--mode","standard","--out",str(self.root/"slice"))
        page = Path(out["indexPath"]).read_text(encoding="utf8")
        self.assertEqual(out["stats"]["images"],0)
        self.assertEqual(out["redaction"]["counts"]["EMAIL"],1)
        for hide in ("海边","mail.invalid","view.png","session-share]"):
            self.assertNotIn(hide,page)

    def test_publish_update_revoke(self):
        self.populate()
        self.assertTrue(self.cli("publish",rc=1)["needsRange"])
        entry = self.cli("publish","--from","1","--to","1","--mode","standard")["entry"]
        self.assertEqual(entry["host"],"codex")
        self.message("user","后续问题")
        new = self.cli("update",entry["slug"])["entry"]
        self.assertEqual(new["url"],entry["url"])
        self.assertEqual(new["stats"]["userTurns"],1)
        self.assertEqual(new["range"]["fromQuestion"],"看下海边")
        self.cli("revoke",entry["slug"])
        self.assertFalse((self.root/"published"/entry["slug"]).exists())

    def test_archived_events_and_partial_tail(self):
        self.record("event_msg",type="user_message",message="旧对话",images=[PNG])
        self.record("event_msg",type="agent_message",message="旧答复")
        with self.log.open("ab") as out:
            out.write(b'{"type":')
        archive=self.root/"archived_sessions"
        archive.mkdir()
        self.log.rename(archive/self.log.name)
        doc=codex_reader.load_codex_session(THREAD[:8])
        self.assertEqual([i.text for i in doc.items],["旧对话","旧答复"])
        self.assertEqual(len(doc.assets),1)
        (archive/self.log.name.replace("89ab","89ac")).touch()
        self.cli("turns","--session",THREAD[:8],rc=1)

    def test_event_mirrors_and_mixed_turn_boundaries(self):
        self.message("user", "第一问")
        self.record("event_msg", type="user_message", message="第一问", images=[PNG])
        self.message("assistant", "甲")
        self.record("event_msg", type="user_message", message="第二问")
        self.message("assistant", "范围外答复")
        self.record("event_msg", type="user_message", message="", local_images=["expired.jpg"])
        self.message("assistant", "附件的答复")
        doc = codex_reader.load_codex_session("current")
        self.assertEqual([len(it.images) for it in doc.items if it.role == "user"], [1, 0, 0])
        res = self.cli("preview", "--from", "1", "--to", "1", "--out", str(self.root / "one"))
        page = Path(res["indexPath"]).read_text(encoding="utf8")
        self.assertNotIn("范围外答复", page)
        self.assertNotIn("附件的答复", page)

    def test_rollback_and_hidden_wrapper_images(self):
        self.record("event_msg", type="user_message", message="保留")
        self.record("event_msg", type="agent_message", message="答复")
        self.record("event_msg", type="user_message", message="撤回", images=[PNG])
        self.record("event_msg", type="item_completed", item={"type":"ImageView", "path":"removed.gif"})
        self.record("response_item", type="function_call_output",
                    output=[{"type":"input_image", "image_url":GIF}])
        self.record("event_msg", type="agent_message", message="被删除的答复")
        self.record("event_msg", type="thread_rolled_back", num_turns=1)
        self.message("user", "<environment_context>hidden</environment_context>", PNG)
        self.message("user", "修改")
        self.message("assistant", "![图](removed.gif)")
        doc = codex_reader.load_codex_session("current")
        self.assertFalse(doc.assets)
        self.assertEqual([it.text for it in doc.items if it.role == "user"], ["保留", "修改"])

    def test_cli_activity_without_ui_events(self):
        self.message("user", "查看")
        self.record("response_item", type="function_call", name="exec_command", call_id="one",
                    arguments="DO_NOT_EXPORT")
        self.record("event_msg", type="exec_command_end", call_id="one", exit_code=0, stdout="DO_NOT_EXPORT")
        self.record("response_item", type="web_search_call", action={"query": "DO_NOT_EXPORT"})
        self.message("assistant", "完成")
        out = self.cli("preview","--all","--mode","full","--out",str(self.root/"full"))
        self.assertEqual(out["stats"]["toolCalls"], 2)
        self.assertNotIn("DO_NOT_EXPORT",Path(out["indexPath"]).read_text(encoding="utf8"))

    def test_workspace_image_scope(self):
        (self.root/"outputs").mkdir()
        raw=base64.b64decode(GIF.split(",")[1])
        (self.root/"outputs"/"示意 图.gif").write_bytes(raw)
        (self.root/"private.gif").write_bytes(raw)
        self.message("user","图片")
        self.message("assistant","![A](outputs/示意 图.gif) ![B](outputs/../private.gif)")
        doc=codex_reader.load_codex_session("current")
        self.assertEqual(len(doc.assets),1)
        self.assertEqual(doc.items[-1].meta["inline"],1)
        self.assertNotIn("private.gif",doc.items[-1].text)


if __name__ == "__main__":
    unittest.main()

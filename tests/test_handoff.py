from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import uuid


BASE = Path(__file__).resolve().parents[1] / ".codex"
spec = importlib.util.spec_from_file_location("handoff_monitor", BASE / "handoff/monitor.py")
monitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitor)
NOTE = "*** Begin Patch\n*** Add File: HANDOFF.md\n+待接手\n*** End Patch"
COMMAND = 'python "$HOME/.codex/handoff/monitor.py" '


class HandoffTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        context = patch.multiple(monitor, ROOT=self.root, STATE=self.root / "claims",
                                 DB=self.root / "proxy.db")
        context.start()
        self.addCleanup(context.stop)
        self.sid = str(uuid.uuid4())
        self.log = self.root / f"rollout-{self.sid}.jsonl"
        self.event = dict(session_id=self.sid, transcript_path=str(self.log),
                          hook_event_name="PreToolUse")

    def rounds(self, n):
        row = json.dumps(dict(type="token_usage_record", payload=dict(thread_id=self.sid)))
        self.log.write_text((row + "\n") * n + "{", encoding="utf8")

    def run_tool(self, name="Bash", command="git push", **extra):
        return monitor.hook(dict(self.event, tool_name=name,
                                 tool_input=dict(command=command), **extra))

    def denied(self, result):
        data = result["hookSpecificOutput"]
        self.assertEqual(data["hookEventName"], "PreToolUse")
        self.assertEqual(data["permissionDecision"], "deny")
        self.assertTrue(data["permissionDecisionReason"])

    def test_config(self):
        hooks = json.loads((BASE / "hooks.json").read_text("utf8"))["hooks"]
        self.assertEqual(hooks["PreToolUse"], hooks["UserPromptSubmit"])
        self.assertEqual(hooks["PreToolUse"], hooks["PostToolUse"])
        self.assertFalse(hooks["PreToolUse"][0]["hooks"][0].get("async"))

    def test_stages_and_subagents(self):
        for n, expected in [(69, "continue"), (70, "save"), (75, "prepare"), (78, "handoff")]:
            self.assertEqual(monitor.stage(n, None, 0, 0), expected)
            self.assertEqual(monitor.stage(0, n, 0, 0), expected)
        self.assertEqual(monitor.stage(1, 2, 72000, 100000), "handoff")
        self.assertEqual(monitor.stage(1, 2, 180000, 258400), "handoff")
        self.assertEqual(monitor.stage(1, 2, 0, 0, True), "handoff")
        self.rounds(77)
        self.assertFalse(self.run_tool())
        self.rounds(78)
        self.denied(self.run_tool())
        self.assertFalse(self.run_tool(agent_id="abc"))
        self.assertFalse(self.run_tool(agent_type="worker"))

    def test_new_request_after_completion(self):
        self.rounds(83)
        with self.log.open("a", encoding="utf8") as log:
            for event in ("task_complete", "task_started"):
                log.write("\n" + json.dumps(dict(type="event_msg", payload=dict(type=event))))
        for name in ("UserPromptSubmit", "PostToolUse"):
            msg = monitor.hook(dict(self.event, hook_event_name=name))
            self.assertIn("上一任务结项不重置", msg["hookSpecificOutput"]["additionalContext"])
        self.denied(self.run_tool("apply_patch", NOTE.replace("HANDOFF.md", "work/fx.js")))
        self.denied(self.run_tool(command="Get-Content work/fx.js"))
        self.assertFalse(self.run_tool(command="git status --short"))
        self.rounds(85)
        self.denied(self.run_tool(command="git status --short"))
        self.rounds(90)
        self.assertIn("systemMessage", self.run_tool())
        self.assertIn("systemMessage", monitor.hook(dict(self.event, hook_event_name="UserPromptSubmit")))

    def test_proxy_only_and_isolation(self):
        db = sqlite3.connect(monitor.DB)
        try:
            db.execute("CREATE TABLE proxy_request_logs (app_type, data_source, session_id, "
                       "provider_id, status_code, created_at)")
            db.executemany("INSERT INTO proxy_request_logs VALUES ('codex','proxy',?,?,200,?)",
                           [("codex_" + self.sid, "a", n) for n in range(77)] +
                           [("codex_other", "a", 78), ("codex_" + self.sid, "b", 79)])
            db.commit()
        finally:
            db.close()
        self.assertEqual(monitor.proxy(self.sid), (78, True))
        self.denied(self.run_tool())

    def test_allowed_operations_and_mixed_requests(self):
        self.rounds(99)
        for cmd in [COMMAND + "status", COMMAND + 'claim "D:\\My Project\\HANDOFF.md"',
                    'python3 -I .codex/handoff/monitor.py check --wait',
                    "Get-Content -LiteralPath HANDOFF.md -Encoding UTF8", "cat HANDOFF.md"]:
            self.assertFalse(self.run_tool(command=cmd), cmd)
        for cmd in ["git push; " + COMMAND + "status", COMMAND + "check\ngit push",
                    "echo HANDOFF.md > out", "cat HANDOFF.md | python", "python bad.py status"]:
            self.denied(self.run_tool(command=cmd))
        self.assertFalse(self.run_tool("apply_patch", NOTE))
        self.assertFalse(self.run_tool("apply_patch", NOTE.replace("Add", "Update")))
        for change in ["*** Add File: other.txt", "*** Move to: other.md", "*** Delete File: x"]:
            self.denied(self.run_tool("apply_patch", NOTE.replace("+待接手", change)))
        self.denied(self.run_tool("mcp__other__create_thread"))
        self.assertFalse(self.run_tool("mcp__codex_app__list_projects"))

    def test_single_claim_freeze_and_ack(self):
        self.rounds(83)
        create = "mcp__codex_app__create_thread"
        self.denied(self.run_tool(create))
        doc = self.root / "HANDOFF.md"
        doc.write_text("待接手", encoding="utf8")
        with ThreadPoolExecutor(4) as pool:
            keys = list(pool.map(lambda _: monitor.claim(self.sid, doc), range(6)))
        key = monitor.key_for(self.sid)
        self.assertEqual(keys.count(key), 1)
        self.assertEqual(keys.count("DUPLICATE"), 5)
        self.assertFalse(self.run_tool(create, tool_use_id="one"))
        self.assertFalse(self.run_tool(create, tool_use_id="one"))
        self.denied(self.run_tool(create, tool_use_id="two"))
        self.denied(self.run_tool("apply_patch", NOTE))
        self.denied(self.run_tool())
        self.assertFalse(self.run_tool(command=COMMAND + "check --wait"))
        self.assertEqual(monitor.check(self.sid), "UNCONFIRMED")
        with patch.object(monitor.time, "monotonic", side_effect=[0, 46]):
            self.assertEqual(monitor.check(self.sid, True), "UNCONFIRMED")
        other = str(uuid.uuid4())
        self.assertEqual(monitor.accept(self.sid, key, doc), "SAME_THREAD")
        doc.write_text("待接手 v2", encoding="utf8")
        self.assertEqual(monitor.accept(other, key, doc), "MISMATCH")
        doc.write_text("待接手", encoding="utf8")
        self.assertEqual(monitor.accept(other, key, doc), "ACCEPTED")
        self.assertEqual(monitor.check(self.sid, True), "ACK")
        self.denied(self.run_tool(create))
        self.assertFalse(monitor.hook(dict(self.event, session_id=other, tool_name="Bash")))

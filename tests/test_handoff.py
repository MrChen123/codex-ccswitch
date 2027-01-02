from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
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
        self.root = Path(d.name).resolve()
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
        self.assertEqual(monitor.ROUND_LIMIT, 100)
        for n, expected in [(69, "continue"), (70, "save"), (74, "save"), (75, "prepare"),
                            (77, "prepare"), (78, "handoff"), (100, "handoff"), (101, "handoff")]:
            self.assertEqual(monitor.stage(n, None), expected)
            self.assertEqual(monitor.stage(0, n), expected)
            self.assertEqual(monitor.stage(n, n), expected)
        self.assertEqual(monitor.stage(1, 2, switched=True), "handoff")
        self.rounds(77)
        self.assertFalse(self.run_tool())
        self.rounds(78)
        self.denied(self.run_tool())
        self.assertFalse(self.run_tool(agent_id="abc"))
        self.assertFalse(self.run_tool(agent_type="worker"))

    def test_token_events_only_count_rounds(self):
        for used, window in [(72000, 100000), (180000, 258400), (999999, 1)]:
            info = dict(last_token_usage=dict(total_tokens=used), model_context_window=window)
            row = json.dumps(dict(type="event_msg", payload=dict(type="token_count", info=info)))
            self.log.write_text(row + "\n", encoding="utf8")
            report = monitor.inspect(self.sid, self.log)
            self.assertEqual(report["stage"], "continue")
            self.assertEqual(report["rounds_estimate"], 1)
            self.assertNotIn("last_tokens", report)
            self.assertNotIn("window", report)
            for name in ("UserPromptSubmit", "PostToolUse", "PreToolUse"):
                self.assertFalse(self.run_tool(hook_event_name=name))

        self.log.write_text((row + "\n") * 70, encoding="utf8")
        for name in ("UserPromptSubmit", "PostToolUse"):
            msg = self.run_tool(hook_event_name=name)["hookSpecificOutput"]["additionalContext"]
            self.assertIn('"stage": "save"', msg)
            self.assertNotIn("last_tokens", msg)
            self.assertNotIn("window", msg)
        with self.log.open("a", encoding="utf8") as log:
            log.write(json.dumps(dict(type="token_usage_record", payload=dict(thread_id=self.sid))))
        self.assertEqual(monitor.inspect(self.sid, self.log)["rounds_estimate"], 1)

    def test_provider_switch_still_requires_confirmation(self):
        with patch.object(monitor, "proxy", return_value=(2, True)):
            self.assertFalse(self.run_tool())
            msg = self.run_tool(hook_event_name="PostToolUse")["hookSpecificOutput"]["additionalContext"]
            self.assertIn("供应商", msg)
            self.assertNotIn("上下文", msg)

    def test_automatic_continuation_in_original_directory(self):
        def prompt():
            return self.run_tool(hook_event_name="UserPromptSubmit")["hookSpecificOutput"]["additionalContext"]

        self.rounds(75)
        self.assertNotIn("create_thread", prompt())
        self.rounds(78)
        before = prompt()
        self.assertIn("交接阈值 78 轮", before)
        self.assertIn("上限 100 轮", before)
        self.assertLess(before.index("list_projects"), before.index("monitor.py claim"))
        self.assertLess(before.index("monitor.py claim"), before.index("create_thread"))
        doc = self.write_task(self.sid)["file"]
        ticket = monitor.claim(self.sid, doc, self.root)
        for msg in (before, prompt()):
            self.assertIn("原工作目录", msg)
            self.assertIn("无需再次授权或确认", msg)
            self.assertIn("自动调用一次 create_thread", msg)
            self.assertNotIn("仅获授权", msg)
        self.assertEqual(monitor.accept(str(uuid.uuid4()), ticket, doc, self.root), "ACCEPTED")
        self.assertNotIn("create_thread", prompt())

    def test_new_request_after_completion(self):
        self.rounds(84)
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
        self.rounds(89)
        self.assertNotIn("systemMessage", self.run_tool())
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
        self.rounds(100)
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
        self.rounds(84)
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

    def write_task(self, sid, status="待接手", title="示例任务"):
        info = monitor.task(sid, self.root)
        Path(info["draft"]).write_text(f"# {title}\n更新时间 2026-01-01　状态「{status}」\n",
                                       encoding="utf8")
        return monitor.save(sid, self.root)

    def test_parallel_tasks_and_index_preserve_notes(self):
        index = self.root / "HANDOFF.md"
        notes = b"Original notes\r\n"
        index.write_bytes(notes)
        sessions = [str(uuid.uuid4()) for _ in range(8)]
        with ThreadPoolExecutor(8) as pool:
            tasks = list(pool.map(self.write_task, sessions))
        self.assertEqual(len({info["task_id"] for info in tasks}), len(tasks))
        self.assertTrue(index.read_bytes().startswith(notes))
        for sid, info in zip(sessions, tasks):
            self.assertTrue(info["indexed"])
            self.assertEqual(monitor.task(sid, self.root)["file"], info["file"])
            self.assertEqual(index.read_text("utf8").count(f'.handoff/{info["task_id"]}/HANDOFF.md'), 1)
        first, second = tasks[:2]
        self.assertEqual(monitor.claim(sessions[0], second["file"]), "MISMATCH")
        self.assertEqual(monitor.claim(self.sid, first["file"]), "MISMATCH")
        key = monitor.claim(sessions[0], first["file"])
        self.write_task(sessions[1], "已完成", "其他任务")
        self.write_task(self.sid)
        dest = str(uuid.uuid4())
        self.assertEqual(monitor.accept(dest, key, second["file"]), "MISMATCH")
        self.assertEqual(monitor.accept(sessions[1], key, first["file"]), "BUSY")
        self.assertEqual(monitor.accept(dest, key, first["file"]), "ACCEPTED")
        self.assertEqual(monitor.task_info(dest)["task_id"], first["task_id"])

    def test_repeated_transfer_uses_new_ticket_and_thread_counts(self):
        original = self.write_task(self.sid)
        file = original["file"]
        sender = self.sid
        keys = set()
        db = sqlite3.connect(monitor.DB)
        self.addCleanup(db.close)
        db.execute("CREATE TABLE proxy_request_logs (app_type, data_source, session_id, "
                   "provider_id, status_code, created_at)")
        for _ in range(2):
            receiver = str(uuid.uuid4())
            db.executemany("INSERT INTO proxy_request_logs VALUES ('codex','proxy',?,'a',200,?)",
                           [("codex_" + sender, n) for n in range(78)])
            db.commit()
            self.assertEqual(monitor.inspect(sender)["stage"], "handoff")
            ticket = monitor.claim(sender, file)
            self.assertRegex(ticket, "^[0-9a-f]{24}$")
            self.assertNotIn(ticket, keys)
            self.assertNotEqual(ticket, monitor.key_for(sender))
            keys.add(ticket)
            self.assertEqual(monitor.claim(sender, file), "DUPLICATE")
            self.assertEqual(monitor.accept(sender, ticket, file), "SAME_THREAD")
            self.assertEqual(monitor.accept(receiver, monitor.key_for(sender), file), "MISMATCH")
            self.assertEqual(monitor.accept(receiver, ticket, file), "ACCEPTED")
            self.assertEqual(monitor.check(sender), "ACK")
            self.assertEqual(monitor.inspect(receiver)["stage"], "continue")
            self.assertIsNone(monitor.inspect(receiver)["proxy_requests"])
            self.assertEqual(monitor.task(receiver, self.root)["task_id"], original["task_id"])
            with self.assertRaisesRegex(ValueError, "frozen"):
                monitor.save(sender, self.root)
            self.write_task(receiver, "进行中")
            self.assertEqual(self.write_task(receiver)["file"], file)
            sender = receiver
        self.write_task(sender, "已完成")
        self.assertNotEqual(monitor.task(sender, self.root)["task_id"], original["task_id"])
        self.assertIn("已完成", Path(file).read_text("utf8"))

    def test_single_consumer_and_tamper_check(self):
        doc = Path(self.write_task(self.sid)["file"])
        key = monitor.claim(self.sid, doc)
        original = doc.read_bytes()
        doc.write_bytes(original + b"changed")
        self.assertEqual(monitor.accept(str(uuid.uuid4()), key, doc), "MISMATCH")
        self.assertEqual(monitor.check(self.sid), "UNCONFIRMED")
        doc.write_bytes(original)
        consumers = [str(uuid.uuid4()) for _ in range(6)]
        with ThreadPoolExecutor(6) as pool:
            outcomes = list(pool.map(lambda sid: monitor.accept(sid, key, doc), consumers))
        self.assertEqual(outcomes.count("ACCEPTED"), 1)
        self.assertEqual(outcomes.count("DUPLICATE"), 5)
        for sid, result in zip(consumers, outcomes):
            self.assertEqual(bool(monitor.task_info(sid)), result == "ACCEPTED")

    def test_atomic_save_and_invalid_draft(self):
        info = self.write_task(self.sid, "进行中", "正文提到待接手")
        doc = Path(info["file"])
        draft = Path(info["draft"])
        initial = doc.read_bytes()
        with self.assertRaisesRegex(ValueError, "pending"):
            monitor.claim(self.sid, doc)
        draft.write_bytes(b"incomplete")
        with self.assertRaisesRegex(ValueError, "status"):
            monitor.save(self.sid, self.root)
        draft.write_bytes(initial + b"revision")
        with patch.object(monitor.os, "replace", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                monitor.save(self.sid, self.root)
        self.assertEqual(doc.read_bytes(), initial)
        self.assertEqual(list(doc.parent.glob("*.tmp")), [])
        with self.assertRaisesRegex(ValueError, "different task directory"):
            monitor.save(self.sid, doc.parent)

    def test_legacy_pending_note_unmodified(self):
        index = self.root / "HANDOFF.md"
        index.write_text("待接手", encoding="utf8")
        legacy = str(uuid.uuid4())
        key = monitor.claim(legacy, index)
        info = self.write_task(self.sid)
        self.assertFalse(info["indexed"])
        self.assertEqual(index.read_text("utf8"), "待接手")
        self.assertEqual(monitor.accept(str(uuid.uuid4()), key, index), "ACCEPTED")

    def test_legacy_prose_does_not_hide_task_index(self):
        index = self.root / "HANDOFF.md"
        original = "# 已结束\n状态「已完成」\n文档示例中曾提到待接手。\n"
        index.write_text(original, encoding="utf8")
        info = self.write_task(self.sid)
        self.assertTrue(info["indexed"])
        self.assertTrue(index.read_text("utf8").startswith(original))

    def test_draft_boundaries_before_threshold(self):
        self.event["cwd"] = str(self.root)
        info = self.write_task(self.sid)
        other = self.write_task(str(uuid.uuid4()))
        self.assertFalse(self.run_tool("apply_patch", NOTE.replace("HANDOFF.md", "work.py")))
        self.assertFalse(self.run_tool("apply_patch", NOTE.replace("HANDOFF.md", info["draft"])))
        for name in [info["file"], other["draft"], other["file"]]:
            self.denied(self.run_tool("apply_patch", NOTE.replace("HANDOFF.md", name)))

    def test_unsaved_draft_and_wrong_directory(self):
        info = self.write_task(self.sid)
        doc, draft = Path(info["file"]), Path(info["draft"])
        draft.write_bytes(doc.read_bytes() + b"unsaved")
        self.assertEqual(monitor.claim(self.sid, doc), "UNSAVED")
        self.assertEqual(monitor.claim(self.sid, doc, doc.parent), "MISMATCH")
        monitor.save(self.sid, self.root)
        ticket = monitor.claim(self.sid, doc, self.root)
        successor = str(uuid.uuid4())
        self.assertEqual(monitor.accept(successor, ticket, doc, doc.parent), "MISMATCH")
        self.assertIsNone(monitor.task_info(successor))
        self.assertEqual(monitor.check(self.sid), "UNCONFIRMED")
        draft.write_bytes(doc.read_bytes() + b"changed after claim")
        self.assertEqual(monitor.accept(successor, ticket, doc, self.root), "MISMATCH")
        self.assertIsNone(monitor.task_info(successor))
        draft.write_bytes(doc.read_bytes())
        self.assertEqual(monitor.accept(successor, ticket, doc, self.root), "ACCEPTED")

    def test_failure_to_index_does_not_lose_published_record(self):
        with patch.object(monitor, "index_task", side_effect=PermissionError("index busy")):
            info = self.write_task(self.sid)
        self.assertFalse(info["indexed"])
        self.assertTrue(Path(info["file"]).is_file())
        self.assertTrue(monitor.save(self.sid, self.root)["indexed"])
        self.assertEqual(monitor.task_info(self.sid)["file"], info["file"])

    def test_parallel_claim_for_managed_record(self):
        doc = self.write_task(self.sid)["file"]
        with ThreadPoolExecutor(5) as pool:
            codes = list(pool.map(lambda _: monitor.claim(self.sid, doc), range(5)))
        self.assertEqual(codes.count("DUPLICATE"), 4)
        self.assertEqual(len(list(monitor.STATE.glob("*.source"))), 1)
        with self.assertRaisesRegex(ValueError, "frozen"):
            monitor.task(self.sid, self.root)
        self.assertFalse(self.run_tool("mcp__codex_app__create_thread", tool_use_id="first"))
        self.denied(self.run_tool("mcp__codex_app__create_thread", tool_use_id="retry"))

    def test_managed_hook_at_urgent_threshold(self):
        self.rounds(99)
        self.event["cwd"] = str(self.root)
        info = self.write_task(self.sid)
        other = self.write_task(str(uuid.uuid4()))
        draft = Path(info["draft"]).relative_to(self.root).as_posix()
        for cmd in [COMMAND + "task", COMMAND + "save", f'cat "{draft}"',
                    f'Get-Content -LiteralPath "{draft}" -Encoding UTF8']:
            self.assertFalse(self.run_tool(command=cmd), cmd)
        self.assertFalse(self.run_tool("apply_patch", NOTE.replace("HANDOFF.md", draft)))
        for name in [info["file"], other["file"], other["draft"], "HANDOFF.md"]:
            self.denied(self.run_tool("apply_patch", NOTE.replace("HANDOFF.md", name)))
        self.denied(self.run_tool(command=COMMAND + "save extra"))
        self.denied(self.run_tool(command=COMMAND + "task; git push"))
        monitor.claim(self.sid, info["file"])
        self.denied(self.run_tool(command=COMMAND + "save"))
        self.denied(self.run_tool("apply_patch", NOTE.replace("HANDOFF.md", draft)))
        self.assertFalse(self.run_tool(command=COMMAND + "check --wait"))

    def test_cli_in_separate_processes(self):
        project = self.root / "多任务 project"
        project.mkdir()

        def cli(sid, *args):
            env = dict(os.environ, CODEX_HOME=str(self.root), CODEX_THREAD_ID=sid)
            return subprocess.check_output([sys.executable, "-I", monitor.__file__, *args],
                                           cwd=project, env=env, text=True).strip()

        def start(sid):
            info = json.loads(cli(sid, "task"))
            Path(info["draft"]).write_text("# 标题\n状态「待接手」\n", encoding="utf8")
            self.assertTrue(json.loads(cli(sid, "save"))["indexed"])
            return info

        sessions = [self.sid, str(uuid.uuid4()), str(uuid.uuid4())]
        with ThreadPoolExecutor(3) as pool:
            tasks = list(pool.map(start, sessions))
        index = (project / "HANDOFF.md").read_text("utf8")
        for info in tasks:
            self.assertIn(info["task_id"], index)
        doc = tasks[0]["file"]
        ticket = cli(self.sid, "claim", doc)
        successor = str(uuid.uuid4())
        self.assertEqual(cli(successor, "accept", ticket, doc), "ACCEPTED")
        self.assertEqual(cli(self.sid, "check", "--wait"), "ACK")
        self.assertEqual(json.loads(cli(successor, "task")), tasks[0])

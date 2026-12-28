from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

import app
from tests.fixtures import ID, populate


class ViewerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "样本 #1.db"
        populate(self.db)

    def test_scope_order_aliases_and_provider_join(self):
        data = app.snapshot(self.db)
        self.assertEqual(len(data["rows"]), 34)
        self.assertEqual(len(data["providers"]), 4)
        self.assertEqual(len(set(data["providers"])), 4)
        self.assertNotIn("其他应用", data["providers"])
        self.assertTrue(data["providers"][0].startswith("未命名 · "))
        self.assertEqual(data["rows"][0]["id"], "old")
        self.assertEqual(data["rows"][0]["p"], 0)
        self.assertEqual(data["rows"][-1]["id"], ID)
        self.assertEqual(data["rows"][-1]["cost"], 2033400)
        self.assertIsNone(data["rows"][0]["cost"])
        self.assertFalse(data["rows"][0]["valid"])
        self.assertEqual([r["status"] for r in data["rows"][1:3]], [200, 503])
        self.assertNotIn("DO-NOT-RETURN", json.dumps(data))
        imported = app.snapshot(self.db, "codex_session")
        self.assertEqual(len(imported["rows"]), 1)
        self.assertIsNone(imported["rows"][0]["p"])
        self.assertEqual(imported["providers"], [])
        with self.assertRaises(ValueError):
            app.snapshot(self.db, "other")

    def test_proxy_excludes_removed_providers_on_each_refresh(self):
        data = app.snapshot(self.db)
        self.assertNotIn("removed-only", {r["id"] for r in data["rows"]})
        mixed = [r for r in data["rows"] if r["id"] == ID]
        self.assertEqual(len(mixed), 31)
        self.assertEqual(sum(r["cost"] for r in mixed), 29 * 2033400)
        self.assertEqual([r["status"] for r in mixed if r["reason"]], [403, 429])

        # Remove only the Codex configuration in the temporary fixture.
        # Its ID still exists under another application.
        with closing(sqlite3.connect(self.db)) as writer:
            writer.execute("DELETE FROM providers WHERE id='a' AND app_type='codex'")
            writer.commit()
        refreshed = app.snapshot(self.db)
        self.assertEqual(len(refreshed["providers"]), 3)
        self.assertNotIn("测试甲", refreshed["providers"])
        self.assertEqual(len(refreshed["rows"]), 5)
        self.assertEqual([r["status"] for r in refreshed["rows"] if r["id"] == ID], [403, 429])
        self.assertEqual(len(app.snapshot(self.db, "codex_session")["rows"]), 1)
        with closing(app.open_readonly(self.db)) as reader:
            count = reader.execute("SELECT count(*) FROM proxy_request_logs "
                                   "WHERE app_type='codex' AND data_source='proxy'").fetchone()[0]
            self.assertEqual(count, 36)

    def test_readonly_and_wal(self):
        with closing(sqlite3.connect(self.db)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("UPDATE proxy_request_logs SET model='new' WHERE app_type='codex'")
            writer.commit()
            self.assertEqual(app.snapshot(self.db)["rows"][-1]["model"], "new")
        with closing(app.open_readonly(self.db)) as conn:
            self.assertEqual(conn.execute("PRAGMA query_only").fetchone()[0], 1)
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("CREATE TABLE forbidden(a)")
        missing = self.db.with_name("missing.db")
        with self.assertRaises(sqlite3.OperationalError):
            app.snapshot(missing)
        self.assertFalse(missing.exists())

    def test_failure_mapping_and_cost(self):
        self.assertEqual(app.reason(204, "unexpected"), "")
        self.assertEqual(app.reason(400, "当前会话模型已回复"), "会话模型回复轮次已达上限")
        self.assertEqual(app.reason(429, "gateway_queue_full"), "网关等待队列已满")
        self.assertEqual(app.reason(302, "private value"), "未识别具体原因")
        self.assertEqual(app.reason(0, None), "未记录具体原因")
        self.assertEqual(app.cost_units("0.000000001"), 1)
        self.assertIsNone(app.cost_units("NaN"))

    def test_http_scope_and_source_limits(self):
        with app.make_server(self.db, 0) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def get(path, **headers):
                    with closing(HTTPConnection(app.HOST, server.server_port, timeout=5)) as client:
                        client.request("GET", path, headers=headers)
                        response = client.getresponse()
                        return response.status, response.read()

                self.assertTrue(app.running(server.server_port))
                self.assertEqual(get("/")[0], 200)
                self.assertEqual(get("/app.py")[0], 404)
                self.assertEqual(get("/api/proxy")[0], 403)
                self.assertEqual(get("/", Host="other.test")[0], 403)
                self.assertEqual(get("/api/proxy", Origin="https://other.test", **{"X-Viewer": "local"})[0], 403)
                code, api = get("/api/proxy", **{"X-Viewer": "local"})
                self.assertEqual(code, 200)
                self.assertEqual(len(json.loads(api)["rows"]), 34)
                self.assertNotIn(b"DO-NOT-RETURN", api)
                server.db = self.db.with_name("missing.db")
                self.assertEqual(get("/api/proxy", **{"X-Viewer": "local"})[0], 503)
            finally:
                server.shutdown()
                thread.join()

    def test_custom_web_root_serves_built_assets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index.html").write_text("<h1>built</h1>", encoding="utf-8")
            assets = root / "assets"
            assets.mkdir()
            (assets / "main.js").write_text("console.log('built')", encoding="utf-8")
            with app.make_server(self.db, 0, root) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with closing(HTTPConnection(app.HOST, server.server_port, timeout=5)) as client:
                        client.request("GET", "/assets/main.js")
                        response = client.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertEqual(response.read(), b"console.log('built')")
                finally:
                    server.shutdown()
                    thread.join()

    def test_restart_endpoint_reports_non_windows_platform(self):
        with app.make_server(self.db, 0) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.object(app.os, "name", "posix"):
                    with closing(HTTPConnection(app.HOST, server.server_port, timeout=5)) as client:
                        client.request("POST", "/api/restart-codex", headers={"X-Viewer": "local"})
                        response = client.getresponse()
                        self.assertEqual(response.status, 501)
                        self.assertIn("仅支持查询", response.read().decode())
            finally:
                server.shutdown()
                thread.join()

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell only")
    def test_hidden_powershell_runs_the_command(self):
        result = app.run_powershell("[Console]::Write('executed'); exit 37")
        self.assertEqual((result.returncode, result.stdout), (37, b"executed"))

    def test_restart_requires_a_new_main_process(self):
        launched = subprocess.CompletedProcess([], 0, b"launched")
        with patch.object(app, "run_powershell", return_value=launched) as run, \
                patch.object(app, "codex_desktop_pid", side_effect=[123, None, 123, 456]) as find, \
                patch.object(app.time, "sleep"):
            self.assertEqual(app.restart_codex_desktop(), 123)
            self.assertEqual(find.call_count, 4)
            script = run.call_args.args[0]
            self.assertIn("taskkill.exe /PID 123 /T /F", script)
            self.assertIn("AddSeconds(5)", script)
            self.assertIn(app.CODEX_APP_ID, script)

    def test_restart_starts_codex_when_not_running(self):
        launched = subprocess.CompletedProcess([], 0, b"launched")
        with patch.object(app, "run_powershell", return_value=launched) as run, \
                patch.object(app, "codex_desktop_pid", side_effect=[None, 456]) as find, \
                patch.object(app.time, "sleep"):
            self.assertEqual(app.restart_codex_desktop(), 456)
            script = run.call_args.args[0]
            self.assertNotIn("taskkill.exe", script)
            self.assertIn(app.CODEX_APP_ID, script)
            self.assertEqual(find.call_count, 2)

    def test_start_failure_without_running_codex_has_start_error(self):
        result = subprocess.CompletedProcess([], 2, b"")
        with patch.object(app, "codex_desktop_pid", return_value=None), \
                patch.object(app, "run_powershell", return_value=result):
            with self.assertRaisesRegex(RuntimeError, "重启命令"):
                app.restart_codex_desktop()

    def test_restart_failure_is_not_reported_as_success(self):
        for code, output, reason in [(0, b"", "重启命令"), (2, b"", "无法结束"),
                                     (0, b"launched", "未检测到新的")]:
            result = subprocess.CompletedProcess([], code, output)
            with self.subTest(code=code, output=output), \
                    patch.object(app, "codex_desktop_pid", return_value=123), \
                    patch.object(app, "run_powershell", return_value=result), \
                    patch.object(app.time, "monotonic", side_effect=[0, 20]):
                with self.assertRaisesRegex(RuntimeError, reason):
                    app.restart_codex_desktop()

    def test_restart_codex_endpoint(self):
        with app.make_server(self.db, 0) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.object(app, "restart_codex_desktop", return_value=12345):
                    with closing(HTTPConnection(app.HOST, server.server_port, timeout=5)) as client:
                        client.request("POST", "/api/restart-codex", headers={"X-Viewer": "local"})
                        response = client.getresponse()
                        self.assertEqual(response.status, 202)
                        self.assertEqual(json.loads(response.read()), {"ok": True, "pid": 12345})
                with patch.object(app, "restart_codex_desktop", side_effect=RuntimeError("无法结束 Codex 桌面端。")):
                    with closing(HTTPConnection(app.HOST, server.server_port, timeout=5)) as client:
                        client.request("POST", "/api/restart-codex", headers={"X-Viewer": "local"})
                        response = client.getresponse()
                        self.assertEqual(response.status, 503)
                        self.assertEqual(response.read().decode(), "无法结束 Codex 桌面端。")
            finally:
                server.shutdown()
                thread.join()

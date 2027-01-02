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

    def test_failure_details_extract_diagnostics_without_log_contents(self):
        diagnostics = [
            ('上游错误 (403): {"error":{"code":"region_unavailable","message":'
             '"Our services are currently unavailable in your region. (request id: PRIVATE)"}}',
             "region_unavailable", "当前地区"),
            ('{"code":"INSUFFICIENT_BALANCE","message":"Insufficient account balance",'
             '"prompt":"PRIVATE"}', "INSUFFICIENT_BALANCE", "余额"),
            ('{"error":{"type":"invalid_request_error","message":"本站仅支持带工具调用的编程 Agent 客户端",'
             '"input":"PRIVATE"}}', "invalid_request_error", "工具调用"),
            ("转发失败: error sending request: dns error: failed to lookup address information "
             "for PRIVATE.example", "DNS", "解析"),
            ("转发失败: error sending request: client error (Connect): 通过错误关闭连接", "连接", "关闭"),
            ("上游错误 (502): <html><body>PRIVATE</body></html>", "HTML", "上游"),
            ("流式响应首包超时: 90s（上游未返回响应头）", "首包", "90s"),
            ('上游错误 (400): {"error":{"code":"session_turn_limit_exceeded",'
             '"type":"invalid_request_error","message":"当前会话模型已回复 100 轮，达到上限。'
             '请输入 /compact 压缩上下文后继续。"}}', "session_turn_limit_exceeded", "100 轮"),
            ('{"error":{"message":"当前会话已达 80 轮上限，请新开会话继续。"}}', "80 轮", "新开会话"),
            ('{"error":{"message":"Service temporarily unavailable","input":"<html>PRIVATE"}}',
             "Service temporarily unavailable", "上游"),
        ]
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE proxy_request_logs SET error_message='region_unavailable' WHERE status_code=200")
            for message, first, second in diagnostics:
                with self.subTest(first=first):
                    db.execute("UPDATE proxy_request_logs SET error_message=? WHERE status_code=503", (message,))
                    db.commit()
                    rows = app.snapshot(self.db, "all")["rows"]
                    detail = next(r["errorDetail"] for r in rows if r["status"] == 503)
                    self.assertIn(first, detail)
                    self.assertIn(second, detail)
                    self.assertNotIn("PRIVATE", json.dumps(rows))
                    self.assertFalse(any("errorDetail" in r for r in rows if r["status"] == 200))
            for message in (None, "", '{"error":', "Bearer PRIVATE prompt: PRIVATE",
                            '{"error":{"code":"PRIVATE","message":"https://PRIVATE.example"}}',
                            '{"error":{"code":["PRIVATE"],"message":{"prompt":"PRIVATE"}}}'):
                db.execute("UPDATE proxy_request_logs SET error_message=? WHERE status_code=503", (message,))
                db.commit()
                row = next(r for r in app.snapshot(self.db)["rows"] if r["status"] == 503)
                self.assertNotIn("errorDetail", row)
                self.assertEqual(row["reason"], "服务不可用")
            db.execute("UPDATE proxy_request_logs SET status_code=NULL, error_message='当前会话模型已回复 10 轮' "
                       "WHERE data_source='codex_session'")
            db.commit()
            self.assertNotIn("errorDetail", app.snapshot(self.db, "codex_session")["rows"][0])
            db.execute("UPDATE proxy_request_logs SET status_code=502, error_message='dns error' "
                       "WHERE data_source='codex_session'")
            db.commit()
            imported = app.snapshot(self.db, "codex_session")["rows"][0]
            self.assertIn("DNS", imported["errorDetail"])
            self.assertEqual(imported["reason"], "网关错误")

    def test_current_provider_uses_codex_config_even_without_new_requests(self):
        before = app.snapshot(self.db, "all")
        self.assertEqual(before["currentProvider"], {"name": "测试甲", "p": 3, "basis": "configured"})
        self.assertIsNone(app.snapshot(self.db, "codex_session")["currentProvider"])
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE providers SET is_current=(id='b') WHERE app_type='codex'")
            db.commit()
            after = app.snapshot(self.db, "all")
            self.assertEqual(after["rows"], before["rows"])
            self.assertEqual(after["currentProvider"]["p"], 1)
            self.assertEqual(after["currentProvider"]["name"], after["providers"][1])
            db.execute("INSERT INTO providers VALUES ('private-id','codex','新供应商',1)")
            db.commit()
            self.assertIsNone(app.snapshot(self.db)["currentProvider"])
            db.execute("UPDATE providers SET is_current=0 WHERE id='b'")
            db.commit()
            current = app.snapshot(self.db)["currentProvider"]
            self.assertEqual(current, {"name": "新供应商", "p": None, "basis": "configured"})
            db.execute("ALTER TABLE providers RENAME COLUMN is_current TO legacy")
            db.commit()
            self.assertIsNone(app.snapshot(self.db)["currentProvider"])

    def test_auto_failover_uses_latest_visible_success_only(self):
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript("""
                CREATE TABLE proxy_config (app_type TEXT, auto_failover_enabled INTEGER, enabled INTEGER);
                INSERT INTO proxy_config VALUES ('codex',1,1);
                UPDATE providers SET is_current=(id='b') WHERE app_type='codex';
                UPDATE proxy_request_logs SET created_at=2100000000 WHERE provider_id IN ('deleted','c');
            """)
            data = app.snapshot(self.db, "all")
            self.assertEqual(data["currentProvider"]["basis"], "last_success")
            self.assertEqual(data["providers"][data["currentProvider"]["p"]], "测试甲")
            db.execute("UPDATE proxy_config SET enabled=0")
            db.commit()
            self.assertEqual(app.snapshot(self.db)["currentProvider"]["p"], 1)
            db.execute("UPDATE proxy_config SET enabled=1")
            db.execute("UPDATE proxy_request_logs SET status_code=500")
            db.commit()
            self.assertEqual(app.snapshot(self.db)["currentProvider"]["basis"], "configured")

    def test_auto_failover_breaks_ties_by_rowid_and_respects_proxy_switch(self):
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript("""
                CREATE TABLE proxy_config (app_type TEXT, auto_failover_enabled INTEGER, proxy_enabled INTEGER);
                INSERT INTO proxy_config VALUES ('codex',1,1);
                UPDATE proxy_request_logs SET created_at=2100000000, status_code=204
                  WHERE provider_id IN ('b','c');
            """)
            data = app.snapshot(self.db)
            current = data["currentProvider"]
            self.assertEqual(current["time"], 2100000000)
            self.assertEqual(current["p"], data["rows"][-1]["p"])
            self.assertNotEqual(current["p"], data["rows"][-2]["p"])
            self.assertEqual(current["name"], data["providers"][current["p"]])
            db.execute("UPDATE proxy_config SET proxy_enabled=0")
            db.commit()
            self.assertEqual(app.snapshot(self.db)["currentProvider"]["name"], "测试甲")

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

    def test_combined_snapshot_preserves_sources_without_adding_or_leaking(self):
        data = app.snapshot(self.db, "all")
        self.assertEqual(data["source"], "all")
        proxy = [r for r in data["rows"] if r["source"] == "proxy"]
        imported = [r for r in data["rows"] if r["source"] == "codex_session"]
        self.assertEqual(proxy, app.snapshot(self.db)["rows"])
        self.assertEqual(imported, app.snapshot(self.db, "codex_session")["rows"])
        self.assertEqual(len(proxy), 34)
        self.assertEqual(len(imported), 1)
        self.assertNotIn("removed-only", {r["id"] for r in data["rows"]})
        self.assertNotIn("DO-NOT-RETURN", json.dumps(data))
        self.assertEqual(data["providers"], app.snapshot(self.db)["providers"])
        with closing(sqlite3.connect(self.db)) as writer:
            writer.execute("DELETE FROM providers WHERE app_type='codex'")
            writer.commit()
        remaining = app.snapshot(self.db, "all")
        self.assertEqual(remaining["rows"], imported)
        self.assertEqual(remaining["providers"], [])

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
                chrome = {"Origin": "http://127.0.0.1", "Sec-Fetch-Site": "same-origin"}
                for path, mime in [("/style.css", "text/css"), ("/app.js", "text/javascript"),
                                   ("/data.js", "text/javascript"), ("/icon.svg", "image/svg+xml")]:
                    with self.subTest(path=path), closing(HTTPConnection(app.HOST, server.server_port, timeout=5)) as client:
                        client.request("GET", path, headers=chrome)
                        response = client.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertEqual(response.headers.get_content_type(), mime)
                        self.assertTrue(response.read())
                self.assertEqual(get("/api/proxy", **chrome)[0], 403)
                self.assertEqual(get("/api/proxy", **chrome, **{"X-Viewer": "local"})[0], 200)
                self.assertEqual(get("/style.css", Origin=chrome["Origin"])[0], 403)
                self.assertEqual(get("/app.js", Host="other.test", **chrome)[0], 403)
                for site in ("same-site", "cross-site", "none"):
                    self.assertEqual(get("/style.css", **{**chrome, "Sec-Fetch-Site": site})[0], 403)
                for origin in ("http://127.0.0.1:8080", "https://other.test", "null"):
                    self.assertEqual(get("/app.js", **{**chrome, "Origin": origin})[0], 403)
                code, api = get("/api/proxy", **{"X-Viewer": "local"})
                self.assertEqual(code, 200)
                self.assertEqual(len(json.loads(api)["rows"]), 34)
                self.assertNotIn(b"DO-NOT-RETURN", api)
                code, api = get("/api/all", **{"X-Viewer": "local"})
                self.assertEqual(code, 200)
                self.assertEqual(len(json.loads(api)["rows"]), 35)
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

    def test_restart_endpoint_reports_unsupported_platform(self):
        with app.make_server(self.db, 0) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.object(app.sys, "platform", "linux"):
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

    @patch.object(app.sys, "platform", "win32")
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

    @patch.object(app.sys, "platform", "win32")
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

    @patch.object(app.sys, "platform", "win32")
    def test_start_failure_without_running_codex_has_start_error(self):
        result = subprocess.CompletedProcess([], 2, b"")
        with patch.object(app, "codex_desktop_pid", return_value=None), \
                patch.object(app, "run_powershell", return_value=result):
            with self.assertRaisesRegex(RuntimeError, "重启命令"):
                app.restart_codex_desktop()

    @patch.object(app.sys, "platform", "win32")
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

    @patch.object(app.sys, "platform", "darwin")
    def test_macos_restart_waits_for_exit_and_new_process(self):
        def result(pid):
            return subprocess.CompletedProcess([], 0, pid)

        for old, statuses in [(123, [b"123", b"123", b""]), (None, [b""])]:
            sequence = [result(s) for s in statuses + [b"", b"", b"456"]]
            with self.subTest(old=old), patch.object(app.time, "sleep"), \
                    patch.object(app.subprocess, "run", side_effect=sequence) as run:
                self.assertEqual(app.restart_codex_desktop(), old or 456)
                commands = [c.args[0] for c in run.call_args_list]
                self.assertEqual(commands[0][-2:], ["com.openai.codex", "quit"])
                self.assertEqual(commands.pop(len(statuses)), ["/usr/bin/open", "-b", "com.openai.codex"])
                self.assertTrue(all(c[-1] == "status" for c in commands[1:]))

    @patch.object(app.sys, "platform", "darwin")
    def test_macos_does_not_relaunch_when_quit_fails(self):
        for output, reason in [(b"refused", "退出请求"), (b"multiple", "多个"), (b"invalid", "无法定位"),
                               (b"123", "尚未退出")]:
            with self.subTest(output=output), patch.object(app.time, "monotonic", side_effect=[0, 20]), \
                    patch.object(app.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output)) as run:
                with self.assertRaisesRegex(RuntimeError, reason):
                    app.restart_codex_desktop()
                self.assertEqual(run.call_count, 1)

    @patch.object(app.sys, "platform", "darwin")
    def test_macos_launch_failure(self):
        with patch.object(app, "macos_codex_pid", return_value=None), \
                patch.object(app.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)):
            with self.assertRaisesRegex(RuntimeError, "无法打开"):
                app.restart_codex_desktop()

    @patch.object(app.sys, "platform", "darwin")
    def test_restart_codex_endpoint(self):
        with app.make_server(self.db, 0) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def post(headers):
                    with closing(HTTPConnection(app.HOST, server.server_port, timeout=5)) as client:
                        client.request("POST", "/api/restart-codex", headers=headers)
                        response = client.getresponse()
                        return response.status, response.read()

                chrome = {"Origin": "http://127.0.0.1", "Sec-Fetch-Site": "same-origin", "X-Viewer": "local"}
                with patch.object(app, "restart_codex_desktop", return_value=12345) as restart:
                    for bad in [{"Sec-Fetch-Site": "same-site"}, {"X-Viewer": ""}, {"Host": "other.test"},
                                {"Origin": "http://127.0.0.1:8080"}, {"Origin": "https://other.test"}]:
                        self.assertEqual(post({**chrome, **bad})[0], 403)
                    with server.restart_lock:
                        self.assertEqual(post(chrome)[0], 409)
                    restart.assert_not_called()
                    for headers in (chrome, {"X-Viewer": "local"}):
                        status, body = post(headers)
                        self.assertEqual(status, 202)
                        self.assertEqual(json.loads(body), {"ok": True, "pid": 12345})
                with patch.object(app, "restart_codex_desktop", side_effect=RuntimeError("无法结束 Codex 桌面端。")):
                    with closing(HTTPConnection(app.HOST, server.server_port, timeout=5)) as client:
                        client.request("POST", "/api/restart-codex", headers={"X-Viewer": "local"})
                        response = client.getresponse()
                        self.assertEqual(response.status, 503)
                        self.assertEqual(response.read().decode(), "无法结束 Codex 桌面端。")
            finally:
                server.shutdown()
                thread.join()

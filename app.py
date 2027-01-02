"""Local, read-only CC Switch viewer. Run with Python 3.9+."""
import argparse
from collections import Counter
from contextlib import closing
from decimal import Decimal, InvalidOperation
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import threading
import time
from urllib.parse import unquote, urlsplit
import webbrowser


ROOT = Path(__file__).resolve().parent
DEFAULT_DB = Path.home() / ".cc-switch" / "cc-switch.db"
HOST = "127.0.0.1"
PORT = 17863
CODEX_APP_ID = "OpenAI.Codex_2p2nqsd0c76g0!App"
MAC_CODEX_BUNDLE = "com.openai.codex"
FILES = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/data.js": ("data.js", "text/javascript"),
    "/app.js": ("app.js", "text/javascript"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
}
API_PATHS = {"/api/all", "/api/proxy", "/api/codex_session", "/api/ping"}

# Upstream messages may include credentials, request IDs, endpoints or prompts.
CAUSES = (
    (("client_not_allowed", "仅支持最新官方"), "客户端不受支持或版本过低"),
    (("group_disabled", "分组已停用"), "供应商分组已停用"),
    (("subscription_not_found", "no active subscription"), "分组没有有效订阅"),
    (("gateway_queue_full", "too many pending"), "网关等待队列已满"),
    (("model_not_found", "model is not supported"), "模型不存在或当前分组不支持"),
    (("当前会话模型已回复", "conversation has reached"), "会话模型回复轮次已达上限"),
    (("context_length_exceeded", "maximum context length", "上下文过长"), "输入超过上下文上限"),
    (("只收文本", "only supports text"), "仅接受文本，包含了非文本内容"),
    (("insufficient_quota", "quota exceeded", "额度不足", "余额不足"), "可用额度不足"),
    (("invalid_api_key", "incorrect api key", "invalid token"), "访问凭据无效"),
    (("rate_limit", "too many requests", "请求较多", "请求过于频繁"), "请求过多，触发限流"),
    (("temporarily unavailable", "暂时不可用"), "上游服务暂时不可用"),
    (("timeout", "timed out", "超时"), "上游请求超时"),
    (("connection refused", "连接被拒绝"), "上游拒绝连接"),
    (("connection reset", "连接重置"), "连接被重置"),
    (("upstream request failed", "upstream_error"), "上游请求失败"),
    (("invalid_request_error", "invalid parameter"), "请求参数无效"),
)
STATUS = {
    400: "请求无效", 401: "身份验证失败", 402: "需要付费", 403: "访问被拒绝",
    404: "未找到请求的资源", 408: "请求超时", 413: "请求体过大",
    429: "请求过多", 500: "服务器内部错误", 502: "网关错误",
    503: "服务不可用", 504: "网关超时",
}

DETAILS = (
    (("region_unavailable", "unavailable in your region"), "当前地区无法使用该服务"),
    (("insufficient_balance", "insufficient account balance"), "账户余额不足"),
    (("仅支持带工具调用", "不支持纯聊天"), "该服务要求编程客户端启用工具调用，不接受纯聊天请求"),
    (("无权访问该模型或无可用线路组",), "账户无权使用该模型，或没有可用的线路组"),
    (("not supported by any configured account",), "当前分组中没有支持该模型的账号"),
    (("令牌已过期", "token expired"), "访问令牌已过期"),
    (("dns error", "failed to lookup address"), "DNS 解析失败，无法获取上游地址"),
    (("通过错误关闭连接",), "上游连接在建立过程中意外关闭"),
    (("connection closed before message completed",), "消息尚未传输完毕，连接已关闭"),
    (("gateway_queue_full", "too many pending"), "待处理请求过多，请稍后重试"),
    (("service temporarily unavailable",), "上游暂时无法处理请求（Service temporarily unavailable）"),
    (("temporarily unavailable",), "上游暂时无法处理请求"),
    (("只收文本",), "该服务不接受图片、音频或文件"),
)
ERROR_CODES = {term for terms, _ in CAUSES + DETAILS for term in terms if "_" in term}
ERROR_CODES.update(("api_error", "one_api_error", "rate_limit_error", "session_turn_limit_exceeded"))


def diagnostic(text):
    if re.search(r"<!doctype html|<html\b", text):
        return "上游返回了 HTML 页面，未显示页面内容"
    if "流式响应首包超时" in text:
        elapsed = re.search(r"流式响应首包超时[:：]\s*([0-9]{1,5}(?:\.[0-9]{1,3})?)\s*(m?s|秒|毫秒)", text)
        return "流式响应首包超时" + (f"（{elapsed[1]}{elapsed[2]}）" if elapsed else "")
    limit = re.search(r"当前会话(?:模型已回复|已达)\s*([0-9]{1,5})\s*轮", text)
    if (limit and "上限" in text) or "session_turn_limit_exceeded" in text:
        count = f" {limit[1]} 轮" if limit else "轮次"
        action = "请用 /compact 压缩上下文或新开会话" if "/compact" in text else "请新开会话"
        return f"会话已达{count}上限，{action}"
    for terms, detail in DETAILS:
        if any(term in text for term in terms):
            return detail
    return ""


def error_detail(message):
    text = (message or "").strip()
    codes = []
    prefix, brace, payload = text.partition("{")
    if brace and "<" not in prefix:
        try:
            obj, _ = json.JSONDecoder().raw_decode(brace + payload)
        except (ValueError, RecursionError):
            return ""
        error = obj.get("error", obj)
        if isinstance(error, dict):
            for field in ("code", "type"):
                value = error.get(field)
                if isinstance(value, str) and value.lower() in ERROR_CODES and value not in codes:
                    codes.append(value)
            error = error.get("message")
        text = error if isinstance(error, str) else ""
    elif text:
        first = text.split(maxsplit=1)[0]
        if first.lower() in ERROR_CODES:
            codes.append(first)
    detail = diagnostic(" ".join([text, *codes]).casefold())
    return " · ".join(part for part in [*codes, detail] if part)


def reason(status, message):
    if 200 <= (status or 0) < 300:
        return ""
    text = (message or "").casefold()
    for patterns, label in CAUSES:
        if any(pattern in text for pattern in patterns):
            return label
    return STATUS.get(status, "未识别具体原因" if text else "未记录具体原因")


def open_readonly(db):
    conn = sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
    conn.execute("PRAGMA query_only = ON")
    conn.row_factory = sqlite3.Row
    return conn


def provider_names(rows):
    names = {}
    for row in rows:
        key = row["provider_id"]
        if key not in names:
            name = (row["provider_name"] or "").strip()
            names[key] = name or "未命名"
    counts = Counter(names.values())
    labels = {}
    for i, (key, name) in enumerate(names.items(), start=1):
        if counts[name] > 1 or name == "未命名":
            suffix = key[-6:] if re.fullmatch(r"[0-9a-fA-F-]{32,36}", key) else str(i)
            name += " · " + suffix
        labels[key] = name
    return labels


def cost_units(value):
    # Integer billionths of a dollar, so adding rows in the UI is exact.
    try:
        amount = Decimal(str(value))
        if amount.is_finite() and abs(amount) < 1_000_000:
            return int((amount * 1_000_000_000).to_integral_value())
    except (ValueError, InvalidOperation):
        pass
    return None


def current_provider(conn, rows, labels, indices):
    settings = {r["name"] for r in conn.execute("PRAGMA table_info(proxy_config)")}
    auto = False
    if {"app_type", "auto_failover_enabled"} <= settings:
        flags = [key for key in ("auto_failover_enabled", "enabled", "proxy_enabled") if key in settings]
        mode = conn.execute(f"SELECT {', '.join(flags)} FROM proxy_config WHERE app_type='codex'").fetchone()
        auto = bool(mode and all(value == 1 for value in mode))
    if auto:
        for row in reversed(rows):
            if row["data_source"] == "proxy" and 200 <= (row["status_code"] or 0) < 300:
                key = row["provider_id"]
                return {"p": indices[key], "name": labels[key], "basis": "last_success", "time": row["created_at"]}

    if not any(r["name"] == "is_current" for r in conn.execute("PRAGMA table_info(providers)")):
        return None
    selected = conn.execute("""
        SELECT id, name FROM providers WHERE app_type='codex' AND is_current=1 LIMIT 2
    """).fetchall()
    if len(selected) != 1:
        return None
    key, name = selected[0]
    return {"p": indices.get(key), "name": labels.get(key, (name or "").strip() or "未命名"),
            "basis": "configured"}


def snapshot(db, source="proxy"):
    if source not in ("all", "proxy", "codex_session"):
        raise ValueError("Unknown source")
    with closing(open_readonly(db)) as conn:
        conn.execute("BEGIN")
        rows = conn.execute("""
            SELECT r.session_id, r.provider_id, p.name AS provider_name, r.data_source,
                   r.created_at, r.model, r.status_code, r.error_message,
                   r.input_tokens, r.input_token_semantics, r.cache_read_tokens,
                   r.output_tokens, r.total_cost_usd, r.latency_ms
              FROM proxy_request_logs AS r
              LEFT JOIN providers AS p ON p.id=r.provider_id AND p.app_type=r.app_type
             WHERE r.app_type='codex' AND r.data_source IN ('proxy', 'codex_session')
               AND (?='all' OR r.data_source=?)
               AND (r.data_source='codex_session' OR p.id IS NOT NULL)
             ORDER BY r.created_at, r.rowid
        """, (source, source)).fetchall()

        labels = provider_names(r for r in rows if r["data_source"] == "proxy")
        indices = {key: i for i, key in enumerate(labels)}
        current = None if source == "codex_session" else current_provider(conn, rows, labels, indices)
    result = []
    for r in rows:
        status = r["status_code"]
        # Only the confirmed inclusive convention supports a reliable ratio.
        valid = (r["input_token_semantics"] == 1
                 and 0 <= r["cache_read_tokens"] <= r["input_tokens"])
        row = {
            "id": r["session_id"] or "",
            "source": r["data_source"],
            "p": indices.get(r["provider_id"]) if r["data_source"] == "proxy" else None,
            "time": r["created_at"], "model": r["model"],
            "status": status, "reason": reason(status, r["error_message"]),
            "input": r["input_tokens"], "output": r["output_tokens"],
            "cache": r["cache_read_tokens"], "valid": valid,
            "cost": cost_units(r["total_cost_usd"]), "latency": r["latency_ms"],
        }
        if row["reason"] and (detail := error_detail(r["error_message"])):
            row["errorDetail"] = detail
        result.append(row)
    return {"source": source, "providers": list(labels.values()), "rows": result,
            "currentProvider": current, "updated": int(time.time())}


def run_powershell(script, timeout=5):
    if os.name != "nt":
        raise RuntimeError("仅支持 Windows 上重启 Codex 桌面端。")
    # With DETACHED_PROCESS, Windows PowerShell can exit 0 without running -Command.
    try:
        return subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("执行重启命令超时，请检查 Codex 桌面端状态。") from None


def codex_desktop_pid():
    """Find the packaged desktop main process in this Windows session."""
    script = r"""
$ErrorActionPreference = 'Stop'
$session = [System.Diagnostics.Process]::GetCurrentProcess().SessionId
$process = Get-CimInstance Win32_Process -Filter "Name='ChatGPT.exe' OR Name='Codex.exe'" |
  Where-Object {
    $_.SessionId -eq $session -and
    $_.ExecutablePath -match '\\WindowsApps\\OpenAI\.Codex_[^\\]+__2p2nqsd0c76g0\\app\\(ChatGPT|Codex)\.exe$' -and
    $_.CommandLine -and $_.CommandLine -notmatch '--type='
  } |
  Select-Object -First 1 -ExpandProperty ProcessId
if ($process) { [Console]::Write($process) }
"""
    result = run_powershell(script)
    value = result.stdout.strip()
    if result.returncode != 0 or (value and not value.isdigit()):
        raise RuntimeError("无法定位 Codex 桌面端进程。")
    return int(value) if value else None


def launch_windows_codex():
    pid = codex_desktop_pid()
    if pid is None:
        script = rf"""
$ErrorActionPreference = 'Stop'
Start-Process explorer.exe -ArgumentList 'shell:AppsFolder\{CODEX_APP_ID}'
[Console]::Write('launched')
"""
    else:
        script = rf"""
$ErrorActionPreference = 'Stop'
taskkill.exe /PID {pid} /T /F | Out-Null
if ($LASTEXITCODE -ne 0) {{ exit 2 }}
$deadline = [DateTime]::UtcNow.AddSeconds(5)
do {{
    $stillRunning = Get-Process -Id {pid} -ErrorAction SilentlyContinue
    if (-not $stillRunning) {{ break }}
    Start-Sleep -Milliseconds 100
}} while ([DateTime]::UtcNow -lt $deadline)
if (Get-Process -Id {pid} -ErrorAction SilentlyContinue) {{ exit 2 }}
Start-Sleep -Milliseconds 300
Start-Process explorer.exe -ArgumentList 'shell:AppsFolder\{CODEX_APP_ID}'
[Console]::Write('launched')
"""
    result = run_powershell(script, timeout=15)
    if pid is not None and result.returncode == 2:
        raise RuntimeError("无法结束 Codex 桌面端，请检查进程权限。")
    if result.returncode != 0 or result.stdout.strip() != b"launched":
        raise RuntimeError("未能执行 Codex 重启命令，请检查桌面端是否已打开。")
    return pid


def macos_codex_pid(request_quit=False):
    # Use AppKit's bundle identity, independent of the display name and install path.
    script = """
ObjC.import('AppKit');
function run(argv) {
    const apps = ObjC.unwrap($.NSRunningApplication.runningApplicationsWithBundleIdentifier(argv[0]));
    if (!apps.length) return '';
    if (apps.length !== 1) return 'multiple';
    const app = apps[0];
    const pid = app.processIdentifier;
    if (argv[1] === 'quit' && !app.terminate) return 'refused';
    return String(pid);
}
"""
    result = subprocess.run(
        ["/usr/bin/osascript", "-l", "JavaScript", "-e", script, MAC_CODEX_BUNDLE,
         "quit" if request_quit else "status"],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=5,
    )
    value = result.stdout.strip()
    if value == b"multiple":
        raise RuntimeError("检测到多个 Codex 实例，请先手动关闭多余的实例。")
    if value == b"refused":
        raise RuntimeError("Codex 未接受退出请求，请保存工作后重试。")
    if result.returncode != 0 or (value and not value.isdigit()):
        raise RuntimeError("无法定位 macOS 上的 Codex 桌面端。")
    return int(value) if value else None


def launch_macos_codex():
    pid = macos_codex_pid(request_quit=True)
    if pid is not None:
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            time.sleep(0.5)
            if macos_codex_pid() != pid:
                break
        else:
            raise RuntimeError("Codex 尚未退出，请检查是否有待确认的操作。")
    result = subprocess.run(["/usr/bin/open", "-b", MAC_CODEX_BUNDLE],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
    if result.returncode != 0:
        raise RuntimeError("无法打开 Codex，请检查 macOS 上是否已安装桌面端。")
    return pid


def restart_codex_desktop():
    """Start or restart the packaged desktop and confirm its main process appeared."""
    if sys.platform == "darwin":
        pid, find_pid = launch_macos_codex(), macos_codex_pid
    else:
        pid, find_pid = launch_windows_codex(), codex_desktop_pid
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        time.sleep(0.5)
        new_pid = find_pid()
        if new_pid is not None and (pid is None or new_pid != pid):
            return new_pid if pid is None else pid
    raise RuntimeError("未检测到新的 Codex 主进程，请手动打开桌面端。")


def static_path(web_root, path):
    if path == "/":
        relative = Path("index.html")
    else:
        try:
            relative = Path(unquote(path.lstrip("/")))
        except (ValueError, OSError):
            return None
        if relative.is_absolute() or ".." in relative.parts:
            return None
    root = Path(web_root).resolve()
    candidate = (root / relative).resolve()
    if candidate != root and root not in candidate.parents:
        return None
    return candidate if candidate.is_file() else None


class ViewerHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, code, body, mime="text/plain"):
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; object-src 'none'; base-uri 'none'; "
                         "frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def local_request(self):
        host = f"{HOST}:{self.server.server_port}"
        if self.headers.get("Host") != host:
            return False
        origin = self.headers.get("Origin")
        if origin is None or origin == "http://" + host:
            return True
        # Some Chrome installations omit the port in Origin even for local subresources.
        return origin == "http://" + HOST and self.headers.get("Sec-Fetch-Site") == "same-origin"

    def do_GET(self):
        if not self.local_request():
            return self.respond(403, b"Forbidden")
        path = urlsplit(self.path).path
        if path == "/health":
            return self.respond(200, b"codex-cc-switch-viewer-v1")
        if path in FILES:
            filename, mime = FILES[path]
            candidate = static_path(getattr(self.server, "web_root", ROOT / "web"), "/" + filename)
            if candidate is None:
                return self.respond(404, b"Not found")
            return self.respond(200, candidate.read_bytes(), mime)
        if path.startswith("/api/"):
            if path not in API_PATHS:
                return self.respond(404, b"Not found")
        else:
            candidate = static_path(getattr(self.server, "web_root", ROOT / "web"), path)
            if candidate is None:
                return self.respond(404, b"Not found")
            mime = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
            return self.respond(200, candidate.read_bytes(), mime)
        if path not in API_PATHS:
            return self.respond(404, b"Not found")
        if self.headers.get("X-Viewer") != "local":
            return self.respond(403, b"Forbidden")
        self.server.last_seen = time.monotonic()
        if path == "/api/ping":
            return self.respond(204, b"")
        try:
            data = snapshot(self.server.db, path.split("/")[-1])
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc):
                error = "CC Switch 数据库忙，请稍后刷新。"
            elif "no such" in str(exc):
                error = "数据库缺少所需表或字段，请检查 CC Switch 版本和数据库路径。"
            else:
                error = "无法只读打开 CC Switch 数据库，请检查路径和读取权限。"
            return self.respond(503, error.encode())
        except sqlite3.DatabaseError:
            return self.respond(503, "未能读取 SQLite 数据库，请检查文件。".encode())
        self.respond(200, json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode(),
                     "application/json")

    def do_POST(self):
        if not self.local_request():
            return self.respond(403, b"Forbidden")
        if urlsplit(self.path).path != "/api/restart-codex":
            return self.respond(404, b"Not found")
        if self.headers.get("X-Viewer") != "local":
            return self.respond(403, b"Forbidden")
        if sys.platform not in ("win32", "darwin"):
            return self.respond(501, "当前平台仅支持查询，Codex 桌面端重启支持 Windows 和 macOS。".encode())
        self.server.last_seen = time.monotonic()
        if not self.server.restart_lock.acquire(blocking=False):
            return self.respond(409, "Codex 正在重启，请稍候。".encode())
        try:
            pid = restart_codex_desktop()
        except subprocess.TimeoutExpired:
            return self.respond(503, "执行重启命令超时，请检查 Codex 桌面端状态。".encode())
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            return self.respond(503, str(exc).encode())
        finally:
            self.server.restart_lock.release()
        body = json.dumps({"ok": True, "pid": pid}, separators=(",", ":")).encode()
        self.respond(202, body, "application/json")


def make_server(db, port, web_root=ROOT / "web"):
    server = ThreadingHTTPServer((HOST, port), ViewerHandler)
    server.db = db
    server.web_root = Path(web_root).resolve()
    server.restart_lock = threading.Lock()
    server.last_seen = time.monotonic()
    return server


def running(port):
    try:
        with closing(HTTPConnection(HOST, port, timeout=1)) as conn:
            conn.request("GET", "/health")
            response = conn.getresponse()
            return response.status == 200 and response.read(64) == b"codex-cc-switch-viewer-v1"
    except (OSError, HTTPException, ValueError):
        return False


def stop_when_idle(server, seconds):
    while time.monotonic() - server.last_seen < seconds:
        time.sleep(min(seconds, 30))
    server.shutdown()


def main():
    parser = argparse.ArgumentParser(description="Codex 会话与供应商轮次查询")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--web-root", type=Path, default=ROOT / "web")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--idle", type=int, default=0, help="页面关闭多少秒后停止，默认保持运行")
    args = parser.parse_args()
    url = f"http://{HOST}:{args.port}/"
    if not args.no_browser and args.db == DEFAULT_DB and running(args.port):
        webbrowser.open(url)
        return
    try:
        server = make_server(args.db, args.port, args.web_root)
    except OSError:
        parser.error("端口不可用，请用 --port 指定其他本机端口。")
    with server:
        url = f"http://{HOST}:{server.server_port}/"
        print(f"Codex · CC Switch   {url}\n按 Ctrl+C 停止本地服务。", flush=True)
        if args.idle > 0:
            threading.Thread(target=stop_when_idle, args=(server, args.idle), daemon=True).start()
        if not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()

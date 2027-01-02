"""Synthetic records for Python tests and the browser check page."""
from datetime import datetime, timedelta
import sqlite3
from contextlib import closing

ID = "codex_00000000-1111-4222-8333-000000000001"
SECOND = "00000000-1111-4222-8333-000000000002"


def populate(path):
    now = datetime.now().replace(second=0, microsecond=0)
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("""
            CREATE TABLE providers (id TEXT, app_type TEXT, name TEXT, PRIMARY KEY(id,app_type));
            INSERT INTO providers VALUES ('a','codex','测试甲'),('b','codex','测试乙'),
                ('a','other','其他应用'),('c','codex','测试乙'),('unnamed','codex','  ');
            ALTER TABLE providers ADD COLUMN is_current INTEGER DEFAULT 0;
            UPDATE providers SET is_current=1 WHERE id='a';
            CREATE TABLE proxy_request_logs (
                app_type TEXT, data_source TEXT, session_id TEXT, provider_id TEXT,
                created_at INTEGER, model TEXT, status_code INTEGER, error_message TEXT,
                input_tokens INTEGER, input_token_semantics INTEGER, cache_read_tokens INTEGER,
                output_tokens INTEGER, total_cost_usd TEXT, latency_ms INTEGER
            );
        """)

        def add(session=ID, p="a", minutes=0, code=200, error="", source="proxy",
                app="codex", semantics=1, cost="0.0020334"):
            conn.execute("INSERT INTO proxy_request_logs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                app, source, session, p, int((now - timedelta(minutes=minutes)).timestamp()),
                "codex-test", code, error, 272000 if minutes == 29 else 1200, semantics,
                1000, 55, cost, 987,
            ))

        for i in range(30, -1, -1):
            if i == 15:
                add(p="b", minutes=i, code=429, error="gateway_queue_full secret-DO-NOT-RETURN", cost="0")
            elif i == 16:
                add(p="b", minutes=i, code=403, error="group_disabled", cost="0")
            else:
                add(minutes=i)
        add(session=SECOND, p="b", minutes=48)
        add(session=SECOND, p="c", minutes=48, code=503,
            error='上游错误 (503): {"error":{"type":"api_error","message":"Service temporarily unavailable"}}')
        add(session="old", p="unnamed", minutes=60 * 24 * 20, semantics=0, cost="bad")
        add(session="removed-only", p="deleted", minutes=60, code=403, cost="7")
        add(p="deleted", minutes=10, code=502, cost="9")
        add(session=SECOND, p="_codex_session", source="codex_session")
        add(app="other")
        conn.commit()

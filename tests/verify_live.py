"""Explicit read-only comparison with independent SQLite aggregates. No identifiers printed."""
from contextlib import closing
import json
import subprocess
import sys

import app

JS = """
const Data = require('./web/data.js');
const {rows, cases} = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const groups = Data.sessions(rows);
const results = cases.map(c => {
  const {totals: s, count} = Data.filter(groups, c);
  return [s.count, count, s.failed, s.input, s.output, s.cache, s.cost, s.hit, s.failure];
});
process.stdout.write(JSON.stringify(results));
"""


def checked_snapshot(db, source):
    # The viewer opens its own connection. Pin the SQL reader to the same database version.
    for _ in range(3):
        version = db.execute("PRAGMA data_version").fetchone()[0]
        snapshot = app.snapshot(app.DEFAULT_DB, source)
        db.execute("BEGIN")
        db.execute("SELECT 1 FROM proxy_request_logs LIMIT 1").fetchone()
        if db.execute("PRAGMA data_version").fetchone()[0] == version:
            return snapshot
        db.rollback()
    sys.exit(f"{source}: database changed during snapshot acquisition")


def verify(source):
    with closing(app.open_readonly(app.DEFAULT_DB)) as db:
        snapshot = checked_snapshot(db, source)
        base = " FROM proxy_request_logs WHERE app_type='codex' AND data_source=?"
        # Determine the first occurrence in exactly the same time order, including ties.
        keys = []
        if source == "proxy":
            base += " AND provider_id IN (SELECT id FROM providers WHERE app_type='codex')"
            keys = list(dict.fromkeys(r[0] for r in db.execute(
                "SELECT provider_id" + base + " ORDER BY created_at,rowid", (source,))))
        if len(keys) != len(snapshot["providers"]):
            sys.exit(f"{source} provider count mismatch")
        cases = []
        expected = []

        def check(start=0, end=2**40, provider=None, query=""):
            where = base + " AND created_at>=? AND created_at<?"
            params = [source, start, end]
            if provider is not None:
                where += " AND provider_id=?"
                params.append(keys[provider])
            if query:
                where += " AND lower(replace(session_id,'codex_',''))=?"
                params.append(query.lower().removeprefix("codex_"))
            values = db.execute("""
              SELECT count(*), count(distinct nullif(lower(replace(session_id,'codex_','')),'')),
              coalesce(sum(status_code NOT BETWEEN 200 AND 299),0),
              coalesce(sum(input_tokens),0), coalesce(sum(output_tokens),0),
              coalesce(sum(cache_read_tokens),0),
              coalesce(sum(cast(round(1e9 * total_cost_usd) as integer)),0),
              1.0*sum(case when input_token_semantics=1 and cache_read_tokens between 0 and input_tokens
                        then cache_read_tokens else 0 end) /
                  sum(case when input_token_semantics=1 and cache_read_tokens between 0 and input_tokens
                        then input_tokens else 0 end),
              1.0*sum(status_code NOT BETWEEN 200 AND 299) / count(*)
            """ + where, params).fetchone()
            cases.append(dict(range=[start, end], provider=provider, query=query))
            expected.append(list(values))

        check()
        if source == "proxy":
            for p, key in enumerate(keys):
                check(provider=p)
                sample = db.execute("SELECT session_id,created_at" + base +
                                    " AND provider_id=? AND session_id IS NOT NULL"
                                    " ORDER BY created_at DESC LIMIT 1", (source, key)).fetchone()
                if sample:
                    check(sample[1] - 3600, sample[1] + 1, p, sample[0].removeprefix("codex_"))
        payload = json.dumps(dict(rows=snapshot["rows"], cases=cases)).encode()
        actual = json.loads(subprocess.check_output(["node", "-e", JS], input=payload, cwd=app.ROOT))
        for i, values in enumerate(expected):
            if actual[i] != values:
                sys.exit(f"{source} case {i} mismatch: {values} vs {actual[i]}")
        total = actual[0]
        print(f"{source}: {len(cases)} checks passed. Rows {total[0]}, sessions {total[1]}, "
              f"failed {total[2]}, cost {total[6] / 1e9:.7f} USD, hit {total[7]}")


def verify_combined():
    """An independent SQL source choice, without matching by time or token size."""
    with closing(app.open_readonly(app.DEFAULT_DB)) as db:
        snapshot = checked_snapshot(db, "all")
        normalized = "lower(trim(coalesce(r.session_id,'')))"
        visible = f"""
          WITH visible AS (
            SELECT r.*, r.rowid AS seq, CASE WHEN substr({normalized},1,6)='codex_'
                       THEN substr({normalized},7) ELSE {normalized} END AS k
              FROM proxy_request_logs r
             WHERE r.app_type='codex' AND (r.data_source='codex_session' OR
                (r.data_source='proxy' AND r.provider_id IN
                 (SELECT id FROM providers WHERE app_type='codex')))
          )
        """
        keys = list(dict.fromkeys(r[0] for r in db.execute(visible +
                    "SELECT provider_id FROM visible WHERE data_source='proxy' ORDER BY created_at,seq")))
        cases, expected = [], []

        def check(start=0, end=2**40, provider=None, query=""):
            if provider is None:
                choice = """SELECT * FROM visible v WHERE v.data_source='codex_session'
                    OR v.k='' OR NOT EXISTS (SELECT 1 FROM visible i
                        WHERE i.k=v.k AND i.data_source='codex_session')"""
                params = []
            else:
                choice = "SELECT * FROM visible WHERE data_source='proxy' AND provider_id=?"
                params = [keys[provider]]
            params += [start, end]
            where = " WHERE created_at>=? AND created_at<?"
            if query:
                where += " AND k=?"
                params.append(query)
            values = db.execute(visible + ", chosen AS (" + choice + ")" + """
              SELECT count(*),count(distinct nullif(k,'')),
                coalesce(sum(status_code NOT BETWEEN 200 AND 299),0),
                coalesce(sum(input_tokens),0),coalesce(sum(output_tokens),0),
                coalesce(sum(cache_read_tokens),0),
                coalesce(sum(cast(round(1e9 * total_cost_usd) as integer)),0),
                1.0*sum(case when input_token_semantics=1 and cache_read_tokens between 0 and input_tokens
                    then cache_read_tokens else 0 end) /
                    sum(case when input_token_semantics=1 and cache_read_tokens between 0 and input_tokens
                    then input_tokens else 0 end),
                1.0*sum(status_code NOT BETWEEN 200 AND 299)/count(*)
              FROM chosen
            """ + where, params).fetchone()
            cases.append(dict(range=[start, end], provider=provider, query=query))
            expected.append(list(values))

        check()
        for provider in range(len(keys)):
            check(provider=provider)
        sample = db.execute(visible + "SELECT k,min(created_at),max(created_at) FROM visible "
                            "WHERE k<>'' GROUP BY k HAVING count(distinct data_source)=2 "
                            "ORDER BY max(created_at) DESC LIMIT 1").fetchone()
        if sample:
            check(query=sample[0])
            check(start=sample[2] - 3600, end=sample[2] + 1, query=sample[0])
        payload = json.dumps(dict(rows=snapshot["rows"], cases=cases)).encode()
        actual = json.loads(subprocess.check_output(
            ["node", "-e", JS.replace("Data.sessions(rows)", "Data.sessions(rows, true)")],
            input=payload, cwd=app.ROOT))
        for i, values in enumerate(expected):
            if actual[i] != values:
                sys.exit(f"all case {i} mismatch: {values} vs {actual[i]}")
        print(f"all: {len(cases)} independent SQL checks passed. "
              f"Log-first entries {actual[0][0]}, sessions {actual[0][1]} (not summed API requests).")


if __name__ == "__main__":
    for src in ("proxy", "codex_session"):
        verify(src)
    verify_combined()

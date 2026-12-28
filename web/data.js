// Pure aggregation functions shared with the Node tests. Dates use browser local time.
"use strict";
const Data = (() => {
  const LIMIT = 272000;
  const normalize = value => value.trim().toLowerCase().replace(/^codex_/, "");
  const rate = (n, d) => d === 0 ? null : n / d;

  function timeRange(period, from, to, now = new Date()) {
    const midnight = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const daysAgo = days => new Date(now.getFullYear(), now.getMonth(), now.getDate() - days) / 1000;
    const end = Math.floor(now / 1000) + 1;
    switch (period) {
      case "day": return [midnight / 1000, end];
      case "yesterday": return [daysAgo(1), midnight / 1000];
      case "24h": return [end - 86400, end];
      case "week": return [daysAgo(6), end];
      case "month": return [daysAgo(29), end];
      case "custom": {
        const start = from ? new Date(from) / 1000 : -Infinity;
        const stop = to ? new Date(to) / 1000 + 60 : Infinity;
        if (!(start < stop)) throw new Error("请选择有效时间，开始时间不能晚于结束时间。");
        return [start, stop];
      }
      default: return [-Infinity, Infinity];
    }
  }

  // The API orders by timestamp and SQLite rowid. Number before filtering so
  // a request keeps its position when drilling into a single provider or day.
  function sessions(rows) {
    const grouped = new Map();
    for (const row of rows) {
      const key = normalize(row.id);
      if (!grouped.has(key)) grouped.set(key, { key, id: row.id, rows: [] });
      const group = grouped.get(key);
      if (row.id.length > group.id.length) group.id = row.id;
      group.rows.push({ ...row, round: row.id ? group.rows.length + 1 : null });
    }
    return Array.from(grouped.values());
  }

  function stats(rows) {
    let input = 0, output = 0, cache = 0, validInput = 0, validCache = 0, cost = 0;
    let failed = 0, switches = 0, peak = 0, unknownCost = 0, unknownUsage = 0;
    let previous = null;
    const reasons = new Map();
    for (const row of rows) {
      input += row.input;
      output += row.output;
      cache += row.cache;
      if (row.valid) {
        validInput += row.input;
        validCache += row.cache;
        peak = Math.max(peak, row.input);
      } else unknownUsage++;
      if (row.cost === null) unknownCost++;
      else cost += row.cost;
      if (previous && row.id && row.p !== null && previous.p !== null &&
          row.p !== previous.p && normalize(row.id) === normalize(previous.id)) switches++;
      previous = row;
      if (row.status < 200 || row.status >= 300) {
        failed++;
        const key = (row.status || "无状态码") + " · " + row.reason;
        reasons.set(key, (reasons.get(key) || 0) + 1);
      }
    }
    return {
      count: rows.length, failed, input, output, cache, validInput, validCache, cost,
      peak, switches, unknownCost, unknownUsage,
      hit: rate(validCache, validInput), failure: rate(failed, rows.length),
      reasons: [...reasons].sort((a, b) => b[1] - a[1]),
    };
  }

  function providers(rows) {
    const groups = new Map();
    for (const row of rows) {
      if (row.p === null) continue;
      if (!groups.has(row.p)) groups.set(row.p, []);
      groups.get(row.p).push(row);
    }
    return [...groups].map(([p, entries]) => ({
      p, ...stats(entries),
      sessions: new Set(entries.filter(r => r.id).map(r => normalize(r.id))).size,
    })).sort((a, b) => b.count - a.count);
  }

  function summarize(group, rows = group.rows) {
    return {
      ...stats(rows), group, rows, providers: providers(rows),
      start: rows[0].time, end: rows[rows.length - 1].time,
    };
  }

  function filter(groups, options) {
    const needle = normalize(options.query || "");
    const list = [];
    const [from, to] = options.range;
    for (const group of groups) {
      if (!group.key.includes(needle)) continue;
      const rows = group.rows.filter(row => row.time >= from && row.time < to
        && (options.provider == null || row.p === options.provider));
      if (!rows.length) continue;
      const item = summarize(group, rows);
      if (options.kind === "switch" && !item.switches) continue;
      if (options.kind === "peak" && !(item.peak >= LIMIT && group.id)) continue;
      if (options.kind === "failed" && !item.failed) continue;
      list.push(item);
    }
    const sort = options.sort || "end";
    list.sort((a, b) => (b[sort] ?? -1) - (a[sort] ?? -1) || b.end - a.end);
    const all = list.flatMap(item => item.rows);
    const identified = list.filter(item => item.group.id);
    return {
      list, count: identified.length, switches: identified.filter(item => item.switches).length,
      high: identified.filter(item => item.peak >= LIMIT).length,
      totals: stats(all), providers: providers(all),
    };
  }

  return { LIMIT, normalize, timeRange, sessions, stats, providers, summarize, filter };
})();
if (typeof window !== "undefined") window.Data = Data;
if (typeof module !== "undefined") module.exports = Data;

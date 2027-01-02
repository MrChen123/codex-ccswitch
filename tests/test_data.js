"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const Data = require("../web/data.js");
const id = "00000000-1111-4222-8333-000000000001";
const row = (fields = {}) => ({
  time: 10, id, p: 0, input: 100, valid: true, cache: 50, cost: 123,
  output: 5, status: 200, reason: "", ...fields,
});
const groups = Data.sessions([
  row({ id: "codex_" + id, time: 8 }),
  row({ p: 1, time: 9, status: 429, reason: "限流", input: 0, cache: 0, cost: 0 }),
  row({ input: 300, cache: 300, status: 204 }),
  row({ id: "other", time: 11, input: 272000 }),
  row({ id: "other", time: 11, input: 2, cache: 0, p: 0, status: 301, reason: "重定向" }),
]);
const query = options => Data.filter(groups, { range: [-Infinity, Infinity], ...options });

test("prefix, complete, partial and case-insensitive ID matching", () => {
  for (const q of [id, "CODEX_" + id, "4222-83", " " + id + " "]) {
    const r = query({ query: q });
    assert.equal(r.count, 1);
    assert.equal(r.list[0].group.id, "codex_" + id);
    assert.equal(r.totals.count, 3);
    assert.equal(r.totals.cost, 246);
    assert.equal(r.totals.hit, 350 / 400);
    assert.equal(r.list[0].switches, 2);
    assert.equal(r.totals.failed, 1);
  }
});

test("combined filters keep original request numbers and use half-open ranges", () => {
  const r = query({ query: id, provider: 0, range: [9, 11] });
  assert.equal(r.count, 1);
  assert.equal(r.totals.count, 1);
  assert.equal(r.list[0].rows[0].round, 3);
  assert.equal(r.list[0].switches, 0);
  assert.equal(r.totals.hit, 1);
  assert.equal(r.totals.failed, 0);
  assert.equal(query({ query: id, provider: 1, range: [10, 11] }).count, 0);
  assert.equal(query({ range: [8, 9] }).totals.count, 1);
});

test("provider failure rate includes retries and all non-2xx statuses", () => {
  const r = query({});
  assert.equal(r.totals.failed, 2);
  assert.equal(r.totals.switches, 2);
  assert.equal(Data.stats([row({ p: 1 }), row({ id: "different", p: 0 })]).switches, 0);
  assert.equal(r.providers[0].failure, 1 / 4);
  assert.equal(r.providers[1].failure, 1);
  assert.deepEqual(r.providers[1].reasons, [["429 · 限流", 1]]);
  assert.equal(query({ kind: "switch" }).count, 1);
  assert.equal(query({ kind: "peak" }).high, 1);
  assert.equal(query({ kind: "failed" }).count, 2);
  assert.equal(query({ sort: "count" }).list[0].group.key, id);
});

test("distinct failure details preserve the reason count and per-round order", () => {
  const failures = ["DNS", "连接关闭", "DNS", undefined].map(errorDetail =>
    row({ status: 502, reason: "网关错误", errorDetail }));
  const result = Data.filter(Data.sessions(failures), { range: [0, 100] });
  const [provider] = result.providers;
  assert.deepEqual(provider.reasons, [["502 · 网关错误", 4]]);
  assert.deepEqual([...provider.details.get("502 · 网关错误")], [["DNS", 2], ["连接关闭", 1]]);
  assert.equal(result.list[0].rows[1].errorDetail, "连接关闭");
});

test("missing IDs, unknown semantics, zero input, unknown price and imported data", () => {
  const r = Data.filter(Data.sessions([
    row({ id: "", valid: false, cost: null, p: null }), row({ input: 0, cache: 0, p: null }),
  ]), { range: [0, 100] });
  assert.equal(r.count, 1);
  assert.equal(r.totals.count, 2);
  assert.equal(r.totals.hit, null);
  assert.equal(r.totals.unknownCost, 1);
  assert.equal(r.totals.unknownUsage, 1);
  assert.deepEqual(r.providers, []);
  assert.equal(Data.stats([]).failure, null);
});

test("last seven calendar days, previous day and inclusive end minute", () => {
  const now = new Date(2026, 11, 28, 12, 4, 25);
  assert.deepEqual(Data.timeRange("day", "", "", now), [new Date(2026,11,28)/1000, Math.floor(now / 1000) + 1]);
  assert.equal(Data.timeRange("week", "", "", now)[0], new Date(2026, 11, 22) / 1000);
  assert.deepEqual(Data.timeRange("yesterday", "", "", now), [new Date(2026,11,27)/1000, new Date(2026,11,28)/1000]);
  const range = Data.timeRange("custom", "2026-12-28T10:03", "2026-12-28T10:03");
  assert.equal(range[1] - range[0], 60);
  assert.throws(() => Data.timeRange("custom", "2026-12-28T10:04", "2026-12-28T10:03"));
});

const mixedGroups = Data.sessions([
  row({ id: "CODEX_" + id, source: "codex_session", p: null, time: 8, input: 1000, cost: 200 }),
  row({ source: "proxy", time: 9, input: 5000, cost: 900 }),
  row({ source: "proxy", time: 10, p: 1, status: 429, reason: "限流", input: 0, cost: 0 }),
  row({ source: "codex_session", p: null, time: 11, input: 2000, cost: 300 }),
  row({ id: "proxy-only", source: "proxy", time: 12, input: 50, cost: 20 }),
  row({ id: "import-only", source: "codex_session", p: null, time: 13, input: 30, cost: 10 }),
], true);
const mixedQuery = options => Data.filter(mixedGroups, { range: [0, 100], ...options });

test("combined sessions use one whole-session basis, never sums, maxima or subtraction", () => {
  const r = mixedQuery({ query: id });
  assert.equal(r.count, 1);
  const s = r.list[0];
  assert.equal(s.group.id, "CODEX_" + id);
  assert.equal(s.basis, "codex_session");
  assert.equal(s.count, 2);
  assert.equal(s.input, 3000); // Neither 8000 (sum) nor 5000 (max).
  assert.equal(s.cost, 500);
  assert.equal(s.proxy.input, 5000);
  assert.equal(s.proxy.count, 2);
  assert.equal(s.proxy.failed, 1);
  assert.equal(s.switches, 1);
  assert.equal(s.direct.count, 2); // Both imports have distinct usage from the proxy.
  assert.equal(s.direct.cost, 500);
  assert.equal(s.direct.input, 3000);
  assert.deepEqual(s.rows.map(r => r.round), [1, 2]);
  assert.deepEqual(s.proxyRows.map(r => r.round), [1, 2]);
  assert.equal(r.providers.length, 2);
  assert.equal(r.proxyTotals.cost, 900);
  const all = mixedQuery({});
  assert.equal(all.count, 3);
  assert.equal(all.totals.count, 4);
  assert.equal(all.totals.input, 3080);
  assert.equal(all.totals.cost, 530);
  assert.equal(all.proxyTotals.count, 3);
  assert.equal(all.list.find(s => s.group.key === "proxy-only").basis, "proxy");
  assert.equal(all.list.find(s => s.group.key === "proxy-only").direct, null);
  assert.equal(all.list.find(s => s.group.key === "import-only").direct.input, 30);
});

test("progress adds unmatched imports to all proxy requests before filtering", () => {
  const entry = (time, fields) => row({ time, model: "m", source: "codex_session", p: null, ...fields });
  const [group] = Data.sessions([
    ...Array.from({ length: 48 }, (_, i) => entry(i, { input: 500 })),
    entry(48), // Matches one proxy. The import must not add a second round.
    ...Array.from({ length: 19 }, (_, i) => entry(49 + i, {
      source: "proxy", id: "codex_" + id, p: i % 2, status: i === 18 ? 429 : 200,
    })),
  ], true);
  const full = Data.summarize(group);
  assert.equal(full.direct.count, 48);
  assert.equal(full.proxy.count, 19);
  assert.equal(full.count, 49); // Usage and detail rows still prefer the import log.
  assert.equal(Data.progressRounds(group), 67);
  for (const options of [{ range: [48, 49] }, { range: [0, 100], provider: 1 }]) {
    const [slice] = Data.filter([group], options).list;
    assert.equal(Data.progressRounds(slice.group), 67);
  }
});

test("progress counts a lone source once and preserves single-source views", () => {
  for (const key of ["proxy-only", "import-only"]) {
    assert.equal(Data.progressRounds(mixedGroups.find(g => g.key === key)), 1);
  }
  assert.equal(Data.progressRounds(query({ query: id, provider: 1 }).list[0].group), 3);
});

test("direct estimates consume one proxy per matching import before filtering", () => {
  const entry = (time, fields) => row({ time, model: "m", p: null, source: "codex_session", ...fields });
  const proxy = (time, fields) => entry(time, { p: 0, source: "proxy", ...fields });
  const group = Data.sessions([
    entry(10), entry(11), proxy(70, { id: "codex_" + id }),
    proxy(100), entry(161), // beyond the tolerance
    entry(300, { model: "other" }), proxy(300),
    entry(400), proxy(400, { cache: 51 }),
    entry(500), proxy(500, { status: 429 }),
    entry(600), proxy(600, { valid: false }),
    entry(700, { input: 0, cache: 0 }), proxy(700, { input: 0, cache: 0 }),
    entry(800), proxy(800, { id: "another" }),
  ], true).find(g => g.key === id);
  const full = Data.summarize(group);
  assert.equal(full.count, 9);
  assert.equal(full.proxy.count, 7);
  assert.equal(full.direct.count, 8);
  assert.equal(Data.progressRounds(group), 15);
  assert.equal(full.direct.cost, 8 * 123);
  assert.equal(full.direct.cache, 350);
  assert.deepEqual(full.directRows.map(r => r.round), [2, 3, 4, 5, 6, 7, 8, 9]);
  const slice = Data.filter([group], { range: [10, 11] }).list[0];
  assert.equal(slice.direct.count, 0);
  assert.equal(slice.imported.count, 1);
  assert.equal(slice.proxy.count, 0);
  assert.equal(Data.filter([group], { range: [11, 12] }).list[0].direct.count, 1);
});

test("combined time filters retain the complete-session basis and source numbering", () => {
  const r = mixedQuery({ query: id, range: [9, 11] });
  const s = r.list[0];
  assert.equal(s.basis, "codex_session");
  assert.equal(s.count, 0);
  assert.equal(s.input, 0);
  assert.equal(s.proxy.count, 2);
  assert.equal(s.start, 9);
  assert.equal(s.end, 10);
  assert.equal(s.group.rows.length, 2);
  assert.equal(mixedQuery({ query: id, range: [11, 12] }).list[0].rows[0].round, 2);
  const full = Data.summarize(s.group);
  assert.equal(full.count, 2);
  assert.equal(full.proxy.count, 2);
  assert.equal(full.imported.count, 2);
});

test("combined provider and failure filters operate on attributable proxy traffic", () => {
  const r = mixedQuery({ query: id, provider: 1 });
  assert.equal(r.totals.count, 1);
  assert.equal(r.totals.failed, 1);
  assert.equal(r.list[0].basis, "proxy_filtered");
  assert.equal(r.list[0].imported.count, 0);
  assert.equal(r.list[0].direct, null);
  assert.deepEqual(r.list[0].directRows, []);
  assert.equal(r.list[0].rows[0].round, 2);
  assert.equal(r.providers[0].p, 1);
  assert.equal(r.providers[0].count, 1);
  assert.equal(mixedQuery({ kind: "failed" }).count, 1);
  assert.equal(mixedQuery({ kind: "switch" }).count, 1);
  assert.equal(mixedQuery({ provider: 8 }).count, 0);
});

test("combined unidentified rows cannot establish overlap or manufacture a session", () => {
  const r = Data.filter(Data.sessions([
    row({ id: "", source: "proxy" }),
    row({ id: "", source: "codex_session", p: null }),
  ], true), { range: [0, 100] });
  assert.equal(r.count, 0);
  assert.equal(r.totals.count, 2);
  assert.equal(r.proxyTotals.count, 1);
  assert.equal(r.list.length, 2);
});

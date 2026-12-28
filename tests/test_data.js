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

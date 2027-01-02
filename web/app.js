import "./data.js";

"use strict";
const Data = globalThis.Data;
const $ = id => document.getElementById(id);
const esc = value => String(value).replace(/[&<>"']/g, c =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const icon = name => '<svg aria-hidden="true"><use href="#i-' + name + '"/></svg>';
const num = n => n.toLocaleString("en-US");
const percent = n => n == null ? "—" : (n * 100).toFixed(1) + "%";
const money = (value, exact = false) => value === null ? "—" :
  "$" + (value / 1e9).toLocaleString("en-US", { minimumFractionDigits: 4, maximumFractionDigits: exact ? 9 : 4 });
const amount = stat => stat.unknownCost && stat.unknownCost === stat.count ? "—" : money(stat.cost);
const peak = n => n ? (n / 1000).toFixed(1) + "K" : "—";
const stamp = seconds => {
  const date = new Date(seconds * 1000);
  const two = n => String(n).padStart(2, "0");
  return date.getFullYear() + "-" + two(date.getMonth() + 1) + "-" + two(date.getDate()) +
    " " + two(date.getHours()) + ":" + two(date.getMinutes()) + ":" + two(date.getSeconds());
};
const providerName = p => esc(snapshot.providers[p] || "未识别");
const isCurrent = p => Number.isInteger(p) && p === snapshot.currentProvider?.p;
const providerLabel = p => isCurrent(p)
  ? `<span class="current-provider">${providerName(p)} <span class="current-badge">当前</span></span>`
  : providerName(p);

function showCurrentProvider(current) {
  const summary = $("currentProvider");
  summary.hidden = !current;
  if (!current) return;
  const source = current.basis === "last_success" ? "最近成功 " + stamp(current.time) : "CC Switch 当前配置";
  summary.innerHTML = `<span>当前供应商 <strong>${esc(current.name)}</strong></span><small>${source}</small>`;
}

const failRate = stat => '<span class="' + (stat.failed ? "red" : "") + '">' + percent(stat.failure) + '</span>';
const PAGE_SIZE = 25;
const ROUND_LIMIT = 100;
let snapshot, groups, report, filters, active, toastTimer, seq = 0;
let providersView = false, byRate = false, showAll = false, onlyErrors = false, newest = true, page = 0;
let statsMode = "today", statsReports = null;
let detailSource = "total";
let restoredScroll = 0;
const combined = () => $("source").value === "all";
const proxy = () => $("source").value !== "codex_session";
const basisLabel = s => s.basis === "codex_session" ? "会话日志" : s.basis === "proxy_filtered" ? "供应商代理范围" : "仅代理记录";
const combinedNote = "总览进度按完整会话的直连估算与代理请求相加。直连只计未匹配到可见代理的日志。总览条目、Token 和费用优先用会话日志，无日志时用代理记录，两来源不相加。";
const directUnavailable = s => s.basis === "proxy_filtered" ? "供应商筛选仅含代理" : "当前范围无会话日志";

function notice(message) {
  $("error").textContent = message;
  $("error").hidden = !message;
}

function toast(message) {
  $("toast").textContent = message;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("toast").hidden = true; }, 2000);
}

function headerCards(items) {
  return items.map(([title, value, tip, symbol]) =>
    `<div class="box stat" title="${esc(tip || title)}"><span>${symbol ? icon(symbol) : ""}${title}</span><b>${value}</b></div>`
  ).join("");
}

function cardItems(view) {
  const s = view.totals;
  return [
    ["会话数", num(view.count), "有会话 ID 的匹配会话", "session"],
    [combined() ? "总览条目" : proxy() ? "代理请求数" : "导入记录数", num(s.count),
      combined() ? combinedNote : "匹配范围内的记录数，含失败和重试", "layers"],
    proxy() ? ["切换供应商的会话", num(view.switches), "至少切换一次供应商", "switch"]
      : ["输出 Token", num(s.output), "导入日志的输出量", "layers"],
    ["达到 272K 的会话", num(view.high), "单次输入达到 272,000 Token", "peak"],
    ["估算总费用", amount(s), money(s.cost, true) + " USD", "wallet"],
    ["缓存命中率", percent(s.hit), num(s.validCache) + " / " + num(s.validInput) + " Token", "cache"],
  ];
}

function setStatsMode(mode = statsMode) {
  if (!["today", "week", "total"].includes(mode)) mode = "today";
  statsMode = mode;
  const labels = {
    today: ["当日统计", "本地自然日"],
    week: ["7日统计", "近 7 天"],
    total: ["累计统计", "全部可见时间"],
  };
  const [title, scope] = labels[mode];
  $("statsHeading").textContent = title;
  $("scopeLabel").textContent = scope;
  $("cards").setAttribute("aria-label", title);
  $("cards").hidden = !statsReports;
  $("statsEmpty").hidden = !!statsReports;
  if (statsReports) $("cards").innerHTML = headerCards(cardItems(statsReports[mode]));
  document.querySelectorAll("[data-stats-mode]").forEach(button => {
    const selected = button.dataset.statsMode === mode;
    button.setAttribute("aria-selected", String(selected));
    button.tabIndex = selected ? 0 : -1;
  });
}

function overview() {
  const s = report.totals;
  const common = { ...filters, query: query.value };
  const today = Data.filter(groups, { ...common, range: Data.timeRange("day") });
  const week = Data.filter(groups, { ...common, range: Data.timeRange("week") });
  const total = Data.filter(groups, { ...common, range: Data.timeRange("all") });
  const missing = report.list.filter(item => !item.group.id).reduce((n, item) => n + item.count, 0);
  const notes = [];
  let guide = "会话导入记录无供应商信息，与代理请求分开统计。";
  if (combined()) {
    guide = combinedNote + (filters.provider == null ? "供应商分析仅计算代理记录。" :
      "已选择供应商，汇总仅计算该供应商的代理记录，进度仍显示完整会话。");
  } else if (proxy()) {
    guide = "仅统计当前仍在 CC Switch 中配置的 Codex 供应商的代理请求，含失败和重试。";
  }
  $("info").textContent = guide;
  $("guide").hidden = false;
  if (missing) notes.push(num(missing) + " 条缺少 ID 的记录计入汇总，未计为独立会话。");
  if (s.unknownUsage) notes.push(num(s.unknownUsage) + " 条输入口径不明，已从命中率和峰值中排除。");
  if (s.unknownCost) notes.push(num(s.unknownCost) + " 条记录缺少有效金额，已从费用中排除。");
  $("warnings").textContent = notes.join(" ");
  $("warnings").hidden = !notes.length;
  statsReports = { today, week, total };
  setStatsMode();
  $("count").textContent = "显示 " + report.count + " / " + groups.filter(g => g.id).length + " 个会话";
  const failures = combined() ? report.proxyTotals.failed : s.failed;
  $("failCount").textContent = failures ? num(failures) + " 次失败" : "";
}

function tabs() {
  $("providersTab").hidden = !proxy();
  $("toggleSources").hidden = !combined() || providersView || !!active || !report.list.length;
  updateFilterButton();
  $("sortLabel").hidden = providersView;
  $("sessionsTab").setAttribute("aria-pressed", String(!providersView));
  $("providersTab").setAttribute("aria-pressed", String(providersView));
  $("hint").textContent = active ? "顶部统计沿用列表筛选" :
    providersView ? "点击图表或供应商筛选会话" : "点击会话查看详情";
}

function idLabel(id) {
  if (!id) return '<span class="muted">缺少会话 ID</span>';
  return `<span class="id"><code>${esc(id)}</code><button class="copy" data-copy="${esc(id)}" aria-label="复制会话 ID" title="复制会话 ID">${icon("copy")}</button></span>`;
}

function table(headers, body, name = "") {
  const heads = headers.map(h => `<th scope="col" class="${h.startsWith("#") ? "num" : ""}">${h.replace(/^#/, "")}</th>`).join("");
  return `<div class="scroll ${name}" tabindex="0"><table><thead><tr>${heads}</tr></thead><tbody>${body}</tbody></table></div>`;
}

function roundBar(group, detail = false) {
  if (!group.id) return detail ? "" : '<span class="muted">—</span>';
  const current = Data.progressRounds(group);
  const remaining = ROUND_LIMIT - current;
  const state = remaining <= 0 ? "full" : current >= ROUND_LIMIT * 0.8 ? "near" : "normal";
  const status = remaining === 0 ? "已达上限" : remaining < 0
    ? "超出 " + num(-remaining) + " 轮" : "剩余 " + num(remaining) + " 轮";
  const breakdown = group.combined && group.importedRows.length
    ? `直连估算 ${num(group.directCount)} 轮 + 代理 ${num(group.proxyRows.length)} 轮` : "";
  const title = (proxy() ? "完整会话" : "按完整会话的导入条目计") +
    (breakdown ? "（" + breakdown + "）" : "") +
    " " + num(current) + " 轮，上限 " + ROUND_LIMIT + " 轮，" + status;
  return `<div class="round-bar ${state}" title="${title}">
    <div class="round-label">
      <span>${detail ? combined() ? "总览进度（估算）　" : "会话轮次　" : ""}<b>${num(current)}</b> / ${ROUND_LIMIT}</span>
      ${detail || remaining <= 0 ? "<strong>" + status + "</strong>" : ""}
    </div>
    <progress max="${ROUND_LIMIT}" value="${Math.min(current, ROUND_LIMIT)}"
      aria-label="会话轮次" aria-valuetext="${title}"></progress>
    ${detail && breakdown ? "完整会话 · " + breakdown : ""}
  </div>`;
}

function sessionTable() {
  const heads = ["会话 ID", combined() ? "总览进度（估算）" : "会话轮次", "活动时段", combined() ? "#总览条目" : proxy() ? "#请求数" : "#记录数",
    combined() ? "来源 / 供应商" : proxy() ? "供应商轮次分布" : "模型", "#峰值上下文", "#缓存命中率", "#费用", "标记"];
  const body = report.list.map((s, i) => {
    const badges = [];
    if (s.peak >= Data.LIMIT) badges.push('<span class="tag danger" title="峰值上下文达到 272,000 Token">≥272K</span>');
    if (s.switches) badges.push(`<span class="tag warn">切换 ${num(s.switches)}</span>`);
    const separate = combined() && s.basis === "codex_session";
    if (s.failed) badges.push(`<span class="tag danger">${separate ? "总览" : ""}失败 ${num(s.failed)}</span>`);
    if (separate && s.proxy.failed) badges.push(`<span class="tag danger">代理失败 ${num(s.proxy.failed)}</span>`);
    const providers = !proxy() ? "" : s.providers.map(p =>
      `<span class="tag">${providerLabel(p.p)} <b>×${num(p.count)}</b></span>`).join("");
    const dist = combined() ? esc(basisLabel(s)) : proxy() ? providers :
      [...new Set(s.rows.map(r => esc(r.model)))].join(" / ");
    const start = stamp(s.start), end = stamp(s.end);
    return `<tr class="session" data-open="${i}">
      <td><div class="row-id"><button class="open" aria-label="查看会话详情" title="查看会话详情">${icon("chevron")}</button>${idLabel(s.group.id)}</div>
        <div class="row-summary" aria-hidden="true">${s.group.id ? num(Data.progressRounds(s.group)) + " / " + ROUND_LIMIT + " 轮 · " : ""}${amount(s)} · ${end.slice(5, 16)}</div></td>
      <td>${roundBar(s.group)}</td>
      <td class="time" title="${start} 至 ${end}">${start.slice(0,16)}<br><span>至 ${end.slice(0,10) === start.slice(0,10) ? end.slice(11,16) : end.slice(0,16)}</span></td>
      <td class="num"><b>${num(s.count)}</b></td><td class="dist"><div class="tags">${dist}</div></td>
      <td class="num" title="${num(s.peak)} Token">${peak(s.peak)}</td>
      <td class="num" title="${num(s.validCache)} / ${num(s.validInput)}">${percent(s.hit)}</td>
      <td class="num" title="${money(s.cost,true)}">${amount(s)}</td>
      <td class="flags"><div class="tags">${badges.join("") || '<span class="muted">—</span>'}</div></td>
    </tr>` + (combined() ? `<tr class="source-row" data-open="${i}" data-route="direct">
      <td colspan="3"><button class="route">直连（估算）</button></td><td class="num">${s.direct ? num(s.direct.count) : "—"}</td>
      <td>${s.direct ? "未匹配代理的日志" : directUnavailable(s)}</td>
      <td class="num">${peak(s.direct?.peak)}</td><td class="num">${percent(s.direct?.hit)}</td>
      <td class="num">${s.direct ? amount(s.direct) : "—"}</td><td></td>
    </tr><tr class="source-row" data-open="${i}" data-route="proxy">
      <td colspan="3"><div class="tags"><button class="route">代理</button>${providers}</div></td>
      <td class="num">${num(s.proxy.count)}</td>
      <td>${s.providers.length ? num(s.providers.length) + " 家供应商" : "无可见代理记录"}</td>
      <td class="num">${peak(s.proxy.peak)}</td><td class="num">${percent(s.proxy.hit)}</td><td class="num">${amount(s.proxy)}</td><td></td>
    </tr>` : "");
  }).join("");
  return table(heads, body, "session-list");
}

function providerTable(data, detail = false) {
  const collapsed = new Set(Array.from(document.querySelectorAll(".causes details:not([open])"), el => el.dataset.cause));
  const heads = ["供应商", ...(detail ? [] : ["#会话数"]), "#请求数", "#成功", "#失败",
    "#失败率", "#缓存命中率", "#费用", "失败原因、次数与详情"];
  const list = [...data];
  if (!detail && byRate) list.sort((a, b) => b.failure - a.failure || b.count - a.count);
  const body = list.map(p => {
    const name = detail ? providerLabel(p.p) :
      `<button class="link" data-provider="${p.p}">${providerLabel(p.p)}</button>`;
    const causes = p.reasons.map(([label, n]) => {
      const heading = `${esc(label)} <b>×${num(n)}</b>`;
      const entries = p.details.get(label);
      if (!entries) return `<div>${heading}</div>`;
      const key = JSON.stringify([snapshot.providers[p.p], label]);
      const counts = [...entries];
      const missing = n - counts.reduce((sum, [, count]) => sum + count, 0);
      if (missing) counts.push(["无可用详情", missing]);
      const lines = counts.map(([text, count]) =>
        `<div class="error-detail">${esc(text)} <b>×${num(count)}</b></div>`).join("");
      return `<details data-cause="${esc(key)}"${collapsed.has(key) ? "" : " open"}><summary>${heading}</summary>${lines}</details>`;
    }).join("");
    return `<tr><td>${name}</td>${detail ? "" : '<td class="num">' + num(p.sessions) + '</td>'}
      <td class="num">${num(p.count)}</td><td class="num">${num(p.count - p.failed)}</td>
      <td class="num">${num(p.failed)}</td><td class="num">${failRate(p)}</td>
      <td class="num">${percent(p.hit)}</td><td class="num" title="${money(p.cost, true)}">${amount(p)}</td>
      <td class="causes">${causes || '<span class="muted">无失败</span>'}</td>
    </tr>`;
  }).join("");
  return table(heads, body, "provider-list");
}

const pieMetrics = { count: "请求数", failed: "失败次数", cost: "估算费用" };
const pieColors = ["#4761db", "#128d87", "#eea336", "#785ac5", "#d95674", "#258bb9", "#789631", "#ad638c"];
let pieMetric = "count";

function providerPie() {
  const totals = combined() ? report.proxyTotals : report.totals;
  const total = totals[pieMetric];
  const entries = [...report.providers].sort((a, b) => b[pieMetric] - a[pieMetric]);
  const metric = pieMetrics[pieMetric];
  const format = stat => pieMetric === "cost" ? amount(stat) : num(stat[pieMetric]) + " 次";
  const negative = entries.some(p => p[pieMetric] < 0);
  const drawable = !negative && total > 0;
  const point = fraction => {
    const angle = fraction * 2 * Math.PI;
    return [100 + 98 * Math.sin(angle), 100 - 98 * Math.cos(angle)].join(" ");
  };
  let offset = 0;
  const sectors = [];
  const legend = entries.map(p => {
    const value = p[pieMetric];
    const ratio = drawable ? value / total : 0;
    const share = !drawable ? "—" : ratio > 0 && ratio < 0.0005 ? "&lt;0.1%" : percent(ratio);
    const color = pieColors[p.p % pieColors.length];
    const label = providerName(p.p) + (isCurrent(p.p) ? "（当前）" : "") + " · " + format(p) + " · " + share;
    if (ratio > 0) {
      const shape = value === total ? '<circle cx="100" cy="100" r="98"/>' :
        `<path d="M100 100 L${point(offset / total)} A98 98 0 ${ratio > 0.5 ? 1 : 0} 1 ${point((offset + value) / total)} Z"/>`;
      sectors.push(`<g data-provider="${p.p}" fill="${color}"><title>${label}</title>${shape}</g>`);
      offset += value;
    }
    return `<button class="pie-key" data-provider="${p.p}" title="${label}">
      <svg aria-hidden="true" viewBox="0 0 12 12"><circle cx="6" cy="6" r="5" fill="${color}"/></svg>
      <span>${providerLabel(p.p)}</span><span>${format(p)}</span><b>${share}</b></button>`;
  }).join("");
  const switches = Object.entries(pieMetrics).map(([key, name]) =>
    `<button data-metric="${key}" aria-pressed="${key === pieMetric}">${name}</button>`
  ).join("");
  const empty = negative ? "含负费用，无法计算占比" : pieMetric === "failed" ? "当前范围没有失败请求" : "当前范围没有可分摊的费用";
  return `<section class="provider-pie" aria-label="供应商占比">
    <div class="between"><h3>供应商${metric}占比 <small>${combined() ? "代理" : ""}合计 ${format(totals)}</small></h3>
      <div class="pie-metrics" role="group" aria-label="环形图指标">${switches}</div></div>
    <div class="pie-content">
      ${drawable ? `<div class="donut">
        <svg class="pie-plot" viewBox="0 0 200 200" role="img" aria-label="各供应商${metric}占比">${sectors.join("")}</svg>
        <div class="donut-total"><span>${metric}</span><strong>${format(totals)}</strong></div>
      </div>` :
        `<div class="pie-empty muted">${empty}</div>`}
      <div class="pie-legend">${legend}</div>
    </div>
  </section>`;
}

function providerView() {
  const s = combined() ? report.proxyTotals : report.totals;
  return providerPie() + `<div class="between bar"><div>共 <b>${report.providers.length}</b> 家供应商　失败 ${num(s.failed)} / ${num(s.count)} 次　失败率 ${failRate(s)}</div>
    <button data-action="rate">${byRate ? "按请求数排序" : "按失败率排序"}</button></div>` + providerTable(report.providers);
}

function requests(s, isProxy = proxy()) {
  const rows = onlyErrors ? s.rows.filter(row => row.reason) : [...s.rows];
  if (newest) rows.reverse();
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  page = Math.min(page, pages - 1);
  const hasAliases = s.group.id && s.rows.some(r => r.id !== s.group.id);
  const heads = ["#轮次", "状态", "失败原因与错误详情", "时间", ...(isProxy ? ["供应商"] : []), "模型",
    "#输入", "#缓存读取", "#命中率", "#输出", "#费用", "#耗时", ...(hasAliases ? ["原始会话 ID"] : [])];
  const body = rows.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE).map(r =>
    `<tr><td class="num">${r.round ?? "—"}</td>
      <td class="${r.reason ? "red" : "green"}">${r.status || "无状态码"}</td>
      <td>${esc(r.reason || "—")}${r.errorDetail ? `<div class="error-detail">${esc(r.errorDetail)}</div>` : ""}</td>
      <td>${stamp(r.time)}</td>
      ${isProxy ? "<td>" + providerLabel(r.p) + "</td>" : ""}<td>${esc(r.model)}</td>
      <td class="num">${num(r.input)}</td><td class="num">${num(r.cache)}</td>
      <td class="num">${percent(r.valid && r.input ? r.cache / r.input : null)}</td>
      <td class="num">${num(r.output)}</td><td class="num">${money(r.cost, true)}</td>
      <td class="num">${r.latency == null ? "—" : num(r.latency) + " ms"}</td>
      ${hasAliases ? "<td>" + idLabel(r.id) + "</td>" : ""}</tr>`
  ).join("");
  return `<div class="between bar"><h3>${isProxy ? "逐轮请求" : "逐条记录"} <small>共 ${num(rows.length)} 条</small></h3>
    <div class="actions"><label><input type="checkbox" id="errorsOnly" ${onlyErrors ? "checked" : ""}>只看失败</label>
      <button data-action="order">${newest ? "最新在前" : "最早在前"}</button>
      <button data-action="prev" ${!page ? "disabled" : ""}>上一页</button>
      <span>${page + 1} / ${pages}</span>
      <button data-action="next" ${page + 1 >= pages ? "disabled" : ""}>下一页</button>
    </div></div>` + (rows.length ? table(heads, body, "round-list") : '<div class="empty">当前范围没有匹配记录。</div>');
}

function sourceSummary(s) {
  const cells = stat => [num(stat.count), num(stat.input), num(stat.cache), num(stat.output), num(stat.failed), amount(stat)]
    .map(value => `<td class="num">${value}</td>`).join("");
  const body = `<tr><td>总数据 · ${esc(basisLabel(s))}</td>${cells(s)}</tr>
    <tr><td>↳ 直连（估算）</td>${s.direct ? cells(s.direct) : '<td class="num">—</td>'.repeat(6)}</tr>
    <tr><td>↳ 代理</td>${cells(s.proxy)}</tr>`;
  return `<section class="source-summary" aria-label="直连与代理子数据">
    <div class="bar"><h3>同会话总数据与子数据</h3><p>${combinedNote}</p>
    ${s.basis === "proxy_filtered" ? "<p>已筛选供应商，总数据仅使用匹配的代理记录。</p>" : ""}
    <p>${s.direct ? `会话日志 ${num(s.imported.count)} 条，其中 ${num(s.imported.count - s.direct.count)} 条疑似代理重复，直连估算 ${num(s.direct.count)} 条。` : directUnavailable(s) + "，直连显示为“—”。"} 代理记录 ${num(s.proxy.count)} 条。</p></div>
    ${table(["来源 / 口径", "#条目数", "#输入 Token", "#缓存读取", "#输出 Token", "#失败", "#费用"], body)}</section>`;
}

function requestView(s) {
  if (!combined()) return requests(s);
  const proxyLabel = s.proxy.failed ? "代理 · 失败 " + num(s.proxy.failed) : "代理";
  const tabs = `<div class="actions bar" role="group" aria-label="明细来源">${[["total", "总数据"], ["direct", "直连"], ["proxy", proxyLabel]]
    .map(([key, label]) => `<button data-detail-source="${key}" aria-pressed="${detailSource === key}">${label}</button>`).join("")}</div>`;
  if (detailSource === "direct") {
    if (!s.direct) return tabs + `<div class="empty">${directUnavailable(s)}，无法估算直连。</div>`;
    if (!s.direct.count) return tabs + '<div class="empty">会话日志均已匹配到代理记录，直连估算为 0 条。</div>';
    return tabs + requests({ ...s, rows: s.directRows }, false);
  }
  const selected = detailSource === "proxy" ? { ...s, ...s.proxy, rows: s.proxyRows } : s;
  return tabs + requests(selected, detailSource === "proxy" || s.basis !== "codex_session");
}

function detail() {
  const s = showAll ? Data.summarize(active.group) : active;
  const subset = active.count !== active.group.rows.length || (combined() &&
    (active.proxy.count !== active.group.proxyRows.length || active.imported.count !== active.group.importedRows.length));
  const summary = [
    [combined() ? "总览条目" : proxy() ? "请求轮次" : "记录数", num(s.count)],
    ["缓存命中率", percent(s.hit)], ["输入 Token", num(s.input)],
    ["缓存读取", num(s.cache)], ["输出 Token", num(s.output)],
    ["估算费用", amount(s), money(s.cost, true) + " USD"],
  ];
  return `<div class="between bar detail-heading">
    <button data-action="back">‹ 返回列表</button>
    <div class="scroll identity">${idLabel(s.group.id)}</div>
    ${subset ? '<button data-action="scope">' + (showAll ? "仅看筛选结果" : "查看完整会话") + '</button>' : ""}
  </div>
  <div class="detail-meta">${subset && !showAll ? "筛选内 " + num(s.count) + " / " + num(s.group.rows.length) + " 条" : "全部记录"} ·
    ${stamp(s.start)} 至 ${stamp(s.end)} · 峰值上下文 ${peak(s.peak)}
    ${proxy() ? " · " + (combined() ? "代理" : "") + "切换 " + s.switches + " 次" : ""} · ${combined() ? "总览" : ""}失败 ${s.failed} 次（${failRate(s)}）
    ${combined() ? " · 代理失败 " + s.proxy.failed + " 次（" + failRate(s.proxy) + "）" : ""}</div>
  ${roundBar(s.group, true)}
  <div class="detail-stats">${headerCards(summary)}</div>
  ${combined() ? sourceSummary(s) : ""}
  ${proxy() ? '<div class="bar"><h3>供应商拆分</h3></div>' + providerTable(s.providers, true) : ""}
  <section id="requests">${requestView(s)}</section>`;
}

function draw() {
  tabs();
  if (active) {
    $("results").innerHTML = detail();
  } else if (!report.list.length) {
    const limited = $("period").value !== "all";
    const all = groups.length && (limited || $("query").value || $("provider").value || $("kind").value);
    $("results").innerHTML = `<div class="empty">${groups.length ? "当前条件下没有匹配的会话。" : "此来源尚无 Codex 记录。"}
      ${groups.length && limited ? '<button data-action="widen">扩大到全部时间</button>' : ""}
      ${all ? '<button data-action="all">查看全部记录</button>' : ""}</div>`;
  } else {
    $("results").innerHTML = providersView ? providerView() : sessionTable();
  }
}

function clearDetail() {
  active = null;
  onlyErrors = false;
  showAll = false;
  newest = true;
  page = 0;
  detailSource = "total";
}

const query = $("query");
const idList = $("sessionIds");
let browseIds = false;

function highlightId(option) {
  idList.querySelector('[aria-selected="true"]')?.setAttribute("aria-selected", "false");
  if (!option) return query.removeAttribute("aria-activedescendant");
  option.setAttribute("aria-selected", "true");
  query.setAttribute("aria-activedescendant", option.id);
  option.scrollIntoView({ block: "nearest", inline: "nearest" });
}

function closeIds() {
  highlightId(null);
  idList.hidden = true;
  query.setAttribute("aria-expanded", "false");
}

function showIds(browse = false) {
  if (!snapshot || $("panel").hidden) return;
  // Reopening the picker lets the user switch IDs without clearing the current one.
  browseIds = browse;
  const matches = browse && query.value ? Data.filter(groups, filters) : report;
  const ids = matches.list.map(item => item.group.id).filter(Boolean);
  if (!ids.length) return closeIds();
  const previous = idList.querySelector('[aria-selected="true"]')?.textContent;
  if (idList.children.length !== ids.length || ids.some((id, i) => idList.children[i].textContent !== id)) {
    idList.innerHTML = ids.map((id, i) =>
      `<div role="option" id="sessionId-${i}" aria-selected="false">${esc(id)}</div>`
    ).join("");
    highlightId(idList.children[ids.indexOf(previous)]);
    if (!previous) idList.scrollTop = 0;
  }
  const opening = idList.hidden;
  idList.hidden = false;
  query.setAttribute("aria-expanded", "true");
  if (opening) idList.scrollTo(0, 0);
}

function chooseId(option) {
  query.value = option.textContent;
  closeIds();
  apply();
}

query.addEventListener("focus", () => showIds(true));
query.addEventListener("click", () => { if (idList.hidden) showIds(true); });
query.addEventListener("blur", closeIds);
query.addEventListener("input", () => {
  highlightId(null);
  browseIds = false;
  apply();
  if (document.activeElement === query && idList.hidden) showIds();
});
query.addEventListener("keydown", event => {
  if (event.isComposing) return;
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    if (idList.hidden) showIds(true);
    if (idList.hidden) return;
    event.preventDefault();
    const current = idList.querySelector('[aria-selected="true"]');
    highlightId(event.key === "ArrowDown"
      ? current?.nextElementSibling || idList.firstElementChild
      : current?.previousElementSibling || idList.lastElementChild);
  } else if (!idList.hidden && (event.key === "Escape" || event.key === "Enter")) {
    event.preventDefault();
    const selected = idList.querySelector('[aria-selected="true"]');
    if (event.key === "Enter" && selected) chooseId(selected);
    else closeIds();
  }
});
// Keep focus on the editable field when clicking the arrow or an option.
for (const el of [$("toggleIds"), idList]) el.onmousedown = event => event.preventDefault();
$("toggleIds").onclick = () => {
  if (!idList.hidden) return closeIds();
  if (document.activeElement !== query) query.focus();
  else showIds(true);
};
idList.onclick = event => {
  const option = event.target.closest('[role="option"]');
  if (option) chooseId(option);
};

function updateFilterButton() {
  const button = $("toggleFilters");
  const count = [$("provider").value, $("kind").value, !providersView && $("sort").value !== "end"]
    .filter(Boolean).length;
  const expanded = button.getAttribute("aria-expanded") === "true";
  button.querySelector("span").textContent = (expanded ? "收起筛选" : "更多筛选") + (count ? " · " + count : "");
  button.classList.toggle("filtered", count > 0);
}

function apply(keep = false) {
  $("custom").hidden = $("period").value !== "custom";
  if (!snapshot) return;
  let range;
  try {
    range = Data.timeRange($("period").value, $("from").value, $("to").value);
  } catch (error) {
    closeIds();
    notice(error.message);
    $("cards").innerHTML = $("results").innerHTML = $("count").textContent = $("failCount").textContent = "";
    statsReports = null;
    $("guide").hidden = $("warnings").hidden = true;
    $("statsEmpty").textContent = "统计暂不可用";
    setStatsMode();
    $("panel").hidden = true;
    return;
  }
  notice("");
  $("panel").hidden = false;
  const value = $("provider").value;
  filters = {
    provider: value === "" ? null : Number(value),
    kind: $("kind").value, sort: $("sort").value, range,
  };
  report = Data.filter(groups, { ...filters, query: query.value });
  if (!idList.hidden) showIds(browseIds);
  if (keep && active) active = report.list.find(s => s.group.key === active.group.key);
  if (!keep || !active) clearDetail();
  overview();
  draw();
}

function reset(all = false) {
  closeIds();
  $("period").value = all ? "all" : "week";
  for (const id of ["provider", "kind", "from", "to", "query"]) $(id).value = "";
  $("sort").value = "end";
  byRate = false;
  pieMetric = "count";
  apply();
}

function setView(provider) {
  providersView = provider;
  clearDetail();
  draw();
}

function back() {
  setView(false);
  const container = document.querySelector(".session-list");
  if (container) container.scrollTop = restoredScroll;
}

async function copyId(button) {
  try {
    await navigator.clipboard.writeText(button.dataset.copy);
    toast("已复制会话 ID");
  } catch {
    const range = document.createRange();
    range.selectNodeContents(button.previousElementSibling);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    toast("已选中完整 ID，请按 Ctrl+C 复制");
  }
}

async function restartCodex() {
  if (!window.confirm("确定启动或重启 Codex 桌面端吗？如果当前已打开，会先结束当前会话，请先保存工作。")) return;
  const button = $("restartCodex");
  const errorBox = $("restartError");
  errorBox.hidden = true;
  button.disabled = true;
  button.textContent = "正在重启…";
  try {
    const response = await fetch("/api/restart-codex", {
      method: "POST", headers: { "X-Viewer": "local" },
    });
    if (!response.ok) throw new Error(await response.text() || "未能重启 Codex。");
    toast("Codex 桌面端已重新启动");
  } catch (error) {
    errorBox.textContent = error instanceof TypeError ? "无法连接本地服务，请检查 Codex 桌面端状态。" : error.message;
    errorBox.hidden = false;
  } finally {
    button.disabled = false;
    button.textContent = "重启 Codex";
  }
}

function updateRequests() {
  const s = showAll ? Data.summarize(active.group) : active;
  $("requests").innerHTML = requestView(s);
}

$("results").addEventListener("click", event => {
  const button = event.target.closest("button");
  if (button?.dataset.copy) return copyId(button);
  if (button?.dataset.detailSource) {
    detailSource = button.dataset.detailSource;
    page = 0;
    onlyErrors = false;
    return updateRequests();
  }
  if (button?.dataset.metric) {
    pieMetric = button.dataset.metric;
    draw();
    $("results").querySelector('[data-metric][aria-pressed="true"]').focus({ preventScroll: true });
    return;
  }
  const provider = event.target.closest("[data-provider]");
  if (provider) {
    $("provider").value = provider.dataset.provider;
    if ($("kind").value === "switch") $("kind").value = "";
    providersView = false;
    return apply();
  }
  switch (button?.dataset.action) {
    case "back": return back();
    case "all": return reset(true);
    case "widen": $("period").value = "all"; return apply();
    case "rate": byRate = !byRate; return draw();
    case "scope": showAll = !showAll; page = 0; onlyErrors = false; return draw();
    case "order": newest = !newest; page = 0; return updateRequests();
    case "prev": page--; return updateRequests();
    case "next": page++; return updateRequests();
  }
  const row = event.target.closest("[data-open]");
  if (row && window.getSelection().isCollapsed) {
    restoredScroll = row.closest(".scroll").scrollTop;
    active = report.list[Number(row.dataset.open)];
    detailSource = row.dataset.route || "total";
    draw();
    $("panel").scrollIntoView({ block: "nearest" });
  }
});
$("results").addEventListener("change", event => {
  if (event.target.id === "errorsOnly") {
    onlyErrors = event.target.checked;
    page = 0;
    updateRequests();
  }
});

async function readSnapshot(source) {
  const response = await fetch("/api/" + source, { headers: { "X-Viewer": "local" } });
  // A still-running older Python service serves the new JS but lacks /api/all.
  if (source === "all" && response.status === 404) {
    const [proxyData, imports] = await Promise.all([readSnapshot("proxy"), readSnapshot("codex_session")]);
    const rows = [
      ...proxyData.rows.map(row => ({ ...row, source: "proxy" })),
      ...imports.rows.map(row => ({ ...row, source: "codex_session", p: null })),
    ].sort((a, b) => a.time - b.time);
    return { source, rows, providers: proxyData.providers, currentProvider: proxyData.currentProvider,
      updated: Math.min(proxyData.updated, imports.updated) };
  }
  if (!response.ok) throw new Error(response.status === 503 ? await response.text() : "本地查询服务不可用。");
  return response.json();
}

async function load(automatic = false) {
  if (automatic && (!$("autoRefresh").checked || $("results").getAttribute("aria-busy") === "true")) return;
  const current = ++seq;
  const source = $("source").value;
  if (!automatic) {
    $("refresh").disabled = true;
    $("updated").textContent = "正在读取…";
  }
  $("results").setAttribute("aria-busy", "true");
  $("sourceInfo").textContent = combined() ? "会话总览 · 用量日志优先" : proxy() ? "本地代理请求" : "会话导入记录";
  $("providerLabel").hidden = !proxy();
  $("kind").querySelector('[value="switch"]').disabled = !proxy();
  if (!proxy()) {
    providersView = false;
    if ($("kind").value === "switch") $("kind").value = "";
  }
  if (snapshot?.source !== source) {
    closeIds();
    clearDetail();
    snapshot = null;
    showCurrentProvider(null);
    $("provider").value = "";
    $("cards").innerHTML = $("results").innerHTML = $("count").textContent = "";
    statsMode = "today";
    statsReports = null;
    $("guide").hidden = $("warnings").hidden = true;
    $("statsEmpty").textContent = "正在读取统计…";
    setStatsMode();
    $("panel").hidden = true;
  }
  try {
    const data = await readSnapshot(source);
    if (current !== seq || (automatic && !$("autoRefresh").checked)) return;
    const previous = snapshot;
    const namesChanged = !previous || JSON.stringify(data.providers) !== JSON.stringify(previous.providers);
    const currentChanged = data.currentProvider?.p !== previous?.currentProvider?.p;
    const period = $("period").value;
    const sameDay = previous && stamp(previous.updated).slice(0, 10) === stamp(data.updated).slice(0, 10);
    const unchanged = automatic && sameDay && period !== "24h" && !namesChanged && !currentChanged &&
      $("error").hidden && JSON.stringify(data.rows) === JSON.stringify(previous.rows);
    snapshot = data;
    if (JSON.stringify(data.currentProvider) !== JSON.stringify(previous?.currentProvider)) {
      showCurrentProvider(data.currentProvider);
    }
    $("updated").textContent = "更新于 " + stamp(data.updated);
    // Keep the existing DOM (including selections and focus) on idle ticks.
    if (unchanged) return;
    groups = Data.sessions(data.rows, source === "all");
    if (namesChanged || currentChanged) {
      const previousName = previous?.providers[$("provider").value];
      const selected = data.providers.indexOf(previousName);
      $("provider").replaceChildren(new Option("全部供应商", ""));
      data.providers.forEach((name, i) => $("provider").add(new Option(name + (isCurrent(i) ? "（当前）" : ""), String(i))));
      $("provider").value = selected === -1 ? "" : String(selected);
    }
    const offsets = [...$("results").querySelectorAll(".scroll")].map(el => [el.scrollLeft, el.scrollTop]);
    apply(true);
    $("results").querySelectorAll(".scroll").forEach((el, i) => {
      if (offsets[i]) el.scrollTo(...offsets[i]);
    });
  } catch (error) {
    if (current !== seq) return;
    $("updated").textContent = snapshot ? "刷新失败，上次更新于 " + stamp(snapshot.updated) : "读取失败";
    notice(error instanceof TypeError ? "无法连接本地服务，请重新运行启动脚本并刷新。" : error.message);
  } finally {
    if (current === seq) {
      $("refresh").disabled = false;
      $("results").setAttribute("aria-busy", "false");
    }
  }
}

for (const id of ["period", "provider", "kind", "sort", "from", "to"]) {
  $(id).addEventListener("input", () => apply());
}
$("toggleFilters").onclick = event => {
  const button = event.currentTarget;
  button.setAttribute("aria-expanded", String(button.getAttribute("aria-expanded") !== "true"));
  updateFilterButton();
};
$("toggleSources").onclick = event => {
  const collapsed = $("results").classList.toggle("collapsed");
  event.currentTarget.setAttribute("aria-expanded", String(!collapsed));
  event.currentTarget.querySelector("span").textContent = collapsed ? "展开子行" : "收起子行";
};
$("statsTabs").onkeydown = event => {
  const buttons = [...event.currentTarget.querySelectorAll("button")];
  const i = buttons.indexOf(event.target);
  const next = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: buttons.length - 1 }[event.key];
  if (!Number.isInteger(next)) return;
  event.preventDefault();
  const button = buttons[(next + buttons.length) % buttons.length];
  button.focus();
  button.click();
};
document.addEventListener("click", event => {
  if (!$("guide").contains(event.target)) $("guide").open = false;
});
$("reset").onclick = () => reset();
$("source").onchange = () => load();
$("refresh").onclick = () => load();
$("restartCodex").onclick = restartCodex;
let refreshTimer;
function setAutoRefresh() {
  clearInterval(refreshTimer);
  if ($("autoRefresh").checked) refreshTimer = setInterval(() => load(true), 1000);
}
$("autoRefresh").onchange = setAutoRefresh;
setAutoRefresh();
document.querySelectorAll("[data-stats-mode]").forEach(button => {
  button.onclick = () => setStatsMode(button.dataset.statsMode);
});
$("sessionsTab").onclick = () => setView(false);
$("providersTab").onclick = () => setView(true);
$("explain").onclick = () => $("help").showModal();
$("close").onclick = () => $("help").close();
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && $("guide").open) {
    $("guide").open = false;
    $("guide").querySelector("summary").focus();
    return;
  }
  if (event.key === "Escape" && !$("help").open && active && event.target.tagName !== "INPUT") back();
});
setInterval(() => fetch("/api/ping", { headers: { "X-Viewer": "local" } }).catch(() => {}), 60000);
load();

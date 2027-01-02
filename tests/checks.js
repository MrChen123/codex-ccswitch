"use strict";

const frame = document.querySelector("iframe");
const log = text => { document.getElementById("output").textContent += text + "\n"; };
const id = "codex_00000000-1111-4222-8333-000000000001";
let passed = 0;
function check(condition, message) {
  if (!condition) throw new Error(message);
  passed++;
}

async function settle(condition) {
  for (let i = 0; i < 200; ++i) {
    if (condition()) return;
    await new Promise(resolve => setTimeout(resolve, 25));
  }
  throw new Error("等待页面加载超时");
}

async function run() {
  frame.src = "/";
  await settle(() => frame.contentDocument?.querySelector(".session"));
  const doc = frame.contentDocument;
  const $ = selector => doc.querySelector(selector);
  const text = selector => $(selector).textContent;
  const click = selector => $(selector).click();
  check($("#source").value === "all" && !!$(".source-row"), "默认未显示同会话总览和子数据");
  check(text("#currentProvider strong") === "测试甲" && !!$('.source-row .current-provider'), "总览未标记当前供应商");
  check(!!$('[data-route="proxy"] td:first-child .current-provider'), "代理子行首列未显示当前供应商");
  click("#guide summary");
  check($("#guide").open && text("#info").includes("两来源不相加"), "未显示当前数据来源说明");
  doc.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  check(!$("#guide").open, "Esc 未关闭数据来源说明");
  const statsKey = key => $('[role="tab"][aria-selected="true"]').dispatchEvent(
    new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
  statsKey("ArrowRight");
  check($("#statsWeek").tabIndex === 0 && doc.activeElement === $("#statsWeek"), "方向键未切换统计范围");
  statsKey("End");
  check($("#statsTotal").getAttribute("aria-selected") === "true", "End 未切至累计统计");
  statsKey("Home");
  check($("#statsToday").getAttribute("aria-selected") === "true", "Home 未切回当天");
  const totalsBefore = text("#cards");
  click("#toggleSources");
  check($("#toggleSources").getAttribute("aria-expanded") === "false" &&
    !$(".source-row").getClientRects().length && !!$(".session").getClientRects().length, "未单独收起子行");
  click("#refresh");
  await settle(() => $("#results").getAttribute("aria-busy") === "false");
  check(!$(".source-row").getClientRects().length && text("#cards") === totalsBefore, "刷新改变折叠状态或统计");
  click("#toggleSources");
  check(!!$(".source-row").getClientRects().length && text("#cards") === totalsBefore, "展开后明细或汇总出错");
  const measure = el => Math.ceil(el.getBoundingClientRect().height);
  for (const width of [320, 390, 768, 1280, 1382]) {
    frame.width = String(width);
    await settle(() => frame.contentWindow.innerWidth === width);
    check(doc.documentElement.scrollWidth <= width + 1, width + " 像素总览页面溢出");
    if (width < 680) {
      check(measure($(".filters")) < 120 && !measure($("#providerLabel")), "手机筛选未默认精简");
      check(!!measure($(".session .row-summary")), "窄屏缺少进度和费用摘要");
      check(text(".session .row-summary").includes(" / 100 轮"), "窄屏摘要轮次上限错误");
      click("#toggleFilters");
      check(!!measure($("#providerLabel")) && !!measure($("#sortLabel")), "展开筛选项失败");
      $("#kind").value = "switch";
      $("#kind").dispatchEvent(new Event("input", { bubbles: true }));
      click("#toggleFilters");
      check(text("#toggleFilters").includes("1") && $("#kind").value === "switch", "折叠后未保留筛选条件");
      click("#reset");
      check(!$("#kind").value && !text("#toggleFilters").includes("1"), "重置未清除筛选标识");
    } else if (width >= 1280) {
      check($(".session-list").scrollWidth <= $(".session-list").clientWidth + 1, "桌面总览表格溢出");
      check(measure($(".filters")) < 65, "桌面筛选栏换行");
      check([...doc.querySelectorAll(".session")].every(row => measure(row) < 90), "重复标记导致会话行过高");
    }
    log(width + " px · 总览筛选栏 " + measure($(".filters")) + " px，最高会话行 " +
      Math.max(...[...doc.querySelectorAll(".session")].map(measure)) + " px");
  }
  $("#source").value = "proxy";
  $("#source").dispatchEvent(new Event("change", { bubbles: true }));
  await settle(() => $("#results").getAttribute("aria-busy") === "false");
  check(frame.contentWindow.getComputedStyle($("#cards")).display === "grid" &&
    $("#refresh svg").getBoundingClientRect().width === 15, "查询页样式未生效");
  check(!!$("#restartCodex") && text("#restartCodex") === "重启 Codex", "重启 Codex 按钮缺失");
  function checkProxyScope() {
    const options = [...$("#provider").options].map(option => option.textContent);
    check(options.length === 5 && options[1].startsWith("未命名 · "), "现存未命名供应商或供应商数量错误");
    check(!options.some(name => name.includes("已删除")), "删除的供应商仍在筛选列表中");
    check(text("#count").includes("2 / 3"), "仅有已删除供应商的会话仍在列表中");
    check(text("#cards .stat:nth-child(2) b") === "33", "已删除供应商的请求仍在汇总中");
    check(text("#cards .stat:nth-child(5) b") === "$0.0630", "汇总费用包含已删除供应商的请求");
    check(text("#failCount").includes("3 次失败"), "失败计数包含已删除供应商的请求");
  }
  checkProxyScope();
  check(!!$('.session td[title="272,000 Token"]') && text(".session-list").includes("≥272K"),
    "历史峰值上下文或标记缺失");
  check(text(".session .current-provider").includes("测试甲") && text("#provider").includes("测试甲（当前）"), "代理列表或筛选缺少当前标记");
  check(!$("#cards").hidden && $("#statsToday").getAttribute("aria-selected") === "true" &&
    text("#statsHeading") === "当日统计", "进入页面未默认显示当日统计");
  check(text("#cards .stat:nth-child(1) b") === "2" && text("#cards .stat:nth-child(2) b") === "33",
    "当日统计数值错误");
  click("#statsWeek");
  check($("#statsWeek").getAttribute("aria-selected") === "true" && text("#statsHeading") === "7日统计" &&
    text("#scopeLabel").includes("近 7 天"), "切换 7 日统计失败");
  check(text("#cards .stat:nth-child(1) b") === "2" && text("#cards .stat:nth-child(2) b") === "33",
    "7 日统计数值错误");
  click("#statsTotal");
  check($("#statsTotal").getAttribute("aria-selected") === "true" && text("#statsHeading") === "累计统计" &&
    text("#scopeLabel").includes("全部可见时间"), "切换累计统计失败");
  check(text("#cards .stat:nth-child(1) b") === "3", "累计会话统计错误");
  check(text("#cards .stat:nth-child(2) b") === "34", "累计请求统计错误");
  click("#statsToday");
  check($("#statsToday").getAttribute("aria-selected") === "true" && text("#statsHeading") === "当日统计",
    "切回当日统计失败");
  function checkProgress(selector, count) {
    const box = $(selector);
    const bar = box.querySelector("progress");
    check(bar.max === 100 && bar.value === Math.min(count, 100), "轮次进度比例错误");
    check(box.textContent.includes(count + " / 100"), "轮次文本错误");
    check(bar.clientWidth > 100 && bar.clientWidth > bar.clientHeight, "轮次条没有横向显示");
  }
  for (const [rounds, state, label] of [[1, "normal", "剩余 99 轮"], [79, "normal", "剩余 21 轮"],
    [80, "near", "剩余 20 轮"], [99, "near", "剩余 1 轮"], [100, "full", "已达上限"],
    [101, "full", "超出 1 轮"], [185, "full", "超出 85 轮"]]) {
    const sample = doc.createElement("div");
    sample.innerHTML = frame.contentWindow.roundBar({ id, rows: Array(rounds) }, true);
    const progress = sample.querySelector("progress");
    check(!!sample.querySelector(".round-bar." + state), "轮次状态错误 " + rounds);
    check(progress.max === 100 && progress.value === Math.min(rounds, 100), "超限绘制错误 " + rounds);
    check(sample.textContent.includes(rounds + " / 100") && sample.textContent.includes(label), "轮次说明错误 " + rounds);
    check(progress.getAttribute("aria-valuetext").includes("上限 100 轮，" + label), "无障碍轮次说明错误 " + rounds);
  }
  function change(selector, value) {
    $(selector).value = value;
    $(selector).dispatchEvent(new Event(selector === "#source" ? "change" : "input", { bubbles: true }));
  }
  const input = $("#query");
  const menu = $("#sessionIds");
  const ids = () => [...menu.children].map(item => item.textContent);
  const key = key => input.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
  function checkPicker() {
    input.focus();
    check(!menu.hidden && input.getAttribute("aria-expanded") === "true", "聚焦时未自动展开会话 ID");
    check(ids().length === 2 && ids()[0] === id, "会话 ID 未按当前范围及排序显示");
    check(menu.scrollWidth <= menu.clientWidth + 1 && menu.getBoundingClientRect().right <= frame.contentWindow.innerWidth,
      "会话 ID 候选溢出");
    check(frame.contentWindow.getComputedStyle(menu.firstElementChild).whiteSpace === "nowrap", "候选 ID 换行");
    click("#sessionIds [role=option]");
    check(input.value === id && menu.hidden && text("#count").includes("1 / 3"), "鼠标选择 ID 无效");
    check(input.scrollWidth <= input.clientWidth + 1, "选择后输入框 ID 被截断");
    click("#toggleIds");
    check(!menu.hidden && ids().length === 2, "已有选择时不能改选其他会话");
    key("ArrowUp");
    const next = menu.lastElementChild;
    check(input.getAttribute("aria-activedescendant") === next.id, "候选键盘定位错误");
    key("Enter");
    check(input.value === next.textContent && text(".session code") === next.textContent && menu.hidden, "键盘选择 ID 失败");
    change("#query", id.slice(-7));
    check(!menu.hidden && ids().length === 1 && ids()[0] === id, "手动输入片段未匹配候选");
    key("Escape");
    check(menu.hidden && input.value === id.slice(-7), "收起列表破坏手动输入");
    change("#query", "removed-only");
    check(menu.hidden && input.value === "removed-only" && !!$(".empty"), "无匹配时未保留手动输入");
    change("#query", "");
    check(!menu.hidden && ids().length === 2, "清空输入后未恢复列表");
    input.blur();
    check(menu.hidden && !input.hasAttribute("aria-activedescendant"), "失焦时未收起列表");
    click("#reset");
  }
  function checkId(selector) {
    const el = $(selector);
    const rect = el.getBoundingClientRect();
    const range = doc.createRange();
    range.selectNodeContents(el);
    check(el.textContent === id, "ID 不完整");
    check(range.getClientRects().length === 1, "ID 换行");
    check(rect.width >= range.getBoundingClientRect().width - 1, "ID 内容裁剪");
    check(frame.contentWindow.getComputedStyle(el).whiteSpace === "nowrap", "ID 缺少 nowrap");
    check(el.closest(".id").querySelector("button").dataset.copy === id, "复制目标不完整");
    check(doc.documentElement.scrollWidth <= doc.documentElement.clientWidth + 1, "页面整体溢出");
    const scroll = el.closest(".scroll");
    if (frame.width === "390") {
      check(scroll.scrollWidth > scroll.clientWidth, "窄屏缺少水平滚动");
      scroll.scrollLeft = scroll.scrollWidth;
      check(el.getBoundingClientRect().right <= scroll.getBoundingClientRect().right + 1, "滚动后仍无法看到结尾");
      scroll.scrollLeft = 0;
    }
    return Math.round(rect.width);
  }
  for (const width of [1382, 390]) {
    frame.width = String(width);
    await settle(() => frame.contentWindow.innerWidth === width);
    checkPicker();
    const listWidth = checkId(".session code");
    checkProgress(".session .round-bar", 31);
    const table = $(".session-list");
    const metrics = "表格 " + table.scrollWidth + " / " + table.clientWidth + " px";
    const cards = $("#cards");
    const cardTops = [...cards.querySelectorAll(".stat")].map(el => Math.round(el.getBoundingClientRect().top));
    check(new Set(cardTops).size === 1, "统计卡片发生换行");
    if (width === 390) check(cards.scrollWidth > cards.clientWidth, "窄屏统计卡片未保持单行横向滚动");
    if (width === 1382) {
      check(table.scrollWidth <= table.clientWidth + 1, "参考宽度表格溢出 " + metrics);
      check($("#cards").getBoundingClientRect().height < 100, "参考宽度未单行排列六卡");
      check($(".filters").getBoundingClientRect().height < 65, "参考宽度筛选栏未单行排列");
    }
    click(".session .open");
    const detailWidth = checkId(".identity code");
    checkProgress("#results > .round-bar", 31);
    check(text("#results > .round-bar").includes("剩余 69 轮"), "详情剩余轮数错误");
    check(text(".detail-meta").includes("切换 2 次"), "切换次数错误");
    check(text(".causes") && text(".provider-list").includes("网关等待队列已满"), "详情未展示失败原因");
    check(!!$(".causes details") && !$(".causes details:not([open])") &&
      !!$(".causes .error-detail").getClientRects().length, "供应商拆分未默认展开全部错误详情");
    const firstCause = $(".causes details").dataset.cause;
    click(".causes summary");
    check(!$(".causes details").open, "错误详情无法单独收起");
    click("#refresh");
    await settle(() => $("#results").getAttribute("aria-busy") === "false");
    check($(".causes details:not([open])")?.dataset.cause === firstCause &&
      doc.querySelectorAll(".causes details:not([open])").length === 1, "刷新改变手动收起的错误详情");
    click(".causes summary");
    check(!!$(".causes details[open] .error-detail").getClientRects().length, "供应商错误详情未展开");
    const expanded = text(".causes details[open] .error-detail");
    click("#refresh");
    await settle(() => $("#results").getAttribute("aria-busy") === "false");
    check($(".causes details[open] .error-detail")?.textContent === expanded, "刷新后丢失已展开的错误详情");
    check(doc.querySelectorAll(".round-list tbody tr").length === 25, "明细分页错误");
    click('[data-action="next"]');
    check(doc.querySelectorAll(".round-list tbody tr").length === 6, "第二页记录数错误");
    click("#errorsOnly");
    check(doc.querySelectorAll(".round-list tbody tr").length === 2, "只看失败错误");
    check(text(".round-list").includes("待处理请求过多") && text(".round-list").includes("group_disabled") &&
      !text("#results").includes("DO-NOT-RETURN"), "失败明细缺少错误详情或泄露日志");
    const detail = $(".round-list .error-detail");
    check(detail.getBoundingClientRect().right <= $(".round-list").getBoundingClientRect().right + 1 &&
      detail.scrollWidth <= detail.clientWidth + 1, "错误详情被截断或需要横向滚动");
    click('[data-action="back"]');
    log(width + " px · 列表和详情 ID 分别为 " + listWidth + " / " + detailWidth + " px，完整单行。" + metrics);
  }
  frame.width = "1382";
  change("#period", "all");
  click("#toggleIds");
  check(ids().length === 3 && ids().includes("old") && !ids().includes("removed-only"), "全部时间候选不符");
  change("#provider", "0");
  check(ids().length === 1 && ids()[0] === "old", "供应商筛选未更新候选");
  input.blur();
  click("#reset");
  change("#query", "old");
  click('[data-action="widen"]');
  check($("#query").value === "old" && text(".session code") === "old", "扩大时间时会话 ID 丢失");
  check(text(".session .dist").includes("未命名 · "), "未命名供应商的会话丢失");
  change("#query", "removed-only");
  check(!!$(".empty"), "全部时间仍能查到仅有已删除供应商的会话");
  click("#reset");
  change("#query", id);
  check($("#query").scrollWidth <= $("#query").clientWidth + 1, "参考宽度下搜索框 ID 被截断");
  change("#query", id.slice(6));
  check(text("#count").includes("1 / 3"), "裸 ID 查询错误");
  const p = [...$("#provider").options].find(el => el.textContent.startsWith("测试乙") && el.value === "1");
  change("#provider", p.value);
  check(text("#cards .stat:nth-child(2) b") === "2", "供应商查询错误");
  change("#period", "custom");
  change("#from", "2001-01-01T00:00");
  change("#to", "2001-01-01T00:01");
  check(!!$(".empty"), "时间查询错误");
  change("#from", "2002-01-01T00:00");
  check(!$("#error").hidden && $("#panel").hidden, "时间校验无效");
  change("#to", "");
  click(".session .open");
  check(text(".detail-meta").includes("2 / 31"), "筛选详情条数错误");
  checkProgress("#results > .round-bar", 31);
  click('[data-action="scope"]');
  check(text(".detail-meta").includes("全部记录"), "完整会话切换失败");
  check(text("#requests h3").includes("共 31 条") && !text(".round-list").includes("502"),
    "完整会话包含已删除供应商的轮次");
  click("#reset");
  click("#providersTab");
  const slices = () => doc.querySelectorAll(".pie-plot g");
  check(doc.querySelectorAll(".pie-key .current-badge").length === 1 &&
    text(".provider-list .current-provider").includes("测试甲"), "供应商分析高亮错误");
  const shares = () => [...doc.querySelectorAll(".pie-key b")].map(el => el.textContent).join(",");
  check(slices().length === 3 && shares() === "87.9%,9.1%,3.0%", "请求数扇区或占比不符");
  check(text(".donut-total strong") === "33 次", "环形图中心总数错误");
  check(text(".provider-pie h3").includes("33 次") && text(".pie-key").includes("测试甲"), "请求合计或图例错误");
  check([...slices()].every(g => g.querySelector("path").getTotalLength() > 196 &&
    g.querySelector("title").textContent.includes("%")), "饼图路径或悬停提示错误");
  for (const width of [1382, 390]) {
    frame.width = String(width);
    await settle(() => frame.contentWindow.innerWidth === width);
    const bounds = $(".pie-plot").getBoundingClientRect();
    check(bounds.width > 150 && Math.abs(bounds.width - bounds.height) < 1, "饼图未保持圆形");
    const center = $(".donut-total").getBoundingClientRect();
    check(Math.abs(center.width / bounds.width - 0.62) < 0.02 &&
      Math.abs(center.x + center.width / 2 - bounds.x - bounds.width / 2) < 1, "环形图中心偏移或比例失真");
    check($(".provider-pie").scrollWidth <= $(".provider-pie").clientWidth + 1, "饼图或图例溢出");
  }
  frame.width = "1382";
  click('[data-metric="failed"]');
  check(slices().length === 2 && shares() === "66.7%,33.3%,0.0%", "失败次数占比错误");
  check(text(".donut-total strong") === "3 次", "切换指标后图表总数错误");
  const chartTime = text("#updated");
  await settle(() => text("#updated") !== chartTime);
  check(text(".provider-pie h3").includes("失败次数占比") && slices().length === 2, "自动刷新丢失饼图指标");
  click('[data-metric="cost"]');
  check(shares() === "93.5%,3.2%,3.2%" && text(".provider-pie h3").includes("$0.0630"), "费用占比错误");
  click('[data-metric="count"]');
  const firstSector = $(".pie-plot g");
  const chosen = firstSector.dataset.provider;
  firstSector.querySelector("path").dispatchEvent(new MouseEvent("click", { bubbles: true }));
  check(!!$(".session-list") && $("#provider").value === chosen, "点击扇区未筛选供应商");
  click("#providersTab");
  check(!!$(".pie-plot circle") && shares() === "100.0%", "单供应商整圆错误");
  click('[data-metric="failed"]');
  check(!$(".pie-plot") && !!$(".pie-empty") && shares() === "—", "无失败时仍显示占比");
  click(".pie-key");
  check(!!$(".session-list") && $("#provider").value === chosen, "图例跳转错误");
  click("#reset");
  click("#providersTab");
  change("#query", id);
  check(slices().length === 2 && text(".provider-pie h3").includes("31 次"), "饼图未跟随会话筛选");
  change("#query", "removed-only");
  check(!$(".provider-pie") && !!$(".empty"), "无匹配记录时残留饼图");
  click("#reset");
  check(doc.querySelectorAll(".provider-list tbody tr").length === 3 &&
    text("#results .bar").includes("失败 3 / 33 次"), "供应商分析包含已删除供应商");
  check(text(".provider-list").includes("66.7%"), "供应商失败率错误");
  check(text(".provider-list").includes("分组已停用"), "失败分类错误");
  check(!!$(".causes details") && !$(".causes details:not([open])") &&
    [...doc.querySelectorAll(".causes .error-detail")].every(el => el.getClientRects().length),
    "供应商分析未默认展示全部错误详情");
  click('[data-action="rate"]');
  check(text(".provider-list tbody tr:first-child").includes("100.0%"), "失败率排序错误");
  click(".provider-list [data-provider]");
  check(!!$(".session-list") && $("#provider").value !== "", "供应商会话跳转失败");
  click("#reset");
  change("#source", "codex_session");
  await settle(() => $("#results").getAttribute("aria-busy") === "false");
  check($("#providersTab").hidden && $("#providerLabel").hidden, "导入来源供应商未隐藏");
  check($("#currentProvider").hidden && !$(".current-provider"), "导入来源残留高亮");
  check(!$(".provider-pie"), "导入来源不应显示饼图");
  check(text("#count").includes("1 / 1"), "导入来源数量错误");
  checkProgress(".session .round-bar", 1);
  input.focus();
  check(!menu.hidden && ids().length === 1 && ids()[0] === text(".session code"), "切换导入来源后候选错误");
  input.blur();
  change("#source", "proxy");
  await settle(() => $("#results").getAttribute("aria-busy") === "false");
  click("#refresh");
  await settle(() => $("#results").getAttribute("aria-busy") === "false");
  check(text("#count").includes("2 / 3"), "刷新失败");
  click("#explain");
  check($("#help").open, "统计口径未打开");
  check(text("#help").includes("67 / 100，剩余 33 轮") && text("#help").includes("80 轮起显示橙色，达到 100 轮时变红"),
    "页面说明与轮次上限不一致");
  click("#close");
  check($("#autoRefresh").checked, "自动刷新未默认开启");
  input.focus();
  change("#query", "4222");
  key("ArrowDown");
  const picked = input.getAttribute("aria-activedescendant");
  const beforeTick = text("#updated");
  await settle(() => text("#updated") !== beforeTick && !$("#refresh").disabled);
  check(!menu.hidden && input.value === "4222" && picked && input.getAttribute("aria-activedescendant") === picked,
    "自动刷新打断会话 ID 输入或选择");
  input.blur();
  change("#query", id);
  click(".session .open");
  click('[data-action="next"]');
  const initialTime = text("#updated");
  const previousTable = $(".round-list");
  await settle(() => text("#updated") !== initialTime && !$("#refresh").disabled);
  check($(".round-list") === previousTable, "数据不变时重绘了详情");
  check($("#query").value === id && doc.querySelectorAll(".round-list tbody tr").length === 6, "自动刷新丢失筛选或分页");
  click("#autoRefresh");
  const pausedTime = text("#updated");
  await new Promise(resolve => setTimeout(resolve, 1250));
  check(text("#updated") === pausedTime, "暂停自动刷新失败");
  click("#refresh");
  await settle(() => $("#results").getAttribute("aria-busy") === "false");
  check(text("#updated") !== pausedTime, "暂停时手动刷新失败");
  const manualTime = text("#updated");
  click("#autoRefresh");
  await settle(() => text("#updated") !== manualTime);
  check($("#autoRefresh").checked && $("#query").value === id, "恢复自动刷新失败");
  const win = frame.contentWindow;
  const originalConfirm = win.confirm;
  const originalFetch = win.fetch;
  try {
    win.fetch = async (url, options) => {
      const response = await originalFetch.call(win, url, options);
      if (url !== "/api/proxy") return response;
      const data = await response.json();
      data.currentProvider = { p: 1, name: data.providers[1], basis: "configured" };
      return new Response(JSON.stringify(data));
    };
    await settle(() => text("#currentProvider strong").startsWith("测试乙"));
    check(text(".provider-list .current-provider").startsWith("测试乙") && $("#query").value === id &&
      doc.querySelectorAll(".round-list tbody tr").length === 6, "只切换供应商时未更新高亮或丢失详情分页");
  } finally {
    win.fetch = originalFetch;
  }
  try {
    let requests = 0;
    win.fetch = (url, options) => {
      if (url !== "/api/restart-codex") return originalFetch.call(win, url, options);
      check(options.method === "POST" && options.headers["X-Viewer"] === "local", "重启请求错误");
      if (++requests === 1) return originalFetch.call(win, url, options);
      return Promise.resolve(new Response('{"ok":true,"pid":123}', { status: 202 }));
    };
    win.confirm = () => false;
    click("#restartCodex");
    check(requests === 0 && !$("#restartCodex").disabled, "取消后仍然发起重启");
    win.confirm = () => true;
    click("#restartCodex");
    check($("#restartCodex").disabled, "重启期间未禁用按钮");
    await settle(() => !$("#restartCodex").disabled);
    click("#refresh");
    await settle(() => !$("#refresh").disabled);
    check(!$("#restartError").hidden && text("#restartError") === "样本服务禁止重启。", "重启错误丢失");
    click("#restartCodex");
    await settle(() => !$("#restartCodex").disabled);
    check(requests === 2 && $("#restartError").hidden && text("#toast").includes("已重新启动"), "重启反馈错误");
    check($("#query").value === id && text("#restartCodex") === "重启 Codex", "重启后筛选或按钮未恢复");
  } finally {
    win.confirm = originalConfirm;
    win.fetch = originalFetch;
  }
  click("#reset");
  checkProxyScope();
  change("#source", "all");
  await settle(() => $("#results").getAttribute("aria-busy") === "false");
  check(text("#cards .stat:nth-child(2) b") === "32", "总览将可能重叠的来源直接相加");
  check(doc.querySelectorAll(".session").length === 2 && doc.querySelectorAll(".source-row").length === 4, "同会话未归并或子行不完整");
  check(text("#info").includes("两来源不相加") && text(".source-row").includes("直连（估算）"), "缺少总量及直连口径说明");
  change("#query", "000000000002");
  check(doc.querySelectorAll(".session").length === 1 && text(".session").includes("会话日志"), "同一 ID 没有统一总数据");
  for (const [direct, expected, status] of [[48, 67, "剩余 33 轮"], [81, 100, "已达上限"], [82, 101, "超出 1 轮"]]) {
    const [group] = win.Data.sessions([
      ...Array.from({ length: direct }, () => ({ id, source: "codex_session" })),
      ...Array.from({ length: 19 }, () => ({ id, source: "proxy" })),
    ], true);
    const sample = doc.createElement("div");
    sample.innerHTML = win.roundBar(group, true);
    check(sample.textContent.includes(expected + " / 100") && sample.textContent.includes(status),
      "总览进度未合计直连估算与代理，或剩余轮数错误");
    check(sample.querySelector("progress").value === Math.min(expected, 100), "总览进度填充错误");
    check(sample.querySelector("progress").getAttribute("aria-valuetext").includes("直连估算 " + direct + " 轮 + 代理 19 轮"),
      "总览进度未说明完整会话构成");
  }
  for (const width of [1382, 390]) {
    frame.width = String(width);
    await settle(() => frame.contentWindow.innerWidth === width);
    check(doc.documentElement.scrollWidth <= doc.documentElement.clientWidth + 1, "总览页面整体溢出");
    check($('[data-route="direct"]').cells[1].textContent === "1" &&
      text('[data-route="direct"]').includes("$0.0020"), "直连子行缺少条数或费用");
    checkProgress(".session .round-bar", 3);
    click(".session .open");
    checkProgress("#results > .round-bar", 3);
    check(text("#results > .round-bar").includes("剩余 97 轮"), "总览详情剩余轮数错误");
    const sourceRows = doc.querySelectorAll(".source-summary tbody tr");
    check(sourceRows.length === 3 && sourceRows[0].cells[1].textContent === "1" &&
      sourceRows[1].cells[1].textContent === "1" && sourceRows[2].cells[1].textContent === "2", "总数据/直连/代理条目数错误");
    check([...sourceRows[1].cells].slice(2).map(c => c.textContent).join("|") === "1,200|1,000|55|0|$0.0020", "直连 Token、失败或费用错误");
    check(doc.querySelectorAll(".round-list tbody tr").length === 1, "总数据明细包含重复代理记录");
    check(!$(".round-list .error-detail") && text('[data-detail-source="proxy"]').includes("失败 1"),
      "总数据混入代理错误或没有指出代理失败");
    click('[data-detail-source="proxy"]');
    check(doc.querySelectorAll(".round-list tbody tr").length === 2 && text(".round-list").includes("供应商"), "代理子数据明细错误");
    check(text(".round-list .error-detail").includes("temporarily unavailable") &&
      text(".round-list .error-detail").includes("api_error"), "混合会话丢失代理错误详情");
    click('[data-detail-source="direct"]');
    check(!$(".round-list .error-detail"), "直连数据显示了代理错误详情");
    check(doc.querySelectorAll(".round-list tbody tr").length === 1 &&
      !text(".round-list").includes("供应商") && text(".round-list").includes("1,200"), "直连明细缺失或错误归属供应商");
    click('[data-action="back"]');
    click('[data-route="direct"]');
    check($('[data-detail-source="direct"]').getAttribute("aria-pressed") === "true" && !!$(".round-list"), "直连子行未打开对应明细");
    click('[data-action="back"]');
  }
  frame.width = "1382";
  change("#provider", "1");
  check(text("#info").includes("仅计算该供应商的代理记录") && text(".session").includes("供应商代理范围"), "总览供应商筛选口径错误");
  check($('[data-route="direct"]').cells[1].textContent === "—", "供应商筛选错误分配直连数据");
  checkProgress(".session .round-bar", 3);
  click('[data-route="direct"]');
  checkProgress("#results > .round-bar", 3);
  check(!$(".round-list") && text("#requests").includes("供应商筛选仅含代理"), "筛选后显示了未归属供应商的日志");
  click('[data-action="scope"]');
  check(doc.querySelectorAll(".round-list tbody tr").length === 1, "恢复完整会话未恢复直连数据");
  click("#reset");
  click("#providersTab");
  check(text(".provider-pie h3").includes("代理合计 33 次") && shares() === "87.9%,9.1%,3.0%", "总览供应商分析混入未知路由日志");
  click("#sessionsTab");
  click(".session .open");
  click('[data-detail-source="proxy"]');
  const combinedTime = text("#updated");
  await settle(() => text("#updated") !== combinedTime && !$("#refresh").disabled);
  check($('[data-detail-source="proxy"]').getAttribute("aria-pressed") === "true", "总览刷新丢失明细来源");
  log("PASS · " + passed + " 项检查通过");
}

run().catch(error => log("FAIL · " + error.message + "\n" + error.stack));

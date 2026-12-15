"use strict";

const byId = (id) => document.getElementById(id);
const setText = (id, value) => { byId(id).textContent = value ?? "—"; };
const formatter = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});
const signaturePattern = /^[1-9A-HJ-NP-Za-km-z]{64,88}$/;
const thresholdLabels = {
  matched: ["达到阈值", "good"], not_matched: ["低于阈值", "neutral"],
  unknown: ["估值未知", "warn"], excluded_self: ["自转账排除", "neutral"],
};
const reportLabels = {
  disabled: ["未启用", "neutral"], not_applicable: ["无达标转账", "neutral"],
  generated: ["已生成", "good"], failed: ["生成失败", "bad"],
};
let scanning = false;

function element(tag, value, className) {
  const node = document.createElement(tag);
  if (value !== null && value !== undefined) node.textContent = String(value);
  if (className) node.className = className;
  return node;
}

function timeLabel(seconds) {
  if (!Number.isSafeInteger(seconds) || seconds <= 0 || seconds > 8.64e12) return "—";
  return formatter.format(seconds * 1000);
}

function usd(value) {
  return value == null ? "—" : "$" + value;
}

function marketSize(value) {
  if (value == null) return "—";
  const number = Number(value);
  if (!Number.isFinite(number) || number < 1e8) return usd(value);
  return "$" + (number / 1e8).toFixed(2) + " 亿";
}

function pill(id, [label, tone]) {
  const node = byId(id);
  node.className = "pill " + tone;
  node.textContent = label;
}

function state(stateName, text) {
  byId("scan-status").dataset.state = stateName;
  setText("status-text", text);
}

function renderMarket(market) {
  const data = market.data || {};
  const states = {
    fresh: ["行情有效", "good"], stale: ["行情已过期", "warn"],
    unavailable: ["行情不可用", "bad"], not_requested: ["未查询行情", "neutral"],
  };
  pill("market-status", states[market.status] || states.unavailable);
  setText("market-price", usd(data.price_usd));
  setText("market-cap", marketSize(data.market_cap_usd));
  setText("market-volume", marketSize(data.volume_24h_usd));
  byId("market-cap").title = usd(data.market_cap_usd);
  byId("market-volume").title = usd(data.volume_24h_usd);
  const change = Number(data.price_change_24h_pct);
  const hasChange = data.price_change_24h_pct != null && Number.isFinite(change);
  byId("market-change").className = hasChange ? (change < 0 ? "negative" : "positive") : "";
  setText("market-change", hasChange ? (change > 0 ? "+" : "") + change.toFixed(2) + "%" : "—");
  setText("market-time", data.price_updated_at
    ? "价格更新 " + timeLabel(data.price_updated_at) + " · 行情查询 " + timeLabel(data.fetched_at)
      + "（北京时间）· 价格年龄 " + (market.age_seconds ?? "—") + " 秒"
    : "当前结果没有可显示的行情时间。");
}

function renderEvents(result) {
  const coverage = result.coverage;
  setText("coverage-requested", coverage.requested);
  setText("coverage-fetched", coverage.details_fetched);
  setText("coverage-parsed", coverage.transactions_parsed);
  setText("coverage-failed", coverage.failed);
  const events = result.events;
  const counts = result.threshold_counts;
  pill("activity-count", [events.length + " 条转账 · " + counts.matched + " 达标",
                          counts.matched ? "good" : "neutral"]);
  const warnings = [...new Set((result.errors || []).map((error) => error.message).filter(Boolean))];
  if (coverage.status === "partial") warnings.unshift("本次扫描仅覆盖可取得并解析的交易。");
  const notice = byId("scan-notice");
  notice.hidden = warnings.length === 0;
  notice.textContent = warnings.join(" ");
  byId("table-wrap").hidden = !events.length;
  byId("activity-empty").hidden = !!events.length;
  if (!events.length) {
    setText("activity-empty", coverage.status === "complete"
      ? "本次覆盖范围内没有识别到原生 SOL 转账。"
      : "扫描覆盖不完整，暂无法判断是否存在符合规则的转账。");
  }
  const rows = byId("transaction-rows");
  rows.replaceChildren();
  const directions = {in: "转入", out: "转出", self: "自转账"};
  for (const event of events) {
    const row = element("tr");
    const direction = Object.hasOwn(directions, event.direction) ? event.direction : "";
    row.append(element("td", directions[direction] || "—", "direction " + direction));
    row.append(element("td", event.amount_sol == null ? "—" : event.amount_sol + " SOL"));
    row.append(element("td", usd(event.amount_usd)));
    const date = element("td", timeLabel(event.block_time));
    date.title = "交易发生时间（北京时间）";
    row.append(date);
    const [label, tone] = thresholdLabels[event.threshold_status] || thresholdLabels.unknown;
    const status = element("td");
    status.append(element("span", label, "pill " + tone));
    if (event.report_status === "not_selected") status.append(element("div", "未生成研报"));
    row.append(status);
    const signature = element("td");
    if (typeof event.signature === "string" && signaturePattern.test(event.signature)) {
      const link = element("a", event.signature.slice(0, 8) + "…" + event.signature.slice(-5) + " ↗", "signature");
      link.href = "https://explorer.solana.com/tx/" + event.signature;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.title = event.signature;
      signature.append(link);
    } else signature.textContent = "—";
    row.append(signature);
    rows.append(row);
  }
}

function reportColumn(title, items) {
  const column = element("div", null, "report-column");
  column.append(element("h3", title));
  const list = element("ul");
  for (const item of items) {
    const text = typeof item === "string" ? item : item.text;
    const row = element("li", text);
    if (Array.isArray(item.evidence_ids)) {
      row.append(element("span", "[" + item.evidence_ids.join(" · ") + "]", "refs"));
    }
    list.append(row);
  }
  column.append(list);
  return column;
}

function renderReport(result) {
  const ai = result.ai_report;
  const dataset = ai.report;
  pill("report-status", reportLabels[ai.status] || reportLabels.failed);
  const columns = byId("report-columns");
  const message = byId("report-message");
  columns.replaceChildren();
  columns.hidden = !dataset;
  message.hidden = !!dataset;
  if (dataset) {
    columns.append(reportColumn("事实", dataset.facts), reportColumn("推断", dataset.inferences),
                   reportColumn("未知", dataset.unknowns));
  } else {
    message.textContent = ai.error?.message || (ai.status === "disabled"
      ? "本次扫描未启用 AI 研报。"
      : "本次没有可生成研报的达标事件，请查看扫描覆盖和估值结果。");
  }
  const evidence = result.events.find((event) => event.signature === ai.signature
    && event.instruction_index === ai.instruction_index)?.evidence
    || result.events.find((event) => event.evidence)?.evidence;
  const limits = evidence?.E4?.limitations || result.limitations || [];
  byId("evidence-limits").replaceChildren(...limits.map((text) => element("li", text)));
  byId("evidence-box").hidden = limits.length === 0;
}

function render(result) {
  renderMarket(result.market);
  renderEvents(result);
  renderReport(result);
  setText("raw-json", JSON.stringify(result, null, 2));
  byId("output").hidden = false;
  const status = result.coverage.status;
  const label = status === "complete" ? "扫描完成" : status === "partial" ? "扫描覆盖不完整" : "扫描未完成";
  state(status === "complete" ? "done" : "error", label + " · " + timeLabel(result.queried_at));
}

byId("scan-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (scanning) return;
  scanning = true;
  const form = event.currentTarget;
  const button = byId("scan-button");
  button.disabled = true;
  form.setAttribute("aria-busy", "true");
  setText("button-label", "正在扫描…");
  state("busy", "正在查询交易，等待估值与研报结果…");
  const payload = {
    wallet: byId("wallet").value.trim(), threshold_usd: byId("threshold").value.trim(),
    limit: Number(byId("limit").value), ai_report: byId("ai").checked,
  };
  try {
    const response = await fetch("/api/check", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    });
    const result = await response.json();
    if (!response.ok) {
      state("error", result.error?.message || "扫描请求未能完成。");
      return;
    }
    render(result);
  } catch {
    state("error", "无法读取本地服务的扫描结果，请检查服务后再试。");
  } finally {
    button.disabled = false;
    form.removeAttribute("aria-busy");
    setText("button-label", "开始扫描");
    scanning = false;
  }
});

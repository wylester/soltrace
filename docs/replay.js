"use strict";

const byId = (id) => document.getElementById(id);
const text = (id, value) => { byId(id).textContent = value; };
const dateFormat = new Intl.DateTimeFormat("en-GB", {
  dateStyle: "medium", timeStyle: "medium", timeZone: "UTC",
});
const utc = (seconds) => seconds == null ? "Unknown" : dateFormat.format(new Date(seconds * 1000)) + " UTC";
const usd = (value) => value == null ? "Unavailable" : "$" + value;
const compactUsd = (value) => value == null ? "Unavailable" : new Intl.NumberFormat("en", {
  style: "currency", currency: "USD", notation: "compact", maximumFractionDigits: 2,
}).format(Number(value));

function metrics(id, values) {
  const nodes = values.map(([label, value]) => {
    const cell = document.createElement("div");
    const term = document.createElement("dt");
    const detail = document.createElement("dd");
    term.textContent = label;
    detail.textContent = value;
    cell.append(term, detail);
    return cell;
  });
  byId(id).replaceChildren(...nodes);
}

function showReport(report) {
  const sections = [["Facts", report.facts], ["Inferences", report.inferences], ["Unknowns", report.unknowns]];
  byId("report").replaceChildren(...sections.map(([label, rows]) => {
    const section = document.createElement("section");
    const title = document.createElement("h3");
    const list = document.createElement("ul");
    title.textContent = label;
    for (const row of rows) {
      const item = document.createElement("li");
      item.textContent = typeof row === "string" ? row : row.text;
      if (Array.isArray(row.evidence_ids)) {
        const refs = document.createElement("span");
        refs.className = "refs";
        refs.textContent = row.evidence_ids.join(" · ");
        item.append(refs);
      }
      list.append(item);
    }
    section.append(title, list);
    return section;
  }));
}

function render(scan) {
  const { E1: chain, E2: market, E3: value } = scan.evidence;
  text("coverage", scan.coverage.transactions_parsed + "/" + scan.coverage.requested + " parsed · 1 transfer");
  metrics("transfer-metrics", [
    ["Direction", chain.direction === "out" ? "Outgoing" : "Incoming"],
    ["Amount", chain.amount_sol + " SOL"],
    ["USD estimate", usd(value.amount_usd)],
    ["Threshold", usd(value.threshold_usd) + " · Matched"],
  ]);
  text("transaction-time", "Transaction time " + utc(chain.block_time) + " · Top-level instruction #" + chain.instruction_index);
  text("wallet", chain.wallet_address);
  if (!/^[1-9A-HJ-NP-Za-km-z]{64,88}$/.test(chain.signature)) throw new Error("Invalid transaction signature");
  byId("explorer").href = "https://explorer.solana.com/tx/" + chain.signature;
  text("explorer", chain.signature);
  metrics("market-metrics", [
    ["SOL / USD", usd(market.price_usd)],
    ["24h change", market.price_change_24h_pct == null ? "Unavailable" : Number(market.price_change_24h_pct).toFixed(2) + "%"],
    ["Market cap", compactUsd(market.market_cap_usd)],
    ["24h volume", compactUsd(market.volume_24h_usd)],
  ]);
  text("freshness", scan.market_age_seconds + " seconds old at scan");
  text("market-time", "Price updated " + utc(market.price_updated_at) + " · Fetched " + utc(market.fetched_at));
  text("model", scan.model === "nvidia/nemotron-3-ultra-550b-a55b:free" ? "Nemotron via OpenRouter" : scan.model);
  showReport(scan.report);
  text("evidence", JSON.stringify(scan.evidence, null, 2));
  byId("results").hidden = false;
}

byId("replay").addEventListener("click", async () => {
  const button = byId("replay");
  button.disabled = true;
  text("status", "Loading archived scan…");
  try {
    const response = await fetch("./scan.json");
    if (!response.ok) throw new Error("Archive unavailable");
    const scan = await response.json();
    render(scan);
    text("status", "Archived scan loaded · " + utc(scan.queried_at));
  } catch {
    byId("results").hidden = true;
    text("status", "The archived scan could not be loaded. Please try again.");
  } finally {
    button.disabled = false;
  }
});

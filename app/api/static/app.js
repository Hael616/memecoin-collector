"use strict";

const state = {
  wallets: [],
  addresses: {},
  wallet: null,
  tab: "overview",
  refreshing: false,
};

const REFRESH_MS = 5000;
const COLLECTOR_LABELS = {
  running: "Collector: running",
  starting: "Collector: starting…",
  external: "Collector: running (external)",
  stopped: "Collector: stopped",
  disabled: "Collector: auto-start off",
  not_started: "Collector: idle",
  not_managed: "Collector: manual",
  unknown: "Collector: status unavailable",
};

let renderSeq = 0;

function byId(id) {
  return document.getElementById(id);
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "text") node.textContent = String(value);
    else if (key === "class") node.className = value;
    else if (key === "title") node.title = value;
    else if (key === "value") node.value = value;
    else if (key === "disabled") node.disabled = Boolean(value);
    else if (key === "selected") node.selected = Boolean(value);
    else if (key === "checked") node.checked = Boolean(value);
    else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2), value);
    } else {
      node.setAttribute(key, value);
    }
  }
  const append = (child) => {
    if (child === null || child === undefined || child === false) return;
    if (Array.isArray(child)) child.forEach(append);
    else if (child instanceof Node) node.appendChild(child);
    else node.appendChild(document.createTextNode(String(child)));
  };
  append(children);
  return node;
}

function num(value) {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function fmtSol(value, { signed = true } = {}) {
  const parsed = num(value);
  if (parsed === null) return "n/a";
  const prefix = signed && parsed > 0 ? "+" : "";
  return `${prefix}${parsed.toFixed(6)} SOL`;
}

function fmtPct(value, { signed = true } = {}) {
  const parsed = num(value);
  if (parsed === null) return "n/a";
  const prefix = signed && parsed > 0 ? "+" : "";
  return `${prefix}${parsed.toFixed(2)}%`;
}

function fmtRate(value) {
  const parsed = num(value);
  return parsed === null ? "n/a" : `${parsed.toFixed(2)}%`;
}

function fmtNumber(value, digits = 2) {
  const parsed = num(value);
  return parsed === null ? "n/a" : parsed.toFixed(digits);
}

function fmtInt(value) {
  const parsed = num(value);
  return parsed === null ? "n/a" : String(Math.round(parsed));
}

function fmtSeconds(value) {
  const parsed = num(value);
  if (parsed === null) return "n/a";
  if (parsed < 60) return `${parsed.toFixed(1)}s`;
  if (parsed < 3600) return `${(parsed / 60).toFixed(1)}m`;
  return `${(parsed / 3600).toFixed(1)}h`;
}

function fmtTime(value) {
  if (!value) return "n/a";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}

function short(value, length = 10) {
  if (value === null || value === undefined || value === "") return "n/a";
  const text = String(value);
  return text.length > length ? `${text.slice(0, length)}…` : text;
}

function toneForPnl(value) {
  const parsed = num(value);
  if (parsed === null) return "";
  if (parsed > 0) return "tone-good";
  if (parsed < 0) return "tone-bad";
  return "";
}

function badge(text, tone = "") {
  return el("span", { class: `badge ${tone}`.trim(), text });
}

function table(columns, rows) {
  if (!rows || rows.length === 0) {
    return el("div", { class: "empty", text: "No rows." });
  }
  const head = el(
    "thead",
    {},
    el(
      "tr",
      {},
      columns.map((column) =>
        el("th", {
          class: column.className || "",
          text: column.label,
        })
      )
    )
  );
  const body = el(
    "tbody",
    {},
    rows.map((row) =>
      el(
        "tr",
        {},
        columns.map((column) => {
          const value = column.render
            ? column.render(row)
            : row[column.key] ?? "n/a";
          const cell = el("td", { class: column.className || "" });
          if (value instanceof Node) cell.appendChild(value);
          else cell.textContent = String(value);
          return cell;
        })
      )
    )
  );
  return el(
    "div",
    { class: "table-wrap" },
    el("table", {}, head, body)
  );
}

function statCard(label, value, tone = "") {
  return el(
    "div",
    { class: "stat" },
    el("span", { class: "stat-label", text: label }),
    el("span", { class: `stat-value ${tone}`.trim(), text: value })
  );
}

function statsGrid(items) {
  return el(
    "div",
    { class: "stats-grid" },
    items.map((item) => statCard(item[0], item[1], item[2] || ""))
  );
}

function panel(title, note, ...children) {
  const head = el(
    "div",
    { class: "panel-head" },
    el("h2", { text: title }),
    note ? el("span", { class: "panel-note", text: note }) : null
  );
  return el("section", { class: "panel" }, head, ...children);
}

function subheading(text) {
  return el("h3", { class: "subheading", text });
}

function setError(message) {
  const banner = byId("error-banner");
  if (!message) {
    banner.hidden = true;
    banner.textContent = "";
    return;
  }
  banner.hidden = false;
  banner.textContent = message;
}

async function api(path) {
  const response = await fetch(path, {
    headers: { Accept: "application/json" },
  });
  let payload = null;
  try {
    payload = await response.json();
  } catch (_error) {
    payload = null;
  }
  if (!response.ok) {
    const message =
      payload && payload.message
        ? payload.message
        : `Request failed (${response.status})`;
    throw new Error(message);
  }
  return payload;
}

function setActiveTab() {
  document.querySelectorAll(".tab").forEach((button) => {
    button.classList.toggle("active", button.dataset.tab === state.tab);
  });
}

function addressFor(label) {
  return state.addresses[label] || "";
}

function walletWithAddress(label) {
  const address = addressFor(label);
  return el(
    "span",
    { class: "wallet-cell" },
    el("strong", { text: label }),
    address
      ? el("code", { class: "wallet-address", text: address })
      : null
  );
}

function populateWalletSelect() {
  const select = byId("wallet-select");
  select.replaceChildren(
    ...state.wallets.map((label) => {
      const address = addressFor(label);
      return el("option", {
        value: label,
        text: address ? `${label} · ${address}` : label,
      });
    })
  );
  if (!state.wallet || !state.wallets.includes(state.wallet)) {
    state.wallet = state.wallets[0] || null;
  }
  if (state.wallet) select.value = state.wallet;
  select.disabled = state.wallets.length === 0;
}

async function renderOverview(seq) {
  const data = await api("/api/wallet-table");
  if (seq !== renderSeq) return null;
  const rows = data.rows || [];
  const directoryRows = state.wallets.map((label) => ({
    wallet: label,
    address: addressFor(label) || "n/a",
  }));
  const directoryColumns = [
    { label: "Label", render: (row) => badge(row.wallet) },
    {
      label: "Public wallet address",
      render: (row) =>
        el("code", { class: "wallet-address full", text: row.address }),
    },
  ];
  const columns = [
    { label: "Wallet", render: (row) => walletWithAddress(row.wallet) },
    { label: "Buys", key: "buys", className: "num" },
    { label: "Sells", key: "sells", className: "num" },
    { label: "Round trips", key: "round_trips", className: "num" },
    {
      label: "W / L",
      className: "num",
      render: (row) => `${row.wins}/${row.losses}`,
    },
    {
      label: "Realized PnL",
      className: "num",
      render: (row) => el("span", { class: toneForPnl(row.realized_pnl_sol), text: fmtSol(row.realized_pnl_sol) }),
    },
    {
      label: "PnL %",
      className: "num",
      render: (row) => el("span", { class: toneForPnl(row.realized_pnl_pct), text: fmtPct(row.realized_pnl_pct) }),
    },
    { label: "Open", key: "open_positions", className: "num" },
    { label: "Entries", key: "entries", className: "num" },
    {
      label: "Final mean",
      className: "num",
      render: (row) => fmtPct(row.final_return_mean_pct),
    },
    {
      label: "MFE mean",
      className: "num",
      render: (row) => fmtPct(row.mfe_mean_pct),
    },
    {
      label: "Win rate",
      className: "num",
      render: (row) => fmtRate(row.win_rate_pct),
    },
  ];
  return el(
    "div",
    { class: "stack" },
    panel(
      "Wallet directory",
      "Public addresses mapped to stable dashboard labels",
      table(directoryColumns, directoryRows)
    ),
    panel(
      "Wallet overview",
      "All wallets in the collector database",
      table(columns, rows)
    )
  );
}

async function renderWallet(seq) {
  if (!state.wallet) {
    return el("div", { class: "empty", text: "No wallets found in the collector database." });
  }
  const wallet = state.wallet;
  const [performance, intelligence] = await Promise.all([
    api(`/api/wallets/${encodeURIComponent(wallet)}/performance`),
    api(`/api/wallets/${encodeURIComponent(wallet)}/intelligence`),
  ]);
  if (seq !== renderSeq) return null;

  const performanceStats = statsGrid([
    ["Trades", fmtInt(performance.trade_count)],
    ["Mints", fmtInt(performance.mint_count)],
    ["Round trips", fmtInt(performance.round_trip_count)],
    ["Wins / losses", `${performance.win_count}/${performance.loss_count}`],
    ["Cost basis", fmtSol(performance.cost_basis_sol, { signed: false })],
    ["Proceeds", fmtSol(performance.proceeds_sol, { signed: false })],
    ["Realized PnL", fmtSol(performance.realized_pnl_sol), toneForPnl(performance.realized_pnl_sol)],
    ["Realized %", fmtPct(performance.realized_pnl_pct), toneForPnl(performance.realized_pnl_pct)],
    ["Open positions", fmtInt(performance.open_position_count)],
    ["Unmatched sells", fmtInt(performance.unmatched_sell_count)],
    ["Protocol fees", fmtSol(performance.pump_fee_sol, { signed: false })],
    ["Network fees", fmtSol(performance.tx_fee_sol, { signed: false })],
  ]);

  const mintColumns = [
    { label: "Mint", render: (row) => short(row.mint, 12), className: "" },
    { label: "Buys", key: "buy_count", className: "num" },
    { label: "Sells", key: "sell_count", className: "num" },
    { label: "Open tokens", render: (row) => fmtNumber(row.open_tokens, 4), className: "num" },
    { label: "Cost", render: (row) => fmtSol(row.cost_basis_sol, { signed: false }), className: "num" },
    { label: "Proceeds", render: (row) => fmtSol(row.proceeds_sol, { signed: false }), className: "num" },
    {
      label: "Realized",
      className: "num",
      render: (row) => el("span", { class: toneForPnl(row.realized_pnl_sol), text: fmtSol(row.realized_pnl_sol) }),
    },
    {
      label: "PnL %",
      className: "num",
      render: (row) => el("span", { class: toneForPnl(row.realized_pnl_pct), text: fmtPct(row.realized_pnl_pct) }),
    },
  ];

  const returnStats = intelligence.return_pct || {};
  const multiple = intelligence.multiple || {};
  const holding = intelligence.holding_seconds || {};
  const peak = intelligence.time_to_peak_seconds || {};
  const intelligenceStats = statsGrid([
    ["Entries", fmtInt(intelligence.entries)],
    ["Priced", fmtInt(intelligence.priced_entries)],
    ["Skipped observations", fmtInt(intelligence.skipped_observations)],
    ["Round trips", `${fmtInt(intelligence.round_trips)} (${fmtInt(intelligence.multi_venue_round_trips)} multi-venue)`],
    ["Curve → pool trips", fmtInt(intelligence.curve_to_pool_round_trips)],
    ["Win rate", fmtRate(intelligence.win_rate_pct)],
    ["Profit factor", fmtNumber(intelligence.profit_factor, 2)],
    ["Mean return", fmtPct(returnStats.mean), toneForPnl(returnStats.mean)],
    ["Median return", fmtPct(returnStats.median), toneForPnl(returnStats.median)],
    ["Return std", fmtPct(returnStats.std)],
    ["Best / worst", `${fmtPct(returnStats.best)} / ${fmtPct(returnStats.worst)}`],
    ["Max consecutive losses", fmtInt(returnStats.max_consecutive_losses)],
    ["Mean multiple", `${fmtNumber(multiple.mean, 3)}x`],
    ["Max multiple mean", `${fmtNumber(multiple.mean_max, 3)}x`],
    ["Mean holding", fmtSeconds(holding.mean)],
    ["Median holding", fmtSeconds(holding.median)],
    ["Time to peak mean", fmtSeconds(peak.mean)],
  ]);

  const latencyColumns = [
    { label: "Metric", render: (row) => row.label || row.metric },
    { label: "Count", key: "count", className: "num" },
    { label: "Mean", render: (row) => `${fmtNumber(row.mean_ms, 1)} ms`, className: "num" },
    { label: "Median", render: (row) => `${fmtNumber(row.median_ms, 1)} ms`, className: "num" },
    { label: "P90", render: (row) => `${fmtNumber(row.p90_ms, 1)} ms`, className: "num" },
    { label: "Max", render: (row) => `${fmtNumber(row.max_ms, 1)} ms`, className: "num" },
  ];

  const rangeColumns = [
    { label: "Bucket", key: "label" },
    { label: "Entries", key: "entries", className: "num" },
    { label: "Priced", key: "priced", className: "num" },
    { label: "Final mean", render: (row) => fmtPct(row.mean_final_return_pct), className: "num" },
    { label: "Win rate", render: (row) => fmtRate(row.win_rate_pct), className: "num" },
  ];

  const graduation = intelligence.graduation || {};
  const graduationRows = [
    ["graduated", graduation.graduated || {}],
    ["not graduated", graduation.not_graduated || {}],
  ].map(([label, cohort]) => ({
    label,
    entries: cohort.entries,
    priced: cohort.priced,
    final: cohort.mean_final_return_pct,
    mfe: cohort.mean_max_return_pct,
    win: cohort.win_rate_pct,
  }));
  const graduationColumns = [
    { label: "Cohort", key: "label" },
    { label: "Entries", key: "entries", className: "num" },
    { label: "Priced", key: "priced", className: "num" },
    { label: "Final mean", render: (row) => fmtPct(row.final), className: "num" },
    { label: "MFE mean", render: (row) => fmtPct(row.mfe), className: "num" },
    { label: "Win rate", render: (row) => fmtRate(row.win), className: "num" },
  ];

  return el(
    "div",
    { class: "stack" },
    panel(
      `${wallet} · performance`,
      "All-in SOL cost basis from stored trades",
      performanceStats,
      subheading("Mint breakdown"),
      table(mintColumns, performance.mints || [])
    ),
    panel(
      `${wallet} · intelligence`,
      "Behavioral consistency, latency, entry ranges, and graduation",
      intelligenceStats,
      subheading("Detection latency"),
      table(latencyColumns, intelligence.latency || []),
      el(
        "div",
        { class: "two-col subtable" },
        el(
          "div",
          {},
          subheading("Preferred entry market cap"),
          table(rangeColumns, intelligence.market_cap_ranges || [])
        ),
        el(
          "div",
          {},
          subheading("Preferred entry liquidity"),
          table(rangeColumns, intelligence.liquidity_ranges || [])
        )
      ),
      subheading("Graduation behavior within observed window"),
      table(graduationColumns, graduationRows),
      graduation.unknown_entries
        ? el("p", {
            class: "muted",
            text: `Unknown graduation entries: ${graduation.unknown_entries}`,
          })
        : null
    )
  );
}

function venueLabel(row) {
  if (!row.exit_program || row.exit_program === row.entry_program) {
    return row.entry_program || "unknown";
  }
  return `${row.entry_program} → ${row.exit_program}`;
}

function statusBadge(status) {
  if (status === "closed") return badge(status, "good");
  if (status === "partial") return badge(status, "warn");
  return badge(status || "unknown", "");
}

async function renderPositions(seq) {
  const suffix = state.wallet
    ? `?wallet=${encodeURIComponent(state.wallet)}`
    : "";
  const data = await api(`/api/positions${suffix}`);
  if (seq !== renderSeq) return null;
  const rows = data.rows || [];
  const stats = statsGrid([
    ["Positions", fmtInt(data.positions)],
    ["Unmatched sell tokens", String(data.unmatched_sell_tokens ?? "0")],
    ["Multi-venue positions", fmtInt(data.multi_venue_positions)],
    ["Curve → pool exits", fmtInt(data.curve_to_pool_positions)],
  ]);
  const columns = [
    { label: "Wallet", render: (row) => walletWithAddress(row.wallet) },
    { label: "Mint", render: (row) => short(row.mint, 12) },
    { label: "Venue", render: venueLabel },
    { label: "Entry", render: (row) => fmtTime(row.entry_time) },
    { label: "Exit", render: (row) => fmtTime(row.exit_time) },
    { label: "Held", render: (row) => fmtSeconds(row.holding_seconds), className: "num" },
    { label: "Bought", render: (row) => fmtNumber(row.tokens_bought, 4), className: "num" },
    { label: "Sold", render: (row) => fmtNumber(row.tokens_sold, 4), className: "num" },
    { label: "Open", render: (row) => fmtNumber(row.open_tokens, 4), className: "num" },
    { label: "Cost", render: (row) => fmtSol(row.cost_basis_sol, { signed: false }), className: "num" },
    { label: "Proceeds", render: (row) => fmtSol(row.proceeds_sol, { signed: false }), className: "num" },
    {
      label: "Realized",
      className: "num",
      render: (row) => el("span", { class: toneForPnl(row.realized_pnl_sol), text: fmtSol(row.realized_pnl_sol) }),
    },
    {
      label: "PnL %",
      className: "num",
      render: (row) => el("span", { class: toneForPnl(row.realized_pnl_pct), text: fmtPct(row.realized_pnl_pct) }),
    },
    { label: "Max", render: (row) => (row.max_multiple ? `${fmtNumber(row.max_multiple, 2)}x` : "n/a"), className: "num" },
    { label: "Peak", render: (row) => (row.time_to_peak_seconds !== null && row.time_to_peak_seconds !== undefined ? `T+${row.time_to_peak_seconds}s` : "n/a"), className: "num" },
    { label: "Status", render: (row) => statusBadge(row.status) },
  ];
  return el(
    "div",
    { class: "stack" },
    panel(
      `Positions · ${state.wallet || "all wallets"}`,
      "FIFO allocation across buys and sells, preserving venue transitions",
      stats,
      table(columns, rows)
    )
  );
}

async function renderPostEntry(seq) {
  const suffix = state.wallet
    ? `?wallet=${encodeURIComponent(state.wallet)}`
    : "";
  const data = await api(`/api/post-entry${suffix}`);
  if (seq !== renderSeq) return null;

  const finals = data.final_return_pct || {};
  const maxes = data.max_return_pct || {};
  const mins = data.min_return_pct || {};
  const stats = statsGrid([
    ["Entries", fmtInt(data.entries)],
    ["Mints", fmtInt(data.mints)],
    ["Priced entries", fmtInt(data.priced_entries)],
    ["Complete windows", fmtInt(data.complete_windows)],
    ["Final mean", fmtPct(finals.mean)],
    ["Final median", fmtPct(finals.median)],
    ["MFE mean", fmtPct(maxes.mean)],
    ["MAE mean", fmtPct(mins.mean)],
    ["Win rate", fmtRate(data.win_rate_pct)],
    ["Reached positive", fmtRate(data.reached_positive_pct)],
    ["Exited before window", fmtInt(data.exited_before_window)],
    ["No checkpoints", fmtInt(data.no_checkpoint_entries)],
  ]);

  const horizonColumns = [
    { label: "Horizon", render: (row) => `T+${row.elapsed_seconds}s` },
    { label: "Count", key: "count", className: "num" },
    { label: "Mean return", render: (row) => fmtPct(row.mean_return_pct), className: "num" },
    { label: "Median return", render: (row) => fmtPct(row.median_return_pct), className: "num" },
  ];

  const checkpointColumns = [
    { label: "Elapsed", render: (row) => `T+${row.elapsed_seconds}s`, className: "num" },
    { label: "Price SOL", render: (row) => fmtNumber(row.price_sol, 9), className: "num" },
    { label: "Return", render: (row) => fmtPct(row.return_pct), className: "num" },
    { label: "Vs spot", render: (row) => fmtPct(row.return_vs_spot_pct), className: "num" },
    { label: "Late", render: (row) => (row.late_seconds === null || row.late_seconds === undefined ? "n/a" : `${fmtNumber(row.late_seconds, 3)}s`), className: "num" },
  ];

  const entryDetails = (data.per_entry || []).map((entry) => {
    const summary = el(
      "summary",
      {},
      el("span", { text: `${short(entry.signature, 12)} · ${short(entry.mint, 12)} · ${entry.program}` }),
      el("span", {
        class: "summary-meta",
        text: `${fmtInt(entry.observed_checkpoints)}/${fmtInt(entry.expected_checkpoints)} checkpoints · coverage ${fmtRate(entry.coverage_pct)} · final ${fmtPct(entry.final_return_pct)}`,
      })
    );
    const plainStats = statsGrid([
      ["Entry basis", fmtNumber(entry.entry_price_sol, 9)],
      ["Final return", fmtPct(entry.final_return_pct), toneForPnl(entry.final_return_pct)],
      ["MFE", fmtPct(entry.max_return_pct), toneForPnl(entry.max_return_pct)],
      ["MAE", fmtPct(entry.min_return_pct), toneForPnl(entry.min_return_pct)],
      ["Peak", entry.time_to_peak_seconds === null || entry.time_to_peak_seconds === undefined ? "n/a" : `T+${entry.time_to_peak_seconds}s`],
      ["Max drawdown", fmtPct(entry.max_drawdown_pct, { signed: false })],
      ["Window", entry.window_seconds === null || entry.window_seconds === undefined ? "n/a" : `${entry.window_seconds}s`],
      ["Complete", entry.window_complete ? "yes" : "no"],
    ]);
    const checkpoints = entry.checkpoints || [];
    return el(
      "details",
      {},
      summary,
      plainStats,
      checkpoints.length
        ? table(checkpointColumns, checkpoints)
        : el("p", {
            class: "muted",
            text: entry.window_started
              ? "No priced checkpoints were captured for this entry."
              : "No observation window was started for this entry.",
          })
    );
  });

  return el(
    "div",
    { class: "stack" },
    panel(
      `Post-entry performance · ${state.wallet || "all wallets"}`,
      "Returns measured from each entry's all-in fill basis",
      stats,
      subheading("By horizon"),
      table(horizonColumns, data.horizons || []),
      subheading("Per entry"),
      entryDetails.length
        ? el("div", {}, entryDetails)
        : el("div", { class: "empty", text: "No entries." })
    )
  );
}

function field(labelText, name, value, type = "text", placeholder = "") {
  return el(
    "div",
    { class: "field" },
    el("label", { for: `bt-${name}`, text: labelText }),
    el("input", {
      id: `bt-${name}`,
      name,
      type,
      value: value ?? "",
      placeholder,
      step: "any",
    })
  );
}

function backtestResult(data) {
  const config = data.config || {};
  const skipped = data.skipped || {};
  const stats = statsGrid([
    ["Entries", fmtInt(data.entries)],
    ["Trades", fmtInt(data.trades)],
    ["Closed / open", `${fmtInt(data.closed)}/${fmtInt(data.open)}`],
    ["Wins / losses", `${fmtInt(data.wins)}/${fmtInt(data.losses)}`],
    ["Win rate", fmtRate(data.win_rate_pct)],
    ["Realized PnL", fmtSol(data.realized_pnl_sol), toneForPnl(data.realized_pnl_sol)],
    ["Unrealized PnL", fmtSol(data.unrealized_pnl_sol), toneForPnl(data.unrealized_pnl_sol)],
    ["Total PnL", fmtSol(data.total_pnl_sol), toneForPnl(data.total_pnl_sol)],
    ["Deployed capital", fmtSol(data.deployed_capital_sol, { signed: false })],
    ["ROI", fmtPct(data.roi_pct), toneForPnl(data.roi_pct)],
    ["Mean return", fmtPct(data.mean_return_pct), toneForPnl(data.mean_return_pct)],
    ["Median return", fmtPct(data.median_return_pct), toneForPnl(data.median_return_pct)],
    ["Profit factor", fmtNumber(data.profit_factor, 2)],
    ["Max drawdown", fmtSol(data.max_drawdown_sol, { signed: false })],
    ["Mean holding", fmtSeconds(data.mean_holding_seconds)],
  ]);
  const configNote = `position ${config.position_sol ?? "n/a"} SOL · fee ${config.fee_bps ?? "n/a"} bps · slippage ${config.slippage_bps ?? "n/a"} bps · TP ${config.take_profit_pct ?? "off"} · SL ${config.stop_loss_pct ?? "off"} · max hold ${config.max_holding_seconds ?? "off"}s`;
  const skippedNote = `Skipped: unpriced ${fmtInt(skipped.unpriced)}, no checkpoints ${fmtInt(skipped.no_checkpoints)}, filters ${fmtInt(skipped.filters)}`;
  const tradeColumns = [
    { label: "Wallet", render: (row) => walletWithAddress(row.wallet) },
    { label: "Mint", render: (row) => short(row.mint, 12) },
    { label: "Status", render: (row) => statusBadge(row.status) },
    { label: "Exit reason", key: "exit_reason" },
    { label: "Entry", render: (row) => fmtNumber(row.entry_price_sol, 9), className: "num" },
    { label: "Exit", render: (row) => fmtNumber(row.exit_price_sol, 9), className: "num" },
    { label: "PnL", render: (row) => el("span", { class: toneForPnl(row.pnl_sol), text: fmtSol(row.pnl_sol) }), className: "num" },
    { label: "Return %", render: (row) => el("span", { class: toneForPnl(row.return_pct), text: fmtPct(row.return_pct) }), className: "num" },
    { label: "Holding", render: (row) => fmtSeconds(row.holding_seconds), className: "num" },
  ];
  return el(
    "div",
    { class: "stack" },
    stats,
    el("p", { class: "muted", text: configNote }),
    el("p", { class: "muted", text: skippedNote }),
    table(tradeColumns, data.per_trade || [])
  );
}

async function executeBacktest(form, results, seq) {
  const button = form.querySelector("button[type='submit']");
  if (button) button.disabled = true;
  results.replaceChildren(el("div", { class: "loading", text: "Running backtest…" }));
  try {
    const formData = new FormData(form);
    const params = new URLSearchParams();
    if (state.wallet) params.set("wallet", state.wallet);
    const names = [
      "position_sol",
      "fee_bps",
      "slippage_bps",
      "network_fee_sol",
      "take_profit_pct",
      "stop_loss_pct",
      "max_holding_seconds",
      "min_market_cap_sol",
      "max_market_cap_sol",
      "min_liquidity_sol",
      "max_liquidity_sol",
      "require_graduated",
    ];
    for (const name of names) {
      const raw = String(formData.get(name) ?? "").trim();
      if (name === "take_profit_pct" || name === "stop_loss_pct" || name === "max_holding_seconds") {
        params.set(name, raw || "none");
      } else if (name === "require_graduated") {
        if (raw) params.set(name, raw);
      } else if (raw) {
        params.set(name, raw);
      }
    }
    const data = await api(`/api/backtest?${params.toString()}`);
    if (seq !== renderSeq) return;
    results.replaceChildren(backtestResult(data));
  } catch (error) {
    if (seq !== renderSeq) return;
    setError(error.message);
    results.replaceChildren(el("div", { class: "empty", text: "Backtest failed." }));
  } finally {
    if (button) button.disabled = false;
  }
}

function cycleStatusBadge(status) {
  if (status === "ok") return badge(status || "ok", "good");
  if (status === "error") return badge(status, "bad");
  return badge(status || "unknown", "warn");
}

async function renderBackfill(seq) {
  const data = await api("/api/backfill");
  if (seq !== renderSeq) return null;
  const settings = data.settings || {};
  const cycles = data.cycles || [];
  const backfilled = data.backfilled_trades || {};
  const latest = cycles[0] || null;

  const settingsStats = statsGrid([
    [
      "Poll interval",
      settings.periodic_enabled
        ? `${fmtNumber(settings.backfill_seconds, 0)}s between cycles`
        : "Disabled (0)",
    ],
    ["Recent signatures per wallet", fmtInt(settings.backfill_limit)],
    ["Max queued per cycle (all wallets)", fmtInt(settings.max_per_cycle)],
    [
      "Periodic polling",
      settings.periodic_enabled ? "On" : "Off",
      settings.periodic_enabled ? "tone-good" : "tone-warn",
    ],
    [
      "Startup pass when periodic is off",
      settings.initial_pass_when_periodic_off ? "Enabled" : "Disabled",
    ],
    ["Deep history pagination", "Not implemented (latest page only)"],
  ]);

  const latestStats = latest
    ? statsGrid([
        ["Last cycle finished", fmtTime(latest.finished_at)],
        ["Mode", latest.mode],
        ["Status", latest.status],
        ["Wallets checked", fmtInt(latest.wallets_checked)],
        ["Signatures queued", fmtInt(latest.signatures_scheduled)],
        ["Already seen skipped", fmtInt(latest.signatures_seen)],
        ["Already queued skipped", fmtInt(latest.signatures_blocked)],
        ["Queue full deferral", latest.deferred_queue_full ? "Yes" : "No"],
        ["Cooldown stopped", latest.cooldown_stopped ? "Yes" : "No"],
      ])
    : el("div", {
        class: "empty",
        text: "No backfill cycles recorded yet. Start the dashboard/collector and the first cycle will appear here.",
      });

  const cycleColumns = [
    { label: "Finished", render: (row) => fmtTime(row.finished_at) },
    { label: "Mode", key: "mode" },
    { label: "Status", render: (row) => cycleStatusBadge(row.status) },
    { label: "Wallets", key: "wallets_checked", className: "num" },
    { label: "Queued", key: "signatures_scheduled", className: "num" },
    { label: "Seen skipped", key: "signatures_seen", className: "num" },
    { label: "Queued skipped", key: "signatures_blocked", className: "num" },
    { label: "Invalid", key: "signatures_invalid", className: "num" },
    {
      label: "Queue full",
      className: "num",
      render: (row) => (row.deferred_queue_full ? "yes" : "no"),
    },
    {
      label: "Cooldown",
      className: "num",
      render: (row) => (row.cooldown_stopped ? "yes" : "no"),
    },
    { label: "Error", render: (row) => row.error || "—" },
  ];

  const byWallet = backfilled.by_wallet || [];
  const tradeColumns = [
    { label: "Time", render: (row) => row.timestamp_human || fmtTime(row.timestamp) },
    { label: "Wallet", render: (row) => walletWithAddress(row.wallet) },
    {
      label: "Side",
      render: (row) => badge(row.side, row.side === "buy" ? "good" : "warn"),
    },
    { label: "Mint", render: (row) => short(row.mint, 12) },
    { label: "Program", key: "program" },
    {
      label: "SOL",
      className: "num",
      render: (row) => fmtSol(row.sol_amount, { signed: false }),
    },
    {
      label: "Tokens",
      className: "num",
      render: (row) => fmtNumber(Math.abs(Number(row.token_amount || 0)), 4),
    },
    { label: "Signature", render: (row) => short(row.signature, 14) },
  ];

  const explanation = el(
    "div",
    { class: "stack" },
    el("p", {
      class: "muted",
      text: "Backfill is the collector's catch-up poller. It asks Solana for recent transaction signatures for each watched wallet, queues ones it has not seen before, and parses them with the same trade detector as live events.",
    }),
    el(
      "div",
      { class: "two-col" },
      el(
        "div",
        { class: "callout" },
        el("h3", { text: "Live WebSocket stream" }),
        el(
          "ul",
          {},
          el("li", { text: "Receives transactions as they happen while connected." }),
          el("li", { text: "Only covers watched wallets, not every Pump.fun trade globally." }),
          el("li", { text: "Can miss activity during startup, disconnects, restarts, or queue overflow." })
        )
      ),
      el(
        "div",
        { class: "callout" },
        el("h3", { text: "Backfill catch-up poller" }),
        el(
          "ul",
          {},
          el("li", { text: `Polls recent signatures every ${fmtNumber(settings.backfill_seconds, 0)}s across watched wallets.` }),
          el("li", { text: `Checks up to the latest ${fmtInt(settings.backfill_limit)} signatures per wallet request.` }),
          el("li", { text: `Queues at most ${fmtInt(settings.max_per_cycle)} unseen signatures per cycle globally and rotates wallets.` }),
          el("li", { text: "Skips signatures already processed as (signature, wallet) and respects RPC rate-limit cooldowns." })
        )
      )
    ),
    el(
      "ol",
      { class: "explain-list" },
      el("li", { text: "Backfill does not replace live collection; it fills gaps and recent history." }),
      el("li", { text: "Backfilled trades are saved exactly like live trades, but old entries whose checkpoint window passed are marked skipped:stale_entry rather than given fake observations." }),
      el("li", { text: "Current backfill does not paginate past the newest per-wallet page; deeper history support would need cursor pagination." }),
      el("li", { text: "Changing backfill environment settings requires restarting the dashboard/collector process." })
    )
  );

  const backfillSummary = statsGrid([
    ["Backfilled trades recorded", fmtInt(backfilled.total)],
    ["Tracked wallets with backfill trades", fmtInt(byWallet.length)],
  ]);

  return el(
    "div",
    { class: "stack" },
    panel(
      "Backfill",
      "Understand what catch-up polling does and inspect recent cycles",
      explanation
    ),
    panel(
      "Current settings",
      "Loaded from the collector environment at process start",
      settingsStats
    ),
    panel(
      "Latest cycle",
      latest ? "Most recent backfill poll" : "No cycles recorded yet",
      latestStats,
      cycles.length
        ? el(
            "div",
            {},
            subheading("Recent backfill cycles"),
            table(cycleColumns, cycles)
          )
        : null
    ),
    panel(
      "Backfilled trades",
      "Across all wallets · trades detected with ingest_mode=backfill (live trades are not listed here)",
      backfillSummary,
      byWallet.length
        ? el(
            "div",
            { class: "pill-row" },
            byWallet.map((row) =>
              badge(`${row.wallet}: ${fmtInt(row.trades)} trade${row.trades === 1 ? "" : "s"}`)
            )
          )
        : el("p", {
            class: "muted",
            text: "No backfilled trades recorded yet. They appear only when backfill finds an unseen signature that parses as a trade.",
          }),
      (backfilled.recent || []).length
        ? table(tradeColumns, backfilled.recent)
        : null
    )
  );
}

function renderBacktest(seq) {
  const form = el(
    "form",
    { class: "backtest-form" },
    el(
      "div",
      { class: "form-grid" },
      field("Position SOL", "position_sol", "1"),
      field("Fee bps", "fee_bps", "100"),
      field("Slippage bps", "slippage_bps", "50"),
      field("Network fee SOL", "network_fee_sol", "0.000005"),
      field("Take profit %", "take_profit_pct", "50", "text", "none to disable"),
      field("Stop loss %", "stop_loss_pct", "25", "text", "none to disable"),
      field("Max holding seconds", "max_holding_seconds", "180", "text", "none to disable"),
      field("Min market cap SOL", "min_market_cap_sol", "", "text", "optional"),
      field("Max market cap SOL", "max_market_cap_sol", "", "text", "optional"),
      field("Min liquidity SOL", "min_liquidity_sol", "", "text", "optional"),
      field("Max liquidity SOL", "max_liquidity_sol", "", "text", "optional")
    ),
    el(
      "div",
      { class: "field", style: "margin-top:12px;max-width:220px" },
      el("label", { for: "bt-require_graduated", text: "Require graduated" }),
      el(
        "select",
        { id: "bt-require_graduated", name: "require_graduated" },
        el("option", { value: "", text: "Any" }),
        el("option", { value: "yes", text: "Yes" }),
        el("option", { value: "no", text: "No" })
      )
    ),
    el(
      "div",
      { class: "form-actions" },
      el("button", { class: "button", type: "submit", text: "Run backtest" }),
      el("span", { class: "muted", text: state.wallet ? `Selected wallet: ${state.wallet}` : "All wallets" })
    )
  );
  const results = el(
    "div",
    { class: "stack", id: "backtest-results" },
    el("div", { class: "empty", text: "Run a backtest to see results." })
  );
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    executeBacktest(form, results, seq);
  });
  const wrapper = el(
    "div",
    { class: "stack" },
    panel(
      `Backtest configuration · ${state.wallet || "all wallets"}`,
      "Deterministic copy-entry simulation over stored entries and checkpoints",
      form
    ),
    panel("Backtest results", "Explicit fees, slippage, and first-trigger exits", results)
  );
  executeBacktest(form, results, seq);
  return wrapper;
}

async function render(options = {}) {
  const silent = Boolean(options.silent);
  const seq = ++renderSeq;
  setActiveTab();
  const view = byId("view");
  if (!silent) {
    setError("");
    view.replaceChildren(el("div", { class: "loading", text: "Loading reports…" }));
  }
  if (!state.wallet && state.tab !== "overview") {
    view.replaceChildren(
      el("div", { class: "empty", text: "No wallets found in the collector database." })
    );
    return;
  }
  try {
    let content = null;
    if (state.tab === "overview") content = await renderOverview(seq);
    else if (state.tab === "wallet") content = await renderWallet(seq);
    else if (state.tab === "positions") content = await renderPositions(seq);
    else if (state.tab === "post") content = await renderPostEntry(seq);
    else if (state.tab === "backfill") content = await renderBackfill(seq);
    else if (state.tab === "backtest") content = renderBacktest(seq);
    if (seq !== renderSeq) return;
    if (content) view.replaceChildren(content);
  } catch (error) {
    if (seq !== renderSeq || silent) return;
    setError(error.message);
    view.replaceChildren(
      el("div", { class: "empty", text: "Unable to load this report." })
    );
  }
}

async function updateCollectorStatus() {
  const node = byId("collector-status");
  if (!node) return;
  try {
    const data = await api("/api/collector");
    const collectorState = data.state || "unknown";
    node.dataset.state = collectorState;
    node.textContent =
      COLLECTOR_LABELS[collectorState] || `Collector: ${collectorState}`;
    node.title = `managed=${Boolean(data.managed)} running=${Boolean(data.running)}`;
  } catch (_error) {
    node.dataset.state = "unknown";
    node.textContent = COLLECTOR_LABELS.unknown;
  }
}

async function refreshLiveData() {
  if (document.visibilityState === "hidden" || state.refreshing) return;
  state.refreshing = true;
  try {
    const data = await api("/api/wallets");
    const wallets = data.wallets || [];
    const addresses = data.addresses || {};
    if (
      JSON.stringify(wallets) !== JSON.stringify(state.wallets) ||
      JSON.stringify(addresses) !== JSON.stringify(state.addresses)
    ) {
      state.wallets = wallets;
      state.addresses = addresses;
      populateWalletSelect();
    }
    if (state.tab !== "backtest") {
      await render({ silent: true });
    }
  } catch (_error) {
    // Keep the current view during transient background refresh failures.
  } finally {
    state.refreshing = false;
  }
}

function bindEvents() {
  document.querySelectorAll(".tab").forEach((button) => {
    button.addEventListener("click", () => {
      state.tab = button.dataset.tab;
      render();
    });
  });
  byId("wallet-select").addEventListener("change", (event) => {
    state.wallet = event.target.value;
    render();
  });
}

async function init() {
  bindEvents();
  await updateCollectorStatus();
  try {
    const data = await api("/api/wallets");
    state.wallets = data.wallets || [];
    state.addresses = data.addresses || {};
  } catch (error) {
    setError(error.message);
  }
  populateWalletSelect();
  await render();
  window.setInterval(() => {
    updateCollectorStatus();
    refreshLiveData();
  }, REFRESH_MS);
}

document.addEventListener("DOMContentLoaded", init);

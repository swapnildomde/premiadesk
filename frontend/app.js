const $ = (sel) => document.querySelector(sel);

const state = {
  universe: [],
  selectedSymbol: "ALL",
  emailTo: "swapnildomde@gmail.com",
};

function fmt(n, d = 2) {
  if (n === null || n === undefined || Number.isNaN(n)) return "—";
  return Number(n).toLocaleString("en-IN", {
    minimumFractionDigits: d,
    maximumFractionDigits: d,
  });
}

function ivBadge(iv, bucket) {
  const cls = bucket || (iv >= 40 ? "elevated" : iv >= 25 ? "high" : "normal");
  return `<span class="badge ${cls}">${fmt(iv, 1)}</span>`;
}

function fmtMcap(cr) {
  if (cr === null || cr === undefined || Number.isNaN(cr)) return "—";
  const n = Number(cr);
  if (n >= 100000) return `₹${fmt(n / 100000, 2)}L Cr`;
  if (n >= 1000) return `₹${fmt(n / 1000, 1)}k Cr`;
  return `₹${fmt(n, 0)} Cr`;
}

async function api(path) {
  const res = await fetch(path);
  if (!res.ok) throw new Error(`API ${res.status}`);
  return res.json();
}

function filterParams(extra = {}) {
  const params = new URLSearchParams({
    min_iv: String($("#minIv").value),
    sector: $("#sectorSelect").value,
    symbol: $("#stockSelect").value,
    side: $("#sideSelect").value,
    market_cap: $("#mcapSelect").value,
    min_price: String($("#minPrice").value || 0),
    max_price: String($("#maxPrice").value || 0),
    min_atr_pct: String($("#minAtr").value || 0),
    max_atr_pct: String($("#maxAtr").value || 0),
    sort_by: $("#sortSelect").value,
    live: "true",
    ...extra,
  });
  return params;
}

async function loadUniverse() {
  const data = await api("/api/universe");
  state.universe = data.stocks || [];
  $("#universePill").textContent = `Universe ${data.count}`;
  $("#thresholdPill").textContent = `IV ≥ ${data.high_iv_threshold}`;

  try {
    const mail = await api("/api/email/status");
    if (mail.default_to) {
      state.emailTo = mail.default_to;
      $("#emailToHint").textContent = mail.default_to;
    }
  } catch (_) {
    /* optional */
  }
  const stockSelect = $("#stockSelect");
  const sectorSelect = $("#sectorSelect");
  const mcapSelect = $("#mcapSelect");

  for (const s of state.universe) {
    const opt = document.createElement("option");
    opt.value = s.symbol;
    opt.textContent = `${s.symbol} — ${s.name}`;
    stockSelect.appendChild(opt);
  }

  for (const sec of data.sectors || []) {
    const opt = document.createElement("option");
    opt.value = sec;
    opt.textContent = sec;
    sectorSelect.appendChild(opt);
  }

  for (const bucket of data.market_cap_buckets || ["Large Cap", "Mid Cap", "Small Cap"]) {
    const opt = document.createElement("option");
    opt.value = bucket;
    opt.textContent = bucket;
    mcapSelect.appendChild(opt);
  }
}

async function runScan(refresh = false) {
  const params = filterParams({
    only_high_iv: "true",
    refresh: refresh ? "true" : "false",
  });
  $("#scannerMeta").textContent = refresh
    ? "Refreshing live NSE chains (Top 100)…"
    : "Loading live NSE scanner…";
  const data = await api(`/api/scan?${params}`);

  $("#statHigh").textContent = data.high_iv_count;
  $("#statMatched").textContent = data.matched;
  $("#statAvg").textContent = `${fmt(data.avg_iv, 1)}%`;

  const src = data.data_source || "demo";
  const liveN = data.live_count ?? 0;
  const demoN = data.demo_count ?? 0;
  const ts = data.timestamp ? ` · ${data.timestamp}` : "";
  const cacheNote = data.cached ? " (cached)" : "";
  $("#sourcePill").textContent =
    src.startsWith("nse")
      ? `Live NSE ${liveN}/100${cacheNote}`
      : "Demo scanner";
  $("#sourcePill").title = `Scanner: ${liveN} live NSE, ${demoN} fallback${ts}`;

  $("#scannerMeta").textContent =
    `${data.matched} high-IV names · ${liveN} live NSE / ${demoN} fallback · ` +
    `threshold ${data.threshold}% · sorted by ${data.sort_by || "best_iv"}${ts}`;

  const tbody = $("#scannerTable tbody");
  tbody.innerHTML = "";

  if (!data.rows.length) {
    tbody.innerHTML = `<tr class="empty"><td colspan="16">No names above IV filter. Lower Min IV or clear sector / market cap.</td></tr>`;
    return;
  }

  data.rows.forEach((r, i) => {
    const strike = r.best_side === "PE" ? r.otm_put_strike : r.otm_call_strike;
    const tr = document.createElement("tr");
    if (r.symbol === state.selectedSymbol) tr.classList.add("active");
    const expNote = r.expiry ? ` · ${r.expiry}` : "";
    const atrTitle = r.atr != null
      ? `21-day ATR ₹${fmt(r.atr, 2)} · avg daily range ${fmt(r.avg_daily_range_pct, 2)}%`
      : "ATR unavailable";
    tr.innerHTML = `
      <td class="mono">${i + 1}</td>
      <td><span class="sym">${r.symbol}</span></td>
      <td>${r.sector}</td>
      <td title="${r.market_cap_bucket || ''}"><span class="mono">${fmtMcap(r.market_cap_cr)}</span></td>
      <td class="mono">${fmt(r.spot, 2)}</td>
      <td>${ivBadge(r.atm_iv, r.iv_bucket)}${r.data_source === 'nse' ? '' : ' <span class="badge normal" title="Fallback estimate">est</span>'}</td>
      <td title="OTM call IV${expNote}">${ivBadge(r.ce_iv_otm, r.ce_iv_otm >= 40 ? 'elevated' : r.ce_iv_otm >= 25 ? 'high' : 'normal')}</td>
      <td title="OTM put IV${expNote}">${ivBadge(r.pe_iv_otm, r.pe_iv_otm >= 40 ? 'elevated' : r.pe_iv_otm >= 25 ? 'high' : 'normal')}</td>
      <td><span class="badge ${r.best_side.toLowerCase()}">${r.best_side}</span></td>
      <td title="${r.best_side} ${fmt(strike,0)}${expNote}">${ivBadge(r.best_iv, r.iv_bucket)}</td>
      <td class="mono">${fmt(strike, 0)}</td>
      <td class="mono">${fmt(r.best_premium, 2)}</td>
      <td class="mono">${fmt(r.premium_per_lot, 0)}</td>
      <td class="mono">${fmt(r.premium_yield_pct, 2)}</td>
      <td class="mono" title="${atrTitle}">${r.atr_pct != null ? fmt(r.atr_pct, 2) + '%' : '—'}</td>
      <td><button class="btn tiny" data-sym="${r.symbol}">Map</button></td>
    `;
    tr.querySelector("button").addEventListener("click", (e) => {
      e.stopPropagation();
      selectStock(r.symbol, true);
    });
    tr.addEventListener("click", () => selectStock(r.symbol, true));
    tbody.appendChild(tr);
  });
}

async function selectStock(symbol, loadChain = false) {
  state.selectedSymbol = symbol;
  $("#stockSelect").value = symbol;
  document.querySelectorAll("#scannerTable tbody tr").forEach((tr) => {
    tr.classList.toggle("active", tr.querySelector(".sym")?.textContent === symbol);
  });
  if (loadChain && symbol !== "ALL") {
    await runChain();
  }
}

function fillExpirySelect(expiries, preferred) {
  const sel = $("#expirySelect");
  const prev = preferred || sel.value || "ALL";
  sel.innerHTML = `<option value="ALL">All expiries</option>`;
  for (const e of expiries || []) {
    const opt = document.createElement("option");
    opt.value = e;
    opt.textContent = e;
    sel.appendChild(opt);
  }
  if ([...sel.options].some((o) => o.value === prev)) {
    sel.value = prev;
  } else if (expiries?.length) {
    sel.value = expiries[0];
  }
}

async function runChain() {
  const symbol = $("#stockSelect").value;
  if (!symbol || symbol === "ALL") {
    $("#detailMeta").textContent = "Choose a stock from the dropdown first.";
    return;
  }

  const expiryVal = $("#expirySelect").value;
  const params = new URLSearchParams({
    min_iv: String($("#minIv").value),
    side: $("#sideSelect").value,
    moneyness: $("#moneySelect").value,
    min_premium: String($("#minPrem").value || 0),
    max_distance_pct: String($("#maxDist").value || 10),
    live: "true",
  });
  if (expiryVal && expiryVal !== "ALL") {
    params.set("expiry", expiryVal);
  }

  $("#detailTitle").textContent = `${symbol} — high IV strikes`;
  $("#detailMeta").textContent = "Loading live NSE option chain…";

  const data = await api(`/api/chain/${encodeURIComponent(symbol)}?${params}`);
  state.selectedSymbol = symbol;

  fillExpirySelect(data.expiries || [], expiryVal);

  const isLive = data.source === "nse";
  $("#sourcePill").textContent = isLive
    ? `Live NSE · ${data.timestamp || "today"}`
    : "Calibrated demo (NSE blocked)";
  $("#sourcePill").title = isLive
    ? "Implied volatility & expiries from NSE option-chain-v3"
    : "NSE unreachable — demo IV with last known / estimated expiries";

  const sum = data.summary || {};
  const box = $("#detailSummary");
  box.hidden = false;
  box.innerHTML = `
    <div class="mini"><span>Spot</span><strong>${fmt(data.spot, 2)}</strong></div>
    <div class="mini"><span>Max IV</span><strong>${fmt(sum.max_iv, 1)}%</strong></div>
    <div class="mini"><span>Avg IV</span><strong>${fmt(sum.avg_iv, 1)}%</strong></div>
    <div class="mini"><span>High IV spots</span><strong>${sum.high_iv_spots ?? 0}</strong></div>
  `;
  const nearExp = (data.expiries && data.expiries[0]) || "—";
  const srcNote = isLive ? `NSE live · as of ${data.timestamp || "—"}` : "demo";
  $("#detailMeta").textContent = `${data.name} · near expiry ${nearExp} · lot ${data.lot_size} · ${sum.opportunities || 0} candidates · ${srcNote}`;

  const tbody = $("#oppTable tbody");
  tbody.innerHTML = "";

  if (!data.opportunities?.length) {
    tbody.innerHTML = `<tr class="empty"><td colspan="10">No high-IV strikes for current filters.</td></tr>`;
    return;
  }

  for (const o of data.opportunities.slice(0, 80)) {
    const tr = document.createElement("tr");
    const w = Math.max(8, Math.min(100, o.score));
    tr.innerHTML = `
      <td><span class="badge ${o.side.toLowerCase()}">${o.side}</span></td>
      <td class="mono">${fmt(o.strike, 0)}</td>
      <td>${o.expiry}</td>
      <td>${ivBadge(o.iv, o.iv_bucket)}</td>
      <td class="mono">${fmt(o.premium, 2)}</td>
      <td class="mono">${fmt(o.premium_per_lot, 0)}</td>
      <td class="mono">${fmt(o.distance_pct, 1)}</td>
      <td>${o.moneyness}</td>
      <td class="mono">${fmt(o.oi, 0)}</td>
      <td>
        <span class="score-bar mono">
          ${fmt(o.score, 0)}
          <i style="--w:${w}%"></i>
        </span>
      </td>
    `;
    tbody.appendChild(tr);
  }
}

async function downloadScanExcel() {
  // Export whatever the scanner filters currently show (full columns)
  const params = filterParams({
    only_high_iv: "true",
    complete: "false",
    live: "true",
  });
  $("#scannerMeta").textContent = "Preparing filtered market scanner Excel…";
  const url = `/api/export/scan.xlsx?${params}`;
  const res = await fetch(url);
  if (!res.ok) throw new Error(`Excel export failed (${res.status})`);
  const blob = await res.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `PremiaDesk_Filtered_Scanner_${new Date().toISOString().slice(0, 10)}.xlsx`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(a.href);
  $("#scannerMeta").textContent = `Filtered scanner Excel downloaded (${$("#statMatched").textContent || "—"} rows)`;
}

async function downloadChainExcel() {
  const symbol = $("#stockSelect").value;
  if (!symbol || symbol === "ALL") {
    alert("Select a stock first for strike-map Excel.");
    return;
  }
  const expiryVal = $("#expirySelect").value;
  const params = new URLSearchParams({
    min_iv: String($("#minIv").value),
    side: $("#sideSelect").value,
    moneyness: $("#moneySelect").value,
    min_premium: String($("#minPrem").value || 0),
    max_distance_pct: String($("#maxDist").value || 10),
    live: "true",
  });
  if (expiryVal && expiryVal !== "ALL") params.set("expiry", expiryVal);

  $("#detailMeta").textContent = "Preparing Excel…";
  const res = await fetch(`/api/export/chain/${encodeURIComponent(symbol)}.xlsx?${params}`);
  if (!res.ok) throw new Error(`Excel export failed (${res.status})`);
  const blob = await res.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `PremiaDesk_${symbol}_Strikes_${new Date().toISOString().slice(0, 10)}.xlsx`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(a.href);
  $("#detailMeta").textContent = `${symbol} Excel downloaded`;
}

async function sendEmailReport() {
  const to = window.prompt(
    "Send high-IV report to:",
    state.emailTo || "swapnildomde@gmail.com"
  );
  if (!to) return;

  $("#scannerMeta").textContent = `Emailing report to ${to}…`;
  const body = {
    to,
    min_iv: Number($("#minIv").value),
    sector: $("#sectorSelect").value,
    symbol: $("#stockSelect").value,
    side: $("#sideSelect").value,
    market_cap: $("#mcapSelect").value,
    min_price: Number($("#minPrice").value || 0),
    max_price: Number($("#maxPrice").value || 0),
    min_atr_pct: Number($("#minAtr").value || 0),
    max_atr_pct: Number($("#maxAtr").value || 0),
    sort_by: $("#sortSelect").value,
    only_high_iv: true,
  };

  const res = await fetch("/api/email/report", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json();
  if (!data.ok) {
    $("#scannerMeta").textContent = data.error || "Email failed";
    alert(
      (data.error || "Email failed") +
        "\n\nCreate a .env from .env.example with Gmail App Password:\n" +
        "SMTP_USER / SMTP_PASS / EMAIL_TO=swapnildomde@gmail.com"
    );
    return;
  }
  state.emailTo = to;
  $("#scannerMeta").textContent = `Report emailed to ${data.to}`;
}

function wire() {
  const iv = $("#minIv");
  const out = $("#minIvOut");
  iv.addEventListener("input", () => {
    out.textContent = iv.value;
    $("#thresholdPill").textContent = `IV ≥ ${iv.value}`;
  });

  $("#scanBtn").addEventListener("click", () => runScan(false).catch(showErr));
  const refreshBtn = $("#refreshLiveBtn");
  if (refreshBtn) {
    refreshBtn.addEventListener("click", () => runScan(true).catch(showErr));
  }
  $("#chainBtn").addEventListener("click", () => runChain().catch(showErr));
  $("#emailBtn").addEventListener("click", () => sendEmailReport().catch(showErr));
  $("#excelBtn").addEventListener("click", () => downloadScanExcel().catch(showErr));
  const emailPanel = $("#emailBtnPanel");
  if (emailPanel) {
    emailPanel.addEventListener("click", () => sendEmailReport().catch(showErr));
  }
  const excelPanel = $("#excelBtnPanel");
  if (excelPanel) {
    excelPanel.addEventListener("click", () => downloadScanExcel().catch(showErr));
  }
  const excelChain = $("#excelChainBtn");
  if (excelChain) {
    excelChain.addEventListener("click", () => downloadChainExcel().catch(showErr));
  }
  $("#stockSelect").addEventListener("change", (e) => {
    state.selectedSymbol = e.target.value;
    if (e.target.value !== "ALL") runChain().catch(showErr);
  });
  $("#sortSelect").addEventListener("change", () => runScan(false).catch(showErr));
  $("#mcapSelect").addEventListener("change", () => runScan(false).catch(showErr));
  $("#minPrice").addEventListener("change", () => runScan(false).catch(showErr));
  $("#maxPrice").addEventListener("change", () => runScan(false).catch(showErr));
  $("#minAtr").addEventListener("change", () => runScan(false).catch(showErr));
  $("#maxAtr").addEventListener("change", () => runScan(false).catch(showErr));
  $("#expirySelect").addEventListener("change", () => {
    if ($("#stockSelect").value !== "ALL") runChain().catch(showErr);
  });
}

function showErr(err) {
  console.error(err);
  $("#scannerMeta").textContent = `Error: ${err.message}`;
  $("#detailMeta").textContent = `Error: ${err.message}`;
}

async function boot() {
  wire();
  try {
    await loadUniverse();
    await runScan(false);
  } catch (err) {
    showErr(err);
  }
}

boot();

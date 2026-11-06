const $ = id => document.getElementById(id);
let last = null, timer = null, tradeOffset = 30, loadingOlder = false, historyRows = [], historyInitialized = false;

const s2 = sol => window.SOL_PRICE ? money(sol * window.SOL_PRICE) : "–";
const s2p = sol => window.SOL_PRICE ? money(sol * window.SOL_PRICE, true) : "–";

function ago(ts) {
  const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (s < 60) return s + "s ago";
  if (s < 3600) return Math.floor(s / 60) + "m ago";
  if (s < 86400) return Math.floor(s / 3600) + "h ago";
  return Math.floor(s / 86400) + "d ago";
}

function imgHTML(p) {
  return p.image && p.image.startsWith("https://")
    ? `<img src="${esc(p.image)}" alt="" loading="lazy">`
    : `<div class="ph">${esc((p.symbol || "?")[0])}</div>`;
}

function render() {
  if (!last || !window.ME) return;
  $("pfUser").textContent = window.ME.username;
  $("pfTotal").textContent = s2(last.total_sol);
  $("pfCash").textContent = s2(last.sol);
  const pnl = last.total_sol - last.start_sol;
  $("pfPnl").textContent = s2p(pnl);
  $("pfPnl").className = pnl >= 0 ? "up" : "dn";

  $("pfGrid").innerHTML = last.positions.length ? last.positions.map(p => {
    const cls = p.pnl_sol >= 0 ? "up" : "dn";
    const pct = (p.pnl_pct >= 0 ? "+" : "") + p.pnl_pct.toFixed(1) + "%";
    return `<div class="card" data-ca="${esc(p.ca)}">
      <div class="top">${imgHTML(p)}
        <div><div class="sym">${esc(p.symbol)}</div><div class="nm">${esc(compact(p.tokens))} tokens</div></div></div>
      <div class="mc">${s2(p.value_sol)}</div>
      <div class="row"><span>P&amp;L</span><span class="${cls}">${s2p(p.pnl_sol)} (${pct})</span></div>
    </div>`;
  }).join("") : '<div class="empty">No open positions yet. Find a coin on Discover and buy it!</div>';
  $("pfGrid").querySelectorAll("img").forEach(im => im.addEventListener("error", () => im.remove()));

  if (!historyInitialized) {
    historyRows = last.trades.slice();
    historyInitialized = true;
  } else {
    historyRows = last.trades.concat(historyRows.slice(30));
  }
  $("pfTrades").innerHTML = historyRows.length ? historyRows.map(tradeRow).join("") : '<div class="empty">No trades yet.</div>';
  tradeOffset = historyRows.length;
  $("tradeMoreWrap").hidden = !(last.has_more_trades || historyRows.length > last.trades.length);
}

function tradeRow(t) {
  if(t.side==='reward') return `<div class="tr reward-transaction"><span class="tag reward">REWARD</span><span><b>Daily leaderboard reward</b> <span class="mut">${esc(t.ca.replace('daily-reward:',''))}</span></span><span class="up">+${Number(t.sol||0).toFixed(2)} demo SOL</span><span class="tm mut">${ago(t.ts)}</span></div>`;
  return `<div class="tr">
    <span class="tag ${t.side}">${t.exit_reason ? esc(t.exit_reason) : (t.side === "buy" ? "BUY" : "SELL")}</span>
    <span><b>${esc(t.symbol)}</b> <span class="mut">${esc(compact(t.tokens))}</span></span>
    <span>${s2(t.sol)}${t.pnl_sol != null ? ` <span class="${t.pnl_sol >= 0 ? "up" : "dn"}">${s2p(t.pnl_sol)}</span>` : ""}</span>
    <span class="tm mut">${ago(t.ts)}</span>
    ${t.side === "sell" ? `<button class="mini pnl-download" type="button" data-trade="${esc(JSON.stringify(t))}">PNL card ↓</button>` : ""}
  </div>`;
}

async function loadOlderTrades() {
  if (loadingOlder) return;
  loadingOlder = true;
  const btn = $("tradeMore"); btn.disabled = true; btn.textContent = "Loading…";
  try {
    const r = await fetch(`/api/trades?offset=${tradeOffset}&limit=30`);
    if (!r.ok) throw new Error("history");
    const d = await r.json();
    historyRows.push(...(d.trades || []));
    $("pfTrades").innerHTML = historyRows.map(tradeRow).join("");
    tradeOffset = historyRows.length;
    $("tradeMoreWrap").hidden = !d.has_more;
  } catch (e) { toast("Couldn't load older trades. Try again."); }
  finally { loadingOlder = false; btn.disabled = false; btn.textContent = "Load older trades"; }
}

async function load() {
  try {
    const r = await fetch("/api/portfolio");
    if (r.status === 401) { start(); return; }
    last = await r.json();
    window.ME.sol = last.sol;
    paintBal();
    render();
  } catch (e) { /* try again on the next tick */ }
}

function start() {
  if (!window.ME) {
    $("pfLogin").hidden = false; $("pfMain").hidden = true;
    return;
  }
  $("pfLogin").hidden = true; $("pfMain").hidden = false;
  load();
  if (!timer) timer = setInterval(load, 8000);
}

$("pfTrades").addEventListener("click", e => {
  const b=e.target.closest(".pnl-download"); if(!b)return;
  try { window.downloadPnlCard(JSON.parse(b.dataset.trade)); } catch(err) { toast("Couldn't create that PNL card"); }
});

$("pfGrid").addEventListener("click", e => {
  const c = e.target.closest(".card[data-ca]");
  if (c) location.href = "/token/" + c.dataset.ca;
});
$("pfOpen").addEventListener("click", () => openAuth("login"));
$("tradeMore").addEventListener("click", loadOlderTrades);
$("pfLogout").addEventListener("click", async () => { await api("/api/logout"); location.reload(); });
document.addEventListener("me", start);
document.addEventListener("solprice", render);
document.addEventListener("curchange", render);
document.addEventListener("riskexit", () => { historyInitialized = false; load(); });
if (window.ME_LOADED) start();

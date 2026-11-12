const $ = id => document.getElementById(id);
let socketReloadTimer = 0;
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
  $("pfTotal").textContent = s2(last.total_sol) + (last.valuation_complete === false ? " · partial" : "");
  const valuationNote=$("pfValuationNote");
  if(valuationNote){valuationNote.hidden=last.valuation_complete!==false;valuationNote.textContent=`${Number(last.unpriced_positions||0)} position${Number(last.unpriced_positions||0)===1?' is':'s are'} not included in this total because a current quote is unavailable.`;}
  $("pfCash").textContent = s2(last.sol);
  const pnl = last.total_sol - last.start_sol;
  $("pfPnl").textContent = s2p(pnl);
  $("pfPnl").className = pnl >= 0 ? "up" : "dn";

  $("pfGrid").innerHTML = last.positions.length ? last.positions.map(p => {
    const priced = p.value_usd != null && p.pnl_usd != null;
    const cls = !priced ? "mut" : (p.pnl_usd >= 0 ? "up" : "dn");
    const pct = priced && p.pnl_pct != null ? ` (${p.pnl_pct >= 0 ? "+" : ""}${Number(p.pnl_pct).toFixed(1)}%)` : "";
    const capLabel = p.market_cap_type === "MC" ? "Market cap" : p.market_cap_type === "FDV (est.)" ? "FDV (est.)" : "Market cap unavailable";
    const age = p.data_age_seconds == null ? "age unavailable" : `${Math.max(0, Math.floor(p.data_age_seconds))}s since received`;
    const updated = p.source_updated_at ? `${ago(p.source_updated_at)} · ${age}` : `${age} · provider time unavailable`;
    return `<div class="card portfolio-position-card" data-ca="${esc(p.ca)}">
      <div class="top">${imgHTML(p)}
        <div><div class="sym">${esc(p.symbol)}</div><div class="nm">${esc(compact(p.tokens))} tokens</div></div></div>
      <div class="mc">${p.value_usd != null ? money(p.value_usd) : "Value unavailable"}</div>
      <div class="row"><span>Current price</span><b>${p.price != null ? money(p.price) : "Unavailable"}</b></div>
      <div class="row"><span>Entry price</span><b>${p.entry_price_usd != null ? money(p.entry_price_usd) : "Unavailable"}</b></div>
      <div class="row"><span>${capLabel}</span><b>${p.market_cap != null ? "$" + compact(p.market_cap) : "Unavailable"}</b></div>
      <div class="row"><span>Entry market cap</span><b>${p.entry_market_cap != null ? "$" + compact(p.entry_market_cap) : "Unavailable"}</b></div>
      <div class="row"><span>Unrealized P&amp;L</span><span class="${cls}">${priced ? money(p.pnl_usd, true)+pct : "Unavailable"}</span></div>
      <small class="position-freshness">${esc(String(p.status || "unavailable").toUpperCase())} · ${esc(p.source || "source unavailable")} · ${esc(updated)}</small>
    </div>`;
  }).join("") : '<div class="empty">No open positions yet. Find a coin on Discover and buy it!</div>';
  $("pfGrid").querySelectorAll("img").forEach(im => im.addEventListener("error", () => im.remove()));
  if (typeof refreshCardMarketCaps === "function") refreshCardMarketCaps();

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
  if (t.side === 'tip_sent' || t.side === 'tip_received') {
    const sent = t.side === 'tip_sent';
    const other = String(t.symbol || '@trader').replace(/^@/, '');
    const amount = Number(t.sol || t.tokens || 0);
    const amountText = amount.toFixed(6).replace(/0+$/, '').replace(/\.$/, '');
    const quote = Number(t.sol_price || 0);
    const usdText = quote > 0 ? ` <small class="tip-ledger-usd">≈ ${new Intl.NumberFormat('en-US',{style:'currency',currency:'USD',maximumFractionDigits:2}).format(amount * quote)}</small>` : '';
    const noteText = String(t.note || '').trim();
    const noteHTML = noteText ? `<small class="tip-ledger-note">“${esc(noteText)}”</small>` : `<small class="tip-ledger-note">Community demo transfer</small>`;
    return `<div class="tr tip-transaction ${sent ? 'tip-out' : 'tip-in'}">
      <span class="tag ${sent ? 'tip-sent' : 'tip-received'}">${sent ? 'TIP SENT' : 'TIP RECEIVED'}</span>
      <span><b>${sent ? 'Tipped' : 'Received from'} @${esc(other)}</b>${noteHTML}</span>
      <span class="${sent ? 'dn' : 'up'}">${sent ? '−' : '+'}${amountText} demo SOL${usdText}${sent && Number(t.fee_usd)>0 ? `<small class="tip-ledger-usd">+$${Number(t.fee_usd).toFixed(2)} fee</small>` : ''}</span>
      <span class="tm mut">${ago(t.ts)}</span>
    </div>`;
  }
  if(t.side==='reward') {
    const day=String(t.ca||'').replace(/^daily-reward:/,'');
    return `<button class="tr reward-transaction" type="button" data-reward-day="${esc(day)}" aria-label="Show reward celebration for ${esc(day)}"><span class="tag reward">REWARD</span><span><b>Daily leaderboard reward</b> <span class="mut">${esc(day)}</span><small class="reward-reopen-hint">View celebration again</small></span><span class="up">+${Number(t.sol||0).toFixed(2)} demo SOL</span><span class="tm mut">${ago(t.ts)}</span></button>`;
  }
  if (t.side === 'cleanup') {
    const names = String(t.note || '').trim();
    const n = Math.round(Number(t.tokens || 0));
    const fee = Number(t.fee_usd) > 0 ? Number(t.fee_usd) : 1;
    return `<div class="tr cleanup-transaction"><span class="tag cleanup">CLEANUP</span><span><b>Cleaned ${n} ${n === 1 ? 'token' : 'tokens'}</b><small>${esc(names)}</small></span><span class="dn">−$${fee.toFixed(2)} demo fee<small class="tip-ledger-usd">≈ ${Number(t.fee_sol || t.sol || 0).toFixed(6).replace(/0+$/, '').replace(/\.$/, '')} SOL</small></span><span class="tm mut">${ago(t.ts)}</span></div>`;
  }
  return `<div class="tr">
    <span class="tag ${t.side}">${t.exit_reason ? esc(t.exit_reason) : (t.side === "buy" ? "BUY" : "SELL")}</span>
    <span><b>${esc(t.symbol)}</b> <span class="mut">${esc(compact(t.tokens))}</span></span>
    <span>${s2(t.sol)}${Number(t.fee_usd)>0 ? `<small class="tip-ledger-usd">$${Number(t.fee_usd).toFixed(2)} fee</small>` : ""}${t.pnl_sol != null ? ` <span class="${t.pnl_sol >= 0 ? "up" : "dn"}">${s2p(t.pnl_sol)}</span>` : ""}</span>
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
  if (window.io && !window.__portfolioSocket) {
    const socket = window.io({ transports: ["websocket", "polling"], reconnection: true, reconnectionDelayMax: 5000 });
    window.__portfolioSocket = socket;
    socket.on("connect", load);
    socket.on("position_tick", () => {
      clearTimeout(socketReloadTimer);
      socketReloadTimer = setTimeout(load, 350);
    });
  }
}

$("pfTrades").addEventListener("click", e => {
  const reward=e.target.closest(".reward-transaction[data-reward-day]");
  if(reward){openRewardCelebration(reward.dataset.rewardDay,reward);return;}
  const b=e.target.closest(".pnl-download"); if(!b)return;
  try { window.downloadPnlCard(JSON.parse(b.dataset.trade)); } catch(err) { toast("Couldn't create that PNL card"); }
});

async function openRewardCelebration(day,row) {
  if(!/^\d{4}-\d{2}-\d{2}$/.test(day||"")){toast("Reward details are unavailable");return;}
  row.disabled=true;
  try {
    const response=await fetch(`/api/rewards/day/${encodeURIComponent(day)}`,{cache:"no-store"});
    const data=await response.json();
    if(!response.ok)throw new Error(data.error||"Reward details unavailable");
    if(!Array.isArray(data.rewards)||!data.rewards.length){toast("No reward details were found for that day");return;}
    window.showRewardCelebration(data.rewards,{replay:true});
  } catch(error) { toast(error.message||"Couldn't open that reward celebration"); }
  finally { row.disabled=false; }
}

$("pfGrid").addEventListener("click", e => {
  const c = e.target.closest(".card[data-ca]");
  if (c) location.href = "/token/" + c.dataset.ca;
});
$("pfOpen").addEventListener("click", () => openAuth("login"));
$("tradeMore").addEventListener("click", loadOlderTrades);
$("pfLogout").addEventListener("click", () => window.logoutAndRedirect($("pfLogout")));
document.addEventListener("me", start);
document.addEventListener("solprice", render);
document.addEventListener("curchange", render);
document.addEventListener("riskexit", () => { historyInitialized = false; load(); });
document.addEventListener("demo-tip-sent", () => { historyInitialized = false; load(); });
if (window.ME_LOADED) start();

// A finished cleanup changes holdings, cash and history: refresh right away.
document.addEventListener('cleanup-done', () => { load(); });

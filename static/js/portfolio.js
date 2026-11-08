const $ = id => document.getElementById(id);
let last = null, timer = null, tradeOffset = 30, loadingOlder = false, historyRows = [], historyInitialized = false;

const s2 = sol => window.SOL_PRICE ? money(sol * window.SOL_PRICE)
  : (Number.isFinite(Number(sol)) ? `${Number(sol).toFixed(4)} SOL` : "–");
const s2p = sol => window.SOL_PRICE ? money(sol * window.SOL_PRICE, true)
  : (Number.isFinite(Number(sol)) ? `${Number(sol) >= 0 ? "+" : ""}${Number(sol).toFixed(4)} SOL` : "–");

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
  if(valuationNote){valuationNote.hidden=last.valuation_complete!==false;valuationNote.textContent=`${Number(last.unpriced_positions||0)} position${Number(last.unpriced_positions||0)===1?' is':'s are'} not included because the token quote is delayed, stale or unavailable, or the SOL/USD conversion reference is not current.`;}
  $("pfCash").textContent = s2(last.sol);
  const pnl = last.total_sol - last.start_sol;
  $("pfPnl").textContent = s2p(pnl);
  $("pfPnl").className = pnl >= 0 ? "up" : "dn";

  $("pfGrid").innerHTML = last.positions.length ? last.positions.map(p => {
    const priced = p.value_usd != null && p.pnl_usd != null;
    const pnlUsd = Number(p.pnl_usd);
    const cls = !priced ? "mut" : (pnlUsd >= 0 ? "up" : "dn");
    const pct = priced && p.pnl_pct != null ? ` (${p.pnl_pct >= 0 ? "+" : ""}${Number(p.pnl_pct).toFixed(1)}%)` : "";
    const positionValue = priced ? money(p.value_usd) : (p.value_sol != null ? s2(p.value_sol) : "Value unavailable");
    const positionPnl = priced ? money(p.pnl_usd, true) : "Current mark unavailable";
    const state = String(p.valuation_status || "unavailable").toUpperCase();
    const source = [String(p.source || "unknown").toUpperCase(),
      p.sol_reference_status === "stale" ? "SOL/USD STALE" : ""].filter(Boolean).join(" · ");
    const tokenAge = p.source_age_seconds != null && Number.isFinite(Number(p.source_age_seconds))
      ? `${Math.floor(Number(p.source_age_seconds))}s token-source age` : "token age unknown";
    const solAge = p.sol_source_age_seconds != null && Number.isFinite(Number(p.sol_source_age_seconds))
      ? `${Math.floor(Number(p.sol_source_age_seconds))}s SOL-source age` : "SOL age unknown";
    const age = tokenAge + " · " + solAge;
    const price = Number(p.price_usd) > 0 ? `$${Number(p.price_usd).toPrecision(5)}` : "N/A";
    const entryPrice = Number(p.tokens) > 0 && Number(p.cost_usd) > 0
      ? `$${(Number(p.cost_usd) / Number(p.tokens)).toPrecision(5)}` : "N/A";
    const mcProvider = p.market_cap_source || "DexScreener";
    const currentMcValue = Number(p.market_cap) > 0 ? `$${compact(p.market_cap)} · ${mcProvider}`
      : (Number(p.fdv) > 0 ? `FDV (est.) $${compact(p.fdv)}` : "MC unavailable");
    const marketAge = p.data_age_seconds != null && Number.isFinite(Number(p.data_age_seconds))
      ? ` · observed ${Math.floor(Number(p.data_age_seconds))}s ago` : "";
    const currentMc = currentMcValue + marketAge;
    const sourceTime = Number(p.source_updated_at) > 0
      ? new Date(Number(p.source_updated_at) * 1000).toLocaleTimeString() : "time unavailable";
    return `<div class="card portfolio-position-card" data-ca="${esc(p.ca)}">
      <div class="top">${imgHTML(p)}
        <div><div class="sym">${esc(p.symbol)}</div><div class="nm">${esc(p.name || "")}</div><div class="nm">${esc(compact(p.tokens))} tokens</div></div></div>
      <div class="mc">${positionValue}</div>
      <div class="row"><span>Entry price</span><b>${entryPrice}</b></div>
      <div class="row"><span>Token price</span><b>${price}</b></div>
      <div class="row"><span>Market cap / FDV</span><b class="card-live-mcap">${currentMc}</b></div>
      <div class="row"><span>P&amp;L · ${state}</span><span class="${cls}">${positionPnl}${priced ? pct : ""}</span></div>
      <div class="row"><span>Data source</span><b title="${esc(source)} · ${esc(age)} · ${esc(sourceTime)}">${esc(source)} · ${esc(age)} · ${esc(sourceTime)}</b></div>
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

const $ = id => document.getElementById(id);
const ca = $("tk").dataset.ca;

// Navigate back to the page the user actually came from; use Discover only for direct visits.
document.querySelectorAll(".back").forEach(back => {
  back.addEventListener("click", e => {
    let sameOrigin = false;
    try { sameOrigin = !!document.referrer && new URL(document.referrer).origin === location.origin; } catch (_) {}
    if (sameOrigin && history.length > 1) { e.preventDefault(); history.back(); }
  });
});

let T = null;            // latest token data from the server
const quoteStartedAt = performance.now();
let quoteFailureAt = 0; // client timestamp after which an older cached snapshot is not accepted
let tf = "h1";           // selected timeframe for the stats
let mode = "buy";        // "buy" or "sell"
let lastPair = null, lastPrice = null, lastMcap = null, busy = false;

let chartMode = "live", pro = null, myTrades = [];
let activeDemoQuote = null;
let HOLD = 0, POS = null;   // POS = {tokens, cost_sol, cost_usd} of the logged-in user
let chartLoadTimer = 0;
let lastKnownMcap = null;
let lastKnownPoolPrice = null;

function rememberPoolPrice(snapshot) {
  const value = Number(snapshot && snapshot.price);
  const pair = String(snapshot && snapshot.pair || "");
  if (!(Number.isFinite(value) && value > 0) || !pair) return;
  const quoteTs = Number(snapshot.quote_ts || snapshot.ts || snapshot._ts || Date.now() / 1000);
  const providerAge = Number(snapshot.provider_price_age_ms);
  const providerTs = Number(snapshot.price_ts);
  const checkedAt = Number.isFinite(providerTs) && providerTs > 0 ? providerTs
    : Number.isFinite(providerAge) && providerAge >= 0 ? quoteTs - providerAge / 1000 : quoteTs;
  if (lastKnownPoolPrice && lastKnownPoolPrice.pair !== pair) lastKnownPoolPrice = null;
  if (!lastKnownPoolPrice || checkedAt >= lastKnownPoolPrice.checkedAt) {
    lastKnownPoolPrice = { value, pair, checkedAt,
      source: snapshot.data_source || snapshot.quote_source || "Selected pool" };
  }
}

function poolPriceView() {
  if (T) rememberPoolPrice(T);
  if (T && Number(T.price) > 0 && !T.quote_stale) {
    const checkedAt = lastKnownPoolPrice && lastKnownPoolPrice.pair === String(T.pair || "")
      ? lastKnownPoolPrice.checkedAt : 0;
    return { value: Number(T.price), stale: false,
      source: T.data_source || T.quote_source || "Selected pool",
      age: checkedAt > 0 ? Math.max(0, Date.now() / 1000 - checkedAt) : 0 };
  }
  if (lastKnownPoolPrice && (!T || !T.pair || lastKnownPoolPrice.pair === String(T.pair))) {
    return { value: lastKnownPoolPrice.value, stale: true, source: lastKnownPoolPrice.source,
      age: lastKnownPoolPrice.checkedAt > 0
        ? Math.max(0, Date.now() / 1000 - lastKnownPoolPrice.checkedAt) : null };
  }
  return null;
}

function rememberMarketCap(snapshot) {
  const value = Number(snapshot && snapshot.mcap);
  if (!(Number.isFinite(value) && value > 0)) return;
  const pair = String(snapshot.pair || "");
  const checkedAt = Number(snapshot.market_checked_at || (snapshot.mcap_source ? snapshot.quote_ts : 0) || 0);
  if (!lastKnownMcap || lastKnownMcap.pair !== pair || checkedAt >= lastKnownMcap.checkedAt) {
    lastKnownMcap = { value, pair, checkedAt, source: snapshot.mcap_source || snapshot.market_source || snapshot.source || "Market-data provider" };
  }
}

function marketSnapshotAge() {
  if (!T) return null;
  const now = Date.now() / 1000;
  const checkedAt = Number(T.market_checked_at || (T.market_source ? T.quote_ts : 0) || 0);
  if (checkedAt > 0) return Math.max(0, now - checkedAt);
  const poolAge = Number(T.provider_price_age_ms);
  return Number.isFinite(poolAge) ? Math.max(0, poolAge / 1000) : null;
}

function marketSnapshotCurrent() {
  const age = marketSnapshotAge();
  return age != null && age <= 60;
}

function marketCapView() {
  if (T) rememberMarketCap(T);
  const marketAge = marketSnapshotAge();
  if (T && Number(T.mcap) > 0 && marketAge != null && marketAge <= 120) {
    return { value: Number(T.mcap), stale: false, source: T.mcap_source || T.market_source || "Market-data provider", age: marketAge };
  }
  if (lastKnownMcap && (!T || !T.pair || lastKnownMcap.pair === String(T.pair))) {
    return { value: lastKnownMcap.value, stale: true, source: lastKnownMcap.source,
      age: lastKnownMcap.checkedAt > 0 ? Math.max(0, Date.now() / 1000 - lastKnownMcap.checkedAt) : null };
  }
  return null;
}

function marketCapText() {
  const view = marketCapView();
  return view ? "$" + compact(view.value) + (view.stale ? " · STALE" : "") : "N/A";
}

function marketCapTitle() {
  const view = marketCapView();
  return view ? (view.stale ? "Last reported market cap · stale · " : "Market cap · ") +
    view.source + (view.age == null ? " · age unknown" : " · checked " + Math.floor(view.age) + "s ago")
    : "Market cap unavailable";
}

function showChartLoading(title, note) {
  $("tkLoadTitle").textContent = title;
  $("tkLoadNote").textContent = note;
  $("tkLoading").classList.remove("is-error");
  $("tkLoading").hidden = false;
}
function showChartError(title, note) {
  $("tkLoadTitle").textContent = title;
  $("tkLoadNote").textContent = note;
  $("tkLoading").classList.add("is-error");
  $("tkLoading").hidden = false;
}
function finishChartLoading() {
  clearTimeout(chartLoadTimer);
  $("tkLoading").hidden = true;
}

// Manual refresh updates every quote-dependent panel from the same exact pool.
let mcRefreshBusy = false;
function markQuoteUnavailable(message) {
  quoteFailureAt = Date.now() / 1000;
  if (T) {
    rememberMarketCap(T);
    rememberPoolPrice(T);
    // Stop treating the last quote as current or tradable. The UI can keep a
    // separately timestamped market cap, clearly marked stale.
    T = { ...T, quote_stale:true, quote_executable:false, quote_error:message || "Quote unavailable" };
  }
  $("tkErr").textContent = message || "The selected-pool market feed is stale. Values show their own source age; request a Jupiter indicative quote to see whether this demo order is available.";
  if (T) render();
  renderPosition();
  updateTrade();
}
function paintFreshQuote(d) {
  if (!T || !d || d.pair !== T.pair || !(Number(d.price) > 0)
      || !(Number(d.liq) > 0)) return false;
  quoteFailureAt = 0;
  const oldPair = T.pair;
  if (d.pair && d.pair !== oldPair) lastKnownMcap = null;
  T = { ...T, ...d, quote_stale:!!d.quote_stale, quote_executable:d.quote_executable === true,
        _ts:Number(d.ts || Date.now()/1000), ts:Number(d.ts || Date.now()/1000),
        quote_age_ms:Number(d.quote_age_ms || 0) };
  rememberMarketCap(T);
  rememberPoolPrice(T);
  if (T.pair && T.pair !== oldPair) lastPair = null;
  lastPrice = T.price;
  lastMcap = T.mcap;
  $("tkErr").textContent = "";
  render();
  if (window.ME) loadHolding();
  return true;
}
$("tkMcRefresh").addEventListener("click", async () => {
  if (mcRefreshBusy) return;
  if (!T || !T.pair) { toast("Wait for the token's market pool to load, then try again."); return; }
  mcRefreshBusy = true;
  const btn = $("tkMcRefresh");
  btn.disabled = true; btn.classList.remove("is-fresh");
  btn.querySelector("span").textContent = "…";
  try {
    // Refresh price/liquidity from the exact selected pool; MC is not supplied by DexPaprika.
    const params = new URLSearchParams({ pair: T.pair, _: String(Date.now()) });
    const r = await fetch("/api/mcap/" + encodeURIComponent(ca) + "/refresh?" + params.toString(), {
      cache: "no-store",
      headers: { "Cache-Control": "no-cache", "Pragma": "no-cache" }
    });
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || "Current quote unavailable");
    if (!paintFreshQuote(d)) throw new Error("The provider did not return a usable price and liquidity quote.");
    btn.classList.add("is-fresh");
    const updatedAt = new Date(Number(d.ts || Date.now() / 1000) * 1000).toLocaleTimeString();
    btn.title = "Exact chart pool checked at " + updatedAt;
    toast(d.quote_executable === true ? "Current pool quote refreshed" : "Display snapshot refreshed; request a Jupiter quote to check a demo order");
  } catch (e) {
    markQuoteUnavailable(e.message || "Could not refresh the current pool quote. Previous values are no longer marked current.");
    toast(e.message || "Could not refresh current quote");
  }
  finally { btn.disabled = false; btn.querySelector("span").textContent = "↻"; mcRefreshBusy = false; }
});

// Community list: public demo holders plus accounts who opted into watching this token.
let communityBusy = false;
function memberMarkup(member) {
  const name = esc(member.display_name || member.username || "Trader");
  const handle = esc(member.username || "");
  const online = !!member.online;
  const avatar = member.avatar && String(member.avatar).startsWith("/")
    ? `<img src="${esc(member.avatar)}" alt="" loading="lazy">`
    : `<span>${esc(name.slice(0,1).toUpperCase())}</span>`;
  const last = online ? "Online now" : member.last_seen ? "Last seen " + timeAgo(member.last_seen) : "Offline";
  const holding = member.tokens_held != null
    ? `<small class="tk-community-holding">Holding ${compact(Number(member.tokens_held))} tokens</small>` : "";
  const pnl = (member.valuation_status === "latest_indexed" || member.valuation_status === "live") && member.pnl_usd != null
    ? `<small class="tk-community-pnl ${Number(member.pnl_usd)>=0?'up':'dn'}">${money(Number(member.pnl_usd), true)} · ${Number(member.pnl_pct||0)>=0?'+':''}${Number(member.pnl_pct||0).toFixed(1)}%</small>`
    : (member.tokens_held != null ? `<small class="tk-community-pnl unavailable">Current value unavailable</small>` : "");
  return `<a class="tk-community-member" href="/profile/${encodeURIComponent(handle)}"><span class="tk-community-avatar">${avatar}<i class="${online?'on':''}" aria-hidden="true"></i></span><span class="tk-community-copy"><b>${name}</b><small>@${handle} · ${last}</small>${holding}${pnl}</span></a>`;
}
function timeAgo(ts) {
  const secs = Math.max(0, Math.floor(Date.now()/1000 - Number(ts || 0)));
  return secs < 60 ? "just now" : secs < 3600 ? Math.floor(secs/60)+"m ago" : secs < 86400 ? Math.floor(secs/3600)+"h ago" : Math.floor(secs/86400)+"d ago";
}
async function loadTokenCommunity() {
  if (communityBusy || document.visibilityState === "hidden") return;
  communityBusy = true;
  try {
    const r = await fetch("/api/token/" + encodeURIComponent(ca) + "/community", { cache: "no-store" });
    if (!r.ok) throw new Error("Community list unavailable");
    const d = await r.json();
    $("tkHolderCount").textContent = Number(d.holding_count || 0).toLocaleString();
    $("tkInterestedCount").textContent = Number(d.interested_count || 0).toLocaleString();
    $("tkHolders").innerHTML = d.holders?.length ? d.holders.map(memberMarkup).join("") : '<span class="tk-community-empty">No demo holders yet.</span>';
    $("tkInterested").innerHTML = d.interested?.length ? d.interested.map(memberMarkup).join("") : '<span class="tk-community-empty">No one has marked interest yet.</span>';
    $("tkInterestBtn").setAttribute("aria-pressed", String(!!d.me_interested));
    $("tkInterestBtn").textContent = d.me_interested ? "✓ Watching this token" : "＋ I'm interested";
    $("tkCommunityUpdated").textContent = "Updated " + new Date((d.sampled_at || Date.now()/1000)*1000).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit"});
  } catch (_) {
    $("tkCommunityUpdated").textContent = "Community data temporarily unavailable";
  } finally { communityBusy = false; }
}
$("tkInterestBtn").addEventListener("click", async () => {
  if (!window.ME) { openAuth("login"); return; }
  const btn = $("tkInterestBtn");
  const interested = btn.getAttribute("aria-pressed") !== "true";
  btn.disabled = true;
  try {
    const result = await api("/api/token/" + encodeURIComponent(ca) + "/interest", { interested });
    if (!result.ok) throw new Error(result.data.error || "Could not update interest");
    await loadTokenCommunity();
  } catch (e) { toast(e.message || "Could not update interest"); }
  finally { btn.disabled = false; }
});
loadTokenCommunity();
setInterval(loadTokenCommunity, 30000);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") loadTokenCommunity(); });

// ---------- live data (refreshes every 2 seconds) ----------
async function poll() {
  let nextDelay = 5000;
  try {
    // One shared quote stream drives the screen; trading separately fetches an uncached server quote.
    const r = await fetch("/api/token/" + encodeURIComponent(ca), { cache: "no-store" });
    const d = await r.json();
    if (d.loading && !T) {
      nextDelay = Math.max(1200, Math.min(5000, Number(d.retry_after_ms) || 2500));
      const waited = (performance.now() - quoteStartedAt) / 1000;
      showChartLoading(waited > 8 ? "Still waiting for a market quote" : "Connecting to live market data", waited > 8
      ? "The provider is taking longer than usual. Market values stay marked by age; a Jupiter indicative order quote is checked separately."
        : "The chart, quote and token details will appear as soon as the selected pool responds.");
      $("tkErr").textContent = "";
    } else if (!r.ok) {
      nextDelay = Math.max(1500, Math.min(8000, Number(d.retry_after_ms) || 4000));
      if (T) markQuoteUnavailable(d.error || "The selected-pool feed could not be confirmed. Market values stay marked by age; Jupiter order quotes are checked separately.");
      else if (r.status === 404) showChartError("Token pool not found", d.error || "No indexed Solana pool was found for this address.");
      else showChartLoading("Market data is temporarily unavailable", d.error || "We will retry automatically as the live feed reconnects.");
    } else {
      const incomingTs = Number(d.ts || 0);
      const newerThanFailure = !quoteFailureAt || incomingTs > quoteFailureAt;
      const samePool = !T || !T.pair || !d.pair || T.pair === d.pair;
      const newerThanView = !T || !samePool || incomingTs > Number(T._ts || 0)
        || (!!d.quote_stale !== !!T.quote_stale && incomingTs >= Number(T._ts || 0));
      // Do not let a stale server cache repaint an old quote immediately after a failed refresh.
      if ((d.quote_stale || newerThanFailure) && newerThanView) {
        if (T && T.pair && d.pair && T.pair !== d.pair) {
          lastKnownMcap = null;
          lastKnownPoolPrice = null;
        }
        T = { ...d, _ts: incomingTs || Date.now() / 1000 };
        rememberMarketCap(T);
        rememberPoolPrice(T);
        if (!d.quote_stale) quoteFailureAt = 0;
        $("tkErr").textContent = d.quote_stale
          ? "The selected-pool price feed is stale. The last observation stays visible; request a fresh indicative quote to check this simulated order."
          : d.status === "fallback"
            ? "Showing a recent display-only snapshot from this exact pool. It cannot authorize an order; request a fresh indicative quote for the simulation."
            : !d.quote_executable
              ? "The selected pool is not reporting a current price. Market actions stay paused until a fresh indicative quote is available."
              : "";
        render();
      }
    }
  } catch (e) {
    // Fail closed: a network failure must not leave a stale number looking current.
    if (T) markQuoteUnavailable("The selected-pool feed could not be confirmed. Market values retain their own source age; request a Jupiter indicative quote to check the demo order.");
    else if ((performance.now() - quoteStartedAt) / 1000 > 12) {
      showChartLoading("Waiting for the market feed", "The app will keep retrying. You can also return to Discover while the connection recovers.");
    }
  }
  setTimeout(poll, document.visibilityState === "visible" ? nextDelay : 20000);
}

function pct(v) {
  if (v == null) return { txt: "–", cls: "" };
  return { txt: (v >= 0 ? "+" : "") + v.toFixed(2) + "%", cls: v >= 0 ? "up" : "dn" };
}

function renderSnapshot() {
  if (!T) return;
  $("snapMc").textContent = marketCapText();
  $("snapMc").title = marketCapTitle();
  $("snapLiq").textContent = marketSnapshotCurrent() && T.liq != null ? "$" + compact(T.liq) : "N/A";
  const liqSource = $("snapLiqSource");
  if (liqSource) liqSource.textContent = T.liq_source ? T.liq_source.toUpperCase() : "NOT REPORTED";
  $("snapVol").textContent = marketSnapshotCurrent() && T.vol && T.vol.h24 != null ? "$" + compact(T.vol.h24) : "–";
  const ch = marketSnapshotCurrent() ? pct((T.chg || {}).h24) : {txt:"–",cls:""};
  $("snapChg").textContent = ch.txt;
  $("snapChg").className = "snap-value " + ch.cls;
}

function render() {
  // header
  document.title = T.symbol + " · SOL Demo";
  $("tkSym").textContent = T.name || T.symbol;
  $("tkName").textContent = T.ca.slice(0, 4) + "…" + T.ca.slice(-4) + "  ⧉";
  if (!$("tkImg").dataset.done) {
    $("tkImg").dataset.done = "1";
    if (T.image && T.image.startsWith("https://")) {
      const im = document.createElement("img");
      im.className = "avatar"; im.src = T.image; im.alt = "";
      im.onerror = () => { $("tkImg").innerHTML = '<div class="avatar">' + esc(T.symbol[0]) + "</div>"; };
      $("tkImg").appendChild(im);
    } else {
      $("tkImg").innerHTML = '<div class="avatar">' + esc(T.symbol[0]) + "</div>";
    }
  }

  // Keep the last selected-pool observation visible when the provider is delayed.
  // A stale display value is explicitly labelled and remains non-executable.
  const priceView = poolPriceView();
  $("tkPrice").textContent = priceView
    ? fmtPrice(priceView.value) + (priceView.stale ? " · STALE" : "") : "—";
  $("tkPrice").title = priceView
    ? (priceView.stale ? "Last observed pool price · stale · " : "Current selected-pool price · ")
      + priceView.source + (priceView.age == null ? " · age unknown" : " · last source update " + Math.floor(priceView.age) + "s ago")
      + (priceView.stale ? " · display only, not tradable" : "")
    : "Selected-pool price is not available";
  const pe = $("tkMc");
  pe.textContent = marketCapText() === "N/A" ? "— MC" : marketCapText() + " MC";
  pe.title = marketCapTitle();
  if (lastPrice != null && T.price != null && T.price !== lastPrice) {
    const direction = T.price > lastPrice ? "quote-up" : "quote-down";
    const priceEl = $("tkPrice");
    priceEl.classList.remove("quote-up", "quote-down"); void priceEl.offsetWidth; priceEl.classList.add(direction);
  }
  if (lastMcap != null && T.mcap != null && T.mcap !== lastMcap) {
    const direction = T.mcap > lastMcap ? "quote-up" : "quote-down";
    pe.classList.remove("quote-up", "quote-down"); void pe.offsetWidth; pe.classList.add(direction);
  }
  lastPrice = T.price;
  lastMcap = T.mcap;
  const source = String(T.data_source || T.quote_source || "DexPaprika").toUpperCase();
  const observedAge = T.provider_price_age_ms == null ? NaN : Number(T.provider_price_age_ms);
  const ageLabel = Number.isFinite(observedAge) ? " · POOL UPDATE " + Math.max(0, Math.floor(observedAge / 1000)) + "s AGO" : "";
  const snapshotAge = Number(T.quote_age_ms);
  const fallbackLabel = T.status === "fallback"
    ? "DEXSCREENER FALLBACK" + (Number.isFinite(snapshotAge) ? " · FETCHED " + Math.max(0, Math.floor(snapshotAge / 1000)) + "s AGO" : "")
    : source + " EXACT-POOL SNAPSHOT" + ageLabel;
  const staleAgeLabel = T.status === "fallback" && Number.isFinite(snapshotAge)
    ? "LAST FETCH " + Math.max(0, Math.floor(snapshotAge / 1000)) + "s AGO"
    : "LAST SOURCE UPDATE " + (Number.isFinite(observedAge) ? Math.max(0, Math.floor(observedAge / 1000)) + "s AGO" : "UNKNOWN");
  $("quoteSource").textContent = T.quote_stale
    ? "FEED STALE · " + staleAgeLabel
    : T.data_status === "delayed" ? "DELAYED · " + fallbackLabel : fallbackLabel;
  $("quoteSource").classList.toggle("delayed", !!T.quote_stale || T.status === "fallback");
  $("quoteSource").title = T.status === "fallback"
    ? source + " does not provide a pool price timestamp here. This exact-pair snapshot is display-only and cannot authorize an order; Jupiter indicative demo quotes are checked independently."
    : T.quote_stale ? "The selected-pool price update is stale. Market cap and pool statistics retain their separate source timestamps; request a Jupiter quote to check a demo order."
    : "Exact selected-pool market snapshot from " + source + ageLabel;
  const c24 = !marketSnapshotCurrent() ? {txt:"–",cls:""} : pct((T.chg || {}).h24);
  $("tkChg").className = "chg " + c24.cls;
  $("tkChg").textContent = c24.txt + " (24h)";

  // chart (set once per pair so it doesn't reload every 2s)
  if (T.pair && T.pair !== lastPair) {
    lastPair = T.pair;
    if (pro) { pro.loadedTf = null; pro.bars = []; pro.series.setData([]); }
    if (chartMode === "pro") startPro(); else setChart();
  }

  // stats for the chosen timeframe
  $("sMc").textContent = marketCapText();
  $("sMc").title = marketCapTitle();
  const metricsCurrent = marketSnapshotCurrent();
  $("sLiq").textContent = metricsCurrent && T.liq != null ? "$" + compact(T.liq) : "N/A";
  $("sVol").textContent = metricsCurrent && T.vol && T.vol[tf] != null ? "$" + compact(T.vol[tf]) : "–";
  const c = !metricsCurrent ? {txt:"–",cls:""} : pct((T.chg || {})[tf]);
  $("sChg").textContent = c.txt; $("sChg").className = c.cls;

  // buy / sell pressure (number of buy vs sell transactions)
  const x = metricsCurrent ? ((T.txns || {})[tf] || { buys: 0, sells: 0 }) : {buys:0,sells:0};
  const total = x.buys + x.sells;
  const bp = total ? (x.buys / total) * 100 : 50;
  $("pBuy").style.width = bp + "%";
  $("pSell").style.width = (100 - bp) + "%";
  $("pTx").textContent = total + " txns";
  $("pBuyTxt").textContent = "Buys " + x.buys + " (" + bp.toFixed(0) + "%)";
  $("pSellTxt").textContent = "Sells " + x.sells + " (" + (100 - bp).toFixed(0) + "%)";

  // info
  $("iCa").textContent = T.ca.slice(0, 6) + "…" + T.ca.slice(-6);
  $("iDex").textContent = T.dex || "–";
  if (T.created) {
    const mins = Math.max(0, Math.floor((Date.now() - T.created) / 60000));
    $("iAge").textContent = mins < 60 ? mins + "m" : mins < 1440
      ? Math.floor(mins / 60) + "h " + (mins % 60) + "m" : Math.floor(mins / 1440) + "d";
  }
  const links = [];
  (T.websites || []).forEach(u => links.push(["Website", u]));
  (T.socials || []).forEach(s => links.push([s.type || "Link", s.url]));
  $("iLinks").innerHTML = links.filter(l => l[1].startsWith("https://")).slice(0, 5)
    .map(l => `<a class="lnk" href="${esc(l[1])}" target="_blank" rel="noopener noreferrer">${esc(l[0])}</a>`).join("") || "–";

  renderSnapshot();
  updateTrade();
  renderMilestones();
  syncBond();
  renderTop();
  renderPosition();
  proTick();
}

// ---------- timeframe tabs ----------
$("tfTabs").addEventListener("click", e => {
  const b = e.target.closest("button[data-tf]");
  if (!b) return;
  tf = b.dataset.tf;
  document.querySelectorAll("#tfTabs button").forEach(x => x.classList.toggle("on", x === b));
  if (T) render();
});

function copiedFeedback(button) {
  if (!button.dataset.copyLabel) button.dataset.copyLabel = button.textContent;
  clearTimeout(button.copyResetTimer);
  button.textContent = "✓ Copied";
  button.classList.remove("copied"); void button.offsetWidth; button.classList.add("copied");
  button.setAttribute("aria-label", "Contract address copied");
  button.copyResetTimer = setTimeout(() => {
    button.textContent = button.dataset.copyLabel;
    button.classList.remove("copied");
    button.removeAttribute("aria-label");
  }, 1500);
}
async function copyContract(button) {
  try {
    if (!navigator.clipboard || !navigator.clipboard.writeText) throw new Error("Clipboard unavailable");
    await navigator.clipboard.writeText(ca);
    copiedFeedback(button);
    toast("Contract address copied");
  } catch (e) { toast("Couldn't copy the contract address"); }
}
$("copyCa").addEventListener("click", e => copyContract(e.currentTarget));

// ---------- buy / sell panel ----------
function setMode(m) {
  mode = m;
  activeDemoQuote = null;
  const review = $("demoQuoteReview"); if (review) { review.hidden = true; review.textContent = ""; }
  $("tabBuy").classList.toggle("on", m === "buy");
  $("tabSell").classList.toggle("on", m === "sell");
  $("act").className = "act " + m;
  $("actTxt").textContent = m === "buy" ? "Buy token" : "Sell token";
  $("amt").value = "";
  updateTrade();
}
$("tabBuy").addEventListener("click", () => setMode("buy"));
$("tabSell").addEventListener("click", () => setMode("sell"));

function setQuick(html) {
  const k = mode + "|" + window.CUR;
  if ($("quick").dataset.k !== k) { $("quick").innerHTML = html; $("quick").dataset.k = k; }
}

// Mirrors the server rule (the server decides): a position 95%+ below its average entry can only be
// removed with Clean Up, never sold normally.
function sellLocked() {
  const pct = Number(window.SELL_LOCK_PCT) || 95;
  if (!POS || !(POS.cost_usd > 0) || !(POS.tokens > 0) || !T || !(Number(T.price) > 0)) return false;
  return Number(T.price) <= (POS.cost_usd / POS.tokens) * (1 - pct / 100);
}

function updateTrade() {
  const sp = window.SOL_PRICE;
  $("maxHint").textContent = mode === "buy" && T && T.max_buy_usd != null && sp
    ? "$0.10 simulated fee per order · pool limit ≈ " + money(T.max_buy_usd)
    : (mode === "buy" && T && T.liq == null ? "Pool liquidity unavailable · Jupiter quote availability is checked when requested" : "$0.10 simulated fee per order");
  // balance (switches with the USD/SOL button)
  $("balTxt").textContent = !window.ME_LOADED ? "–" : !window.ME ? "Log in to trade"
    : (sp ? money(window.ME.sol * sp) : "–");
  $("actTxt").textContent = (mode === "buy" ? "Buy " : "Sell ") + (T && T.symbol ? T.symbol.toUpperCase() : "token");
  $("holdTxt").textContent = HOLD > 0
    ? compact(HOLD) + " " + (T ? T.symbol : "") + (T && T.price ? " (" + money(HOLD * T.price) + ")" : "")
    : "0";

  let quick;
  if (mode === "buy") {
    $("amtUnit").textContent = window.CUR;
    $("amtLbl").textContent = "Amount to spend";
    quick = window.CUR === "SOL" ? [0.1, 0.25, 0.5, 1] : [10, 25, 50, 100];
    setQuick(quick.map(v => `<button data-v="${v}">${v}</button>`).join("") + '<button data-max="1">Max</button>');
  } else {
    $("amtUnit").textContent = "%";
    $("amtLbl").textContent = "Amount to sell (% of your tokens)";
    setQuick([25, 50, 75, 100].map(v => `<button data-v="${v}">${v}%</button>`).join(""));
  }

  const v = parseFloat($("amt").value);
  const quoteReady = !!(T && T.pair && (mode !== "sell" || HOLD > 0));
  const marketEstimateReady = !!(T && Number(T.price) > 0 && Number(T.liq) > 0
    && !T.quote_stale && marketSnapshotCurrent() && sp && Number(sp) > 0);
  const quoteMatches = activeDemoQuote && activeDemoQuote.expires_at * 1000 > Date.now()
    && activeDemoQuote.order.side === mode && activeDemoQuote.order.pair === T?.pair
    && String(activeDemoQuote.order.amount) === String(v)
    && (mode === "sell" || activeDemoQuote.order.unit === window.CUR);
  if (activeDemoQuote && !quoteMatches) {
    activeDemoQuote = null;
    const review = $("demoQuoteReview"); if (review) { review.hidden = true; review.textContent = ""; }
  }
  const inputValid = Number.isFinite(v) && v > 0 && (mode !== "sell" || v <= 100);
  $("act").disabled = (!quoteReady || !inputValid || busy);
  $("act").setAttribute("aria-disabled", String($("act").disabled));
  $("act").title = quoteMatches ? "Confirm the displayed simulated quote" : "Request an indicative quote for this simulated order";
  $("actTxt").textContent = quoteMatches ? `Confirm demo ${mode}` : "Get indicative quote";
  const locked = mode === "sell" && sellLocked();
  const lockBox = $("sellLock");
  if (lockBox) { lockBox.hidden = !locked; $("sellLockPct").textContent = String(Number(window.SELL_LOCK_PCT) || 95); }
  if (locked) {
    $("act").disabled = true; $("act").setAttribute("aria-disabled", "true");
    $("act").title = "This token can only be removed with Clean Up";
    $("actTxt").textContent = "Sell locked · use Clean Up";
    $("recvLbl").textContent = "You get ≈"; $("recvTxt").textContent = "–";
    return;
  }
  if (!quoteReady || !(v > 0)) {
    $("recvTxt").textContent = T && T.pair ? "Enter an amount" : "–";
    $("recvLbl").textContent = mode === "buy" ? "You receive ≈" : "You get ≈";
    return;
  }
  if (quoteMatches) {
    $("recvLbl").textContent = mode === "buy" ? "Indicative quote · you receive" : "Indicative quote · you get";
    $("recvTxt").textContent = mode === "buy"
      ? compact(activeDemoQuote.output_tokens) + " " + T.symbol
      : money(activeDemoQuote.output_sol) + " SOL";
    return;
  }
  if (!marketEstimateReady) {
    $("recvLbl").textContent = "Indicative output";
    $("recvTxt").textContent = "Request a Jupiter quote";
    return;
  }
  if (mode === "buy") {
    const usd = window.CUR === "SOL" ? v * sp : v;
    $("recvLbl").textContent = "You receive ≈";
    $("recvTxt").textContent = compact(usd / T.price) + " " + T.symbol;
  } else {
    const grossUsd = (HOLD * (v / 100)) * T.price;
    const netUsd = Math.max(0, grossUsd - 0.10);
    $("recvLbl").textContent = "You get ≈ (after $0.10 fee)";
    $("recvTxt").textContent = money(netUsd);
  }
}

$("quick").addEventListener("click", e => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.max) {                            // reserve the exact demo fee before sizing Max
    if (!window.ME || !window.SOL_PRICE) { toast("Log in first"); return; }
    const feeSol = 0.10 / Number(window.SOL_PRICE);
    const spendableSol = Math.max(0, Number(window.ME.sol || 0) - feeSol);
    $("amt").value = window.CUR === "SOL"
      ? Math.floor(spendableSol * 1e6) / 1e6
      : Math.floor(spendableSol * window.SOL_PRICE * 100) / 100;
  } else if (b.dataset.v) {
    $("amt").value = b.dataset.v;
  } else { return; }
  updateTrade();
});
$("amt").addEventListener("input", updateTrade);
document.addEventListener("curchange", () => { $("amt").value = ""; updateTrade(); });
document.addEventListener("solprice", updateTrade);

// ---------- the 0.6 second button animation + the real demo trade ----------
async function loadHolding() {
  if (!window.ME) { HOLD = 0; POS = null; updateTrade(); renderPosition(); return; }
  try {
    const r = await fetch("/api/holding/" + encodeURIComponent(ca), { cache: "no-store" });
    const d = await r.json();
    HOLD = d.tokens || 0;
    POS = HOLD > 0 ? d : null;
  } catch (e) { /* keep old value */ }
  updateTrade();
  renderPosition();
}
document.addEventListener("me", loadHolding);
if (window.io) {
  const socket = window.__portfolioSocket || window.io({
    transports: ["websocket", "polling"], reconnection: true, reconnectionDelayMax: 5000
  });
  window.__portfolioSocket = socket;
  socket.on("connect", loadHolding);
  socket.on("position_tick", mark => {
    if (!mark || mark.ca !== ca || !T || mark.pair !== T.pair) return;
    T = { ...T, price:mark.price, mcap:mark.mcap, mcap_type:mark.mcap_type,
      liq:mark.liq, data_source:mark.source, status:mark.status,
      source_updated_at:mark.source_updated_at, quote_ts:mark.received_at,
      quote_stale:mark.status === "stale", _ts:mark.received_at };
    render(); updateTrade(); renderPosition(); proTick();
    clearTimeout(window.__positionRefreshTimer);
    window.__positionRefreshTimer = setTimeout(loadHolding, 350);
  });
}

const sleep = ms => new Promise(r => setTimeout(r, ms));

// little number that floats up after a trade
function floatChip(host, text, cls) {
  const el = document.createElement("div");
  el.className = "float " + cls;
  el.textContent = text;
  host.appendChild(el);
  setTimeout(() => el.remove(), 1400);
}

function chartTradeFlash(trade) {
  const host = $("tradeStage");
  if (!host) return;
  const side = trade.side === "buy" ? "buy" : "sell";
  const qty = compact(trade.tokens);
  host.replaceChildren();
  host.className = "trade-stage show " + side;

  const card = document.createElement("div");
  card.className = "fill-card";
  const top = document.createElement("div");
  top.className = "fill-top";
  const badge = document.createElement("span");
  badge.className = "fill-badge";
  badge.textContent = side === "buy" ? "BUY FILLED" : "SELL FILLED";
  const live = document.createElement("span");
  live.className = "fill-live";
  live.textContent = "JUST NOW";
  top.append(badge, live);
  const amount = document.createElement("strong");
  amount.className = "fill-amount";
  amount.textContent = (side === "buy" ? "+" : "−") + qty;
  const symbol = document.createElement("span");
  symbol.className = "fill-symbol";
  symbol.textContent = " " + String(trade.symbol || "TOKEN").toUpperCase();
  const detail = document.createElement("div");
  detail.className = "fill-detail";
  detail.textContent = (side === "buy" ? "Spent " : "Net received ") + Number(trade.sol || 0).toFixed(4) + " SOL · $0.10 fee";
  card.append(top, amount, symbol, detail);
  host.appendChild(card);

  // A short particle burst makes a successful fill unmistakable without blocking the chart.
  for (let i = 0; i < 16; i++) {
    const spark = document.createElement("i");
    spark.className = "fill-spark";
    const angle = (Math.PI * 2 * i) / 16;
    const distance = 42 + Math.random() * 74;
    spark.style.setProperty("--dx", Math.cos(angle) * distance + "px");
    spark.style.setProperty("--dy", Math.sin(angle) * distance + "px");
    host.appendChild(spark);
  }
  host.setAttribute("data-side", side);
  window.setTimeout(() => {
    host.className = "trade-stage";
    host.replaceChildren();
  }, 2200);
}

function idempotencyKey() {
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID().replace(/-/g, "");
  return (Date.now().toString(36) + Math.random().toString(36).slice(2) + Math.random().toString(36).slice(2)).slice(0, 48);
}

function orderMatchesQuote(order) {
  return !!(activeDemoQuote && activeDemoQuote.expires_at * 1000 > Date.now()
    && activeDemoQuote.order.ca === order.ca && activeDemoQuote.order.pair === order.pair
    && activeDemoQuote.order.side === order.side
    && String(activeDemoQuote.order.amount) === String(order.amount)
    && activeDemoQuote.order.unit === order.unit);
}

async function requestDemoQuote(order, btn) {
  busy = true; updateTrade(); btn.classList.add("loading");
  try {
    const result = await api("/api/demo-quote", order);
    btn.classList.remove("loading");
    if (!result.ok) throw new Error(result.data.error || "No indicative quote is available");
    activeDemoQuote = { ...result.data, order: { ...order }, idempotency_key: idempotencyKey() };
    // The server quote includes the exact SOL/USD conversion used for its
    // simulated fill. Use that value for this quote instead of depending on
    // the independently refreshed browser price cache.
    const quoteSolPrice = Number(result.data.sol_price);
    if (Number.isFinite(quoteSolPrice) && quoteSolPrice > 0) {
      window.SOL_PRICE = quoteSolPrice;
      window.SOL_PRICE_TS = Date.now();
      window.SOL_PRICE_SOURCE = result.data.sol_price_source || "Jupiter quote reference";
      document.dispatchEvent(new Event("solprice"));
    }
    const review = $("demoQuoteReview");
    const fill = Number(result.data.simulated_fill_price);
    const fillText = (window.CUR === "SOL" && quoteSolPrice > 0)
      ? (fill / quoteSolPrice).toPrecision(4) + " SOL"
      : fmtPrice(fill);
    const impact = result.data.price_impact_pct == null ? "Unavailable" : Number(result.data.price_impact_pct).toFixed(3) + "%";
    const output = order.side === "buy"
      ? compact(result.data.output_tokens) + " " + (result.data.symbol || T.symbol)
      : money(result.data.output_sol) + " SOL";
    const solRef = result.data.sol_price_source ? ` · SOL/USD ${esc(result.data.sol_price_source)}${result.data.sol_price_status === "fallback" ? " fallback" : result.data.sol_price_status === "delayed" ? " delayed" : ""}` : "";
    const expiresIn = Math.max(1, Math.ceil(Number(result.data.expires_at) - Date.now() / 1000));
    review.innerHTML = `<b>Indicative quote · simulated only</b><span>Simulated Fill Price: ${fillText} per token</span><span>Quoted output: ${esc(output)}</span><span>Price impact: ${esc(impact)} · $${Number(result.data.fee_usd || 0).toFixed(2)} demo fee</span><small>${esc(result.data.source)}${solRef} · quote expires in ${expiresIn} seconds · no transaction was created</small>`;
    review.hidden = false;
    window.clearTimeout(window.__demoQuoteExpiryTimer);
    window.__demoQuoteExpiryTimer = window.setTimeout(() => {
      if (!activeDemoQuote || activeDemoQuote.expires_at * 1000 > Date.now()) return;
      activeDemoQuote = null; review.hidden = true; updateTrade();
    }, Math.max(50, Number(result.data.expires_at) * 1000 - Date.now() + 50));
  } catch (error) {
    btn.classList.remove("loading"); activeDemoQuote = null;
    const review = $("demoQuoteReview");
    if (review) { review.hidden = false; review.textContent = error.message || "No valid indicative quote is available. Confirmation is disabled."; }
    toast(error.message || "No valid indicative quote is available");
  } finally { busy = false; updateTrade(); }
}

async function submitDemoOrder(order, btn, host) {
  if (busy) return false;
  if (!window.ME) { openAuth("login"); return false; }
  if (orderMatchesQuote(order)) {
    return doTrade({ ca:order.ca, pair:order.pair, side:order.side,
      quote_id:activeDemoQuote.quote_id, idempotency_key:activeDemoQuote.idempotency_key }, btn, host);
  }
  await requestDemoQuote(order, btn);
  return false;
}

// sends the reviewed quote, plays loader -> tick on `btn`, updates the page.
async function doTrade(body, btn, host) {
  // The server validates the stored, unexpired Jupiter quote and uses the
  // SOL/USD value captured with it. A browser SOL_PRICE refresh must not
  // invalidate a quote that the server has already issued.
  if (!T || !T.pair || !body || !body.quote_id) {
    toast("Paper order paused: request a current indicative quote for this pool first.");
    updateTrade();
    return false;
  }
  if (!body || body.pair !== T.pair) {
    toast("Paper order paused: selected pool changed. Refresh the token quote first.");
    updateTrade();
    return false;
  }
  busy = true;
  updateTrade();
  btn.classList.add("loading");                  // spinner (at least 0.6s)
  let res;
  try {
    [res] = await Promise.all([api("/api/trade", body), sleep(320)]);
  } catch (err) {
    btn.classList.remove("loading");
    busy = false;
    updateTrade();
    toast("The demo order could not reach the server. Check the connection and retry.");
    return false;
  }
  btn.classList.remove("loading");
  if (!res.ok) {                                 // failed: shake and explain
    btn.classList.remove("shake"); void btn.offsetWidth; btn.classList.add("shake");
    toast(res.data.error || "Trade failed");
    busy = false;
    updateTrade();
    return false;
  }
  const d = res.data;
  activeDemoQuote = null;
  const quoteReview = $("demoQuoteReview"); if (quoteReview) { quoteReview.hidden = true; quoteReview.textContent = ""; }
  window.notifyAchievementUnlocks && window.notifyAchievementUnlocks(d.new_achievements);
  if (Number.isFinite(Number(d.sol_price)) && Number(d.sol_price) > 0) {
    window.SOL_PRICE = Number(d.sol_price);
    window.SOL_PRICE_TS = Date.now();
    document.dispatchEvent(new Event("solprice"));
  }
  btn.classList.add("success");                  // tick + burst
  window.ME.sol = d.balance_sol;
  paintBal();
  HOLD = d.holding;
  POS = d.holding > 0 ? { tokens: d.holding, cost_sol: d.cost_sol, cost_usd: d.cost_usd,
    sl_pct: d.sl_pct, tp_pct: d.tp_pct } : null;
  // Paint the exact DexPaprika pool quote used for this simulated fill immediately.
  if (T && d.price != null) {
    T = { ...T, price:d.price, mcap:d.mcap, liq:d.liq, fdv:d.fdv, pair:d.pair || T.pair,
      quote_stale:false, quote_executable:true, data_source:d.quote_source || "DexPaprika",
      provider_price_age_ms:d.provider_price_age_ms, source_updated_at:d.source_updated_at,
      _ts:Number(d.quote_ts || Date.now()/1000) };
    render();
  }
  $("amt").value = "";
  updateTrade();
  renderPosition(true);
  refreshMarkers();
  chartTradeFlash(d);
  // Server-confirmed fill only: the popup above and the sound start in the same tick.
  if (window.SolSound && !d.already_processed) SolSound.play(d.side === "buy" ? "buy" : "sell");
  if (d.side === "buy") {
    floatChip(host, "+" + compact(d.tokens) + " " + d.symbol, "up");
    { /* particle burst removed: success is shown by the button tick + floating chip */ }
    toast("Bought " + compact(d.tokens) + " " + d.symbol + " for " + money(d.usd) +
          (d.mcap ? " at $" + compact(d.mcap) + " MC" : ""));
  } else {
    const p = d.pnl_sol * (Number(d.sol_price) > 0 ? Number(d.sol_price) : (window.SOL_PRICE || 0));
    const receipt = {symbol:d.symbol,tokens:d.tokens,sol:d.sol,usd:d.usd,price_usd:d.price,
      pnl_sol:d.pnl_sol,pnl_pct:d.pnl_pct,sol_price:d.sol_price,entry_mcap:d.entry_mcap,mcap:d.mcap,
      username:window.ME && window.ME.username,
      ts:d.trade_ts || Math.floor(Date.now()/1000)};
    window.downloadPnlCard && window.downloadPnlCard(receipt);
    floatChip(host, money(p, true), d.pnl_sol >= 0 ? "up" : "dn");
    if (d.pnl_sol > 0) { const r = btn.getBoundingClientRect(); confetti(r.left + r.width / 2, r.top, 54); }
    toast("Sold " + compact(d.tokens) + " " + d.symbol + " for " + money(d.usd) +
          " (" + money(p, true) + ")");
  }
  await sleep(1100);
  btn.classList.remove("success");
  busy = false;
  updateTrade();
  return true;
}

$("act").addEventListener("click", async () => {
  if (busy) return;
  if (!window.ME) { openAuth("login"); return; }
  const v = parseFloat($("amt").value);
  const btn = $("act");
  if (!(v > 0)) {
    btn.classList.remove("shake"); void btn.offsetWidth; btn.classList.add("shake");
    toast("Enter an amount first");
    return;
  }
  const body = { ca, pair:T && T.pair, side:mode, amount:v, unit:mode === "buy" ? window.CUR : "%" };
  const ok = await submitDemoOrder(body, btn, document.getElementById("tradeBox"));
  if (ok) closeSheet();
});

// ---------- phone: slide-up trade sheet ----------
function openSheet(m) {
  if (!window.ME) { openAuth("login"); return; }
  setMode(m);
  $("tradeBox").classList.add("open");
  $("sheetBg").classList.add("on");
  document.body.classList.add("sheet-open");
}
function closeSheet() {
  $("tradeBox").classList.remove("open");
  $("sheetBg").classList.remove("on");
  document.body.classList.remove("sheet-open");
}
$("abBuy").addEventListener("click", () => openSheet("buy"));
$("abSell").addEventListener("click", () => openSheet("sell"));
$("sheetBg").addEventListener("click", closeSheet);
$("sheetClose").addEventListener("click", closeSheet);
document.addEventListener("keydown", e => { if (e.key === "Escape") closeSheet(); });

// ---------- chart timeframe buttons (1s 1m 5m ...) ----------
let chInt = "1"; // DexScreener default: 1-minute candles
function setChart() {
  if (!T || !T.pair || chartMode === "pro") return;
  // Force DexScreener's native market-cap candlesticks. Keep 1m as the default;
  // the embed streams its own candle updates while the app quote refreshes below.
  const params = new URLSearchParams({
    embed: "1", loadChartSettings: "0", theme: "dark", chartTheme: "dark",
    trades: "0", info: "0", chartLeftToolbar: "0",
    interval: chInt, chartType: "marketCap", chartStyle: "1"
  });
  const frame = $("chart");
  showChartLoading("Opening live chart", "Your market quote and token details are already updating while chart candles connect.");
  clearTimeout(chartLoadTimer);
  frame.onload = finishChartLoading;
  chartLoadTimer = setTimeout(finishChartLoading, 15000);
  frame.src = "https://dexscreener.com/solana/" + T.pair + "?" + params.toString();
}
$("ctf").addEventListener("click", e => {
  const b = e.target.closest("button[data-i]");
  if (!b) return;
  chInt = b.dataset.i;
  document.querySelectorAll("#ctf button[data-i]").forEach(x => x.classList.toggle("on", x === b));
  setChart();
  if (chartMode === "pro") loadBars();
});

// ---------- Stats / Info tabs (phone) ----------
$("stabs").addEventListener("click", e => {
  const b = e.target.closest("button[data-t]");
  if (!b) return;
  document.querySelectorAll("#stabs button").forEach(x => x.classList.toggle("on", x === b));
  ["secStats", "secInfo"].forEach(id => $(id).classList.toggle("off", id !== b.dataset.t));
});

// ---------- top bar: symbol, age, star, share ----------
function renderTop() {
  if (!T) return;
  $("topSym").textContent = T.symbol;
  if (T.created) {
    const mins = Math.max(0, Math.floor((Date.now() - T.created) / 60000));
    $("topAge").textContent = "🌱 " + (mins < 60 ? mins + "m" : mins < 1440
      ? Math.floor(mins / 60) + "h" : Math.floor(mins / 1440) + "d");
  }
}
function getWatch() { try { return JSON.parse(localStorage.getItem("watch") || "[]"); } catch (e) { return []; } }
function paintStar() { $("starBtn").classList.toggle("on", getWatch().includes(ca)); }
$("starBtn").addEventListener("click", () => {
  let w = getWatch();
  const had = w.includes(ca);
  w = had ? w.filter(x => x !== ca) : [ca].concat(w).slice(0, 12);
  try { localStorage.setItem("watch", JSON.stringify(w)); } catch (e) {}
  paintStar();
  toast(had ? "Removed from watchlist" : "Added to your watchlist ⭐");
});
paintStar();

async function shareIt() {
  if (!T) return;
  let text = "Check out $" + T.symbol + " on SOL Demo Terminal";
  if (POS && POS.cost_usd > 0 && T.price) {
    const p = (T.price / (POS.cost_usd / POS.tokens) - 1) * 100;
    text = "I'm " + (p >= 0 ? "up +" : "down ") + p.toFixed(1) + "% on $" + T.symbol +
           (T.mcap ? " ($" + compact(T.mcap) + " MC)" : "") + " on SOL Demo Terminal 🚀";
  }
  const url = location.href;
  if (navigator.share) { try { await navigator.share({ title: "SOL Demo Terminal", text, url }); } catch (e) {} }
  else { try { await navigator.clipboard.writeText(text + " " + url); toast("Copied. Paste it anywhere!"); } catch (e) { toast(url); } }
}
$("shareTop").addEventListener("click", shareIt);
$("posShare").addEventListener("click", shareIt);
$("tkName").addEventListener("click", e => copyContract(e.currentTarget));

// ---------- ATH + graduation progress ----------
function renderMilestones() {
  if (!T) return;
  const historyHigh = Number(T.available_history_ath ?? T.ath);
  const hasPoolHistory = !!T.ath_history_available && Number.isFinite(historyHigh) && historyHigh > 0;
  $("mAth").textContent = hasPoolHistory ? fmtPrice(historyHigh) : "N/A";
  $("mAthTitle").textContent = T.ath_label || (hasPoolHistory ? "Available pool-history high" : "Pool-history ATH unavailable");
  const athBits = [];
  if (hasPoolHistory && T.ath_mcap != null) athBits.push("est. MC $" + compact(T.ath_mcap));
  if (hasPoolHistory && T.from_ath != null) {
    athBits.push(T.from_ath > 0.5
      ? "+" + T.from_ath.toFixed(1) + "% above available-history high"
      : T.from_ath > -0.5 ? "At available-history high"
      : Math.abs(T.from_ath).toFixed(1) + "% below available-history high");
  }
  if (hasPoolHistory) {
    athBits.push(T.ath_history_complete ? "history reaches pool start date · not a lifetime guarantee" : "partial available history · not lifetime ATH");
    const historyAge = Math.max(0, Number(T.ath_history_age_seconds) || 0);
    const historyAgeText = historyAge < 60 ? Math.floor(historyAge) + "s ago"
      : historyAge < 3600 ? Math.floor(historyAge / 60) + "m ago"
      : historyAge < 86400 ? Math.floor(historyAge / 3600) + "h ago"
      : Math.floor(historyAge / 86400) + "d ago";
    if (historyAge > 0) athBits.push("history checked " + historyAgeText);
    if (T.ath_history_error) athBits.push("refresh failed · keeping saved provider history");
  } else if (!T.ath_history_ready) athBits.push("checking GeckoTerminal pool history…");
  else if (T.ath_history_error) athBits.push("provider history unavailable");
  else athBits.push("no confirmed daily candles for this pool");
  if (Number(T.tracked_ath) > 0) {
    const trackedDate = Number(T.tracked_ath_since) > 0
      ? new Date(Number(T.tracked_ath_since) * 1000).toLocaleDateString()
      : "tracking start";
    athBits.push("observed high since " + trackedDate + ": " + fmtPrice(Number(T.tracked_ath)));
  }
  $("mAthSub").textContent = athBits.join(" · ");
  const athPanel = $("mAth").closest(".mile");
  const nearAth = !!(hasPoolHistory && T.from_ath != null && T.from_ath >= -1.0 && T.from_ath <= 1.0);
  const atAth = !!(nearAth && Math.abs(T.from_ath) <= 0.25);
  athPanel.classList.toggle("ath-near", nearAth);
  athPanel.classList.toggle("ath-record", atAth);
  athPanel.setAttribute("aria-label", atAth ? "At available pool-history high" : nearAth ? "Within one percent of available pool-history high" : hasPoolHistory ? "Available pool-history high; coverage shown below" : "Pool-history ATH unavailable; observed high shown below");
  $("snapLiq").title = "Liquidity source: " + (T.liq_source || "not reported");
  const g = T.grad || { state: "na" };
  if (g.state === "curve") {
    $("mGradBar").style.width = (g.pct == null ? 0 : g.pct) + "%";
    $("mGradPct").textContent = g.pct == null ? "–" : g.pct.toFixed(1) + "%";
    $("mGradSub").textContent = "Bonding curve" + (g.grad_mcap ? " · graduates at about $" + compact(g.grad_mcap) + " MC" : "");
  } else if (g.state === "graduated") {
    $("mGradBar").style.width = "100%";
    $("mGradPct").textContent = "100%";
    $("mGradSub").textContent = "Graduated ✅ now trading on a normal pool";
  } else {
    $("mGradBar").style.width = "0";
    $("mGradPct").textContent = "–";
    $("mGradSub").textContent = "Not a pump.fun token";
  }
}

// ---------- live position panel (numbers glide smoothly between updates) ----------
function syncBond() {
  $("tgBar").style.width = $("mGradBar").style.width;
  $("tgPct").textContent = $("mGradPct").textContent;
}

function renderPosition(pulse) {
  const box = $("posBox");
  if (!POS || !(POS.tokens > 0)) {
    box.hidden = true; drawAvg(); return;
  }
  box.hidden = false;
  if (!T || !T.quote_executable || !T.price || !T.liq || T.quote_stale || !window.SOL_PRICE) {
    // Pool feed is stale: value the position from Jupiter's reference price (clearly labelled)
    // instead of showing nothing. It is not a trade price; sells still use a fresh quote.
    const ref = Number(POS.ref_price_usd);
    if (ref > 0 && window.SOL_PRICE) {
      const inSolR = window.CUR === "SOL";
      const valueR = POS.tokens * ref;
      const invR = inSolR ? POS.cost_sol * window.SOL_PRICE : POS.cost_usd;
      const pnlR = valueR - invR;
      const avgR = POS.cost_usd > 0 ? POS.cost_usd / POS.tokens : null;
      $("posVal").textContent = money(valueR);
      $("posVal").className = "pos-big " + (pnlR >= 0 ? "up" : "dn");
      $("posPnl").textContent = money(pnlR, true);
      $("posPnl").className = pnlR >= 0 ? "up" : "dn";
      if (avgR) {
        const pctR = (ref / avgR - 1) * 100;
        $("posPct").textContent = (pctR >= 0 ? "+" : "") + pctR.toFixed(1) + "%";
        $("posPct").className = "pct " + (pctR >= 0 ? "up" : "dn");
        $("posMult").textContent = "x" + (ref / avgR).toFixed(2);
        $("posTrack").style.width = Math.max(2, Math.min(100, 50 * (ref / avgR))) + "%";
        $("posTrack").style.background = pctR >= 0 ? "var(--green)" : "var(--red)";
      } else {
        $("posPct").textContent = "–"; $("posMult").textContent = "–";
      }
      $("posNow").textContent = "Reference price · Jupiter (not a trade price)";
      $("posInv").textContent = money(invR);
      $("posTok").textContent = compact(POS.tokens) + " " + (T ? T.symbol : "tokens");
      drawAvg(); return;
    }
    $("posVal").textContent = "—";
    $("posPnl").textContent = "Current quote unavailable";
    $("posPnl").className = "mut";
    $("posPct").textContent = "—";
    $("posMult").textContent = "—";
    $("posNow").textContent = "Not currently valued";
    $("posTok").textContent = compact(POS.tokens) + " " + (T ? T.symbol : "tokens");
    drawAvg(); return;
  }
  const sp = window.SOL_PRICE;
  const inSol = window.CUR === "SOL";
  const supply = T.mcap ? T.mcap / T.price : null;
  const avg = POS.cost_usd > 0 ? POS.cost_usd / POS.tokens : null;     // average price you paid
  const entryMc = avg && supply ? avg * supply : null;                  // market cap you bought at
  const valueUsd = POS.tokens * T.price;
  const invUsdLike = inSol ? POS.cost_sol * sp : POS.cost_usd;          // money() shows it in the chosen currency
  const pnl = valueUsd - invUsdLike;
  const pct = avg ? (T.price / avg - 1) * 100 : null;
  const mult = avg ? T.price / avg : null;

  tween($("posVal"), valueUsd, v => money(v));
  $("posVal").className = "pos-big " + (pnl >= 0 ? "up" : "dn");
  tween($("posPnl"), pnl, v => money(v, true));
  $("posPnl").className = pnl >= 0 ? "up" : "dn";
  if (pct != null) {
    tween($("posPct"), pct, v => (v >= 0 ? "+" : "") + v.toFixed(1) + "%");
    $("posPct").className = "pct " + (pct >= 0 ? "up" : "dn");
    $("posMult").textContent = "x" + mult.toFixed(2);
    $("posTrack").style.width = Math.max(2, Math.min(100, 50 * mult)) + "%";   // the white mark is your entry (x1)
    $("posTrack").style.background = pct >= 0 ? "var(--green)" : "var(--red)";
  } else {
    $("posPct").textContent = "–"; $("posMult").textContent = "–";
  }
  $("posEntry").textContent = entryMc ? "$" + compact(entryMc) + " MC" : "–";
  if (T.mcap) tween($("posNow"), T.mcap, v => "$" + compact(v) + " MC");
  $("posInv").textContent = money(invUsdLike);
  $("posTok").textContent = compact(POS.tokens) + " " + T.symbol +
    (supply ? " (" + (POS.tokens / supply * 100).toFixed(2) + "%)" : "");
  const slInput = $("slPct"), tpInput = $("tpPct");
  if (slInput && document.activeElement !== slInput) slInput.value = POS.sl_pct == null ? "" : POS.sl_pct;
  if (tpInput && document.activeElement !== tpInput) tpInput.value = POS.tp_pct == null ? "" : POS.tp_pct;
  const slPrice = avg && POS.sl_pct != null ? avg * (1 - POS.sl_pct / 100) : null;
  const tpPrice = avg && POS.tp_pct != null ? avg * (1 + POS.tp_pct / 100) : null;
  const levels = [];
  if (slPrice) levels.push("SL " + fmtPrice(slPrice) + " (−" + POS.sl_pct + "%)");
  if (tpPrice) levels.push("TP " + fmtPrice(tpPrice) + " (+" + POS.tp_pct + "%)");
  $("riskSummary").textContent = levels.length ? levels.join(" · ") : "No exit levels set";

  if (pulse) { box.classList.remove("pulse"); void box.offsetWidth; box.classList.add("pulse"); }
  drawAvg();
}

async function saveRiskLevels(clear = false) {
  if (!window.ME) { openAuth("login"); return; }
  const sl = clear ? null : $("slPct").value.trim();
  const tp = clear ? null : $("tpPct").value.trim();
  const result = await api("/api/risk", { ca, sl_pct: sl === "" ? null : sl, tp_pct: tp === "" ? null : tp });
  if (!result.ok) { toast(result.data.error || "Couldn't save risk levels"); return; }
  if (!POS) return;
  POS.sl_pct = result.data.sl_pct; POS.tp_pct = result.data.tp_pct;
  renderPosition();
  toast(clear ? "Stop loss and take profit cleared" : "Risk levels saved · automatic paper exits enabled");
}
$("riskSave").addEventListener("click", () => saveRiskLevels(false));
$("riskClear").addEventListener("click", () => saveRiskLevels(true));
document.addEventListener("riskexit", async e => {
  const exits = e.detail || [];
  const hit = exits.find(x => x.ca === ca);
  if (hit) {
    POS = null; HOLD = 0; updateTrade(); renderPosition();
  }
  await loadHolding();
});
document.addEventListener("curchange", () => renderPosition());
document.addEventListener("solprice", () => renderPosition());

// =====================================================================
// PRO CHART: our own candles (TradingView Lightweight Charts) with your
// average-price line and buy/sell markers
// =====================================================================
const LWC_URL = "https://cdn.jsdelivr.net/npm/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js";
const BUCKET = { "1S": 1, "1": 60, "5": 300, "15": 900, "60": 3600, "240": 14400 };

// Pro candles are shown in USD per token, not a locally inferred market-cap series.
function loadLWC() {
  return new Promise((ok, fail) => {
    if (window.LightweightCharts) return ok();
    const s = document.createElement("script");
    s.src = LWC_URL; s.onload = ok; s.onerror = () => fail(new Error("chart library"));
    document.head.appendChild(s);
  });
}

function setChartMode(m) {
  chartMode = m;
  document.querySelectorAll("#cmode button").forEach(b => b.classList.toggle("on", b.dataset.m === m));
  $("chart").hidden = m === "pro";
  $("proChart").hidden = m !== "pro";
  $("lwcCredit").hidden = m !== "pro";
  if (m !== "pro") { $("proNote").hidden = true; setChart(); return; }
  startPro();
}
$("cmode").addEventListener("click", e => {
  const b = e.target.closest("button[data-m]");
  if (b) setChartMode(b.dataset.m);
});

async function startPro() {
  // Fetch the chart library and candle history at the same time to reduce first paint delay.
  const history = (T && chInt !== "1S") ? fetchBarsFast(chInt) : Promise.resolve(null);
  showChartLoading("Preparing Pro candles", "Loading indexed candle history. Live quote details remain available while the chart starts.");
  try { await loadLWC(); }
  catch (e) { toast("Couldn't load the Pro chart. Check your internet."); setChartMode("live"); return; }
  if (!pro) createPro();
  await loadBars(history);
  refreshMarkers();
  finishChartLoading();
}

function createPro() {
  const chart = LightweightCharts.createChart($("proChart"), {
    autoSize: true,
    layout: { background: { color: "#0b0d12" }, textColor: "#8b94a8" },
    grid: { vertLines: { color: "#151922" }, horzLines: { color: "#151922" } },
    rightPriceScale: { borderColor: "#222633", scaleMargins: { top: 0.12, bottom: 0.1 } },
    timeScale: { borderColor: "#222633", timeVisible: true, secondsVisible: false, rightOffset: 4 },
    crosshair: { mode: 0 },
    localization: { priceFormatter: v => fmtPrice(v) },
  });
  const series = chart.addCandlestickSeries({
    upColor: "#3df08a", downColor: "#ff5c7a", wickUpColor: "#3df08a", wickDownColor: "#ff5c7a",
    borderVisible: false, priceFormat: { type: "custom", formatter: v => fmtPrice(v), minMove: 0.0000000000000001 },
  });
  pro = { chart, series, bars: [], bucket: 60, avg: null, avgKey: null, loadedTf: null };
}

async function fetchBarsFast(key) {
  const cacheKey = "sol-demo-bars:" + ca + ":" + key;
  try {
    const cached = JSON.parse(sessionStorage.getItem(cacheKey) || "null");
    if (cached && Date.now() - cached.at < 60000 && cached.bars) return cached;
  } catch (e) {}
  try {
    const r = await fetch("/api/candles/" + encodeURIComponent(ca) + "?tf=" + encodeURIComponent(key));
    const d = await r.json();
    if (r.ok && d.bars) {
      const item = { at: Date.now(), bars: d.bars };
      try { sessionStorage.setItem(cacheKey, JSON.stringify(item)); } catch (e) {}
      return item;
    }
  } catch (e) {}
  return null;
}

async function loadBars(prefetched) {
  if (!pro || !T) return;
  const key = chInt;
  if (pro.loadedTf === key && pro.bars.length) { drawAvg(); drawMarkers(); return; }
  pro.loadedTf = key;
  pro.bucket = BUCKET[key];
  pro.bars = [];
  pro.series.setData([]);
  pro.chart.applyOptions({ timeScale: { secondsVisible: key === "1S" } });
  $("proNote").hidden = true;
  if (key !== "1S") {
    try {
      const d = prefetched ? await prefetched : await fetchBarsFast(key);
      if (d && d.bars && d.bars.length && key === chInt)
        pro.bars = d.bars.map(b => ({ time: b.t, open: b.o, high: b.h, low: b.l, close: b.c }));
    } catch (e) { /* build live candles instead */ }
  }
  if (key !== chInt) return;                       // you switched timeframe while this loaded
  pro.series.setData(pro.bars);
  if (!pro.bars.length) {
    $("proNote").textContent = key === "1S"
      ? "1-second candles are built live while this page is open."
      : "No saved history for this coin yet. Candles build live while you watch.";
    $("proNote").hidden = false;
  }
  pro.chart.timeScale().fitContent();
  requestAnimationFrame(() => { if (pro) pro.chart.applyOptions({ width: $("proChart").clientWidth, height: $("proChart").clientHeight }); });
  pro.avgKey = null;
  drawAvg();
  drawMarkers();
}

// every price tick updates (or starts) the newest candle
function proTick() {
  if (chartMode !== "pro" || !pro || !T || !T.price) return;
  const v = T.price;
  const now = Math.floor(Date.now() / 1000);
  const last = pro.bars[pro.bars.length - 1];
  let t = now - (now % pro.bucket);
  if (last && t < last.time) t = last.time;        // never go back in time
  if (last && last.time === t) {
    last.high = Math.max(last.high, v); last.low = Math.min(last.low, v); last.close = v;
    pro.series.update(last);
  } else {
    const open = last ? last.close : v;
    const bar = { time: t, open, high: Math.max(open, v), low: Math.min(open, v), close: v };
    pro.bars.push(bar);
    pro.series.update(bar);
    if (pro.bars.length === 1) { $("proNote").hidden = true; }
  }
}

// blue dashed "Avg" line = the market cap you bought at
function drawAvg() {
  if (!pro) return;
  const ok = chartMode === "pro" && POS && POS.cost_usd > 0 && POS.tokens > 0 && T;
  const key = ok ? POS.tokens + "|" + POS.cost_usd : "";
  if (pro.avgKey === key) return;
  pro.avgKey = key;
  if (pro.avg) { pro.series.removePriceLine(pro.avg); pro.avg = null; }
  if (!ok) return;
  pro.avg = pro.series.createPriceLine({
    price: POS.cost_usd / POS.tokens, color: "#38bdf8", lineWidth: 1, lineStyle: 2,
    axisLabelVisible: true, title: "Avg",
  });
}

async function refreshMarkers() {
  if (!window.ME) { myTrades = []; drawMarkers(); return; }
  try { myTrades = (await (await fetch("/api/mytrades/" + encodeURIComponent(ca))).json()).trades || []; } catch (e) {}
  drawMarkers();
}
function drawMarkers() {
  if (!pro || chartMode !== "pro") return;
  const b = pro.bucket, first = pro.bars.length ? pro.bars[0].time : 0;
  const ms = myTrades.map(t => ({ t, time: Math.floor(t.ts / b) * b }))
    .filter(m => m.time >= first)
    .sort((x, y) => x.time - y.time)
    .map(m => m.t.side === "buy"
      ? { time: m.time, position: "belowBar", color: "#3df08a", shape: "arrowUp", text: "B" }
      : { time: m.time, position: "aboveBar", color: "#ff5c7a", shape: "arrowDown",
          text: m.t.pnl_pct == null ? "S" : (m.t.pnl_pct >= 0 ? "+" : "") + m.t.pnl_pct.toFixed(0) + "%" });
  pro.series.setMarkers(ms);
}
document.addEventListener("me", refreshMarkers);


setMode("buy");
setChartMode("live");
poll();

// While the pool feed is stale, refresh the holding (and its Jupiter reference price) periodically.
setInterval(() => {
  if (window.ME && POS && POS.tokens > 0 && (!T || T.quote_stale || !T.quote_executable) &&
      document.visibilityState === "visible") loadHolding();
}, 20000);

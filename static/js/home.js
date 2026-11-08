const $ = id => document.getElementById(id);
const rareGift = $("rareAtlasGift");
if (rareGift) {
  // A small animated partner drop. It remains available as a tap target after landing.
  let giftTimer = null;
  const dropGift = () => {
    if (document.visibilityState === "hidden") { giftTimer = setTimeout(dropGift, 12000); return; }
    rareGift.classList.remove("gift-dropping");
    void rareGift.offsetWidth;
    rareGift.classList.add("gift-dropping");
    giftTimer = setTimeout(dropGift, 36000);
  };
  setTimeout(dropGift, 1800);
  // Touch/mouse drag: the gift is a real movable shortcut, with position saved
  // only in this browser. A short tap still opens the Atlas quest normally.
  try {
    const saved=JSON.parse(localStorage.getItem("atlasGiftPositionV2")||"null");
    if(saved&&Number.isFinite(saved.x)&&Number.isFinite(saved.y)){
      rareGift.style.setProperty("left",Math.max(4,Math.min(innerWidth-84,saved.x))+"px","important");
      rareGift.style.setProperty("top",Math.max(70,Math.min(innerHeight-150,saved.y))+"px","important");
      rareGift.style.setProperty("right","auto","important"); rareGift.style.setProperty("bottom","auto","important");
    }
  } catch(_){}
  let drag=null, moved=false, suppressClick=false;
  rareGift.classList.add("is-movable");
  rareGift.addEventListener("pointerdown",e=>{
    if(e.button!==undefined&&e.button!==0)return;
    const rect=rareGift.getBoundingClientRect();
    drag={id:e.pointerId,startX:e.clientX,startY:e.clientY,left:rect.left,top:rect.top};moved=false;
    try{rareGift.setPointerCapture(e.pointerId);}catch(_){}
  });
  rareGift.addEventListener("pointermove",e=>{
    if(!drag||drag.id!==e.pointerId)return;
    const dx=e.clientX-drag.startX,dy=e.clientY-drag.startY;
    if(!moved&&Math.hypot(dx,dy)<7)return;
    moved=true;
    const x=Math.max(4,Math.min(innerWidth-rareGift.offsetWidth-4,drag.left+dx));
    const y=Math.max(70,Math.min(innerHeight-rareGift.offsetHeight-90,drag.top+dy));
    rareGift.style.setProperty("left",x+"px","important");
    rareGift.style.setProperty("top",y+"px","important");
    rareGift.style.setProperty("right","auto","important"); rareGift.style.setProperty("bottom","auto","important");
    rareGift.style.setProperty("transform","none","important");
  });
  const endDrag=e=>{
    if(!drag||drag.id!==e.pointerId)return;
    if(moved){const rect=rareGift.getBoundingClientRect();try{localStorage.setItem("atlasGiftPositionV2",JSON.stringify({x:rect.left,y:rect.top}));}catch(_){} suppressClick=true;setTimeout(()=>{suppressClick=false;},350);}
    drag=null;
  };
  rareGift.addEventListener("pointerup",endDrag);rareGift.addEventListener("pointercancel",endDrag);
  rareGift.addEventListener("click",e=>{if(suppressClick){e.preventDefault();e.stopPropagation();}},true);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && !rareGift.classList.contains("gift-dropping")) {
      clearTimeout(giftTimer); giftTimer = setTimeout(dropGift, 900);
    }
  });
}

let P = null, resetAt = 0;

function paint() {
  if (!window.ME_LOADED) return;
  const user = !!window.ME;
  $("homeGuest").hidden = user;
  $("howBlock").hidden = user;
  $("endCta").hidden = user;
  $("homeUser").hidden = !user;
  $("featureGuide").hidden = false;
  if (user) { $("wName").textContent = window.ME.username; loadUser(); }
}

async function loadUser() {
  try {
    const r = await fetch("/api/portfolio");
    if (!r.ok) return;
    P = await r.json();
    window.ME.sol = P.sol;
    paintBal();
    renderUser();
  } catch (e) { /* ignore */ }
}
function renderUser() {
  if (!P) return;
  const sp = window.SOL_PRICE;
  if (!sp) return;
  const pnl = P.total_sol - P.start_sol;
  tween($("wTotal"), P.total_sol * sp, v => money(v), 900);
  tween($("wPnl"), pnl * sp, v => money(v, true), 900);
  $("wPnl").className = pnl >= 0 ? "up" : "dn";
  $("wPos").textContent = P.positions.length;
  const note = $("homeValuationNote");
  if (note) {
    const count = Number(P.unpriced_positions || 0);
    note.hidden = count === 0;
    note.textContent = count
      ? `${count} open position${count === 1 ? " is" : "s are"} excluded from this total because a usable current quote is unavailable. The value shown is partial.`
      : "";
  }
}

let trendRetry = 0, trendBusy = false;
async function loadTrend() {
  if (trendBusy) return;
  trendBusy = true;
  let nextDelay = 60000;
  try {
    const r = await fetch("/api/trending", { cache: "no-store" });
    const list = await r.json();
    const warming = r.headers.get("X-Feed-Warming") === "1";
    const hasList = Array.isArray(list) && list.length > 0;
    if (hasList) $("homeTrend").innerHTML = list.slice(0, 8).map((t, i) => tokenCard(t, i, true)).join("");
    const state = $("homeFeedState");
    state.hidden = hasList && !warming && r.headers.get("X-Feed-Source") !== "geckoterminal";
    if (!state.hidden) {
      const retry = Math.max(0, Number(r.headers.get("Retry-After") || 0)) * 1000;
      const feedAgeHeader = r.headers.get("X-Feed-Data-Age");
      const feedAge = feedAgeHeader == null ? NaN : Number(feedAgeHeader);
      const ageText = Number.isFinite(feedAge) ? ` · source data ${feedAge}s old` : "";
      const cachedAgeHeader = r.headers.get("X-Feed-Age");
      const cachedAge = cachedAgeHeader == null ? NaN : Number(cachedAgeHeader);
      const cachedAgeText = Number.isFinite(cachedAge) ? ` · cached ${cachedAge}s` : "";
      const feedStale = r.headers.get("X-Feed-Status") === "stale";
      state.textContent = r.headers.get("X-Feed-Source") === "geckoterminal"
        ? "DEX Screener is rate-limited · showing " + (feedStale ? "stale " : "") + "GeckoTerminal new pools" + ageText
        : hasList ? "Refreshing market list in the background · last usable list remains visible" + cachedAgeText
        : warming ? "Connecting to live markets · showing provider data as soon as available"
        : "No recent market activity · checking again shortly";
      nextDelay = retry ? Math.max(5000, Math.min(60000, retry)) : warming ? 5000 : 15000;
    }
    if (!hasList && !$("homeTrend").children.length) $("homeTrend").innerHTML = '<div class="empty">Live market activity will appear here.</div>';
    fixImgs($("homeTrend"));
    refreshCardMarketCaps();
  } catch (e) {
    $("homeFeedState").hidden = false;
    $("homeFeedState").textContent = "Market feed is reconnecting · this page is still ready to use";
    nextDelay = 15000;
  } finally {
    trendBusy = false;
    clearTimeout(trendRetry);
    if (document.visibilityState === "hidden") nextDelay = Math.max(nextDelay, 15000);
    trendRetry = setTimeout(loadTrend, nextDelay);
  }
}

const medal = n => n === 1 ? "🥇" : n === 2 ? "🥈" : n === 3 ? "🥉" : "#" + n;
async function loadBoard() {
  try {
    const D = await (await fetch("/api/leaderboard")).json();
    resetAt = Date.now() / 1000 + D.reset_in;
    let rows, today = D.today.length > 0;
    $("lbTitle").textContent = today ? "🏆 Top traders today" : "🏆 Top traders";
    rows = today
      ? D.today.slice(0, 5).map(r => [r.rank, r.username, (r.roi >= 0 ? "+" : "") + r.roi.toFixed(1) + "%", r.roi >= 0 ? "up" : "dn", r.online])
      : D.alltime.slice(0, 5).map(r => [r.rank, r.username, (r.return_pct >= 0 ? "+" : "") + r.return_pct.toFixed(1) + "%", r.return_pct >= 0 ? "up" : "dn", r.online]);
    $("homeLb").innerHTML = rows.length ? rows.map(r =>
      `<div class="lb-row" data-go="1"><span class="rk">${medal(r[0])}</span><span class="un"><b>${dotHTML(r[4])}${esc(r[1])}</b></span><span class="ex"></span><span class="v ${r[3]}">${r[2]}</span></div>`
    ).join("") : '<div class="empty">No traders yet. Be the first!</div>';
  } catch (e) { /* ignore */ }
}

setInterval(() => {
  const s = Math.max(0, Math.floor(resetAt - Date.now() / 1000));
  const p = n => String(n).padStart(2, "0");
  if (resetAt) $("wReset").textContent = p(Math.floor(s / 3600)) + ":" + p(Math.floor(s / 60) % 60) + ":" + p(s % 60);
}, 1000);

document.addEventListener("click", e => {
  const c = e.target.closest(".card[data-ca]");
  if (c) { location.href = "/token/" + c.dataset.ca; return; }
  if (e.target.closest("[data-go]")) location.href = "/leaderboard";
});
$("heroStart").addEventListener("click", () => openAuth("signup"));
$("endStart").addEventListener("click", () => openAuth("signup"));
$("homeSearch").addEventListener("submit", e => {
  e.preventDefault();
  searchCA($("homeCa").value, $("homeErr"));
});
document.addEventListener("me", paint);
document.addEventListener("solprice", renderUser);
document.addEventListener("curchange", renderUser);

paint();
loadTrend();
loadBoard();
setInterval(loadBoard, 15000);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") { clearTimeout(trendRetry); loadTrend(); }
});

// ---- watchlist (coins you starred on the token page) ----
let watchFirst = true, watchRetry = 0, watchBusy = false, watchCursor = 0, watchSignature = "";
const watchQuotes = new Map();
async function loadWatch() {
  if (watchBusy) return;
  let w = [];
  try { w = JSON.parse(localStorage.getItem("watch") || "[]"); } catch (e) {}
  $("watchBlk").hidden = !w.length;
  if (!w.length) { watchQuotes.clear(); watchCursor = 0; clearTimeout(watchRetry); return; }
  const keys = w.slice(0, 12), signature = keys.join("|");
  if (signature !== watchSignature) { watchSignature = signature; watchCursor = 0; watchQuotes.clear(); }
  const batch = keys.slice(watchCursor, watchCursor + 4);
  watchBusy = true;
  try {
    const res = await Promise.all(batch.map(async ca => {
      try {
        const r = await fetch("/api/token/" + encodeURIComponent(ca), { cache: "no-store" });
        const d = await r.json();
        return { ca, data: r.ok && !d.loading ? d : null, pending: !!d.loading || r.status >= 500 };
      } catch (e) { return { ca, data: null, pending: true }; }
    }));
    res.forEach(x => { if (x.data) watchQuotes.set(x.ca, x.data); });
    const pending = res.some(x => x.pending);
    if (!pending) watchCursor = watchCursor + batch.length >= keys.length ? 0 : watchCursor + batch.length;
    const list = keys.map(ca => watchQuotes.get(ca)).filter(Boolean);
    $("homeWatch").innerHTML = list.length
      ? list.map((t, i) => tokenCard(t, i, watchFirst)).join("")
      : pending ? '<div class="feed-status">Syncing saved tokens…</div>' : '<div class="empty">No live watchlist quotes are available.</div>';
    fixImgs($("homeWatch"));
    refreshCardMarketCaps();
    if (list.length) watchFirst = false;
    clearTimeout(watchRetry);
    if (document.visibilityState === "visible") {
      const wait = pending ? 2800 : watchCursor > 0 ? 160 : 20000;
      watchRetry = setTimeout(loadWatch, wait);
    }
  } finally { watchBusy = false; }
}
loadWatch();
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") { clearTimeout(watchRetry); loadWatch(); }
});

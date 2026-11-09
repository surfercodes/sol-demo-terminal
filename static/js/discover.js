const $ = id => document.getElementById(id);
let LIST = [], sort = "hot", first = true, retryTimer = 0, loadingFeed = false;

const KING_TAG = { hot: "👑 King of the hill", gain: "🚀 Top gainer", new: "🆕 Freshest launch", low: "💎 Top low cap" };

function sorted() {
  let l = LIST.slice();
  if (sort === "hot") l.sort((a, b) => b.vol6 - a.vol6);
  else if (sort === "gain") l.sort((a, b) => (b.chg6 ?? -1e9) - (a.chg6 ?? -1e9));
  else if (sort === "new") l.sort((a, b) => (b.created || 0) - (a.created || 0));
  else if (sort === "low") l = l.filter(t => t.mcap && t.mcap < 100000).sort((a, b) => b.vol6 - a.vol6);
  return l;
}

function kingHTML(t) {
  const chg = t.chg6;
  const volumeWindow = t.volume_window || "6h";
  const gainTag = sort === "gain" && t.change_window ? ` (${esc(t.change_window)})` : "";
  const cls = chg == null ? "" : chg >= 0 ? "up" : "dn";
  const txt = chg == null ? "–" : (chg >= 0 ? "+" : "") + chg.toFixed(1) + "%";
  const img = t.image && t.image.startsWith("https://")
    ? `<img src="${esc(t.image)}" data-l="${esc((t.symbol || "?")[0])}" alt="">`
    : `<div class="ph">${esc((t.symbol || "?")[0])}</div>`;
  const g = t.grad && t.grad.state === "curve" && t.grad.pct != null ? t.grad.pct
          : t.grad && t.grad.state === "graduated" ? 100 : null;
  const bar = g == null ? "" : `<div class="gbar"><div style="width:${g}%"></div></div>`;
  return `<div class="king" data-ca="${esc(t.ca)}">
    <div class="k-tag">${KING_TAG[sort]}${gainTag}</div>
    <div class="k-main">${img}
      <div class="k-info"><div class="k-sym">${esc(t.symbol)}</div><div class="k-name">${esc(t.name)}</div></div>
      <span class="pill ${cls}">${txt}</span></div>
    <div class="k-mc">$${compact(t.mcap)}<small>market cap</small></div>
    ${bar}
    <div class="mini"><span>Vol ${esc(volumeWindow)} $${compact(t.vol6)}</span><span>Liq ${t.liq != null ? "$" + compact(t.liq) : "N/A"}</span></div>
    <div class="k-go"><span class="cta2 main sm">Trade now →</span></div>
  </div>`;
}

function render() {
  const l = sorted();
  if (!l.length) {
    $("king").innerHTML = "";
    $("grid").innerHTML = '<div class="empty">Nothing here right now. Try another filter.</div>';
    return;
  }
  $("king").innerHTML = kingHTML(l[0]);
  $("grid").innerHTML = l.slice(1).map((t, i) => tokenCard(t, i, first)).join("");
  fixImgs($("king")); fixImgs($("grid"));
  refreshCardMarketCaps();
}

async function loadTrending() {
  if (loadingFeed) return;
  loadingFeed = true;
  let nextDelay = 90000;
  try {
    const r = await fetch("/api/trending", { cache: "no-store" });
    const data = await r.json();
    const warming = r.headers.get("X-Feed-Warming") === "1";
    const hasNewList = Array.isArray(data) && data.length > 0;
    if (hasNewList) LIST = data;
    if (LIST.length) {
      render();
      first = false;
      const source = r.headers.get("X-Feed-Source");
      const retry = Math.max(0, Number(r.headers.get("Retry-After") || 0)) * 1000;
      const showStatus = warming || source === "geckoterminal";
      $("feedState").hidden = !showStatus;
      if (showStatus) {
        const feedAgeHeader = r.headers.get("X-Feed-Data-Age");
        const feedAge = feedAgeHeader == null ? NaN : Number(feedAgeHeader);
        const ageText = Number.isFinite(feedAge) ? ` · source data ${feedAge}s old` : "";
        const cachedAgeHeader = r.headers.get("X-Feed-Age");
        const cachedAge = cachedAgeHeader == null ? NaN : Number(cachedAgeHeader);
        const cachedAgeText = Number.isFinite(cachedAge) ? ` · cached ${cachedAge}s` : "";
        const feedStale = r.headers.get("X-Feed-Status") === "stale";
        $("feedState").textContent = source === "geckoterminal"
          ? "DEX Screener is rate-limited · showing " + (feedStale ? "stale " : "") + "GeckoTerminal new pools" + ageText
          : "Refreshing the market feed · keeping the last usable token list visible" + cachedAgeText;
        nextDelay = retry ? Math.max(5000, Math.min(60000, retry)) : 10000;
      }
    } else {
      $("feedState").hidden = false;
      const retry = Math.max(0, Number(r.headers.get("Retry-After") || 0)) * 1000;
      $("feedState").textContent = warming
        ? retry ? `Market feed is rate-limited · retrying in about ${Math.ceil(retry / 1000)} seconds`
          : "Connecting to live Solana markets · your screen is ready while the feed warms"
        : "No recent market activity · checking again shortly";
      nextDelay = retry ? Math.max(5000, Math.min(60000, retry)) : warming ? 5000 : 15000;
    }
  } catch (e) {
    $("feedState").hidden = false;
    $("feedState").textContent = "Market feed is reconnecting · try another filter or paste a contract address";
    nextDelay = 15000;
  } finally {
    loadingFeed = false;
    clearTimeout(retryTimer);
    if (document.visibilityState === "hidden") nextDelay = Math.max(nextDelay, 15000);
    retryTimer = setTimeout(loadTrending, nextDelay);
  }
}

document.addEventListener("click", e => {
  const c = e.target.closest(".card[data-ca], .king[data-ca]");
  if (c) location.href = "/token/" + c.dataset.ca;
});

$("chips").addEventListener("click", e => {
  const b = e.target.closest("button[data-s]");
  if (!b) return;
  sort = b.dataset.s;
  document.querySelectorAll("#chips button").forEach(x => x.classList.toggle("on", x === b));
  first = true;           // replay the entrance animation
  render();
  first = false;
});

$("searchForm").addEventListener("submit", e => {
  e.preventDefault();
  searchCA($("caInput").value, $("searchErr"));
});

loadTrending();
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") { clearTimeout(retryTimer); loadTrending(); }
});

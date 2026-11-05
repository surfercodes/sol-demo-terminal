const $ = id => document.getElementById(id);
let LIST = [], sort = "hot", first = true;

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
  const cls = chg == null ? "" : chg >= 0 ? "up" : "dn";
  const txt = chg == null ? "–" : (chg >= 0 ? "+" : "") + chg.toFixed(1) + "%";
  const img = t.image && t.image.startsWith("https://")
    ? `<img src="${esc(t.image)}" data-l="${esc((t.symbol || "?")[0])}" alt="">`
    : `<div class="ph">${esc((t.symbol || "?")[0])}</div>`;
  const g = t.grad && t.grad.state === "curve" && t.grad.pct != null ? t.grad.pct
          : t.grad && t.grad.state === "graduated" ? 100 : null;
  const bar = g == null ? "" : `<div class="gbar"><div style="width:${g}%"></div></div>`;
  return `<div class="king" data-ca="${esc(t.ca)}">
    <div class="k-tag">${KING_TAG[sort]}</div>
    <div class="k-main">${img}
      <div class="k-info"><div class="k-sym">${esc(t.symbol)}</div><div class="k-name">${esc(t.name)}</div></div>
      <span class="pill ${cls}">${txt}</span></div>
    <div class="k-mc">$${compact(t.mcap)}<small>market cap</small></div>
    ${bar}
    <div class="mini"><span>Vol 6h $${compact(t.vol6)}</span><span>Liq ${t.liq != null ? "$" + compact(t.liq) : "N/A"}</span></div>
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
}

async function loadTrending() {
  try {
    LIST = await (await fetch("/api/trending")).json();
    render();
    first = false;
  } catch (e) {
    if (first) $("grid").innerHTML = '<div class="empty">Couldn\'t load coins. Check your internet and refresh.</div>';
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
setInterval(loadTrending, 30000);

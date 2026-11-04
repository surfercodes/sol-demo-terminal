const $ = id => document.getElementById(id);
let P = null, resetAt = 0;

function paint() {
  if (!window.ME_LOADED) return;
  const user = !!window.ME;
  $("homeGuest").hidden = user;
  $("howBlock").hidden = user;
  $("endCta").hidden = user;
  $("homeUser").hidden = !user;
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
}

async function loadTrend() {
  try {
    const list = await (await fetch("/api/trending")).json();
    $("homeTrend").innerHTML = list.length
      ? list.slice(0, 8).map((t, i) => tokenCard(t, i, true)).join("")
      : '<div class="empty">No coins right now. Check back in a minute.</div>';
    fixImgs($("homeTrend"));
  } catch (e) { $("homeTrend").innerHTML = '<div class="empty">Couldn\'t load coins.</div>'; }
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
setInterval(loadTrend, 60000);
setInterval(loadBoard, 15000);

// ---- watchlist (coins you starred on the token page) ----
let watchFirst = true;
async function loadWatch() {
  let w = [];
  try { w = JSON.parse(localStorage.getItem("watch") || "[]"); } catch (e) {}
  $("watchBlk").hidden = !w.length;
  if (!w.length) return;
  const res = await Promise.all(w.slice(0, 12).map(ca =>
    fetch("/api/token/" + encodeURIComponent(ca)).then(r => r.ok ? r.json() : null).catch(() => null)));
  const list = res.filter(Boolean);
  $("homeWatch").innerHTML = list.map((t, i) => tokenCard(t, i, watchFirst)).join("");
  fixImgs($("homeWatch"));
  watchFirst = false;
}
loadWatch();
setInterval(loadWatch, 20000);

const $ = id => document.getElementById(id);
let D = null, tab = "today", resetAt = 0, lastSig = "", animTab = {};

const medal = n => n === 1 ? "🥇" : n === 2 ? "🥈" : n === 3 ? "🥉" : "#" + n;
const pct = v => (v >= 0 ? "+" : "") + v.toFixed(1) + "%";

// rate === undefined -> no ring in that column
function row(i, rank, name, online, main, mainCls, sub, rate, anim) {
  const me = window.ME && window.ME.username.toLowerCase() === name.toLowerCase() ? " me" : "";
  return `<div class="lb-row${me}${anim ? " enter" : ""}" ${anim ? `style="animation-delay:${Math.min(i, 12) * 40}ms"` : ""} data-user="${esc(name)}">
    <span class="rk">${medal(rank)}</span>
    <span class="un"><b>${dotHTML(online)}${esc(name)}</b><small>${sub}</small></span>
    ${rate === undefined ? "<span></span>" : ringHTML(rate, 42, !anim)}
    <span class="v ${mainCls}">${main}</span></div>`;
}

function render() {
  if (!D) return;
  $("lbInfo").textContent = tab === "today"
    ? "Ranked by RETURN % (profit ÷ your starting balance) from coins you SELL today. Top 10 with at least " + D.min_profit +
      " SOL profit win " + D.reward_sol + " demo SOL each at the reset."
    : tab === "alltime" ? "Ranked by total return % on your starting balance. The circle is the win rate."
    : "Paid out at the last reset" + (D.winners_day ? " (" + D.winners_day + ")." : ".");
  const data = tab === "today" ? D.today : tab === "alltime" ? D.alltime : D.winners;
  const sig = tab + JSON.stringify(data) + (window.ME ? window.ME.username : "") + window.CUR + Math.round((window.SOL_PRICE || 0) * 10);
  if (sig === lastSig) return;
  lastSig = sig;
  const anim = !animTab[tab];
  animTab[tab] = true;
  let html = "";
  if (tab === "today") {
    html = D.today.map((r, i) => row(i, r.rank, r.username, r.online, pct(r.roi), r.roi >= 0 ? "up" : "dn",
      `P&amp;L <span class="${r.profit_sol >= 0 ? "up" : "dn"}">${solMoney(r.profit_sol, true)}</span> (<span class="up">${solMoney(r.gain_sol, true)}</span> / <span class="dn">${solMoney(r.loss_sol)}</span>) · ${r.wins}W ${r.losses}L` +
      (r.rank <= 10 && r.profit_sol >= D.min_profit ? ` · <span class="up">🎁 +${D.reward_sol} SOL</span>` : ""),
      r.win_rate, anim)).join("");
    if (!html) html = '<div class="empty">No sells yet today. Be the first on the board!</div>';
  } else if (tab === "alltime") {
    html = D.alltime.map((r, i) => row(i, r.rank, r.username, r.online, pct(r.return_pct), r.return_pct >= 0 ? "up" : "dn",
      `Value ${solMoney(r.total_sol)} · realized <span class="${r.realized_sol >= 0 ? "up" : "dn"}">${solMoney(r.realized_sol, true)}</span> · ${r.wins}W ${r.losses}L`,
      r.win_rate, anim)).join("");
    if (!html) html = '<div class="empty">No traders yet.</div>';
  } else {
    html = D.winners.map((r, i) => row(i, r.rank, r.username, r.online, solMoney(r.profit_sol, true), "up",
      "🎁 +" + r.sol + " SOL", undefined, anim)).join("");
    if (!html) html = '<div class="empty">No rewards paid yet. The first payout happens at the next UTC midnight.</div>';
  }
  $("lbList").innerHTML = html;
  animateRings($("lbList"));
}

async function load() {
  try {
    D = await (await fetch("/api/leaderboard")).json();
    resetAt = Date.now() / 1000 + D.reset_in;
    render();
  } catch (e) { /* try again next time */ }
}

setInterval(() => {
  const s = Math.max(0, Math.floor(resetAt - Date.now() / 1000));
  const p = n => String(n).padStart(2, "0");
  $("lbReset").textContent = resetAt ? p(Math.floor(s / 3600)) + ":" + p(Math.floor(s / 60) % 60) + ":" + p(s % 60) : "--:--:--";
  if (resetAt && s === 0) load();
}, 1000);

$("lbTabs").addEventListener("click", e => {
  const b = e.target.closest("button[data-tab]");
  if (!b) return;
  tab = b.dataset.tab;
  document.querySelectorAll("#lbTabs button").forEach(x => x.classList.toggle("on", x === b));
  lastSig = "";
  render();
});
$("lbList").addEventListener("click", e => {
  const r = e.target.closest(".lb-row[data-user]");
  if (r) openProfile(r.dataset.user);
});
document.addEventListener("me", () => { lastSig = ""; render(); });
document.addEventListener("solprice", render);
document.addEventListener("curchange", () => { lastSig = ""; render(); });

load();
setInterval(load, 10000);

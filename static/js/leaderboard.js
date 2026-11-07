const $ = id => document.getElementById(id);
let D = null, tab = "today", mode = "performance", resetAt = 0, lastSig = "", animTab = {};

const medal = n => n === 1 ? "🥇" : n === 2 ? "🥈" : n === 3 ? "🥉" : "#" + n;
const pct = v => (v >= 0 ? "+" : "") + v.toFixed(1) + "%";

// rate === undefined -> no ring in that column
function userCell(name, online, avatar, displayName, sub) {
  return `<span class="un">${profileAvatarHTML(avatar,displayName||name,"lb-avatar")}<span class="lb-user-copy"><b>${dotHTML(online)}${esc(displayName||name)}</b><small>@${esc(name)}${sub ? " · "+sub : ""}</small></span></span>`;
}

function row(i, rank, name, online, main, mainCls, sub, rate, anim, avatar, displayName, winner=false) {
  const me = window.ME && window.ME.username.toLowerCase() === name.toLowerCase() ? " me" : "";
  return `<div class="lb-row${me}${anim ? " enter" : ""}${winner ? " winner-row" : ""}" role="link" tabindex="0" aria-label="Open ${esc(displayName||name)}'s profile" data-rank="${rank}" ${anim ? `style="animation-delay:${Math.min(i, 12) * 40}ms"` : ""} data-user="${esc(name)}">
    <span class="rk">${medal(rank)}</span>
    ${userCell(name,online,avatar,displayName,sub)}
    ${rate === undefined ? "<span></span>" : ringHTML(rate, 42, !anim)}
    <span class="v ${mainCls}">${main}</span></div>`;
}

function render() {
  if (!D) return;
  if (mode === "community") {
    $("lbInfo").textContent = "Community ranking is based on earned achievements, active-day streaks and active time. No trading rewards are attached.";
    $("lbTabs").hidden = true; $("lbPrizeStrip").hidden = true;
    const sig = "community" + JSON.stringify(D.community || []); if(sig===lastSig)return; lastSig=sig;
    const icons = ["🏆","🥈","🥉"];
    const html=(D.community||[]).map((r,i)=>`<div class="lb-row enter" role="link" tabindex="0" aria-label="Open ${esc(r.display_name||r.username)}'s profile" data-rank="${i+1}" data-user="${esc(r.username)}"><span class="rk">${icons[i]||"#"+(i+1)}</span>${userCell(r.username,r.online,r.avatar,r.display_name,`${r.achievements} badges · ${r.streak_days} day streak · ${Math.floor((r.active_seconds||0)/3600)}h active`)}<span></span><span class="v">${r.achievements} ✦</span></div>`).join("");
    $("lbList").innerHTML=html||'<div class="empty">No community achievements yet. Start collecting badges!</div>'; return;
  }
  $("lbTabs").hidden = false; $("lbPrizeStrip").hidden = false;
  $("lbInfo").textContent = tab === "today"
    ? "Ranked by RETURN % (profit ÷ your starting balance) from coins you SELL today. Top 5 with at least " + D.min_profit +
      " SOL profit qualify for the position-based demo SOL prizes shown above."
    : tab === "week" ? "Ranked by return % from demo sells during the last seven days."
    : tab === "alltime" ? "Ranked by total return % on your starting balance. The circle is the win rate."
    : "Paid out at the last reset" + (D.winners_day ? " (" + D.winners_day + ")." : ".");
  const data = tab === "today" ? D.today : tab === "week" ? D.week : tab === "alltime" ? D.alltime : D.winners;
  const sig = mode + tab + JSON.stringify(data) + (window.ME ? window.ME.username : "") + window.CUR + Math.round((window.SOL_PRICE || 0) * 10);
  if (sig === lastSig) return;
  lastSig = sig;
  const anim = !animTab[tab];
  animTab[tab] = true;
  let html = "";
  if (tab === "today") {
    html = D.today.map((r, i) => row(i, r.rank, r.username, r.online, pct(r.roi), r.roi >= 0 ? "up" : "dn",
      `P&amp;L <span class="${r.profit_sol >= 0 ? "up" : "dn"}">${solMoney(r.profit_sol, true)}</span> (<span class="up">${solMoney(r.gain_sol, true)}</span> / <span class="dn">${solMoney(r.loss_sol)}</span>) · ${r.wins}W ${r.losses}L` +
      (r.rank <= 5 && r.profit_sol >= D.min_profit ? ` · <span class="up">🎁 +${(D.reward_by_place||{})[r.rank]||0} SOL</span>` : ""),
      r.win_rate, anim, r.avatar, r.display_name)).join("");
    if (!html) html = '<div class="empty">No sells yet today. Be the first on the board!</div>';
  } else if (tab === "week") {
    html = (D.week || []).map((r, i) => row(i, r.rank, r.username, r.online, pct(r.roi), r.roi >= 0 ? "up" : "dn",
      `7d P&amp;L <span class="${r.profit_sol >= 0 ? "up" : "dn"}">${solMoney(r.profit_sol, true)}</span> · ${r.wins}W ${r.losses}L`, r.win_rate, anim, r.avatar, r.display_name)).join("");
    if (!html) html = '<div class="empty">No closed trades in the last seven days yet.</div>';
  } else if (tab === "alltime") {
    html = D.alltime.map((r, i) => row(i, r.rank, r.username, r.online, pct(r.return_pct), r.return_pct >= 0 ? "up" : "dn",
      `Value ${solMoney(r.total_sol)}${r.valuation_complete===false?` · ${Number(r.unpriced_positions||0)} unpriced position(s)`:""} · realized <span class="${r.realized_sol >= 0 ? "up" : "dn"}">${solMoney(r.realized_sol, true)}</span> · ${r.wins}W ${r.losses}L`,
      r.win_rate, anim, r.avatar, r.display_name)).join("");
    if (!html) html = '<div class="empty">No traders yet.</div>';
  } else {
    html = D.winners.map((r, i) => row(i, r.rank, r.username, r.online, solMoney(r.profit_sol, true), "up",
      "🎁 +" + r.sol + (r.claimed ? " demo SOL received" : " demo SOL awarded · claim pending"), undefined, anim, r.avatar, r.display_name, true)).join("");
    if (!html) html = `<div class="empty">No winners recorded for ${esc(D.winners_day||"the latest completed day")}.</div>`;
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

$("lbModeTabs").addEventListener("click", e => {
  const b=e.target.closest("button[data-mode]"); if(!b)return; mode=b.dataset.mode;
  document.querySelectorAll("#lbModeTabs button").forEach(x=>x.classList.toggle("on",x===b));
  lastSig="";render();
});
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
$("lbList").addEventListener("keydown", e => {
  const r=e.target.closest(".lb-row[data-user]");
  if(r&&(e.key==="Enter"||e.key===" ")){e.preventDefault();openProfile(r.dataset.user);}
});
document.addEventListener("me", () => { lastSig = ""; render(); });
document.addEventListener("solprice", render);
document.addEventListener("curchange", () => { lastSig = ""; render(); });

load();
setInterval(load, 10000);

// ---- helpers shared by every page ----
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}

// 3000 -> "3K", 1250000 -> "1.3M"
function compact(n) {
  if (n == null) return "–";
  const a = Math.abs(n);
  const t = (v, s) => (v >= 100 ? Math.round(v) : Math.round(v * 10) / 10) + s;
  if (a >= 1e9) return t(n / 1e9, "B");
  if (a >= 1e6) return t(n / 1e6, "M");
  if (a >= 1e3) return t(n / 1e3, "K");
  return String(Math.round(n));
}

// token prices: 0.00007912 stays readable
function fmtPrice(p) {
  if (p == null) return "–";
  if (p >= 1) return "$" + p.toFixed(p >= 100 ? 2 : 4);
  const zeros = -Math.floor(Math.log10(p)) - 1;
  return "$" + p.toFixed(Math.min(zeros + 4, 18));
}

// ---- USD / SOL switch (remembered in the browser) ----
window.CUR = "USD";
try { window.CUR = localStorage.getItem("cur") === "SOL" ? "SOL" : "USD"; } catch (e) {}

// Show a USD amount in the user's chosen currency. plus=true adds "+" to gains.
function money(usd, plus) {
  if (usd == null || isNaN(usd)) return "–";
  const sign = usd < 0 ? "-" : (plus && usd > 0 ? "+" : "");
  const a = Math.abs(usd);
  if (window.CUR === "SOL") {
    if (!window.SOL_PRICE) return "–";
    const s = a / window.SOL_PRICE;
    return sign + (s >= 100 ? s.toFixed(2) : s.toFixed(4)) + " SOL";
  }
  return sign + "$" + a.toLocaleString("en-US", { maximumFractionDigits: 2 });
}

function paintCur() {
  document.querySelectorAll("#curSeg button").forEach(b =>
    b.classList.toggle("on", b.dataset.cur === window.CUR));
}
function setCur(c) {
  window.CUR = c;
  try { localStorage.setItem("cur", c); } catch (e) {}
  paintCur();
  document.dispatchEvent(new Event("curchange"));
}
document.querySelectorAll("#curSeg button").forEach(b =>
  b.addEventListener("click", () => setCur(b.dataset.cur)));
paintCur();

// small message at the bottom of the screen
function toast(msg) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.remove("show"), 2800);
}

// send JSON to the server, never throws
async function api(url, body) {
  try {
    const r = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {})
    });
    const data = await r.json().catch(() => ({}));
    return { ok: r.ok, data };
  } catch (e) {
    return { ok: false, data: { error: "Network error, try again" } };
  }
}

// ---- live SOL price in the header (every 5 seconds) ----
async function updateSol() {
  try {
    const r = await fetch("/api/sol");
    const d = await r.json();
    if (d.price) {
      window.SOL_PRICE = d.price;
      document.getElementById("solPrice").innerHTML = '<span class="lab">SOL </span>$' + d.price.toFixed(2);
      document.dispatchEvent(new Event("solprice"));
    }
  } catch (e) { /* keep the old price on network errors */ }
}
updateSol();
setInterval(updateSol, 5000);

// ---- login state ----
window.ME = null;          // {username, sol} when logged in
window.ME_LOADED = false;  // true once we asked the server

function paintBal() {
  const el = document.getElementById("hdrBal");
  if (!el || !window.ME) return;
  const txt = window.SOL_PRICE ? money(window.ME.sol * window.SOL_PRICE)
                               : window.ME.sol.toFixed(4) + " SOL";
  if (el.textContent !== txt && el.textContent !== "–") {
    el.parentElement.classList.remove("bump"); void el.parentElement.offsetWidth;
    el.parentElement.classList.add("bump");
  }
  el.textContent = txt;
}
function paintAuth() {
  const a = document.getElementById("auth");
  if (!window.ME) {
    a.innerHTML = '<button class="btn sm" id="openAuth">Log in</button>';
    document.getElementById("openAuth").onclick = () => openAuth("login");
    return;
  }
  a.innerHTML = '<a class="bal-chip" href="/portfolio"><span class="u"><i class="pdot on"></i>' + esc(window.ME.username) +
                '</span><b id="hdrBal">–</b></a><a class="gear" href="/settings" aria-label="Settings">⚙</a>';
  paintBal();
}
async function loadMe() {
  try {
    const r = await fetch("/api/me");
    window.ME = (await r.json()).user;
  } catch (e) { /* stay logged out in the UI */ }
  window.ME_LOADED = true;
  paintAuth();
  document.dispatchEvent(new Event("me"));
  if (window.ME) {
    if (window.ME.celebrate && window.ME.celebrate.length) showCelebration(window.ME.celebrate);
    window.ME.celebrate = null;
    ping();
  }
}
document.addEventListener("solprice", paintBal);
document.addEventListener("curchange", paintBal);

// ---- login / sign-up popup ----
let authMode = "login";
const $a = id => document.getElementById(id);
function setAuthMode(m) {
  authMode = m;
  $a("mLogin").classList.toggle("on", m === "login");
  $a("mSignup").classList.toggle("on", m === "signup");
  $a("aGo").textContent = m === "login" ? "Log in" : "Create account";
  $a("aPass").autocomplete = m === "login" ? "current-password" : "new-password";
  $a("aNote").textContent = m === "signup" ? "New accounts start with 1 demo SOL." : "";
  $a("aErr").textContent = "";
}
function openAuth(m) {
  setAuthMode(m || "login");
  $a("authModal").hidden = false;
  setTimeout(() => $a("aUser").focus(), 50);
}
function closeAuth() { $a("authModal").hidden = true; }

$a("mLogin").addEventListener("click", () => setAuthMode("login"));
$a("mSignup").addEventListener("click", () => setAuthMode("signup"));
$a("aClose").addEventListener("click", closeAuth);
$a("authModal").addEventListener("click", e => { if (e.target.id === "authModal") closeAuth(); });
document.addEventListener("keydown", e => { if (e.key === "Escape") closeAuth(); });

$a("authForm").addEventListener("submit", async e => {
  e.preventDefault();
  $a("aErr").textContent = "";
  const res = await api(authMode === "login" ? "/api/login" : "/api/signup",
                        { username: $a("aUser").value, password: $a("aPass").value });
  if (!res.ok) { $a("aErr").textContent = res.data.error || "Something went wrong"; return; }
  window.ME = res.data.user;
  $a("aPass").value = "";
  closeAuth();
  paintAuth();
  document.dispatchEvent(new Event("me"));
  if (window.ME.celebrate && window.ME.celebrate.length) showCelebration(window.ME.celebrate);
  window.ME.celebrate = null;
  ping();
  toast(authMode === "signup" ? "Welcome! You got 1 demo SOL" : "Welcome back, " + window.ME.username);
  if (authMode === "signup") confetti(window.innerWidth / 2, window.innerHeight / 3, 46);
});

loadMe();

// a SOL amount shown in the chosen currency (plus=true adds "+" to gains)
function solMoney(sol, plus) {
  return window.SOL_PRICE ? money(sol * window.SOL_PRICE, plus) : "–";
}

// ===================== shared v2 helpers =====================
// any element with data-go="/some/url" acts like a link
document.addEventListener("click", e => {
  const c = e.target.closest("[data-go]");
  if (c) location.href = c.dataset.go;
});

// broken token pictures turn into a letter badge
function fixImgs(root) {
  (root || document).querySelectorAll("img[data-sym]").forEach(im => {
    if (im.dataset.fx) return;
    im.dataset.fx = "1";
    im.addEventListener("error", () => {
      const d = document.createElement("div");
      d.className = "ph";
      d.textContent = im.dataset.sym;
      im.replaceWith(d);
    });
  });
}

function timeAgo(ts) {
  const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (s < 60) return s + "s ago";
  if (s < 3600) return Math.floor(s / 60) + "m ago";
  if (s < 86400) return Math.floor(s / 3600) + "h ago";
  return Math.floor(s / 86400) + "d ago";
}

// countdown to the next UTC midnight (when rewards are paid)
function untilReset() {
  const n = Date.now() / 1000;
  return Math.max(0, Math.floor((Math.floor(n / 86400) + 1) * 86400 - n));
}
function fmtHMS(s) {
  const p = n => String(n).padStart(2, "0");
  return p(Math.floor(s / 3600)) + ":" + p(Math.floor(s / 60) % 60) + ":" + p(s % 60);
}
function startResetTimer(id) {
  const el = document.getElementById(id);
  if (!el) return;
  const tick = () => { el.textContent = fmtHMS(untilReset()); };
  tick();
  setInterval(tick, 1000);
}

// numbers that count up
function countUp(el, to, decimals) {
  if (!el) return;
  const t0 = performance.now(), dur = 1100;
  (function tick(now) {
    const p = Math.min(1, (now - t0) / dur);
    const v = to * (1 - Math.pow(1 - p, 3));
    el.textContent = decimals ? v.toFixed(decimals) : Math.round(v).toLocaleString("en-US");
    if (p < 1) requestAnimationFrame(tick);
  })(t0);
}

// one coin tile, used on Home and Discover
function tokenCard(t, i, animate) {
  const chg = t.chg6;
  const chgTxt = chg == null ? "–" : (chg >= 0 ? "+" : "") + chg.toFixed(1) + "%";
  const cls = chg == null ? "" : chg >= 0 ? "up" : "dn";
  const sym1 = esc((t.symbol || "?").slice(0, 1));
  const img = t.image && t.image.startsWith("https://")
    ? `<img src="${esc(t.image)}" alt="" data-sym="${sym1}" loading="lazy">`
    : `<div class="ph">${sym1}</div>`;
  const tot = (t.buys6 || 0) + (t.sells6 || 0);
  const bp = tot ? Math.round(t.buys6 / tot * 100) : 50;
  const g = t.grad;
  let grad = "";
  if (g && g.state === "curve" && g.pct != null) {
    grad = `<div class="cg"><div class="cgb"><i style="width:${g.pct.toFixed(0)}%"></i></div>${g.pct.toFixed(0)}% to graduation</div>`;
  } else if (g && g.state === "graduated") {
    grad = '<div class="cg ok">🎓 Graduated</div>';
  }
  const delay = animate ? `style="animation-delay:${Math.min(i, 12) * 50}ms"` : "";
  return `<div class="card v2 ${animate ? "enter" : ""}" ${delay} data-ca="${esc(t.ca)}" data-go="/token/${esc(t.ca)}">
    <div class="top">${img}<div class="ti"><div class="sym">${esc(t.symbol)}</div><div class="nm">${esc(t.name)}</div></div>
      <span class="chgp ${cls}">${chgTxt}</span></div>
    <div class="mc">${t.mcap ? "$" + compact(t.mcap) : "–"} <small>MC</small></div>
    <div class="row"><span>Vol 6h</span><span>$${compact(t.vol6)}</span></div>
    <div class="pr"><i class="b" style="width:${bp}%"></i><i class="s" style="width:${100 - bp}%"></i></div>
    <div class="row sm"><span class="up">${bp}% buys</span><span class="dn">${100 - bp}% sells</span></div>
    ${grad}
  </div>`;
}

// top-3 podium; rows = [{username, val, cls}] already in rank order
function podiumHTML(rows) {
  if (!rows.length) return "";
  const med = ["🥇", "🥈", "🥉"];
  return '<div class="podium">' + [1, 0, 2].map(i => rows[i]
    ? `<div class="pod p${i + 1}" data-user="${esc(rows[i].username)}"><div class="pm">${med[i]}</div>
       <div class="pn">${esc(rows[i].username)}</div><div class="pv ${rows[i].cls || ""}">${rows[i].val}</div><div class="pb"></div></div>`
    : '<div class="pod none"></div>').join("") + "</div>";
}

// =====================================================================
// Stage 6: shared UI pieces (token cards, search, ticker, smooth numbers)
// =====================================================================
function tokenCard(t, i, animate) {
  const chg = t.chg6;
  const txt = chg == null ? "–" : (chg >= 0 ? "+" : "") + chg.toFixed(1) + "%";
  const cls = chg == null ? "" : chg >= 0 ? "up" : "dn";
  const letter = esc((t.symbol || "?")[0]);
  const img = t.image && t.image.startsWith("https://")
    ? `<img src="${esc(t.image)}" data-l="${letter}" alt="" loading="lazy">`
    : `<div class="ph">${letter}</div>`;
  const g = t.grad && t.grad.state === "curve" && t.grad.pct != null ? t.grad.pct
          : t.grad && t.grad.state === "graduated" ? 100 : null;
  const bar = g == null ? "" : `<div class="gbar"><div style="width:${g}%"></div></div>`;
  return `<div class="card coin${animate ? " enter" : ""}" ${animate ? `style="animation-delay:${i * 50}ms"` : ""} data-ca="${esc(t.ca)}">
    <div class="top">${img}
      <div class="who"><div class="sym">${esc(t.symbol)}</div><div class="nm">${esc(t.name)}</div></div>
      <span class="pill ${cls}">${txt}</span></div>
    <div class="mc"><small>MC</small> $${compact(t.mcap)}</div>
    ${bar}
    <div class="mini"><span>Vol 6h $${compact(t.vol6)}</span><span>Liq ${t.liq_est ? "~" : ""}$${compact(t.liq)}</span></div>
  </div>`;
}

// if a token picture fails to load, show its first letter instead
function fixImgs(root) {
  root.querySelectorAll("img[data-l]").forEach(im => im.addEventListener("error", () => {
    const d = document.createElement("div");
    d.className = "ph";
    d.textContent = im.dataset.l || "?";
    im.replaceWith(d);
  }));
}

// paste a contract address -> open the token page
async function searchCA(raw, errEl) {
  const ca = (raw || "").trim();
  if (errEl) errEl.textContent = "";
  if (!ca) return;
  if (!/^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test(ca)) {
    if (errEl) errEl.textContent = "That doesn't look like a Solana contract address.";
    return;
  }
  try {
    const r = await fetch("/api/token/" + encodeURIComponent(ca));
    const d = await r.json();
    if (!r.ok) { if (errEl) errEl.textContent = d.error || "Not found"; return; }
    location.href = "/token/" + d.ca;
  } catch (e) { if (errEl) errEl.textContent = "Network error, try again."; }
}

// scrolling bar of trending coins under the header
async function loadTicker() {
  try {
    const list = await (await fetch("/api/trending")).json();
    if (!list.length) return;
    const items = list.slice(0, 16).map(t => {
      const c = t.chg6, cls = c == null ? "" : c >= 0 ? "up" : "dn";
      const txt = c == null ? "" : (c >= 0 ? "+" : "") + c.toFixed(1) + "%";
      return `<a class="tki" href="/token/${esc(t.ca)}"><b>${esc(t.symbol)}</b><span>$${compact(t.mcap)}</span><em class="${cls}">${txt}</em></a>`;
    }).join("");
    document.getElementById("tickerTrack").innerHTML = items + items;   // twice = seamless loop
    document.getElementById("ticker").classList.add("on");
  } catch (e) { /* no ticker, no problem */ }
}

// count a number smoothly from its old value to the new one (makes live data feel continuous)
function tween(el, to, fmt, ms) {
  ms = ms || 450;
  const from = typeof el._v === "number" ? el._v : to;
  if (from === to || (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches)) {
    el._v = to; el.textContent = fmt(to); return;
  }
  cancelAnimationFrame(el._raf);
  const t0 = performance.now();
  (function step(now) {
    const p = Math.min(1, (now - t0) / ms);
    const e = 1 - Math.pow(1 - p, 3);
    el._v = from + (to - from) * e;
    el.textContent = fmt(el._v);
    if (p < 1) el._raf = requestAnimationFrame(step);
    else { el._v = to; el.textContent = fmt(to); }
  })(t0);
}

loadTicker();
setInterval(loadTicker, 60000);

// =====================================================================
// Stage 8: global search, profiles, win-rate rings, confetti, ripples
// =====================================================================
const CA_TEST = /^[1-9A-HJ-NP-Za-km-z]{32,44}$/;

// small circle that shows a win rate (green = wins, red = the rest)
function ringHTML(pct, px, instant) {
  const has = pct != null;
  const p = has ? Math.max(0, Math.min(100, pct)) : 0;
  return `<span class="ring${has ? "" : " none"}${px >= 80 ? " big" : ""}" style="width:${px}px;height:${px}px" data-pct="${p}"${instant ? "" : ' data-anim="1"'}>
    <svg viewBox="0 0 36 36"><circle class="rt" cx="18" cy="18" r="15.9155"/>
      <circle class="ra" cx="18" cy="18" r="15.9155" stroke-dasharray="${instant ? p : 0} 100" transform="rotate(-90 18 18)"/></svg>
    <b>${has ? Math.round(p) + "%" : "–"}</b></span>`;
}
function animateRings(root) {
  requestAnimationFrame(() => requestAnimationFrame(() => {
    root.querySelectorAll('.ring[data-anim="1"]').forEach(r => {
      r.querySelector(".ra").style.strokeDasharray = r.dataset.pct + " 100";
      r.removeAttribute("data-anim");
    });
  }));
}

// burst of confetti from a point on the screen
function confetti(x, y, n) {
  if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const colors = ["#3df08a", "#c6f432", "#ffd75e", "#ff5c7a", "#2aabee", "#ffffff"];
  for (let i = 0; i < (n || 30); i++) {
    const p = document.createElement("i");
    p.className = "cf";
    const a = Math.random() * Math.PI * 2, d = 60 + Math.random() * 150;
    p.style.cssText = "left:" + x + "px;top:" + y + "px;background:" + colors[i % colors.length] +
      ";--dx:" + (Math.cos(a) * d) + "px;--dy:" + (Math.sin(a) * d - 70) + "px;--r:" + (Math.random() * 720 - 360) + "deg";
    document.body.appendChild(p);
    setTimeout(() => p.remove(), 1100);
  }
}

// ripple on every big button
document.addEventListener("pointerdown", e => {
  const b = e.target.closest(".cta2, .btn, .ab, .act, .fchips button, .ttabs button, .mtabs button");
  if (!b || b.disabled) return;
  const r = b.getBoundingClientRect(), d = Math.max(r.width, r.height);
  const s = document.createElement("span");
  s.className = "ripple";
  s.style.cssText = "width:" + d + "px;height:" + d + "px;left:" + (e.clientX - r.left - d / 2) + "px;top:" + (e.clientY - r.top - d / 2) + "px";
  b.appendChild(s);
  setTimeout(() => s.remove(), 600);
});

// ---------- trader profile popup (works from any page) ----------
function tradeRow(t, cls) {
  const img = t.image && t.image.startsWith("https://")
    ? `<img src="${esc(t.image)}" data-l="${esc((t.symbol || "?")[0])}" alt="" loading="lazy">`
    : `<div class="ph">${esc((t.symbol || "?")[0])}</div>`;
  const mc = t.entry_mcap && t.mcap ? "$" + compact(t.entry_mcap) + " → $" + compact(t.mcap) + " MC" : "";
  const pc = t.pnl_pct == null ? "" : (t.pnl_pct >= 0 ? "+" : "") + t.pnl_pct.toFixed(0) + "%";
  return `<div class="top-tr">${img}<div class="tt"><b>${esc(t.symbol)}</b><small>${mc}</small></div>
    <div class="${cls}">${solMoney(t.pnl_sol, true)}<small class="${cls}">${pc}</small></div></div>`;
}
async function openProfile(name) {
  const modal = document.getElementById("profModal"), body = document.getElementById("profBody");
  body.innerHTML = '<div class="empty">Loading…</div>';
  modal.hidden = false;
  try {
    const r = await fetch("/api/trader/" + encodeURIComponent(name));
    const d = await r.json();
    if (!r.ok) { body.innerHTML = '<div class="empty">' + esc(d.error || "Not found") + "</div>"; return; }
    const joined = new Date(d.joined * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
    const list = (arr, cls) => arr.length ? arr.map(t => tradeRow(t, cls)).join("") : '<div class="empty small">None yet</div>';
    body.innerHTML = `
      <div class="pf-head"><div class="pf-av">${esc(d.username[0].toUpperCase())}</div>
        <div><h3>${dotHTML(d.online)}${esc(d.username)}</h3><small>${d.online ? "Online now · " : ""}Joined ${joined}</small></div>
        ${d.rewards ? `<span class="pf-badge">🎁 ${d.rewards}x winner</span>` : ""}</div>
      <div class="pf-ringrow">${ringHTML(d.win_rate, 96)}
        <div class="pf-legend"><div><span>Win rate</span><b>${d.win_rate == null ? "–" : d.win_rate.toFixed(0) + "%"}</b></div>
          <div class="w"><span>Wins</span><b>${d.wins}</b></div><div class="l"><span>Losses</span><b>${d.losses}</b></div></div></div>
      <div class="pgrid">
        <div class="stat"><span>Balance</span><b>${solMoney(d.total_sol)}</b></div>
        <div class="stat"><span>Realized P&amp;L</span><b class="${d.net_sol >= 0 ? "up" : "dn"}">${solMoney(d.net_sol, true)}</b></div>
        <div class="stat"><span>Profit today</span><b class="${d.today_profit_sol >= 0 ? "up" : "dn"}">${solMoney(d.today_profit_sol, true)}</b></div>
        <div class="stat"><span>Trades</span><b>${d.trades}</b></div>
      </div>
      <h4 class="pf-sec">🏆 Top wins</h4>${list(d.top_wins, "up")}
      <h4 class="pf-sec">💀 Top losses</h4>${list(d.top_losses, "dn")}`;
    fixImgs(body); animateRings(body);
  } catch (e) { body.innerHTML = '<div class="empty">Network error</div>'; }
}
document.getElementById("profClose").addEventListener("click", () => { document.getElementById("profModal").hidden = true; });
document.getElementById("profModal").addEventListener("click", e => { if (e.target.id === "profModal") e.target.hidden = true; });

// ---------- search bar: coin contract address OR a trader's username ----------
function bindSearch(form, input, sug, onDone) {
  const errBox = {};
  Object.defineProperty(errBox, "textContent", { set(v) { if (v) toast(v); } });
  const hide = () => { sug.classList.remove("on"); sug.innerHTML = ""; };
  let timer = null;

  async function suggest() {
    const q = input.value.trim();
    if (!q) { hide(); return; }
    let html;
    if (CA_TEST.test(q)) {
      html = `<div class="gs-item" data-ca="${esc(q)}"><span class="gs-ic">🔎</span><div><b>Open this token</b><small>${esc(q.slice(0, 6))}…${esc(q.slice(-6))}</small></div></div>`;
    } else if (/^[A-Za-z0-9_]{1,16}$/.test(q)) {
      let users = [];
      try { users = (await (await fetch("/api/search?q=" + encodeURIComponent(q))).json()).users || []; } catch (e) {}
      if (input.value.trim() !== q) return;            // you kept typing
      html = users.length
        ? users.map(u => `<div class="gs-item" data-user="${esc(u.username)}"><span class="gs-ic">👤</span><div><b>${dotHTML(u.online)}${esc(u.username)}</b><small>${u.online ? "Online now" : "Offline"} · tap to see their stats</small></div></div>`).join("")
        : `<div class="gs-item none"><span class="gs-ic">🤷</span><div><b>No trader found</b><small>Paste a contract address to find a coin</small></div></div>`;
    } else {
      html = `<div class="gs-item none"><span class="gs-ic">🤷</span><div><b>Try a contract address or a username</b></div></div>`;
    }
    sug.innerHTML = html;
    sug.classList.add("on");
  }
  function go(el) {
    if (!el || (!el.dataset.ca && !el.dataset.user)) return false;
    const ca = el.dataset.ca, user = el.dataset.user;
    input.value = ""; hide(); if (onDone) onDone();
    if (ca) searchCA(ca, errBox); else openProfile(user);
    return true;
  }
  input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(suggest, 180); });
  input.addEventListener("focus", () => { if (input.value.trim()) suggest(); });
  sug.addEventListener("click", e => go(e.target.closest(".gs-item")));
  form.addEventListener("submit", async e => {
    e.preventDefault();
    if (!input.value.trim()) return;
    await suggest();
    if (!go(sug.querySelector(".gs-item[data-ca], .gs-item[data-user]"))) toast("No trader or coin found");
  });
  document.addEventListener("click", e => { if (!form.contains(e.target)) hide(); });
}
function openSearch() {
  document.getElementById("gsov").hidden = false;
  setTimeout(() => document.getElementById("gInput2").focus(), 40);
}
function closeSearch() { document.getElementById("gsov").hidden = true; }
bindSearch(document.getElementById("gSearch"), document.getElementById("gInput"), document.getElementById("gSug"));
bindSearch(document.getElementById("gSearch2"), document.getElementById("gInput2"), document.getElementById("gSug2"), closeSearch);
document.getElementById("gsClose").addEventListener("click", closeSearch);
document.addEventListener("keydown", e => { if (e.key === "Escape") { closeSearch(); document.getElementById("profModal").hidden = true; } });
{ const st = document.getElementById("searchTop"); if (st) st.addEventListener("click", openSearch); }


// =====================================================================
// Stage 10: online dots, heartbeat, reward celebration card
// =====================================================================
// green dot = online right now, grey = offline
function dotHTML(online) { return '<i class="pdot ' + (online ? "on" : "off") + '" title="' + (online ? "Online" : "Offline") + '"></i>'; }

// tell the server we're here (only while the tab is visible)
function ping() {
  if (!window.ME || document.visibilityState !== "visible") return;
  fetch("/api/ping", { method: "POST" }).catch(() => {});
}
setInterval(ping, 30000);
document.addEventListener("visibilitychange", ping);

// "you won the leaderboard" card. The server hands each reward out ONCE.
function showCelebration(list) {
  if (!list || !list.length) return;
  const total = list.reduce((s, r) => s + r.sol, 0);
  const unclaimed = list.filter(r => !r.claimed).reduce((s, r) => s + r.sol, 0);
  const best = list.reduce((a, r) => r.place < a.place ? r : a, list[0]);
  const medal = n => n === 1 ? "🥇" : n === 2 ? "🥈" : n === 3 ? "🥉" : "🏅";
  const $c = id => document.getElementById(id);
  $c("celeIcon").textContent = medal(best.place);
  $c("celeTitle").textContent = list.length === 1
    ? "You finished #" + best.place + " on the leaderboard!"
    : "You won " + list.length + " daily rewards!";
  $c("celeText").textContent = unclaimed > 0
    ? "Claim your +" + total + " SOL reward."
    : "+" + total + " demo SOL was added to your balance.";
  $c("celeList").innerHTML = list.map(r =>
    `<div class="cele-row"><span>${medal(r.place)} #${r.place} · ${esc(r.day)}</span><b class="${r.profit_sol >= 0 ? "up" : "dn"}">${solMoney(r.profit_sol, true)}</b><span class="up">+${r.sol} SOL</span></div>`).join("");
  $c("celeClaim").hidden = unclaimed <= 0;
  $c("celeClose").textContent = unclaimed > 0 ? "Not now" : "Awesome!";
  $c("celeModal").hidden = false;
  setTimeout(() => confetti(window.innerWidth / 2, window.innerHeight / 3, 80), 250);
  setTimeout(() => confetti(window.innerWidth / 3, window.innerHeight / 2, 40), 650);
}
document.getElementById("celeClose").addEventListener("click", () => { document.getElementById("celeModal").hidden = true; });
document.getElementById("celeClaim").addEventListener("click", async () => {
  const res = await api("/api/rewards/claim");
  if (!res.ok) { toast(res.data.error || "Couldn't claim"); return; }
  window.ME.sol = res.data.balance_sol;
  paintBal();
  document.getElementById("celeModal").hidden = true;
  toast("+" + res.data.claimed_sol + " SOL claimed! 🎉");
  confetti(window.innerWidth / 2, window.innerHeight / 2, 60);
});


// ---- live community activity ----
(function activityNotifications(){
  const btn=document.getElementById('noticeBtn'), panel=document.getElementById('noticePanel');
  if(!btn || !panel) return;
  const list=document.getElementById('noticeList'), badge=document.getElementById('noticeCount');
  let newest=0, unread=0, busy=false;
  const fmtAgo=ts=>{const s=Math.max(0,Math.floor(Date.now()/1000-ts));return s<60?s+'s ago':s<3600?Math.floor(s/60)+'m ago':Math.floor(s/3600)+'h ago'};
  async function refresh(){if(busy)return;busy=true;try{
    const r=await fetch('/api/activity',{cache:'no-store'}); if(!r.ok) return; const rows=await r.json();
    if(!Array.isArray(rows))return;
    const fresh=rows.filter(x=>Number(x.id)>newest);
    if(newest && fresh.length) unread=Math.min(99,unread+fresh.length);
    newest=Math.max(newest,...rows.map(x=>Number(x.id)||0));
    badge.textContent=unread>99?'99+':String(unread); badge.hidden=!unread;
    list.innerHTML=rows.length?rows.map(x=>`<div class="notice-item"><span class="notice-dot ${x.side==='buy'?'buy':'sell'}"></span><div><b>${esc(x.username)}</b> ${x.side==='buy'?'bought':'sold'} <b>${esc(x.symbol||'TOKEN')}</b><small>${Number(x.sol||0).toFixed(4)} SOL · ${fmtAgo(x.ts)}</small></div></div>`).join(''):'<div class="notice-empty">No trades yet. Be the first!</div>';
  }catch(e){}finally{busy=false}}
  btn.addEventListener('click',()=>{panel.hidden=!panel.hidden;if(!panel.hidden){unread=0;badge.hidden=true;}});
  document.getElementById('noticeRead').addEventListener('click',()=>{unread=0;badge.hidden=true;});
  document.addEventListener('click',e=>{if(!e.target.closest('.notice-wrap'))panel.hidden=true;});
  refresh(); setInterval(refresh,12000);
})();

// A shareable PNG receipt for completed sells. Preview first; the user chooses whether to save it.
let pnlPreviewUrl = "";
let pnlDownloadName = "sol-demo-trade-receipt.png";

function ensurePnlModal() {
  let modal = document.getElementById("pnlModal");
  if (modal) return modal;
  modal = document.createElement("div");
  modal.id = "pnlModal";
  modal.className = "pnl-modal-layer";
  modal.hidden = true;
  modal.setAttribute("role", "dialog");
  modal.setAttribute("aria-modal", "true");
  modal.setAttribute("aria-labelledby", "pnlModalTitle");
  modal.innerHTML = `
    <section class="pnl-dialog">
      <header class="pnl-dialog-head">
        <div><span class="pnl-eyebrow">TRADE COMPLETE</span><h2 id="pnlModalTitle">Your P&amp;L card is ready</h2><p>Preview it first. Download only when you're happy with it.</p></div>
        <button class="pnl-close" type="button" aria-label="Close preview">×</button>
      </header>
      <div class="pnl-preview-frame"><img class="pnl-preview-img" alt="Preview of your simulated trade P&amp;L card"></div>
      <footer class="pnl-dialog-foot"><span class="pnl-disclaimer">SIMULATED TRADE · NO REAL FUNDS</span><div class="pnl-actions"><button type="button" class="pnl-cancel">Close</button><button type="button" class="pnl-save">↓ Download PNG</button></div></footer>
    </section>`;
  document.body.appendChild(modal);
  const close = () => {
    modal.hidden = true;
    document.body.classList.remove("pnl-open");
  };
  modal.querySelector(".pnl-close").addEventListener("click", close);
  modal.querySelector(".pnl-cancel").addEventListener("click", close);
  modal.addEventListener("click", e => { if (e.target === modal) close(); });
  modal.querySelector(".pnl-save").addEventListener("click", () => {
    if (!pnlPreviewUrl) return;
    const a = document.createElement("a");
    a.href = pnlPreviewUrl;
    a.download = pnlDownloadName;
    document.body.appendChild(a);
    a.click();
    a.remove();
    if (typeof toast === "function") toast("P&L card downloaded");
  });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && !modal.hidden) close();
  });
  return modal;
}

function drawPnlCard(trade) {
  const canvas = document.createElement("canvas");
  canvas.width = 1600;
  canvas.height = 900;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("Canvas is unavailable");

  const pnlSol = Number(trade.pnl_sol || 0);
  const roi = Number(trade.pnl_pct || 0);
  const positive = pnlSol >= 0;
  const accent = positive ? "#42ed9a" : "#ff7189";
  const solPrice = Number(trade.sol_price || window.SOL_PRICE || 0);
  const pnlUsd = pnlSol * solPrice;
  const exitSol = Number(trade.sol || 0);
  const exitUsd = Number(trade.usd || (exitSol * solPrice));
  const token = String(trade.symbol || "TOKEN").toUpperCase().slice(0, 18);
  const sold = Number(trade.tokens || 0);
  const date = new Date((Number(trade.ts) || Date.now() / 1000) * 1000);
  const dateText = date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
  const usd = n => (n < 0 ? "-" : "") + "$" + Math.abs(Number(n || 0)).toLocaleString("en-US", { maximumFractionDigits: 2 });
  const compactTokens = sold.toLocaleString("en-US", { maximumFractionDigits: 3 });

  function rounded(x, y, w, h, r, fill, stroke) {
    ctx.beginPath();
    ctx.moveTo(x + r, y); ctx.lineTo(x + w - r, y); ctx.quadraticCurveTo(x + w, y, x + w, y + r);
    ctx.lineTo(x + w, y + h - r); ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
    ctx.lineTo(x + r, y + h); ctx.quadraticCurveTo(x, y + h, x, y + h - r);
    ctx.lineTo(x, y + r); ctx.quadraticCurveTo(x, y, x + r, y); ctx.closePath();
    if (fill) { ctx.fillStyle = fill; ctx.fill(); }
    if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = 2; ctx.stroke(); }
  }
  function textFit(text, x, y, maxWidth, size, weight, color, family) {
    let fontSize = size;
    ctx.textAlign = "left";
    do { ctx.font = `${weight} ${fontSize}px ${family || "Arial, sans-serif"}`; fontSize -= 2; }
    while (ctx.measureText(String(text)).width > maxWidth && fontSize > 18);
    ctx.fillStyle = color;
    ctx.fillText(String(text), x, y);
  }
  function label(text, x, y) {
    ctx.font = "800 19px Arial, sans-serif";
    ctx.fillStyle = "#8492a4";
    ctx.fillText(text.toUpperCase(), x, y);
  }

  // Background, soft light and decorative grid.
  const bg = ctx.createLinearGradient(0, 0, 1600, 900);
  bg.addColorStop(0, "#111b25"); bg.addColorStop(.52, "#0b1119"); bg.addColorStop(1, "#080d13");
  ctx.fillStyle = bg; ctx.fillRect(0, 0, 1600, 900);
  const glow = ctx.createRadialGradient(1340, 100, 20, 1340, 100, 600);
  glow.addColorStop(0, positive ? "#42ed9a2b" : "#ff71892b"); glow.addColorStop(1, "#42ed9a00");
  ctx.fillStyle = glow; ctx.fillRect(700, 0, 900, 600);
  ctx.strokeStyle = "#ffffff08"; ctx.lineWidth = 1;
  for (let x = 0; x <= 1600; x += 80) { ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, 900); ctx.stroke(); }
  for (let y = 0; y <= 900; y += 80) { ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(1600, y); ctx.stroke(); }
  ctx.fillStyle = accent; ctx.fillRect(0, 0, 1600, 10);
  ctx.fillStyle = accent; ctx.fillRect(76, 70, 8, 72);

  // Brand and receipt status.
  ctx.textAlign = "left";
  ctx.font = "900 39px Arial, sans-serif"; ctx.fillStyle = "#f5f8fb"; ctx.fillText("SOL DEMO", 108, 104);
  ctx.font = "700 17px Arial, sans-serif"; ctx.fillStyle = "#91a0b1"; ctx.fillText("TERMINAL  /  PERFORMANCE RECEIPT", 108, 137);
  rounded(1270, 76, 250, 54, 27, positive ? "#123225" : "#391b25", positive ? "#42ed9a66" : "#ff718966");
  ctx.font = "900 17px Arial, sans-serif"; ctx.fillStyle = accent; ctx.textAlign = "center";
  ctx.fillText(positive ? "PROFITABLE EXIT" : "LOSS REALIZED", 1395, 110);
  ctx.textAlign = "left";

  // Main result panel.
  rounded(76, 190, 900, 570, 30, "#111923e8", "#ffffff16");
  label("Closed position", 120, 250);
  textFit("$" + token, 120, 328, 790, 72, 900, "#f4f7fb");
  ctx.font = "800 19px Arial, sans-serif"; ctx.fillStyle = "#8f9daf"; ctx.fillText("REALIZED P&L", 122, 397);
  textFit((positive ? "+" : "") + pnlSol.toFixed(5) + " SOL", 118, 505, 820, 106, 900, accent);
  rounded(120, 545, 290, 68, 18, positive ? "#123326" : "#3b1c26", positive ? "#42ed9a55" : "#ff718955");
  ctx.font = "900 29px Arial, sans-serif"; ctx.fillStyle = accent; ctx.fillText((roi >= 0 ? "+" : "") + roi.toFixed(2) + "% ROI", 146, 588);
  ctx.font = "700 20px Arial, sans-serif"; ctx.fillStyle = "#8f9daf"; ctx.fillText("Estimated USD result", 122, 670);
  ctx.font = "900 39px Arial, sans-serif"; ctx.fillStyle = "#f2f6f9"; ctx.fillText(usd(pnlUsd), 122, 720);

  // Detail panel.
  rounded(1010, 190, 510, 570, 30, "#101720e8", "#ffffff16");
  label("Trade details", 1054, 250);
  const details = [
    ["Tokens sold", compactTokens],
    ["Exit value", exitSol.toFixed(5) + " SOL"],
    ["Exit value (USD)", usd(exitUsd)],
    ["Exit price", trade.price_usd ? usd(trade.price_usd) : "—"],
    ["Entry market cap", trade.entry_mcap ? usd(trade.entry_mcap) : "—"],
    ["Exit market cap", trade.mcap ? usd(trade.mcap) : "—"],
  ];
  let y = 318;
  details.forEach((row, index) => {
    if (index) { ctx.strokeStyle = "#ffffff14"; ctx.beginPath(); ctx.moveTo(1054, y - 25); ctx.lineTo(1476, y - 25); ctx.stroke(); }
    ctx.font = "700 17px Arial, sans-serif"; ctx.fillStyle = "#8391a2"; ctx.fillText(row[0], 1054, y);
    textFit(row[1], 1054, y + 34, 420, 24, 800, "#edf2f6");
    y += 73;
  });

  // Footer.
  ctx.strokeStyle = "#ffffff20"; ctx.beginPath(); ctx.moveTo(76, 802); ctx.lineTo(1520, 802); ctx.stroke();
  ctx.font = "700 17px Arial, sans-serif"; ctx.fillStyle = "#8190a1";
  ctx.fillText(dateText + (trade.username ? "  ·  " + String(trade.username).slice(0, 20) : ""), 78, 844);
  ctx.textAlign = "right"; ctx.fillStyle = "#657486";
  ctx.fillText("PAPER TRADING ONLY  ·  NO REAL FUNDS OR TRANSACTIONS", 1520, 844);
  ctx.textAlign = "left";
  return canvas.toDataURL("image/png");
}

window.downloadPnlCard = function(trade) {
  const modal = ensurePnlModal();
  try {
    pnlPreviewUrl = drawPnlCard(trade || {});
    const symbol = String((trade && trade.symbol) || "trade").replace(/[^a-z0-9_-]/gi, "_");
    const stamp = Math.floor(Number((trade && trade.ts) || Date.now() / 1000));
    pnlDownloadName = `sol-demo-${symbol}-${stamp}-pnl.png`;
    modal.querySelector(".pnl-preview-img").src = pnlPreviewUrl;
    modal.hidden = false;
    document.body.classList.add("pnl-open");
    modal.querySelector(".pnl-save").focus({ preventScroll: true });
  } catch (err) {
    console.error("Could not render PNL card", err);
    if (typeof toast === "function") toast("Couldn't create the P&L preview");
  }
};

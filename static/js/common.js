// ---- helpers shared by every page ----
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}

function profileAvatarHTML(src, name, cls = "user-avatar") {
  const safeSrc = typeof src === "string" && (/^data:image\//i.test(src) || /^https:\/\//i.test(src) || src.startsWith("/static/") || /^\/api\/avatar\/[A-Za-z0-9_]{3,16}(\?v=[a-f0-9]+)?$/.test(src)) ? src : "";
  const avatarClass = [...new Set(["user-avatar", ...String(cls || "").split(/\s+/).filter(Boolean)])].join(" ");
  return safeSrc
    ? `<span class="${avatarClass}"><img src="${esc(safeSrc)}" alt="" loading="lazy" decoding="async"></span>`
    : `<span class="${avatarClass} fallback">${esc((name || "?").slice(0, 1).toUpperCase())}</span>`;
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
  t.classList.remove("toast-action");
  t.removeAttribute("role"); t.removeAttribute("tabindex"); t.removeAttribute("aria-label"); delete t.dataset.href;
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.remove("show"), 2800);
}

// Achievement details and durable popup delivery. The server only marks a
// notice as seen after this browser closes its popup, so reloads can retry it.
let achievementQueue = [], achievementDialogBusy = false;
let achievementQueuedIds = new Set(), activeAchievementNotice = null;
window.showAchievementInfo = function(item, unlocked = true) {
  if (!item) return;
  const modal = document.getElementById("achievementInfoModal");
  if (!modal) { toast((unlocked ? "🏅 Unlocked · " : "🏅 ") + (item.name || "Achievement")); return; }
  document.getElementById("achievementInfoTitle").textContent = item.name || "Achievement";
  modal.querySelector(".profile-eyebrow").textContent = unlocked ? "ACHIEVEMENT UNLOCKED" : "ACHIEVEMENT DETAILS";
  document.getElementById("achievementInfoText").textContent = item.description || "A milestone in your demo terminal journey.";
  document.getElementById("achievementInfoEmblem").textContent = item.glyph || "✦";
  const reward = document.getElementById("achievementInfoReward");
  reward.textContent = item.theme && String(item.theme).startsWith("theme_")
    ? "Cosmetic reward: " + item.theme.replace("theme_", "").replaceAll("_", " ") + " profile theme"
    : (unlocked ? "Added to your achievement collection." : "Achievement details");
  modal.hidden = false;
  modal.dataset.unlocked = unlocked ? "1" : "0";
};
async function acknowledgeAchievementNotice(item) {
  if (!item || !item.id || !window.ME) return;
  const result = await api("/api/achievements/ack", { ids: [item.id] });
  if (!result.ok) {
    // Keep the notice retryable in this tab as well as on the next page load.
    achievementQueuedIds.delete(item.id);
    setTimeout(() => window.notifyAchievementUnlocks([item]), 2500);
  }
}
function showNextAchievement() {
  if (!achievementQueue.length) {
    achievementDialogBusy = false;
    activeAchievementNotice = null;
    return;
  }
  achievementDialogBusy = true;
  const item = achievementQueue.shift();
  activeAchievementNotice = item;
  const modal = document.getElementById("achievementInfoModal");
  if (!modal) {
    toast("🏅 Unlocked · " + (item.name || "Achievement"));
    activeAchievementNotice = null;
    acknowledgeAchievementNotice(item);
    setTimeout(showNextAchievement, 220);
    return;
  }
  window.showAchievementInfo(item, true);
}
window.notifyAchievementUnlocks = function (items) {
  if (!Array.isArray(items) || !items.length) return;
  for (const item of items) {
    if (!item || !item.id || achievementQueuedIds.has(item.id)) continue;
    achievementQueuedIds.add(item.id);
    achievementQueue.push(item);
  }
  if (!achievementDialogBusy && achievementQueue.length) setTimeout(showNextAchievement, 450);
};
(function bindAchievementDialog() {
  const modal = document.getElementById("achievementInfoModal");
  if (!modal) return;
  const close = () => {
    if (modal.hidden) return;
    modal.hidden = true;
    const finished = activeAchievementNotice;
    activeAchievementNotice = null;
    if (finished) acknowledgeAchievementNotice(finished);
    if (achievementDialogBusy) setTimeout(showNextAchievement, 220);
  };
  document.getElementById("achievementInfoClose").addEventListener("click", close);
  document.getElementById("achievementInfoDone").addEventListener("click", close);
  modal.addEventListener("click", e => { if (e.target === modal) close(); });
  document.addEventListener("keydown", e => { if (e.key === "Escape" && !modal.hidden) close(); });
})();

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

// ---- simulated demo-SOL tipping (SOL or USD input, optional personal note) ----
let activeTipRecipient = "", tipRequestId = "", tipSaving = false, tipCurrency = "sol";
function makeTipRequestId() {
  if (window.crypto && typeof window.crypto.randomUUID === "function") return window.crypto.randomUUID().replace(/-/g, "");
  return "tip" + Date.now().toString(36) + Math.random().toString(36).slice(2, 18);
}
function tipUsd(value) {
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 2 }).format(value);
}
function updateTipConversionPreview() {
  const input = document.getElementById("tipAmount");
  const preview = document.getElementById("tipConversionPreview");
  if (!input || !preview) return;
  const value = Number(input.value), price = Number(window.SOL_PRICE || 0);
  if (!input.value || !Number.isFinite(value) || value <= 0) {
    preview.textContent = price > 0 ? `Live quote: 1 demo SOL ≈ ${tipUsd(price)}.` : "Enter an amount to preview the conversion.";
    return;
  }
  if (price <= 0) {
    preview.textContent = tipCurrency === "usd" ? "Live SOL/USD quote unavailable. USD tips are temporarily unavailable." : "USD equivalent will appear when the live SOL quote is available.";
    return;
  }
  if (tipCurrency === "usd") {
    const sol = value / price;
    preview.textContent = `You will send approximately ${sol.toFixed(6).replace(/0+$/, "").replace(/\.$/, "")} demo SOL (${tipUsd(value)}).`;
  } else {
    preview.textContent = `USD equivalent: approximately ${tipUsd(value * price)}.`;
  }
}
function setTipCurrency(currency) {
  tipCurrency = currency === "usd" ? "usd" : "sol";
  const input = document.getElementById("tipAmount");
  if (!input) return;
  const price = Number(window.SOL_PRICE || 0);
  const usd = tipCurrency === "usd";
  document.querySelectorAll("[data-tip-currency]").forEach(button => {
    const active = button.dataset.tipCurrency === tipCurrency;
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", active ? "true" : "false");
  });
  document.getElementById("tipAmountLabel").textContent = usd ? "Amount in USD" : "Amount in demo SOL";
  document.getElementById("tipAmountPrefix").textContent = usd ? "$" : "◎";
  document.getElementById("tipAmountSuffix").textContent = usd ? "USD" : "DEMO SOL";
  input.min = usd && price > 0 ? String((price * 0.001).toFixed(6)) : (usd ? "0.01" : "0.001");
  input.max = usd && price > 0 ? String(100000 * price) : (usd ? "100000000" : "100000");
  input.step = "any";
  input.placeholder = usd ? "1.00" : "0.100";
  input.value = "";
  updateTipConversionPreview();
}
window.openTipModal = function(username) {
  if (!window.ME) { openAuth("login"); return; }
  const name = String(username || "").trim();
  if (!/^[A-Za-z0-9_]{3,16}$/.test(name)) { toast("That username is not valid"); return; }
  if (window.ME.username.toLowerCase() === name.toLowerCase()) { toast("You can't tip your own account"); return; }
  activeTipRecipient = name; tipRequestId = makeTipRequestId();
  document.getElementById("tipRecipientLabel").textContent = "@" + name;
  document.getElementById("tipAmount").value = "";
  document.getElementById("tipNote").value = "";
  document.getElementById("tipNoteCount").textContent = "0 / 180";
  document.getElementById("tipError").textContent = "";
  const balance = Number(window.ME.sol || 0), price = Number(window.SOL_PRICE || 0);
  document.getElementById("tipBalanceNote").textContent = "Available cash: " + balance.toFixed(4) + " demo SOL" + (price > 0 ? " (≈ " + tipUsd(balance * price) + ")" : "");
  setTipCurrency("sol");
  document.getElementById("tipSend").disabled = false;
  document.getElementById("tipSend").classList.remove("is-sending");
  document.getElementById("tipSend").textContent = "↗ Send demo SOL";
  document.getElementById("tipModal").hidden = false;
  setTimeout(() => document.getElementById("tipAmount").focus(), 80);
};
(function bindTipModal() {
  const modal = document.getElementById("tipModal");
  const sentModal=document.getElementById("tipSentModal");
  const closeSent=()=>{if(sentModal)sentModal.hidden=true;};
  if(sentModal){
    document.getElementById("tipSentClose").addEventListener("click",closeSent);
    document.getElementById("tipSentDone").addEventListener("click",closeSent);
    sentModal.addEventListener("click",e=>{if(e.target===sentModal)closeSent();});
  }
  if (!modal) return;
  const close = () => { if (tipSaving) return; modal.hidden = true; };
  document.getElementById("tipClose").addEventListener("click", close);
  modal.addEventListener("click", e => { if (e.target === modal) close(); });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && !modal.hidden) close();
    if (e.key === "Escape" && sentModal && !sentModal.hidden) closeSent();
  });
  document.querySelectorAll("[data-tip-currency]").forEach(button => button.addEventListener("click", () => setTipCurrency(button.dataset.tipCurrency)));
  document.getElementById("tipAmount").addEventListener("input", updateTipConversionPreview);
  document.getElementById("tipNote").addEventListener("input", e => {
    document.getElementById("tipNoteCount").textContent = e.target.value.length + " / 180";
  });
  document.addEventListener("solprice", () => {
    if (!modal.hidden) {
      const balance = Number(window.ME && window.ME.sol || 0), price = Number(window.SOL_PRICE || 0);
      document.getElementById("tipBalanceNote").textContent = "Available cash: " + balance.toFixed(4) + " demo SOL" + (price > 0 ? " (≈ " + tipUsd(balance * price) + ")" : "");
      const input = document.getElementById("tipAmount");
      if (input) {
        input.min = tipCurrency === "usd" && price > 0 ? String((price * 0.001).toFixed(6)) : (tipCurrency === "usd" ? "0.01" : "0.001");
        input.max = tipCurrency === "usd" && price > 0 ? String(100000 * price) : (tipCurrency === "usd" ? "100000000" : "100000");
      }
      updateTipConversionPreview();
    }
  });
  document.getElementById("tipForm").addEventListener("submit", async e => {
    e.preventDefault();
    if (tipSaving || !window.ME || !activeTipRecipient) return;
    const amount = Number(document.getElementById("tipAmount").value);
    const note = document.getElementById("tipNote").value.trim();
    const price = Number(window.SOL_PRICE || 0);
    const error = document.getElementById("tipError"), button = document.getElementById("tipSend");
    error.textContent = "";
    if (!Number.isFinite(amount) || amount <= 0) { error.textContent = "Enter a valid tip amount."; return; }
    if (note.length > 180) { error.textContent = "Notes must be 180 characters or fewer."; return; }
    if (tipCurrency === "usd" && price <= 0) { error.textContent = "The live SOL/USD quote is unavailable. Please try again shortly."; return; }
    const estimatedSol = tipCurrency === "usd" ? amount / price : amount;
    if (!Number.isFinite(estimatedSol) || estimatedSol < 0.001 || estimatedSol > 100000) {
      error.textContent = tipCurrency === "usd" ? "The USD amount must convert to at least 0.001 and no more than 100,000 demo SOL." : "Enter between 0.001 and 100,000 demo SOL.";
      return;
    }
    tipSaving = true; button.disabled = true; button.classList.add("is-sending"); button.textContent = "Sending…";
    const result = await api("/api/tip", { recipient: activeTipRecipient, amount, currency: tipCurrency, note, request_id: tipRequestId });
    if (!result.ok) {
      error.textContent = result.data.error || "Tip could not be sent. Please retry.";
      tipSaving = false; button.disabled = false; button.classList.remove("is-sending"); button.textContent = "↗ Send demo SOL";
      if (result.data.balance_sol != null && window.ME) { window.ME.sol = Number(result.data.balance_sol); paintBal(); }
      return;
    }
    window.ME.sol = Number(result.data.balance_sol); paintBal();
    const sentAmount = Number(result.data.amount_sol || estimatedSol);
    const sentText = sentAmount.toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
    const recipient = result.data.recipient || activeTipRecipient;
    modal.hidden = true; tipSaving = false; tipRequestId = "";
    button.classList.remove("is-sending");
    const feeSol = Number(result.data.fee_sol || 0);
    const totalDebit = Number(result.data.total_debit_sol || (sentAmount + feeSol));
    document.getElementById("tipSentMessage").textContent = `Your demo tip was delivered to @${recipient}.`;
    document.getElementById("tipSentAmount").textContent = `${sentText} demo SOL`;
    document.getElementById("tipSentFee").textContent = `$${Number(result.data.fee_usd || 0.10).toFixed(2)} · ${feeSol.toFixed(6)} SOL`;
    document.getElementById("tipSentTotal").textContent = `${totalDebit.toFixed(6)} demo SOL`;
    const receiptNote=document.getElementById("tipSentNote");
    receiptNote.textContent=note; receiptNote.hidden=!note;
    document.getElementById("tipSentModal").hidden=false;
    if (window.SolSound && !result.data.already_processed) SolSound.play("tip", { id: "tipsent:" + (result.data.request_id || result.data.id || Date.now()) });
    confetti(window.innerWidth / 2, window.innerHeight / 3, 44);
    document.dispatchEvent(new CustomEvent("demo-tip-sent", { detail: result.data }));
    button.disabled = false; button.textContent = "↗ Send demo SOL";
  });
})();

// ---- live SOL price in the header (every 12 seconds to reduce API and DB pressure) ----
window.SOL_PRICE_TS = 0;
window.SOL_PRICE_SOURCE = null;
window.SOL_PRICE_MAX_AGE_MS = 75000;
async function updateSol() {
  try {
    const r = await fetch("/api/sol", { cache: "no-store" });
    if (!r.ok) throw new Error("SOL reference quote unavailable");
    const d = await r.json();
    // The server refreshes this shared reference once per minute. Accept its
    // full validated cache lifetime instead of rejecting Jupiter after 12s.
    const maxAge = d.source === "DexPaprika" ? 90000 : 75000;
    const usable = Number.isFinite(Number(d.price)) && Number(d.price) > 0
      && !d.quote_stale && Number(d.quote_age_ms) <= maxAge;
    window.SOL_PRICE = usable ? Number(d.price) : null;
    window.SOL_PRICE_TS = usable ? Date.now() : 0;
    window.SOL_PRICE_MAX_AGE_MS = maxAge;
    window.SOL_PRICE_SOURCE = usable ? (d.source || "Market-data provider") : null;
    const priceNode = document.querySelector("#solPrice .sol-live-price");
    const labelNode = document.querySelector("#solPrice .sol-live-label");
    if (priceNode) {
      priceNode.textContent = usable ? "$" + window.SOL_PRICE.toFixed(2) : "—";
      priceNode.title = usable
        ? (d.status === "fallback" ? "Fallback reference from " : d.status === "delayed" ? "Delayed reference from " : "SOL/USD reference from ")
          + window.SOL_PRICE_SOURCE + " · checked " + Math.floor(Number(d.quote_age_ms || 0) / 1000) + "s ago"
        : "SOL/USD reference unavailable";
    }
    if (labelNode) labelNode.textContent = !usable ? "SOL/USD"
      : d.status === "fallback" ? "SOL REF" : d.status === "delayed" ? "DELAYED SOL" : "LIVE SOL";
    document.dispatchEvent(new Event("solprice"));
  } catch (e) {
    // Do not let a failed refresh leave an old SOL/USD conversion looking current.
    const allowedAge = Number(window.SOL_PRICE_MAX_AGE_MS) || 75000;
    if (!window.SOL_PRICE_TS || Date.now() - window.SOL_PRICE_TS > allowedAge) {
      window.SOL_PRICE = null;
      window.SOL_PRICE_SOURCE = null;
      const priceNode = document.querySelector("#solPrice .sol-live-price");
      if (priceNode) priceNode.textContent = "—";
      const labelNode = document.querySelector("#solPrice .sol-live-label");
      if (labelNode) labelNode.textContent = "SOL/USD";
      document.dispatchEvent(new Event("solprice"));
    }
  }
}
updateSol();
setInterval(updateSol, 12000);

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
  const avatar = window.ME.avatar ? `<img class="hdr-avatar" src="${esc(window.ME.avatar)}" alt="">` : `<span class="hdr-avatar hdr-avatar-fallback">${esc((window.ME.display_name || window.ME.username).slice(0,1).toUpperCase())}</span>`;
  a.innerHTML = `<a class="bal-chip" href="/profile/${encodeURIComponent(window.ME.username)}">${avatar}<span class="u">${esc(window.ME.display_name || window.ME.username)}</span><b id="hdrBal">–</b></a><a class="gear" href="/settings" aria-label="Settings">⚙</a>`;
  paintBal();
}
async function loadMe(attempt = 0) {
  try {
    const r = await fetch("/api/me", { cache: "no-store" });
    if (!r.ok) throw new Error("Account service temporarily unavailable");
    window.ME = (await r.json()).user;
  } catch (e) {
    // A short PostgreSQL network interruption should not immediately paint a
    // logged-in user as logged out. Retry before falling back to anonymous UI.
    if (attempt < 2) {
      setTimeout(() => loadMe(attempt + 1), 800 * (attempt + 1));
      return;
    }
  }
  window.ME_LOADED = true;
  paintAuth();
  document.dispatchEvent(new Event("me"));
  if (window.ME) {
    pollIncomingTips();
    window.notifyAchievementUnlocks(window.ME.new_achievements);
    if (window.ME.celebrate && window.ME.celebrate.length) showCelebration(window.ME.celebrate);
    window.ME.celebrate = null;
    ping();
    activityHeartbeat(0);
  }
}

// Durable incoming-tip popups: fetch after login, keep them pending until dismissed,
// and poll periodically so an already-open recipient session is notified too.
let incomingTipQueue = [], incomingTipIds = new Set(), incomingTipActive = null, incomingTipBusy = false, incomingTipPollBusy = false, incomingTipBaselined = false;
async function pollIncomingTips() {
  if (!window.ME || incomingTipPollBusy) return;
  incomingTipPollBusy = true;
  try {
    const response = await fetch("/api/tips/incoming", { cache: "no-store" });
    if (response.status === 401) return;
    if (!response.ok) return;
    const data = await response.json();
    if (data.balance_sol != null) {
      const balance = Number(data.balance_sol);
      if (Number.isFinite(balance)) { window.ME.sol = balance; paintBal(); }
    }
    // The first successful poll after a page load only establishes a baseline: anything already
    // waiting is "old" and stays silent. Only tips that arrive afterwards earn the ping, once each.
    const firstPoll = !incomingTipBaselined;
    for (const item of (Array.isArray(data.notifications) ? data.notifications : [])) {
      const id = Number(item.id);
      if (!Number.isSafeInteger(id) || id <= 0 || incomingTipIds.has(id)) continue;
      incomingTipIds.add(id);
      const alreadyHeard = window.SolSound ? SolSound.seen("tip", id) : true;
      incomingTipQueue.push({ ...item, id, _fresh: !firstPoll && !alreadyHeard });
    }
    incomingTipBaselined = true;
    showNextIncomingTip();
  } catch (e) { /* pending server notifications are retried on the next poll */ }
  finally { incomingTipPollBusy = false; }
}
function showNextIncomingTip() {
  if (incomingTipBusy || !incomingTipQueue.length || !window.ME) return;
  // Don't stack this dialog on top of login, achievement or reward dialogs.
  const competing = ["authModal", "achievementInfoModal", "celeModal", "tipModal"]
    .some(id => { const el = document.getElementById(id); return el && !el.hidden; });
  if (competing) { setTimeout(showNextIncomingTip, 900); return; }
  const modal = document.getElementById("tipReceivedModal");
  if (!modal) return;
  incomingTipBusy = true;
  incomingTipActive = incomingTipQueue.shift();
  const item = incomingTipActive;
  const amount = Number(item.amount_sol || 0);
  const amountText = amount.toLocaleString("en-US", { minimumFractionDigits: 3, maximumFractionDigits: 6 });
  const sender = "@" + String(item.sender_username || "A user");
  document.getElementById("tipReceivedMessage").textContent = sender + " sent you a demo tip. Check your balance — it's already been updated.";
  document.getElementById("tipReceivedAmount").textContent = "+" + amountText + " demo SOL";
  const quote = Number(item.sol_price || 0);
  document.getElementById("tipReceivedUsd").textContent = quote > 0
    ? "≈ " + tipUsd(amount * quote) + " USD at the transfer-time quote"
    : "USD equivalent unavailable for this transfer";
  const note = String(item.note || "").trim();
  document.getElementById("tipReceivedNoteText").textContent = note;
  document.getElementById("tipReceivedPersonalNote").hidden = !note;
  modal.hidden = false;
  if (item._fresh && window.SolSound) SolSound.play("notification", { id: "tipnote:" + item.id });
  requestAnimationFrame(() => setTimeout(() => confetti(window.innerWidth / 2, window.innerHeight / 3, 54), 120));
}
async function closeIncomingTipNotice() {
  const modal = document.getElementById("tipReceivedModal");
  if (!modal || modal.hidden || !incomingTipActive) return;
  const item = incomingTipActive;
  modal.hidden = true;
  incomingTipActive = null;
  incomingTipBusy = false;
  try {
    const response = await fetch("/api/tips/incoming/" + encodeURIComponent(item.id) + "/ack", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: "{}", cache: "no-store"
    });
    if (response.ok) incomingTipIds.delete(item.id);
    else setTimeout(() => { incomingTipQueue.unshift(item); showNextIncomingTip(); }, 5000);
  } catch (e) {
    // If acknowledgement fails, keep the same notification retryable in this session.
    setTimeout(() => { incomingTipQueue.unshift(item); showNextIncomingTip(); }, 5000);
  }
  setTimeout(showNextIncomingTip, 250);
}
(function bindIncomingTipNotice() {
  const modal = document.getElementById("tipReceivedModal");
  if (!modal) return;
  document.getElementById("tipReceivedCloseX").addEventListener("click", closeIncomingTipNotice);
  document.getElementById("tipReceivedCheck").addEventListener("click", async () => {
    await closeIncomingTipNotice();
    setTimeout(() => { location.assign("/portfolio"); }, 120);
  });
  modal.addEventListener("click", e => { if (e.target === modal) closeIncomingTipNotice(); });
  document.addEventListener("keydown", e => { if (e.key === "Escape" && !modal.hidden) closeIncomingTipNotice(); });
})();
setInterval(pollIncomingTips, 30000);

let heartbeatBusy=false;
async function activityHeartbeat(){if(!window.ME||heartbeatBusy||document.visibilityState!=="visible")return;heartbeatBusy=true;try{const r=await fetch("/api/activity/heartbeat",{method:"POST",headers:{"Content-Type":"application/json"},body:"{}",cache:"no-store"});if(r.ok){const d=await r.json();window.notifyAchievementUnlocks(d.new_achievements);if(Array.isArray(d.celebrate)&&d.celebrate.length)showCelebration(d.celebrate);}}catch(e){}finally{heartbeatBusy=false;}}
setInterval(activityHeartbeat,60000);
document.addEventListener("visibilitychange",()=>{if(document.visibilityState==="visible")activityHeartbeat();});

let riskMonitor = null, riskMonitorBusy = false;
async function checkPaperRisk() {
  if (!window.ME || riskMonitorBusy || document.visibilityState !== "visible") return;
  riskMonitorBusy = true;
  try {
    const result = await api("/api/risk/check");
    const closed = result.ok && Array.isArray(result.data.closed) ? result.data.closed : [];
    if (closed.length) {
      if (result.data.balance_sol != null) window.ME.sol = result.data.balance_sol;
      paintBal();
      document.dispatchEvent(new CustomEvent("riskexit", { detail: closed }));
      toast(closed.length === 1
        ? closed[0].reason + " triggered · simulated position closed"
        : closed.length + " simulated positions auto-closed");
    }
  } catch (e) { /* next visible check retries */ }
  finally { riskMonitorBusy = false; }
}
function syncPaperRiskMonitor() {
  if (window.ME && !riskMonitor) {
    checkPaperRisk();
    riskMonitor = setInterval(checkPaperRisk, 10000);
  } else if (!window.ME && riskMonitor) {
    clearInterval(riskMonitor); riskMonitor = null;
  }
}
document.addEventListener("me", syncPaperRiskMonitor);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && window.ME) checkPaperRisk();
});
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
  const creatingAccount = authMode === "signup";
  const res = await api(creatingAccount ? "/api/signup" : "/api/login",
                        { username: $a("aUser").value, password: $a("aPass").value });
  if (!res.ok) { $a("aErr").textContent = res.data.error || "Something went wrong"; return; }
  window.ME = res.data.user;
  $a("aPass").value = "";
  closeAuth();
  if (creatingAccount) { location.assign("/profile/edit"); return; }
  paintAuth();
  document.dispatchEvent(new Event("me"));
  pollIncomingTips();
  window.notifyAchievementUnlocks(window.ME.new_achievements);
  if (window.ME.celebrate && window.ME.celebrate.length) showCelebration(window.ME.celebrate);
  window.ME.celebrate = null;
  ping();
  toast("Welcome back, " + window.ME.username);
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
  const volumeWindow = t.volume_window || "6h";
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
    <div class="mc"><span data-mcap-value data-checked-at="${Number(t.market_checked_at || t.source_checked_at || 0)}" data-market-source="${esc(t.market_data_source || t.feed_source || "market-data provider")}">${t.mcap != null ? "$" + compact(t.mcap) : "—"}</span> <small>MC</small></div>
    <div class="row"><span>Vol ${esc(volumeWindow)}</span><span>$${compact(t.vol6)}</span></div>
    <div class="pr"><i class="b" style="width:${bp}%"></i><i class="s" style="width:${100 - bp}%"></i></div>
    <div class="row sm"><span class="up">${bp}% buys · ${esc(volumeWindow)}</span><span class="dn">${100 - bp}% sells</span></div>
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
  const volumeWindow = t.volume_window || "6h";
  return `<div class="card coin${animate ? " enter" : ""}" ${animate ? `style="animation-delay:${i * 50}ms"` : ""} data-ca="${esc(t.ca)}">
    <div class="top">${img}
      <div class="who"><div class="sym">${esc(t.symbol)}</div><div class="nm">${esc(t.name)}</div></div>
      <span class="pill ${cls}">${txt}</span></div>
    <div class="mc"><small>MC</small> <span data-mcap-value data-checked-at="${Number(t.market_checked_at || t.source_checked_at || 0)}" data-market-source="${esc(t.market_data_source || t.feed_source || "market-data provider")}">${t.mcap != null ? "$" + compact(t.mcap) : "—"}</span></div>
    ${bar}
    <div class="mini"><span>Vol ${esc(volumeWindow)} $${compact(t.vol6)}</span><span>Liq ${t.liq != null ? "$" + compact(t.liq) : "N/A"}</span></div>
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
function searchCA(raw, errEl) {
  const ca = (raw || "").trim();
  if (errEl) errEl.textContent = "";
  if (!ca) return;
  if (!/^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test(ca)) {
    if (errEl) errEl.textContent = "That doesn't look like a Solana contract address.";
    return;
  }
  // The token page resolves providers asynchronously and renders its shell
  // immediately. Do not make navigation wait on third-party market APIs.
  location.assign("/token/" + encodeURIComponent(ca));
}

async function logoutAndRedirect(button) {
  if (button) { button.disabled = true; button.textContent = "Logging out…"; }
  try {
    const response = await fetch("/api/logout", {
      method: "POST", credentials: "same-origin", cache: "no-store",
      headers: { "Cache-Control": "no-cache", "Pragma": "no-cache" }
    });
    if (!response.ok) throw new Error("Logout request failed");
    const verify = await fetch("/api/me?verify=" + Date.now(), {
      credentials: "same-origin", cache: "no-store",
      headers: { "Cache-Control": "no-cache", "Pragma": "no-cache" }
    });
    if (!verify.ok) throw new Error("Could not verify logout");
    const state = await verify.json();
    if (state && state.user) throw new Error("The server session is still active");
    window.ME = null;
    window.ME_LOADED = true;
    location.replace("/?signed_out=" + Date.now());
  } catch (error) {
    if (button) { button.disabled = false; button.textContent = "Log out"; }
    if (window.toast) toast("Couldn't confirm logout. Please try again.");
  }
}
window.logoutAndRedirect = logoutAndRedirect;

// Shared market-cap-only refresh for visible token/position cards. One batched request
// keeps cards aligned to the same deepest-pool selection used by the token page.
let cardMcapBusy = false;
const cardMcapUnavailable = new Set();
function keepCardMarketCap(node, message) {
  const value = (node.textContent || "").trim();
  const cleanValue = value.replace(/\s*[·•]\s*STALE$/i, "").trim();
  const hasKnownValue = cleanValue && cleanValue !== "—" && cleanValue !== "N/A" && cleanValue !== "MC unavailable";
  if (hasKnownValue) node.textContent = cleanValue + " · stale";
  else node.textContent = "MC unavailable";
  node.classList.toggle("mcap-stale", !!hasKnownValue);
  const checkedAt = Number(node.dataset.checkedAt || 0);
  const age = checkedAt > 0 ? Math.max(0, Math.floor(Date.now() / 1000 - checkedAt)) + "s old" : "age unknown";
  const source = node.dataset.marketSource || "market-data provider";
  const lastKnown = hasKnownValue
    ? `Showing the last reported market cap from ${source} · ${age}.`
    : "No market cap is currently available.";
  node.title = message ? message + " " + lastKnown : hasKnownValue
    ? `Last reported market cap from ${source} · ${age}; the latest refresh did not confirm a newer value.`
    : lastKnown;
}
async function refreshCardMarketCaps() {
  if (cardMcapBusy || document.visibilityState === "hidden") return;
  const cards = [...document.querySelectorAll("[data-ca] [data-mcap-value]")];
  if (!cards.length) return;
  const cas = [...new Set(cards.map(node => node.closest("[data-ca]")?.dataset.ca)
    .filter(ca => ca && !cardMcapUnavailable.has(ca)))];
  if (!cas.length) return;
  cardMcapBusy = true;
  try {
    for (let i = 0; i < cas.length; i += 30) {
      const batch = cas.slice(i, i + 30);
      const r = await fetch("/api/market-caps?ca=" + encodeURIComponent(batch.join(",")), { cache: "no-store" });
      if (!r.ok) {
        cards.forEach(node => {
          const ca = node.closest("[data-ca]")?.dataset.ca;
          if (batch.includes(ca)) keepCardMarketCap(node, "Market-cap refresh failed. Showing the last reported value as stale.");
        });
        continue;
      }
      const d = await r.json();
      const quotes = d.quotes || {};
      cards.forEach(node => {
        const ca = node.closest("[data-ca]")?.dataset.ca;
        if (!batch.includes(ca) || !Object.prototype.hasOwnProperty.call(quotes, ca)) return;
        const quote = quotes[ca] || { status:"unavailable", mcap:null };
        if (quote.mcap == null || !Number.isFinite(Number(quote.mcap)) || Number(quote.mcap) <= 0) {
          keepCardMarketCap(node, quote.status === "stale" ? "DEX Screener data is stale. Showing the last reported market cap, if available."
            : quote.status === "provider_unavailable" ? "DEX Screener is unavailable or rate-limited. Showing the last reported market cap, if available."
            : quote.status === "market_cap_unavailable" ? "DEX Screener did not report market cap for this token side; FDV is not substituted."
            : quote.status === "no_pair" ? "No matching Solana pool was returned by DEX Screener."
            : "DEX Screener did not confirm a current market cap; FDV is not substituted.");
          if (quote.status === "market_cap_not_provided") cardMcapUnavailable.add(ca);
          return;
        }
        node.textContent = "$" + compact(Number(quote.mcap));
        node.dataset.checkedAt = String(Number(d.checked_at || Date.now() / 1000));
        node.dataset.marketSource = quote.source || "DexScreener";
        node.classList.remove("mcap-stale");
        node.title = "Market cap reported by " + (quote.source || "DexScreener") +
          (d.checked_at ? " · fetched " + new Date(d.checked_at * 1000).toLocaleTimeString() : "");
      });
    }
  } catch (_) {
    cards.forEach(node => keepCardMarketCap(node, "Market-cap refresh failed. Showing the last reported value as stale."));
  } finally { cardMcapBusy = false; }
}
setTimeout(refreshCardMarketCaps, 1200);
setInterval(refreshCardMarketCaps, 60000);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") refreshCardMarketCaps(); });

// Global presence uses the same heartbeat freshness window as the API's online status.
async function updateOnlineCount() {
  const node = document.querySelector("#globalOnline strong");
  if (!node) return;
  try {
    const r = await fetch("/api/stats", { cache: "no-store" });
    if (!r.ok) return;
    const d = await r.json();
    node.textContent = Number(d.online_users || 0).toLocaleString();
  } catch (_) { /* keep the last known count */ }
}
updateOnlineCount();
setInterval(updateOnlineCount, 15000);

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
  if (!name) return;
  location.href = "/profile/" + encodeURIComponent(name);
  return;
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
  const hide = () => {
    sug.classList.remove("on");
    form.classList.remove("search-active", "search-loading");
    input.setAttribute("aria-expanded", "false");
    sug.innerHTML = "";
  };
  let timer = null, searchController = null;

  async function suggest() {
    const q = input.value.trim();
    if (!q) { hide(); return; }
    form.classList.add("search-active");
    let html;
    if (CA_TEST.test(q)) {
      html = `<div class="gs-item" data-ca="${esc(q)}"><span class="gs-ic">⌕</span><div><b>Open this token</b><small>${esc(q.slice(0, 6))}…${esc(q.slice(-6))}</small></div></div>`;
    } else if (q.length <= 32 && !CA_TEST.test(q)) {
      let users = [];
      form.classList.add("search-loading");
      if (searchController) searchController.abort();
      searchController = new AbortController();
      const controller = searchController;
      try { users = (await (await fetch("/api/search?q=" + encodeURIComponent(q), {signal:controller.signal})).json()).users || []; } catch (e) {}
      finally { if(searchController===controller) form.classList.remove("search-loading"); }
      if (input.value.trim() !== q) return;
      html = users.length
        ? users.map(u => `<div class="gs-item gs-user-result" data-user="${esc(u.username)}"><a class="gs-user-main" href="/profile/${encodeURIComponent(u.username)}">${profileAvatarHTML(u.avatar,u.display_name||u.username,"gs-avatar")}<span class="gs-user-copy"><b>${dotHTML(u.online)}${esc(u.display_name||u.username)}</b><small>@${esc(u.username)} · ${u.online ? "Online now" : "Offline"}</small></span><span class="gs-arrow">↗</span></a>${window.ME && window.ME.username.toLowerCase()!==String(u.username).toLowerCase()?`<button class="gs-tip-btn" type="button" data-tip-user="${esc(u.username)}" aria-label="Tip ${esc(u.username)}">✦ Tip</button>`:""}</div>`).join("")
        : `<div class="gs-item none"><span class="gs-ic">⌁</span><div><b>No trader found</b><small>Paste a contract address to find a coin</small></div></div>`;
    } else {
      html = `<div class="gs-item none"><span class="gs-ic">⌁</span><div><b>Try a contract address or a username</b></div></div>`;
    }
    sug.innerHTML = html;
    sug.classList.add("on");
    input.setAttribute("aria-expanded", "true");
  }
  function go(el) {
    if (!el || (!el.dataset.ca && !el.dataset.user)) return false;
    const ca = el.dataset.ca, user = el.dataset.user;
    input.value = ""; hide(); if (onDone) onDone();
    if (ca) searchCA(ca, errBox); else openProfile(user);
    return true;
  }
  input.setAttribute("aria-expanded", "false");
  input.addEventListener("input", () => {
    clearTimeout(timer);
    form.classList.add("search-active");
    timer = setTimeout(suggest, 105);
  });
  input.addEventListener("focus", () => {
    form.classList.add("search-active");
    if (input.value.trim()) suggest();
  });
  input.addEventListener("keydown", e => { if (e.key === "Escape") hide(); });
  sug.addEventListener("click", e => {
    const tipButton = e.target.closest(".gs-tip-btn[data-tip-user]");
    if (tipButton) {
      e.preventDefault(); e.stopPropagation();
      const name = tipButton.dataset.tipUser;
      input.value = ""; hide(); if (onDone) onDone();
      if (window.openTipModal) window.openTipModal(name);
      return;
    }
    const item = e.target.closest(".gs-item");
    if (item) { e.preventDefault(); go(item); }
  });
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
let lastCelebrationKey = "";
function showCelebration(list, options = {}) {
  if (!list || !list.length) return;
  const $c = id => document.getElementById(id);
  const modal = $c("celeModal");
  if (!modal) return;
  const key = list.map(r => r.id || `${r.day}:${r.place}:${r.sol}`).join("|");
  if (key === lastCelebrationKey && !options.replay) return;
  lastCelebrationKey = key;
  const total = list.reduce((s, r) => s + r.sol, 0);
  const unclaimed = list.filter(r => !r.claimed).reduce((s, r) => s + r.sol, 0);
  const best = list.reduce((a, r) => r.place < a.place ? r : a, list[0]);
  const medal = n => n === 1 ? "🥇" : n === 2 ? "🥈" : n === 3 ? "🥉" : "🏅";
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
  $c("celeClose").setAttribute("aria-label", "Close reward celebration");
  modal.hidden = false;
  // A genuine new celebration only: replays from history and refreshes of an already-announced one stay silent.
  if (!options.replay && window.SolSound && !SolSound.seen("cele", key)) SolSound.play("leaderboard", { id: "cele:" + key });
  // Only acknowledge the reward after the modal has been painted on screen.
  requestAnimationFrame(() => setTimeout(() => {
    if (!modal.hidden && getComputedStyle(modal).display !== "none") api("/api/rewards/seen");
  }, 600));
  setTimeout(() => confetti(window.innerWidth / 2, window.innerHeight / 3, 80), 250);
  setTimeout(() => confetti(window.innerWidth / 3, window.innerHeight / 2, 40), 650);
}
window.showRewardCelebration = showCelebration;
document.getElementById("celeClose").addEventListener("click", () => { document.getElementById("celeModal").hidden = true; if (window.SolSound) SolSound.stop("leaderboard", 250); });
document.getElementById("celeClaim").addEventListener("click", async () => {
  const res = await api("/api/rewards/claim");
  if (!res.ok) { toast(res.data.error || "Couldn't claim"); return; }
  window.ME.sol = res.data.balance_sol;
  paintBal();
  document.getElementById("celeModal").hidden = true;
  if (window.SolSound) SolSound.stop("leaderboard", 250);
  toast("+" + res.data.claimed_sol + " SOL claimed! 🎉");
  confetti(window.innerWidth / 2, window.innerHeight / 2, 60);
});


// ---- live community activity + measured traction alerts ----
(function activityNotifications(){
  const btn=document.getElementById('noticeBtn'), panel=document.getElementById('noticePanel');
  if(!btn || !panel) return;
  const list=document.getElementById('noticeList'), traction=document.getElementById('tractionList'), badge=document.getElementById('noticeCount');
  let newestActivity=0, newestTraction=0, unread=0, busy=false, mode='activity';
  const fmtAgo=ts=>{const s=Math.max(0,Math.floor(Date.now()/1000-ts));return s<60?s+'s ago':s<3600?Math.floor(s/60)+'m ago':Math.floor(s/3600)+'h ago'};
  const paintBadge=()=>{badge.textContent=unread>99?'99+':String(unread);badge.hidden=!unread;};
  function tractionToast(item){
    const ca=String(item.ca||''), symbol=String(item.symbol||'TOKEN');
    if(!CA_TEST.test(ca)){toast('⚡ '+symbol+' is gaining traction');return;}
    const t=document.getElementById('toast');
    clearTimeout(toast._t);
    t.textContent='⚡ $'+symbol+' is gaining traction · Open coin';
    t.dataset.href='/token/'+encodeURIComponent(ca);
    t.setAttribute('role','link');t.setAttribute('tabindex','0');t.setAttribute('aria-label','Open '+symbol+' token page');
    t.classList.add('toast-action','show');
    toast._t=setTimeout(()=>{t.classList.remove('show','toast-action');t.removeAttribute('role');t.removeAttribute('tabindex');t.removeAttribute('aria-label');delete t.dataset.href;},6000);
  }
  async function refreshActivity(){
    const r=await fetch('/api/activity',{cache:'no-store'}); if(!r.ok)return; const rows=await r.json();
    if(!Array.isArray(rows))return;
    const fresh=rows.filter(x=>Number(x.id)>newestActivity);
    if(newestActivity && fresh.length){
      unread=Math.min(99,unread+fresh.length);
      if(window.ME && window.SolSound && fresh.some(x=>x.username!==window.ME.username)) SolSound.play('notification');
    }
    newestActivity=Math.max(newestActivity,...rows.map(x=>Number(x.id)||0));
    list.innerHTML=rows.length?rows.map(x=>`<a class="notice-item" href="/profile/${encodeURIComponent(x.username)}">${profileAvatarHTML(x.avatar,x.display_name||x.username,"notice-avatar")}<span class="notice-dot ${x.side==='buy'?'buy':x.side==='reward'?'reward':'sell'}"></span><div><b>${esc(x.display_name||x.username)}</b> ${x.side==='buy'?'bought':x.side==='reward'?'received a leaderboard reward':'sold'}${x.side==='reward'?'':` <b>${esc(x.symbol||'TOKEN')}</b>`}<small>@${esc(x.username)} · ${Number(x.sol||0).toFixed(4)} demo SOL · ${fmtAgo(x.ts)}</small></div></a>`).join(''):'<div class="notice-empty">No trades yet. Be the first!</div>';
    paintBadge();
  }
  async function refreshTraction(){
    const r=await fetch('/api/traction-alerts',{cache:'no-store'}); if(!r.ok)return; const d=await r.json(); const rows=d.alerts||[];
    const fresh=rows.filter(x=>Number(x.id)>newestTraction);
    if(newestTraction && fresh.length){ unread=Math.min(99,unread+fresh.length); tractionToast(fresh[0]); if(window.ME && window.SolSound) SolSound.play('notification'); }
    newestTraction=Math.max(newestTraction,...rows.map(x=>Number(x.id)||0));
    traction.innerHTML=rows.length?rows.map(x=>{const symbol=esc(x.symbol||'TOKEN'),content=`<span class="traction-pulse">↗</span><span class="traction-copy"><b>${symbol} <small>· ${Number(x.score)||0}/100</small></b><span>${esc(x.reason)}</span><small>${fmtAgo(x.ts)}</small></span><span class="traction-arrow">›</span>`;return CA_TEST.test(String(x.ca||''))?`<a class="traction-item" href="/token/${encodeURIComponent(x.ca)}" aria-label="Open ${symbol} token page">${content}</a>`:`<div class="traction-item unavailable" aria-disabled="true">${content}</div>`;}).join(''):'<div class="notice-empty">Watching for tokens gaining traction…</div>';
    paintBadge();
  }
  function setMode(next){mode=next;document.querySelectorAll('[data-notice-tab]').forEach(b=>b.classList.toggle('on',b.dataset.noticeTab===mode));list.hidden=mode!=='activity';traction.hidden=mode!=='traction';}
  traction.addEventListener('click',e=>{const item=e.target.closest('a.traction-item[href]');if(!item)return;e.preventDefault();panel.hidden=true;location.assign(item.href);});
  const toastEl=document.getElementById('toast');
  toastEl.addEventListener('click',()=>{if(toastEl.dataset.href)location.assign(toastEl.dataset.href);});
  toastEl.addEventListener('keydown',e=>{if(toastEl.dataset.href&&(e.key==='Enter'||e.key===' ')){e.preventDefault();location.assign(toastEl.dataset.href);}});
  btn.addEventListener('click',()=>{panel.hidden=!panel.hidden;if(!panel.hidden){unread=0;paintBadge();refreshActivity();refreshTraction();}});
  document.getElementById('noticeRead').addEventListener('click',()=>{unread=0;paintBadge();});
  document.querySelectorAll('[data-notice-tab]').forEach(b=>b.addEventListener('click',()=>setMode(b.dataset.noticeTab)));
  document.addEventListener('click',e=>{if(!e.target.closest('.notice-wrap'))panel.hidden=true;});
  async function refresh(){if(busy)return;busy=true;try{await Promise.all([refreshActivity(),refreshTraction()]);}catch(e){}finally{busy=false;}}
  refresh(); setInterval(refresh,30000);
})();

// Stage 19: installable mobile web app (no APK or store dependency).
(() => {
  const mobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent) || (navigator.maxTouchPoints > 1 && /Mac/i.test(navigator.platform));
  const standalone = window.matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
  const btn = document.getElementById('appInstall');
  if ('serviceWorker' in navigator) window.addEventListener('load', () => navigator.serviceWorker.register('/sw.js').catch(() => {}));
  if (!mobile || standalone || !btn) return;
  let promptEvent = null;
  const show = () => { btn.hidden = false; syncScrollVisibility(); };
  const syncScrollVisibility = () => {
    btn.classList.toggle('is-scroll-hidden', window.scrollY > 120);
  };
  window.addEventListener('scroll', syncScrollVisibility, { passive: true });
  window.addEventListener('pageshow', syncScrollVisibility);
  const beforeInstall = e => { e.preventDefault(); promptEvent = e; show(); };
  window.addEventListener('beforeinstallprompt', beforeInstall);
  // iOS Safari has no beforeinstallprompt event; show the manual install path.
  if (/iPhone|iPad|iPod/i.test(navigator.userAgent)) show();
  btn.addEventListener('click', async () => {
    if (promptEvent) {
      promptEvent.prompt();
      try { await promptEvent.userChoice; } catch (_) {}
      promptEvent = null; btn.hidden = true;
    } else if (/iPhone|iPad|iPod/i.test(navigator.userAgent)) {
      toast('To install: tap Share, then “Add to Home Screen”.');
    }
  });
})();

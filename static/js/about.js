const $ = id => document.getElementById(id);
const STEPS = ["x", "tg", "share"];
const taskNames = {
  x: "Follow @KRYPTO1NG on X",
  tg: "Join the trading Telegram",
  share: "Share SOL Demo Terminal",
  atlas_discord: "Join Atlas Discord"
};
let taskState = {};

// Fade-in sections as you scroll.
const sections = document.querySelectorAll(".sec");
sections.forEach(s => s.classList.add("rv"));
if ("IntersectionObserver" in window) {
  const io = new IntersectionObserver(es => es.forEach(e => {
    if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); }
  }), { threshold: 0.12 });
  sections.forEach(s => io.observe(s));
} else sections.forEach(s => s.classList.add("in"));

// How-it-works tabs.
$("abTabs").addEventListener("click", e => {
  const b = e.target.closest("button[data-p]");
  if (!b) return;
  document.querySelectorAll("#abTabs button").forEach(x => x.classList.toggle("on", x === b));
  document.querySelectorAll(".panel").forEach(p => p.classList.toggle("on", p.id === b.dataset.p));
});

// Ripple on the big buttons.
document.querySelectorAll(".cta, .mini-cta, .ads-discord-link").forEach(btn => btn.addEventListener("click", e => {
  const r = btn.getBoundingClientRect(), d = Math.max(r.width, r.height);
  const span = document.createElement("span");
  span.className = "ripple";
  span.style.cssText = `width:${d}px;height:${d}px;left:${e.clientX-r.left-d/2}px;top:${e.clientY-r.top-d/2}px`;
  btn.appendChild(span); setTimeout(() => span.remove(), 600);
}));

function showThemeAward(theme) {
  const isAtlas = theme === "theme_atlas";
  const modal = $("themeAwardModal");
  $("themeAwardCard").classList.toggle("atlas-award", isAtlas);
  $("themeAwardTitle").textContent = "Congrats & thank you!";
  $("themeAwardText").textContent = `You just acquired the ${isAtlas ? "Atlas Blue" : "Kryptoing Prestige"} theme. It is now available in Profile → Edit Profile → Themes.`;
  modal.hidden = false;
  if (typeof confetti === "function") confetti(window.innerWidth / 2, window.innerHeight / 2, 72);
}
function closeThemeAward() { $("themeAwardModal").hidden = true; }
$("themeAwardClose").addEventListener("click", closeThemeAward);
$("themeAwardModal").addEventListener("click", e => { if (e.target.id === "themeAwardModal") closeThemeAward(); });
document.addEventListener("keydown", e => { if (e.key === "Escape" && !$("themeAwardModal").hidden) closeThemeAward(); });

function paintTasks() {
  document.querySelectorAll(".step[data-step]").forEach(el => {
    const done = !!taskState[el.dataset.step];
    el.classList.toggle("done", done);
    const b = el.querySelector(".task-confirm");
    if (b) { b.disabled = done; b.textContent = done ? "Task completed ✓" : (el.dataset.step === "atlas_discord" ? "I joined" : "I completed this"); }
  });
  const n = STEPS.filter(k => taskState[k]).length;
  $("progFill").style.width = (n / STEPS.length * 100) + "%";
  $("progTxt").textContent = n === STEPS.length ? "All 3 Support the builder tasks completed 🙌" : n + " of 3 Support the builder tasks completed";
  $("taskBadges").innerHTML = STEPS.filter(k => taskState[k]).map(k => `<span class="community-badge">✦ ${taskNames[k]}</span>`).join("");
  const adsStatus = $("adsTaskStatus");
  if (adsStatus) adsStatus.textContent = !window.ME ? "Log in to complete this quest." : taskState.atlas_discord ? "Atlas Discord quest completed · Atlas Blue unlocked." : "One partner task · complete it to unlock Atlas Blue.";
}

function handleTaskResult(d) {
  if (d && d.task) taskState[d.task] = true;
  paintTasks();
  if (d && d.acquired_theme) showThemeAward(d.acquired_theme);
  else if (d && d.newly_earned) toast("Community task recorded · " + (d.name || taskNames[d.task] || "Task"));
  if (d && Array.isArray(d.new_achievements) && window.notifyAchievementUnlocks) window.notifyAchievementUnlocks(d.new_achievements);
}

async function loadTasks() {
  const host = $("taskBadges");
  if (!window.ME) {
    $("progTxt").textContent = "Log in to earn your community badges";
    host.innerHTML = "";
    if ($("adsTaskStatus")) $("adsTaskStatus").textContent = "Log in to complete this quest.";
    taskState = {};
    paintTasks();
    return;
  }
  try {
    const r = await fetch("/api/achievements", { cache: "no-store" });
    if (!r.ok) throw new Error("Could not load tasks");
    const d = await r.json();
    if (window.notifyAchievementUnlocks) window.notifyAchievementUnlocks(d.new_achievements);
    taskState = {};
    (d.tasks || []).forEach(t => { taskState[t.id] = !!t.completed; });
    paintTasks();
  } catch (e) {
    $("progTxt").textContent = "Couldn't load task progress. Refresh to retry.";
  }
}

async function confirmTask(task, button) {
  if (!window.ME) { openAuth("login"); return; }
  button.disabled = true;
  try {
    const r = await fetch("/api/community-task/" + encodeURIComponent(task), {
      method: "POST", headers: { "Content-Type": "application/json" }, body: "{}"
    });
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || "Could not save task");
    handleTaskResult(d);
  } catch (e) {
    button.disabled = false;
    toast(e.message || "Could not save task");
  }
}
document.querySelectorAll(".task-confirm").forEach(btn => btn.addEventListener("click", () => confirmTask(btn.dataset.task, btn)));

$("shareBtn").addEventListener("click", async () => {
  const url = location.origin, shareText = "Try SOL Demo Terminal — practice with live Solana market data.";
  try {
    if (navigator.share) await navigator.share({ title: "SOL Demo Terminal", text: shareText, url });
    else { await navigator.clipboard.writeText(url); toast("Link copied — send it to a friend!"); }
    if (window.ME) {
      const r = await fetch("/api/community-task/share", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || "Could not record share task");
      handleTaskResult(d);
    }
  } catch (e) { if (e.name !== "AbortError") toast(e.message || "Could not share the link"); }
});

document.addEventListener("me", loadTasks);
loadTasks();

// Live numbers that count up.
function countUp(el, to, decimals) {
  if (!el) return;
  const t0 = performance.now(), dur = 1200;
  (function tick(now) {
    const p = Math.min(1, (now - t0) / dur), v = to * (1 - Math.pow(1 - p, 3));
    el.textContent = decimals ? v.toFixed(decimals) : Math.round(v).toLocaleString("en-US");
    if (p < 1) requestAnimationFrame(tick);
  })(t0);
}
(async () => {
  try {
    const d = await (await fetch("/api/stats")).json();
    countUp(document.querySelector('[data-count="traders"]'), d.traders, 0);
    countUp(document.querySelector('[data-count="trades"]'), d.trades, 0);
    countUp(document.querySelector('[data-count="rewarded"]'), d.rewarded, 2);
  } catch (e) { /* leave zeros */ }
})();

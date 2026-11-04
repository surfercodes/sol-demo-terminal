const $ = id => document.getElementById(id);
const STEPS = ["x", "tg", "share"];

// ---- fade-in sections as you scroll ----
const sections = document.querySelectorAll(".sec");
sections.forEach(s => s.classList.add("rv"));
const io = new IntersectionObserver(es => es.forEach(e => {
  if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); }
}), { threshold: 0.12 });
sections.forEach(s => io.observe(s));

// ---- how-it-works tabs ----
$("abTabs").addEventListener("click", e => {
  const b = e.target.closest("button[data-p]");
  if (!b) return;
  document.querySelectorAll("#abTabs button").forEach(x => x.classList.toggle("on", x === b));
  document.querySelectorAll(".panel").forEach(p => p.classList.toggle("on", p.id === b.dataset.p));
});

// ---- ripple on the big buttons ----
document.querySelectorAll(".cta, .mini-cta").forEach(btn => btn.addEventListener("click", e => {
  const r = btn.getBoundingClientRect();
  const d = Math.max(r.width, r.height);
  const s = document.createElement("span");
  s.className = "ripple";
  s.style.cssText = `width:${d}px;height:${d}px;left:${e.clientX - r.left - d / 2}px;top:${e.clientY - r.top - d / 2}px`;
  btn.appendChild(s);
  setTimeout(() => s.remove(), 600);
}));

// ---- "support" checklist (remembered in this browser) ----
let done = [];
try { done = JSON.parse(localStorage.getItem("aboutSteps") || "[]"); } catch (e) {}

function paintSteps() {
  document.querySelectorAll(".step").forEach(s => s.classList.toggle("done", done.includes(s.dataset.step)));
  const n = STEPS.filter(s => done.includes(s)).length;
  $("progFill").style.width = (n / STEPS.length * 100) + "%";
  $("progTxt").textContent = n === STEPS.length ? "All done. You're a legend 🙌" : n + " of 3 done";
}
function markStep(step) {
  if (!done.includes(step)) {
    done.push(step);
    try { localStorage.setItem("aboutSteps", JSON.stringify(done)); } catch (e) {}
    paintSteps();
    if (STEPS.every(s => done.includes(s))) toast("Thank you for the support! 🙌");
  }
}
document.querySelectorAll("a[data-step], button[data-step]").forEach(el =>
  el.addEventListener("click", () => markStep(el.dataset.step)));
paintSteps();

// ---- share ----
$("shareBtn").addEventListener("click", async () => {
  const url = location.origin;
  const text = "Paper-trade Solana memecoins with real prices and win demo SOL daily";
  if (navigator.share) {
    try { await navigator.share({ title: "SOL Demo Terminal", text, url }); } catch (e) {}
  } else {
    try { await navigator.clipboard.writeText(url); toast("Link copied. Send it to a friend!"); }
    catch (e) { toast("Copy this link: " + url); }
  }
});

// ---- live numbers that count up ----
function countUp(el, to, decimals) {
  const t0 = performance.now(), dur = 1200;
  (function tick(now) {
    const p = Math.min(1, (now - t0) / dur);
    const v = to * (1 - Math.pow(1 - p, 3));
    el.textContent = decimals ? v.toFixed(decimals) : Math.round(v).toLocaleString("en-US");
    if (p < 1) requestAnimationFrame(tick);
  })(t0);
}
(async () => {
  try {
    const d = await (await fetch("/api/stats")).json();
    countUp(document.querySelector('[data-count="traders"]'), d.traders, 0);
    countUp(document.querySelector('[data-count="trades"]'), d.trades, 0);
    countUp(document.querySelector('[data-count="rewarded"]'), d.rewarded, 0);
  } catch (e) { /* leave zeros */ }
})();

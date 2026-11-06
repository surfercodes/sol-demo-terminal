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

// ---- server-backed community tasks and profile badges ----
const taskNames = {x:"Follow @KRYPTO1NG on X",tg:"Join the trading Telegram",share:"Share SOL Demo Terminal"};
let taskState = {};
async function loadTasks(){
  const host=$("taskBadges");
  if(!window.ME){ $("progTxt").textContent="Log in to earn your community badges"; host.innerHTML=""; return; }
  try{const r=await fetch("/api/achievements",{cache:"no-store"});if(!r.ok)throw new Error("login");const d=await r.json();window.notifyAchievementUnlocks&&window.notifyAchievementUnlocks(d.new_achievements);taskState={};(d.tasks||[]).forEach(t=>taskState[t.id]=t.completed);paintTasks();if(d.theme_unlocked){let show=true;try{show=!sessionStorage.getItem("prestige-theme-notice");if(show)sessionStorage.setItem("prestige-theme-notice","1");}catch(e){}if(show)toast("✦ Kryptoing Prestige is unlocked! Choose it in Profile → Edit Profile → Themes.");}}
  catch(e){$("progTxt").textContent="Log in to earn your community badges";}
}
function paintTasks(){
  document.querySelectorAll(".step[data-step]").forEach(el=>{const done=!!taskState[el.dataset.step];el.classList.toggle("done",done);const b=el.querySelector(".task-confirm");if(b){b.disabled=done;b.textContent=done?"Badge earned":"Confirm task";}});
  const n=Object.values(taskState).filter(Boolean).length;$("progFill").style.width=(n/3*100)+"%";$("progTxt").textContent=n===3?"All 3 community badges earned 🙌":n+" of 3 community badges earned";
  $("taskBadges").innerHTML=Object.keys(taskNames).filter(k=>taskState[k]).map(k=>`<span class="community-badge">✦ ${taskNames[k]}</span>`).join("");
}
document.querySelectorAll(".task-confirm").forEach(btn=>btn.addEventListener("click",async()=>{if(!window.ME){openAuth("login");return;}const task=btn.dataset.task;try{const r=await fetch("/api/community-task/"+task,{method:"POST",headers:{"Content-Type":"application/json"},body:"{}"});const d=await r.json();if(!r.ok)throw new Error(d.error||"Could not save task");taskState[task]=true;paintTasks();if(d.newly_earned)toast("🏅 Community task recorded · "+(d.name||taskNames[task]));if(d.theme_unlocked)toast("✦ Kryptoing Prestige theme unlocked! Check your profile themes.");if(Array.isArray(d.new_achievements))window.notifyAchievementUnlocks(d.new_achievements);}catch(e){toast(e.message||"Could not save badge");}}));
$("shareBtn").addEventListener("click",async()=>{const url=location.origin,text="Try SOL Demo Terminal — practice with live Solana market data.";try{if(navigator.share){await navigator.share({title:"SOL Demo Terminal",text,url});}else{await navigator.clipboard.writeText(url);toast("Link copied — send it to a friend!");}if(window.ME){const r=await fetch("/api/community-task/share",{method:"POST",headers:{"Content-Type":"application/json"},body:"{}"}),d=await r.json();if(r.ok){taskState.share=true;paintTasks();if(d.newly_earned)toast("🏅 Community task recorded · "+(d.name||"Share SOL Demo Terminal"));if(d.theme_unlocked)toast("✦ Kryptoing Prestige theme unlocked! Check your profile themes.");if(Array.isArray(d.new_achievements))window.notifyAchievementUnlocks(d.new_achievements);}}}catch(e){if(e.name!=="AbortError")toast("Could not share the link");}});
document.addEventListener("me",loadTasks);loadTasks();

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
    countUp(document.querySelector('[data-count="rewarded"]'), d.rewarded, 2);
  } catch (e) { /* leave zeros */ }
})();

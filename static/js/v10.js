/* v10: show account shortcuts only on your own profile. */
(function () {
  const m = document.getElementById("pfMenu"), r = document.getElementById("publicProfile"); if (!m || !r) return;
  let n = 0; const t = setInterval(() => { if (window.ME || ++n > 24) { clearInterval(t); if (window.ME && window.ME.username.toLowerCase() === (r.dataset.user || "").toLowerCase()) m.hidden = false; } }, 150);
})();
/* rail: collapse/expand (state saved; initial class is applied in <head> so there is no flash) */
(function () {
  const btn = document.getElementById("railToggle"); if (!btn) return;
  const root = document.documentElement;
  document.querySelectorAll(".nav nav a").forEach(a => { const s = a.querySelector("span"); if (s) a.setAttribute("data-tip", s.textContent); });
  const sync = () => { const min = root.classList.contains("rail-min"); btn.setAttribute("aria-expanded", String(!min)); btn.setAttribute("aria-label", min ? "Expand menu" : "Collapse menu"); };
  const toggle = () => { root.classList.toggle("rail-min"); try { localStorage.setItem("railMin", root.classList.contains("rail-min") ? "1" : "0"); } catch (e) {} sync(); };
  btn.addEventListener("click", toggle); sync();
  document.addEventListener("keydown", e => { if (e.key === "[" && !/INPUT|TEXTAREA|SELECT/.test((e.target.tagName || "")) && !e.metaKey && !e.ctrlKey) toggle(); });
})();

/* v11: motion system — result-aware toasts, number tweens + price flashes, medal badges, tip preset feedback. Never fakes a result. */
(function () {
  const reduce = matchMedia("(prefers-reduced-motion:reduce)").matches;
  /* 1. toasts: success/error styling decided by the message the app already shows after the backend answered */
  const ERR = /fail|couldn't|could not|can't|cannot|error|invalid|insufficient|not enough|unable|paused|wait for|log in first|try again|rejected|denied|expired/i;
  const _toast = window.toast;
  if (typeof _toast === "function") window.toast = function (m) { _toast.apply(this, arguments); const el = document.getElementById("toast"); if (!el) return; const bad = ERR.test(String(m)); el.classList.toggle("toast-err", bad); el.classList.toggle("toast-ok", !bad); };
  /* 2. numbers: count between old and new values, flash green/red on direction */
  const NUM = /-?\d[\d,]*\.?\d*/;
  const SEL = "#wTotal,#wPnl,#wPos,#pfTotal,#pfCash,#pfPnl,.tk-price .px,.tk-snap b,.pos-big,#tipSentAmount,#tipReceivedAmount";
  function parse(s) { const m = NUM.exec(s || ""); return m ? { v: parseFloat(m[0].replace(/,/g, "")), m: m[0], i: m.index } : null; }
  function tween(el, a, b, newText) {
    const dec = (b.m.split(".")[1] || "").length, comma = b.m.includes(","), t0 = performance.now(), D = 480;
    el._busy = true;
    (function step(now) {
      const k = Math.min(1, (now - t0) / D), e = 1 - Math.pow(1 - k, 3), v = a.v + (b.v - a.v) * e;
      if (k < 1) { let s = Math.abs(v).toFixed(dec); if (comma) s = Number(s).toLocaleString("en-US", { minimumFractionDigits: dec, maximumFractionDigits: dec }); el.textContent = newText.slice(0, b.i) + (b.v < 0 ? "-" : "") + s.replace(/^-/, "") + newText.slice(b.i + b.m.length); requestAnimationFrame(step); }
      else { el.textContent = newText; setTimeout(() => { el._busy = false; }, 0); }
    })(t0);
  }
  const prev = new WeakMap();
  function changed(el) {
    if (el._busy) return; const now = el.textContent, old = prev.get(el); prev.set(el, now);
    if (old == null || old === now) return; const a = parse(old), b = parse(now); if (!a || !b || a.v === b.v) return;
    el.classList.remove("flash-up", "flash-dn"); void el.offsetWidth; el.classList.add(b.v > a.v ? "flash-up" : "flash-dn");
    if (!reduce && Math.abs(b.v - a.v) <= Math.abs(a.v) * 0.6 + 1e-9 && document.visibilityState === "visible") tween(el, a, b, now);
  }
  const mo = new MutationObserver(list => list.forEach(r => { const el = (r.target.nodeType === 3 ? r.target.parentElement : r.target); const hit = el && el.closest && el.closest(SEL); if (hit) changed(hit); }));
  mo.observe(document.body, { childList: true, characterData: true, subtree: true });
  document.querySelectorAll(SEL).forEach(e => prev.set(e, e.textContent));
  /* 3. medal badges (tiered shield + wings), drawn as inline SVG */
  const PAL = { starter: ["#f6d3c1", "#a8664a", "#5b3326", "#e9b79b"], pro: ["#d7dfff", "#6a74e6", "#262a66", "#8b98ff"], legend: ["#ffe7a6", "#e5702a", "#6e1c2a", "#ffcf75"] };
  const GLY = { TRADING: "M6 17l5-6 4 3 6-8M16 6h5v5", STREAK: "M12 3c1 4 5 5 5 10a5 5 0 0 1-10 0c0-2 1-3 2-4 0 2 1 3 2 3 0-3-1-6 1-9z", PRESENCE: "M12 6v6l4 2M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z", MILESTONE: "M12 3l2.6 5.6 6 .8-4.4 4.2 1.1 6L12 16.7 6.7 19.6l1.1-6L3.4 9.4l6-.8z" };
  let uid = 0;
  function medal(tier, type) {
    const p = PAL[tier] || PAL.starter, id = "m" + (++uid), g = GLY[type] || GLY.MILESTONE;
    return `<svg viewBox="0 0 96 96" width="84" height="84" aria-hidden="true"><defs><linearGradient id="${id}a" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${p[0]}"/><stop offset="1" stop-color="${p[1]}"/></linearGradient><linearGradient id="${id}b" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${p[2]}"/><stop offset="1" stop-color="#0d0d12"/></linearGradient><linearGradient id="${id}w" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="${p[3]}"/><stop offset="1" stop-color="${p[1]}"/></linearGradient></defs>
<path d="M30 34C16 30 8 36 6 46c6-2 12-1 16 4-6 0-11 4-12 10 8-2 14 0 18 5z" fill="url(#${id}w)" opacity=".95"/><path d="M66 34c14-4 22 2 24 12-6-2-12-1-16 4 6 0 11 4 12 10-8-2-14 0-18 5z" fill="url(#${id}w)" opacity=".95"/>
<path d="M48 8l26 15v32L48 88 22 55V23z" fill="url(#${id}a)"/><path d="M48 14l20 11.5v27L48 80 28 52.5v-27z" fill="url(#${id}b)"/><path d="M48 14l20 11.5v27L48 80 28 52.5v-27z" fill="none" stroke="#fff" stroke-opacity=".25"/>
<g transform="translate(33 30) scale(1.25)" fill="none" stroke="#fff" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${g}"/></g></svg>`;
  }
  function badges(root) {
    (root || document).querySelectorAll(".achievement-card:not([data-medal])").forEach(c => {
      const m = c.querySelector(".ach-medal"); if (!m) return; const ty = (c.querySelector(".ach-type") || {}).textContent || "MILESTONE";
      m.innerHTML = medal(c.dataset.tier, ty.trim()); c.dataset.medal = "1"; c.style.setProperty("--i", [...c.parentNode.children].indexOf(c));
    });
  }
  new MutationObserver(() => badges()).observe(document.body, { childList: true, subtree: true }); badges();
  /* 4. tip presets: selected state + amount pulse (the existing send flow is untouched) */
  document.addEventListener("click", e => {
    const b = e.target.closest(".tip-chips button"); if (!b) return;
    b.parentNode.querySelectorAll("button").forEach(x => x.classList.toggle("sel", x === b));
    const w = document.querySelector(".tip-amount-wrap"); if (w) { w.classList.remove("pulse"); void w.offsetWidth; w.classList.add("pulse"); }
  });
  document.addEventListener("input", e => { if (e.target.id === "tipAmount") document.querySelectorAll(".tip-chips button.sel").forEach(x => x.classList.remove("sel")); });
})();

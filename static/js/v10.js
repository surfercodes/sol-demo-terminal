/* v10: show account shortcuts only on your own profile. */
(function () {
  const m = document.getElementById("pfMenu"), r = document.getElementById("publicProfile"); if (!m || !r) return;
  let n = 0; const t = setInterval(() => { if (window.ME || ++n > 24) { clearInterval(t); if (window.ME && window.ME.username.toLowerCase() === (r.dataset.user || "").toLowerCase()) m.hidden = false; } }, 150);
})();

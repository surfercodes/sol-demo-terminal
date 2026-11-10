/* v9: Profile tab behaviour + iOS dock whose active pill expands/contracts from the previous tab. */
(function () {
  document.querySelectorAll("[data-profile]").forEach(a => a.addEventListener("click", e => {
    e.preventDefault(); navigator.vibrate && navigator.vibrate(8);
    if (window.ME && window.ME.username) location.href = "/profile/" + encodeURIComponent(window.ME.username);
    else if (typeof openAuth === "function") openAuth("login"); else location.href = "/profile/edit";
  }));
  const bar = document.querySelector(".bnav"); if (!bar) return;
  const tabs = [...bar.querySelectorAll("a")];
  if (/^\/profile\//.test(location.pathname)) tabs.forEach(t => t.classList.toggle("on", t.hasAttribute("data-profile")));
  const cur = tabs.findIndex(t => t.classList.contains("on")); if (cur < 0) return;
  const cols = i => tabs.map((_, k) => k === i ? "2.5fr" : "1fr").join(" ");
  let prev = cur;
  try { const p = sessionStorage.getItem("tabIdx"); if (p !== null && !isNaN(+p)) prev = +p; sessionStorage.setItem("tabIdx", cur); } catch (e) {}
  const set = i => { bar.style.gridTemplateColumns = cols(i); tabs.forEach((t, k) => t.classList.toggle("on", k === i)); };
  if (prev === cur) { bar.style.gridTemplateColumns = cols(cur); return; }
  bar.style.transition = "none"; set(prev); void bar.offsetWidth; bar.style.transition = "";
  requestAnimationFrame(() => requestAnimationFrame(() => set(cur)));
  tabs.forEach(t => t.addEventListener("click", () => navigator.vibrate && navigator.vibrate(6)));
})();

/* v8: profile section tabs (segmented control). Only toggles visibility; profile.js still fills every section. */
(function () {
  const root = document.getElementById("publicProfile"); if (!root) return;
  const pick = (sel) => { const n = root.querySelector(sel); return n && (n.closest("section") || n); };
  const defs = [["Performance", pick(".profile-chart-card")], ["Positions", pick("#prPositions")], ["Trades", pick("#prTrades")], ["Badges", pick("#profileBadgeSection")]].filter(d => d[1]);
  if (defs.length < 2) return;
  const bar = document.createElement("div"); bar.className = "pf-tabs"; bar.setAttribute("role", "tablist");
  function show(i) { defs.forEach((d, k) => { d[1].classList.toggle("ptab-off", k !== i); bar.children[k].classList.toggle("on", k === i); bar.children[k].setAttribute("aria-selected", k === i); }); }
  defs.forEach((d, i) => { const b = document.createElement("button"); b.type = "button"; b.setAttribute("role", "tab"); b.textContent = d[0]; b.onclick = () => show(i); bar.appendChild(b); });
  defs[0][1].before(bar); show(0);
  root.addEventListener("click", (e) => { const a = e.target.closest('a[href="#profileBadgeSection"]'); if (a) { e.preventDefault(); show(defs.length - 1); bar.scrollIntoView({ behavior: "smooth", block: "center" }); } });
})();

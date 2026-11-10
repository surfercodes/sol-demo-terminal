/* v6: tip amount presets. Only fills the existing #tipAmount input; the send flow is unchanged. */
(function () {
  const wrap = document.querySelector(".tip-amount-wrap"), inp = document.getElementById("tipAmount");
  if (!wrap || !inp) return;
  const row = document.createElement("div"); row.className = "tip-chips"; wrap.after(row);
  const cur = () => (document.querySelector("[data-tip-currency].active") || {}).dataset?.tipCurrency || "sol";
  function draw() {
    const v = cur() === "usd" ? [5, 10, 25, 50] : [0.05, 0.1, 0.25, 0.5];
    row.innerHTML = "";
    v.forEach(n => { const b = document.createElement("button"); b.type = "button"; b.textContent = (cur() === "usd" ? "$" : "◎") + n;
      b.onclick = () => { inp.value = n; inp.dispatchEvent(new Event("input", { bubbles: true })); inp.focus(); }; row.appendChild(b); });
  }
  draw();
  document.querySelectorAll("[data-tip-currency]").forEach(b => b.addEventListener("click", () => setTimeout(draw, 0)));
})();

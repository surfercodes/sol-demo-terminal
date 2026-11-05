(() => {
  const modal = document.createElement("div");
  modal.className = "pnl-modal-layer";
  modal.hidden = true;
  modal.setAttribute("role", "presentation");
  modal.innerHTML = `<section class="pnl-dialog" role="dialog" aria-modal="true" aria-labelledby="pnlTitle">
    <div class="pnl-dialog-head"><div><span class="pnl-eyebrow">TRADE RECEIPT · DEMO ACCOUNT</span><h2 id="pnlTitle">Your closed trade</h2><p id="pnlCaption">A shareable recap of the recorded simulated fill.</p></div><button class="pnl-close" id="pnlClose" type="button" aria-label="Close trade receipt">×</button></div>
    <div class="pnl-preview-frame"><img class="pnl-preview-img" id="pnlPreview" alt="Simulated trade profit and loss card"></div>
    <div class="pnl-dialog-foot"><span class="pnl-disclaimer">SIMULATED TRADING · NO REAL FUNDS</span><div class="pnl-actions"><button class="pnl-cancel" id="pnlCopy" type="button">Copy screenshot</button><button class="pnl-save" id="pnlSave" type="button">Download PNG</button></div></div>
  </section>`;
  document.body.appendChild(modal);

  const $ = id => document.getElementById(id);
  const preview = $("pnlPreview"), title = $("pnlTitle"), caption = $("pnlCaption");
  let canvas = null, cardBlob = null, downloadName = "sol-demo-trade.png", returnFocus = null;
  const number = value => value == null || value === "" ? null : Number.isFinite(Number(value)) ? Number(value) : null;
  const money = value => value == null ? "—" : "$" + Math.abs(value).toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const sol = value => value == null ? "—" : Math.abs(value).toFixed(4) + " SOL";
  const rounded = (ctx, x, y, w, h, r) => {
    ctx.beginPath(); ctx.moveTo(x+r,y); ctx.arcTo(x+w,y,x+w,y+h,r); ctx.arcTo(x+w,y+h,x,y+h,r); ctx.arcTo(x,y+h,x,y,r); ctx.arcTo(x,y,x+w,y,r); ctx.closePath();
  };

  function makeCard(data) {
    const c = document.createElement("canvas"); c.width = 1200; c.height = 675;
    const ctx = c.getContext("2d");
    const pnl = number(data.pnl_sol), pnlPct = number(data.pnl_pct);
    const solPrice = number(data.sol_price) || number(window.SOL_PRICE);
    const pnlUsd = pnl != null && solPrice ? pnl * solPrice : null;
    const positive = pnl == null ? null : pnl >= 0, accent = positive == null ? "#bdc8cb" : positive ? "#8ce8b4" : "#ff8296";
    const symbol = String(data.symbol || "TOKEN").replace(/[^a-z0-9$._-]/gi, "").slice(0, 18).toUpperCase() || "TOKEN";
    const username = String(data.username || (window.ME && window.ME.username) || "Trader").replace(/[^a-z0-9_ -]/gi, "").slice(0, 28);
    const tokens = number(data.tokens), exitUsd = number(data.usd), price = number(data.price_usd || data.price);
    const ts = number(data.ts || data.trade_ts) || Date.now() / 1000;
    const date = new Date(ts * 1000).toLocaleString(undefined, {month:"short",day:"numeric",year:"numeric",hour:"numeric",minute:"2-digit"});

    const bg = ctx.createLinearGradient(0, 0, 1200, 675); bg.addColorStop(0, "#101a20"); bg.addColorStop(.58, "#0a1117"); bg.addColorStop(1, "#11151e");
    ctx.fillStyle = bg; ctx.fillRect(0, 0, c.width, c.height);
    const glow = ctx.createRadialGradient(1000, 30, 20, 1000, 30, 520); glow.addColorStop(0, positive ? "rgba(94,208,145,.23)" : "rgba(240,93,120,.21)"); glow.addColorStop(1, "rgba(10,15,20,0)"); ctx.fillStyle = glow; ctx.fillRect(0, 0, 1200, 675);
    ctx.strokeStyle = "rgba(224,240,233,.12)"; ctx.lineWidth = 2; rounded(ctx, 24, 24, 1152, 627, 30); ctx.stroke();
    ctx.fillStyle = "rgba(255,255,255,.025)"; rounded(ctx, 52, 52, 1096, 571, 22); ctx.fill();

    ctx.fillStyle = "#eaf2ee"; ctx.font = "800 22px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif"; ctx.fillText("SOL", 78, 102);
    ctx.fillStyle = "#8ce8b4"; ctx.fillText("DEMO", 129, 102);
    ctx.fillStyle = "#87959b"; ctx.font = "700 13px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif"; ctx.textAlign = "right"; ctx.fillText("CLOSED TRADE · " + date.toUpperCase(), 1118, 99); ctx.textAlign = "left";
    ctx.fillStyle = "rgba(140,232,180,.10)"; rounded(ctx, 78, 133, 100, 34, 17); ctx.fill();
    ctx.fillStyle = "#a8efc4"; ctx.font = "800 13px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif"; ctx.fillText("SELL FILLED", 94, 155);
    ctx.fillStyle = "#f1f5f4"; ctx.font = "800 48px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif"; ctx.fillText("$" + symbol, 78, 230);
    ctx.fillStyle = "#8b999e"; ctx.font = "600 17px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif"; ctx.fillText("Closed by " + username, 80, 264);

    ctx.fillStyle = accent; ctx.font = "850 92px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif";
    const pnlText = pnl == null ? "P&L UNAVAILABLE" : (pnl >= 0 ? "+" : "−") + sol(pnl);
    ctx.font = pnlText.length > 17 ? "850 64px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif" : "850 82px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif";
    ctx.fillText(pnlText, 78, 390);
    if (pnlPct != null) { ctx.fillStyle = accent; ctx.font = "800 25px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif"; ctx.fillText((pnlPct >= 0 ? "+" : "") + pnlPct.toFixed(2) + "% return", 82, 432); }

    ctx.strokeStyle = "rgba(255,255,255,.09)"; ctx.beginPath(); ctx.moveTo(78, 467); ctx.lineTo(1120, 467); ctx.stroke();
    const metrics = [["EXIT VALUE", money(exitUsd)], ["TOKENS SOLD", tokens == null ? "—" : tokens.toLocaleString(undefined, {maximumFractionDigits:2})], ["EXIT PRICE", price == null ? "—" : price >= 1 ? "$" + price.toLocaleString(undefined,{maximumFractionDigits:4}) : "$" + price.toPrecision(5)], ["P&L IN USD", pnlUsd == null ? "—" : (pnlUsd >= 0 ? "+" : "−") + money(pnlUsd)]];
    const colW = 257;
    metrics.forEach((item, i) => {
      const x = 80 + i * colW;
      ctx.fillStyle = "#839197"; ctx.font = "800 12px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif"; ctx.fillText(item[0], x, 509);
      ctx.fillStyle = "#e3ece8"; ctx.font = "750 22px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif"; ctx.fillText(item[1], x, 545);
    });
    ctx.fillStyle = "#67767d"; ctx.font = "600 12px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif"; ctx.fillText("Paper trade recap · Market prices may move after this recorded fill.", 80, 590);
    ctx.textAlign = "right"; ctx.fillStyle = "#8ce8b4"; ctx.font = "750 13px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif"; ctx.fillText("SOLDEMO.APP", 1118, 590); ctx.textAlign = "left";
    return {canvas:c, symbol, pnlText, pnlPct, pnlUsd, pnl};
  }

  function open(data) {
    const result = makeCard(data || {}); canvas = result.canvas;
    cardBlob = null; canvas.toBlob(blob => { cardBlob = blob; }, "image/png");
    const url = canvas.toDataURL("image/png"); preview.src = url;
    const positive = result.pnl == null ? "flat" : result.pnl >= 0 ? "up" : "down";
    title.textContent = "$" + result.symbol + " · closed trade";
    caption.textContent = result.pnl == null ? "Recorded simulated fill · P&L unavailable" : `${result.pnlText}${result.pnlPct == null ? "" : " · " + (result.pnlPct >= 0 ? "+" : "") + result.pnlPct.toFixed(2) + "%"}${result.pnlUsd == null ? "" : " · " + (result.pnlUsd >= 0 ? "+" : "−") + money(result.pnlUsd)}`;
    modal.dataset.result = positive;
    downloadName = "sol-demo-" + result.symbol.toLowerCase() + "-trade.png";
    returnFocus = document.activeElement;
    modal.hidden = false; document.body.classList.add("pnl-open");
    requestAnimationFrame(() => $("pnlClose").focus());
  }

  function close() {
    modal.hidden = true; document.body.classList.remove("pnl-open");
    if (returnFocus && returnFocus.isConnected) returnFocus.focus();
  }
  function save() {
    if (!canvas) return;
    const deliver = blob => {
      if (!blob) { toast("Couldn't export the P&L card"); return; }
      const url = URL.createObjectURL(blob), link = document.createElement("a");
      link.href = url; link.download = downloadName; document.body.appendChild(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1500); toast("P&L card downloaded");
    };
    if (cardBlob) deliver(cardBlob); else canvas.toBlob(deliver, "image/png");
  }
  async function copyScreenshot() {
    if (!canvas) return;
    try {
      if (!navigator.clipboard || !navigator.clipboard.write || !window.ClipboardItem) throw new Error("Image clipboard unavailable");
      const blob = cardBlob || await new Promise(resolve => canvas.toBlob(resolve, "image/png"));
      if (!blob) throw new Error("Image export failed");
      await navigator.clipboard.write([new ClipboardItem({"image/png":blob})]);
      toast("P&L screenshot copied — paste it anywhere");
    } catch (e) {
      toast("Screenshot copy is unavailable here. Use Download PNG instead.");
    }
  }

  $("pnlClose").addEventListener("click", close);
  $("pnlSave").addEventListener("click", save);
  $("pnlCopy").addEventListener("click", copyScreenshot);
  modal.addEventListener("click", event => { if (event.target === modal) close(); });
  document.addEventListener("keydown", event => { if (!modal.hidden && event.key === "Escape") close(); });
  window.downloadPnlCard = open;
})();

const $ = id => document.getElementById(id);
const PRESETS = [10, 25, 50, 100, 250, 500, 1000];
let S = null, pick = null, built = false;     // pick: a number of USD, or null = the default 1 SOL

function currentUsd() {                          // what the user chose, in USD (or null for default)
  const c = parseFloat($("stCustom").value);
  return c > 0 ? c : pick;
}

function renderPreview() {
  const usd = currentUsd(), sp = window.SOL_PRICE;
  if (usd == null) { $("stPrev").textContent = "You'll start with " + (S ? S.default_sol : 1) + " SOL" + (sp ? " (≈ $" + ((S ? S.default_sol : 1) * sp).toFixed(2) + ")" : "") + "."; return; }
  $("stPrev").textContent = sp
    ? "You'll start with ≈ " + (usd / sp).toFixed(4) + " SOL ($" + usd.toLocaleString("en-US") + ") at today's price of $" + sp.toFixed(2) + " per SOL."
    : "Waiting for the SOL price…";
}

function render() {
  if (!S) return;
  $("stUser").innerHTML = dotHTML(true) + esc(S.username) + " · joined " +
    new Date(S.joined * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
  $("autoClaim").checked = S.auto_claim;
  $("stClaim").hidden = !(S.unclaimed_sol > 0);
  $("stClaimTxt").textContent = "+" + S.unclaimed_sol + " SOL (" + S.unclaimed_n + (S.unclaimed_n === 1 ? " reward)" : " rewards)");
  $("stNow").textContent = "Started with " + S.start_sol.toFixed(4) + " SOL" +
    (window.SOL_PRICE ? " (≈ " + money(S.start_sol * window.SOL_PRICE) + ") · now holding " + solMoney(S.sol) + " in cash" : "");
  $("stRange").textContent = "$" + S.min_usd + " to $" + S.max_usd.toLocaleString("en-US");
  if (!built) {
    built = true;
    $("stChips").innerHTML = '<button data-v="default" class="on">Default (1 SOL)</button>' +
      PRESETS.map(v => `<button data-v="${v}">$${v.toLocaleString("en-US")}</button>`).join("");
  }
  $("stWait").textContent = S.reset_wait > 0 ? "You can start over again in " + Math.ceil(S.reset_wait / 60) + " min." : "";
  $("rstBtn").disabled = S.reset_wait > 0;
  renderPreview();
}

async function load() {
  if (!window.ME) { $("stLogin").hidden = false; $("stMain").hidden = true; return; }
  $("stLogin").hidden = true; $("stMain").hidden = false;
  try {
    const r = await fetch("/api/settings");
    if (!r.ok) return;
    S = await r.json();
    render();
  } catch (e) { /* ignore */ }
}

$("stChips").addEventListener("click", e => {
  const b = e.target.closest("button[data-v]");
  if (!b) return;
  pick = b.dataset.v === "default" ? null : parseFloat(b.dataset.v);
  $("stCustom").value = "";
  document.querySelectorAll("#stChips button").forEach(x => x.classList.toggle("on", x === b));
  renderPreview();
});
$("stCustom").addEventListener("input", () => {
  if ($("stCustom").value) document.querySelectorAll("#stChips button").forEach(x => x.classList.remove("on"));
  renderPreview();
});

$("autoClaim").addEventListener("change", async () => {
  const res = await api("/api/settings", { auto_claim: $("autoClaim").checked });
  toast(res.ok ? ($("autoClaim").checked ? "Rewards will be claimed automatically" : "Rewards will wait for you to claim them") : "Couldn't save");
});

$("claimBtn").addEventListener("click", async () => {
  const res = await api("/api/rewards/claim");
  if (!res.ok) { toast(res.data.error || "Couldn't claim"); return; }
  window.ME.sol = res.data.balance_sol; paintBal();
  toast("+" + res.data.claimed_sol + " SOL claimed! 🎉");
  confetti(window.innerWidth / 2, window.innerHeight / 2, 60);
  load();
});

// ---- reset with a typed confirmation ----
$("rstBtn").addEventListener("click", () => {
  const usd = currentUsd();
  if (usd != null && (usd < S.min_usd || usd > S.max_usd)) { toast("Pick between $" + S.min_usd + " and $" + S.max_usd); return; }
  $("rstText").textContent = "This deletes your positions, trades and win rate and gives you a fresh start with " +
    (usd == null ? S.default_sol + " SOL" : "$" + usd.toLocaleString("en-US") + " worth of SOL") + ". It can't be undone.";
  $("rstType").value = ""; $("rstGo").disabled = true; $("rstErr").textContent = "";
  $("rstModal").hidden = false;
});
$("rstType").addEventListener("input", () => { $("rstGo").disabled = $("rstType").value.trim().toUpperCase() !== "RESET"; });
$("rstClose").addEventListener("click", () => { $("rstModal").hidden = true; });
$("rstGo").addEventListener("click", async () => {
  const usd = currentUsd();
  const res = await api("/api/account/reset", { usd });
  if (!res.ok) { $("rstErr").textContent = res.data.error || "Couldn't reset"; return; }
  $("rstModal").hidden = true;
  window.ME.sol = res.data.balance_sol; paintBal();
  toast("Fresh start! You have " + res.data.balance_sol.toFixed(4) + " SOL 🚀");
  confetti(window.innerWidth / 2, window.innerHeight / 3, 70);
  load();
});

$("stLogout").addEventListener("click", async () => { await api("/api/logout"); location.href = "/"; });
$("stOpen").addEventListener("click", () => openAuth("login"));
document.addEventListener("me", load);
document.addEventListener("solprice", () => { render(); });
if (window.ME_LOADED) load();

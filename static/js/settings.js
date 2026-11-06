const $ = id => document.getElementById(id);
const PRESETS = [10, 25, 50, 100, 250, 500, 1000];
let S = null, pick = null, built = false, claimSaving = false;     // pick: a number of USD, or null = the default 1 SOL

function renderClaimState() {
  const state = $("autoClaimState"), enabled = !!(S && S.auto_claim);
  state.dataset.enabled = String(enabled);
  state.classList.toggle("saving", claimSaving);
  state.textContent = claimSaving ? "Saving your preference…" : !S
    ? "Loading your reward preference…" : enabled
    ? "ON · Eligible prizes will be credited automatically at payout."
    : "OFF · Prizes will stay here until you claim them.";
}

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
  $("autoClaim").checked = !!S.auto_claim;
  $("autoClaim").disabled = claimSaving;
  renderClaimState();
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
  const remaining = Number(S.resets_remaining ?? 2);
  const used = Number(S.resets_used ?? (2 - remaining));
  if (remaining > 0) {
    $("stWait").textContent = used + " of 2 resets used in the last 7 days · " + remaining + " remaining.";
    $("rstBtn").disabled = false;
  } else {
    const seconds = Math.max(0, Number(S.reset_wait || 0));
    const days = Math.floor(seconds / 86400), hours = Math.floor((seconds % 86400) / 3600), mins = Math.ceil((seconds % 3600) / 60);
    const waitText = [days ? days + "d" : "", hours ? hours + "h" : "", mins ? mins + "m" : ""].filter(Boolean).join(" ") || "soon";
    $("stWait").textContent = "You've used both resets. One becomes available in about " + waitText + ".";
    $("rstBtn").disabled = true;
  }
  renderPreview();
}

async function load() {
  if (!window.ME) { $("stLogin").hidden = false; $("stMain").hidden = true; return; }
  $("stLogin").hidden = true; $("stMain").hidden = false;
  $("autoClaim").disabled = true;
  renderClaimState();
  try {
    const r = await fetch("/api/settings", { cache: "no-store" });
    if (!r.ok) {
      $("autoClaimState").textContent = "Couldn't load this preference. Refresh to try again.";
      return;
    }
    S = await r.json();
    render();
  } catch (e) { $("autoClaimState").textContent = "Couldn't load this preference. Check your connection and refresh."; }
}

async function syncClaimPreference(fallback) {
  try {
    const r = await fetch("/api/settings", { cache: "no-store" });
    if (r.ok) { S = await r.json(); render(); return; }
  } catch (e) { /* use the last confirmed preference below */ }
  if (S) S.auto_claim = fallback;
  $("autoClaim").checked = fallback;
  renderClaimState();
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
  if (!S || claimSaving) return;
  const input = $("autoClaim"), previous = !!S.auto_claim, next = input.checked;
  S.auto_claim = next; claimSaving = true; input.disabled = true; renderClaimState();
  try {
    const res = await api("/api/settings", { auto_claim: next });
    if (!res.ok) {
      await syncClaimPreference(previous);
      toast(res.data.error || "Couldn't save reward setting");
    } else {
      S.auto_claim = !!res.data.auto_claim;
      input.checked = S.auto_claim;
      if (res.data.balance_sol != null) {
        S.sol = Number(res.data.balance_sol);
        if (window.ME) window.ME.sol = S.sol;
        paintBal();
      }
      S.unclaimed_sol = Number(res.data.unclaimed_sol || 0);
      S.unclaimed_n = Number(res.data.unclaimed_n || 0);
      if (Number(res.data.claimed_sol) > 0) {
        toast("+" + Number(res.data.claimed_sol).toFixed(4) + " demo SOL credited");
        if (Array.isArray(res.data.claimed_rewards) && res.data.claimed_rewards.length) showCelebration(res.data.claimed_rewards);
      } else {
        toast(S.auto_claim ? "Automatic reward claims are on" : "Manual reward claims are on");
      }
      render();
    }
  } catch (e) {
    await syncClaimPreference(previous); toast("Couldn't save reward setting");
  } finally {
    claimSaving = false; input.disabled = false; renderClaimState();
  }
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
    (usd == null ? S.default_sol + " SOL" : "$" + usd.toLocaleString("en-US") + " worth of SOL") +
    ". You have " + S.resets_remaining + " of 2 resets left in this rolling 7-day period. It can't be undone.";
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
  toast("Fresh start! You have " + res.data.balance_sol.toFixed(4) + " SOL · " + res.data.resets_remaining + " reset(s) left");
  confetti(window.innerWidth / 2, window.innerHeight / 3, 70);
  load();
});

$("stLogout").addEventListener("click", async () => { await api("/api/logout"); location.href = "/"; });
$("stOpen").addEventListener("click", () => openAuth("login"));
document.addEventListener("me", load);
document.addEventListener("solprice", () => { render(); });
if (window.ME_LOADED) load();

const $ = id => document.getElementById(id);
let S = null, claimSaving = false;

function renderClaimState() {
  const state = $("autoClaimState"), enabled = !!(S && S.auto_claim);
  state.dataset.enabled = String(enabled);
  state.classList.toggle("saving", claimSaving);
  state.textContent = claimSaving ? "Saving your preference…" : !S
    ? "Loading your reward preference…" : enabled
    ? "ON · Eligible prizes will be credited automatically at payout."
    : "OFF · Prizes will stay here until you claim them.";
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
  $("stNow").textContent = "Current cash balance: " + Number(S.sol).toFixed(4) + " demo SOL · An account reset restores exactly 1 demo SOL.";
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
    sndPrefs = Object.assign({}, S.sounds || {});
    if (window.SolSound) SolSound.setPrefs(sndPrefs);
    render();
    renderSounds();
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

// ---- sounds: master switch + six independent switches, saved per user ----
const SOUND_ROWS = [
  ["buy", "Buy successful", "When a buy is confirmed."],
  ["sell", "Sell successful", "When a sell is confirmed."],
  ["tip", "SOL tip successful", "When a demo SOL tip is delivered."],
  ["cleanup", "Rocket cleanup", "At rocket ignition after a cleanup is confirmed."],
  ["notification", "New notifications", "When a genuinely new notification arrives."],
  ["leaderboard", "Leaderboard celebration", "When a new leaderboard celebration appears."]
];
let sndPrefs = null, sndQueue = Promise.resolve(), sndBuilt = false;

function buildSounds() {
  if (sndBuilt) return;
  sndBuilt = true;
  $("soundList").innerHTML = SOUND_ROWS.map(([key, label, hint]) =>
    `<div class="st-sound"><div><b>${label}</b><small>${hint}</small></div>
      <button class="st-play" type="button" data-preview="${key}" aria-label="Play the ${label} sound"><svg viewBox="0 0 14 14" aria-hidden="true"><path d="M3 1.5v11l9-5.5z"/></svg></button>
      <label class="switch"><input type="checkbox" id="snd-${key}" data-sound="${key}" aria-label="${label} sound" disabled><span aria-hidden="true"></span></label></div>`).join("");
}

function renderSounds() {
  if (!sndPrefs) return;
  buildSounds();
  $("sndMaster").checked = !!sndPrefs.master;
  $("sndMaster").disabled = false;
  $("stSounds").classList.toggle("is-muted", !sndPrefs.master);
  SOUND_ROWS.forEach(([key]) => {
    const input = $("snd-" + key);
    input.checked = !!sndPrefs[key];
    input.disabled = !sndPrefs.master;
    const play = document.querySelector(`[data-preview="${key}"]`);
    if (play) play.disabled = !sndPrefs.master;
  });
  $("soundState").textContent = sndPrefs.master ? "" : "Sound effects are OFF. Your individual choices are saved.";
}

function saveSound(key, value) {
  const previous = sndPrefs[key];
  sndPrefs[key] = value;
  if (window.SolSound) SolSound.setPrefs(sndPrefs);
  if (window.ME) window.ME.sounds = Object.assign({}, sndPrefs);
  renderSounds();
  sndQueue = sndQueue.then(async () => {
    try {
      const res = await api("/api/settings", { sounds: { [key]: value } });
      if (!res.ok) throw new Error(res.data.error || "Couldn't save sound setting");
      sndPrefs = Object.assign({}, sndPrefs, res.data.sounds);
    } catch (e) {
      sndPrefs[key] = previous;
      toast(e.message || "Couldn't save sound setting");
    }
    if (window.SolSound) SolSound.setPrefs(sndPrefs);
    if (window.ME) window.ME.sounds = Object.assign({}, sndPrefs);
    renderSounds();
  });
}

$("sndMaster").addEventListener("change", () => { if (sndPrefs) saveSound("master", $("sndMaster").checked); });
$("soundList").addEventListener("change", e => {
  const input = e.target.closest("[data-sound]");
  if (input && sndPrefs) saveSound(input.dataset.sound, input.checked);
});
$("soundList").addEventListener("click", e => {
  const b = e.target.closest("[data-preview]");
  if (b && window.SolSound) SolSound.play(b.dataset.preview, { force: true });
});

// ---- reset account activity with a typed confirmation ----
$("rstBtn").addEventListener("click", () => {
  $("rstText").textContent = "This permanently clears your open positions, recorded trades, sent and received tips, and reward history. Your cash balance will return to exactly 1 demo SOL. Your profile, earned themes, task badges and achievements remain. You have " + S.resets_remaining + " of 2 resets left in this 7-day period. This cannot be undone.";
  $("rstType").value = ""; $("rstGo").disabled = true; $("rstErr").textContent = "";
  $("rstModal").hidden = false;
});
$("rstType").addEventListener("input", () => { $("rstGo").disabled = $("rstType").value.trim().toUpperCase() !== "RESET"; });
$("rstClose").addEventListener("click", () => { $("rstModal").hidden = true; });
$("rstGo").addEventListener("click", async () => {
  const btn = $("rstGo"); btn.disabled = true; btn.textContent = "Resetting…";
  const res = await api("/api/account/reset", {});
  btn.textContent = "Yes, reset to 1 demo SOL";
  if (!res.ok) { $("rstErr").textContent = res.data.error || "Couldn't reset"; btn.disabled = false; return; }
  $("rstModal").hidden = true;
  window.ME.sol = Number(res.data.balance_sol); paintBal();
  toast("Account activity cleared · balance restored to 1 demo SOL");
  confetti(window.innerWidth / 2, window.innerHeight / 3, 70);
  load();
});

$("stLogout").addEventListener("click", () => window.logoutAndRedirect($("stLogout")));
$("stOpen").addEventListener("click", () => openAuth("login"));
document.addEventListener("me", load);
document.addEventListener("solprice", () => { render(); });
if (window.ME_LOADED) load();

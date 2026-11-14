/* SOL Demo — Token Cleanup: selection sheet, fee review, rocket launch stage.
 * Paper trading only. The server decides eligibility and charges the one flat $1
 * demo fee; this file never reports success before the server confirms it.
 */
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var root = $("cuRoot"), body = $("cuBody"), foot = $("cuFoot"), openBtn = $("cuOpen");
  var stage = $("cuStage"), panel = $("cuPanel"), scene = $("cuScene"), svg = $("cuSvg");
  if (!root || !stage || !openBtn) return;
  // Portal both overlays to <body>: inside the page wrapper they sit in a lower stacking context
  // than the fixed bottom navigation and would be partly covered on phones.
  document.body.appendChild(root);
  document.body.appendChild(stage);

  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  var usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 2 });
  function sol(n, max) { var v = Number(n); if (!isFinite(v)) return "–"; return v.toFixed(max || 4).replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, ""); }
  function tokens(n) { var v = Number(n); if (!isFinite(v)) return "–"; return v >= 1e9 ? (v / 1e9).toFixed(2) + "B" : v >= 1e6 ? (v / 1e6).toFixed(2) + "M" : v >= 1e3 ? (v / 1e3).toFixed(1) + "K" : v.toFixed(v < 10 ? 3 : 0); }
  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function newKey() {
    if (window.crypto && crypto.randomUUID) return "cu" + crypto.randomUUID().replace(/-/g, "");
    return "cu" + Date.now().toString(36) + Math.random().toString(36).slice(2, 18) + Math.random().toString(36).slice(2, 10);
  }
  var reducedMotion = function () { return !!(window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches); };

  // Keep overlays exactly as tall as the *visible* viewport (mobile URL bars, keyboards, rotation).
  function setVh() {
    var h = (window.visualViewport && window.visualViewport.height) || window.innerHeight;
    document.documentElement.style.setProperty("--cu-vh", Math.round(h) + "px");
  }
  setVh();
  window.addEventListener("resize", setVh);
  window.addEventListener("orientationchange", function () { setTimeout(setVh, 250); });
  if (window.visualViewport) window.visualViewport.addEventListener("resize", setVh);

  var S = { step: "idle", data: null, selected: new Set(), key: null, busy: false, opener: null, loadSeq: 0 };

  function lock(on) { document.documentElement.classList.toggle("cu-lock", !!on); }

  // ---------------------------------------------------------------- selection sheet
  function openSheet() {
    if (S.busy) return;
    S.opener = document.activeElement;
    S.selected = new Set();
    S.key = null;
    root.hidden = false;
    lock(true);
    load();
  }
  function closeSheet(restoreFocus) {
    root.hidden = true;
    if (stage.hidden) lock(false);
    S.step = "idle";
    if (restoreFocus !== false && S.opener && S.opener.focus) { try { S.opener.focus(); } catch (e) { /* ignore */ } }
  }

  async function load() {
    var seq = ++S.loadSeq;
    S.step = "loading";
    $("cuTitle").textContent = "Clean Up";
    body.innerHTML = '<p class="cu-lead">Checking your holdings against live market data…</p><ul class="cu-list"><li class="cu-skel"></li><li class="cu-skel"></li><li class="cu-skel"></li></ul>';
    foot.innerHTML = '<div class="cu-actions"><button class="cu-btn" type="button" data-cu-close>Cancel</button></div>';
    var res, data = null;
    try {
      res = await fetch("/api/cleanup/eligible", { cache: "no-store", credentials: "same-origin" });
      data = await res.json().catch(function () { return null; });
    } catch (e) { res = null; }
    if (seq !== S.loadSeq || root.hidden) return;
    if (!res || !res.ok || !data) {
      if (res && res.status === 401) { location.href = "/"; return; }
      renderProblem((data && data.error) || "We couldn't reach the server. Check your connection and try again.");
      return;
    }
    S.data = data;
    // drop selections that are no longer eligible
    var ok = new Set(data.eligible.map(function (e) { return e.ca; }));
    S.selected.forEach(function (ca) { if (!ok.has(ca)) S.selected.delete(ca); });
    renderSelect();
  }

  function renderProblem(msg) {
    S.step = "problem";
    body.innerHTML = '<div class="cu-empty"><h3>Couldn\'t load cleanup</h3><p>' + esc(msg) + '</p></div>';
    foot.innerHTML = '<div class="cu-actions" style="width:100%"><button class="cu-btn" type="button" data-cu-close>Close</button><button class="cu-btn main" type="button" data-cu-retry>Try again</button></div>';
  }

  function feeText(d) {
    return d && d.fee_sol ? "$1.00 demo (≈ " + sol(d.fee_sol, 5) + " SOL)" : "$1.00 demo";
  }

  function renderSelect() {
    S.step = "select";
    var d = S.data, list = d.eligible, n = S.selected.size;
    $("cuTitle").textContent = "Clean Up";
    if (!list.length) {
      var note = d.unverified ? '<p class="cu-warn">' + d.unverified + (d.unverified === 1 ? " holding" : " holdings") + " couldn't be verified right now, so " + (d.unverified === 1 ? "it isn't" : "they aren't") + " listed. Try again in a moment.</p>" : "";
      body.innerHTML = '<div class="cu-empty"><svg viewBox="0 0 64 64" aria-hidden="true"><path d="M32 6c9 6 14 16 14 27l-6 10H24l-6-10C18 22 23 12 32 6z"/><circle cx="32" cy="26" r="4.5"/><path d="M24 43l-6 12M40 43l6 12M32 48v10"/></svg>' +
        '<h3>Nothing to clean up</h3><p>Only holdings that are verifiably rugged, dead or unsellable, or down 95% or more from your entry, can be cleaned up. ' +
        (d.checked ? "All " + d.healthy + " checked " + (d.healthy === 1 ? "holding is" : "holdings are") + " still tradable." : "You don't hold any tokens right now.") + '</p></div>' + note;
      foot.innerHTML = '<div class="cu-actions" style="width:100%"><button class="cu-btn" type="button" data-cu-close>Close</button>' +
        (d.unverified ? '<button class="cu-btn main" type="button" data-cu-retry>Check again</button>' : "") + "</div>";
      return;
    }
    var allOn = n === Math.min(list.length, d.max_tokens);
    var rows = list.map(function (e) {
      var on = S.selected.has(e.ca);
      var img = e.image && /^https:\/\//.test(e.image) ? '<img src="' + esc(e.image) + '" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.remove()">' : esc((e.symbol || "?").slice(0, 1));
      return '<li><button type="button" class="cu-row" role="checkbox" aria-checked="' + on + '" data-ca="' + esc(e.ca) + '">' +
        '<span class="cu-check"><svg viewBox="0 0 16 16"><path d="M3 8.5l3.2 3.2L13 4.8"/></svg></span>' +
        '<span class="cu-tok">' + img + "</span>" +
        '<span class="cu-meta"><b>' + esc(e.symbol) + "</b><span>" + tokens(e.tokens) + " tokens · cost " + usd.format(Number(e.cost_usd) || 0) + "</span></span>" +
        '<span class="cu-why">' + esc(e.reason_label) + "</span></button></li>";
    }).join("");
    body.innerHTML =
      '<p class="cu-fee-note"><span aria-hidden="true">🚀</span><span><b>One flat $1.00 demo fee</b> covers the whole cleanup, whether you remove 1 token or ' + d.max_tokens + ". Cleaned tokens are removed from your simulated portfolio only.</span></p>" +
      '<div class="cu-bar"><span>' + list.length + " eligible " + (list.length === 1 ? "token" : "tokens") + '</span><button type="button" class="cu-link" data-cu-all>' + (allOn ? "Clear selection" : "Select all") + "</button></div>" +
      '<ul class="cu-list" role="group" aria-label="Eligible tokens">' + rows + "</ul>" +
      (d.unverified ? '<p class="cu-lead" style="margin-top:12px">' + d.unverified + " other " + (d.unverified === 1 ? "holding" : "holdings") + " couldn't be verified right now and " + (d.unverified === 1 ? "isn't" : "aren't") + " listed.</p>" : "");
    foot.innerHTML =
      '<div class="cu-sum"><b>' + n + " selected</b>Flat fee " + esc(feeText(d)) + '</div><div class="cu-actions"><button class="cu-btn" type="button" data-cu-close>Cancel</button><button class="cu-btn main" type="button" data-cu-review ' + (n ? "" : "disabled") + ">Review" + (n ? " (" + n + ")" : "") + "</button></div>";
  }

  function toggle(ca) {
    var d = S.data;
    if (S.selected.has(ca)) S.selected.delete(ca);
    else if (S.selected.size < d.max_tokens) S.selected.add(ca);
    else { if (window.toast) toast("You can clean up at most " + d.max_tokens + " tokens at a time"); return; }
    S.key = null;
    var keep = body.scrollTop;
    renderSelect();
    body.scrollTop = keep;
  }

  function picked() { return S.data.eligible.filter(function (e) { return S.selected.has(e.ca); }); }

  function renderReview() {
    S.step = "review";
    var d = S.data, items = picked(), balance = Number(d.balance_sol);
    var short = d.fee_sol && isFinite(balance) && balance < Number(d.fee_sol);
    $("cuTitle").textContent = "Confirm cleanup";
    body.innerHTML =
      '<p class="cu-lead">You\'re about to remove <b>' + items.length + (items.length === 1 ? " token" : " tokens") + "</b> from your simulated portfolio:</p>" +
      '<div class="cu-chips">' + items.map(function (e) { return '<span class="cu-chip">' + esc(e.symbol) + "</span>"; }).join("") + "</div>" +
      '<div class="cu-total"><div><span>Tokens to clean up</span><b>' + items.length + "</b></div>" +
      '<div class="big"><span>Total cleanup fee</span><b>$1.00 demo</b></div>' +
      (d.fee_sol ? "<div><span>Charged as</span><b>≈ " + sol(d.fee_sol, 5) + " demo SOL</b></div>" : "") + "</div>" +
      '<p class="cu-fee-note"><span aria-hidden="true">ℹ️</span><span>The fee is <b>per cleanup</b>, not per token. Cleaning ' + items.length + " " + (items.length === 1 ? "token" : "tokens") + " together costs <b>$1.00</b> in total. The server converts it using its own SOL/USD price when you confirm.</span></p>" +
      (short ? '<p class="cu-warn">Your demo balance looks too low for the $1.00 fee. The server will check again, and nothing is charged if it can\'t be paid.</p>' : "");
    foot.innerHTML = '<div class="cu-actions" style="width:100%"><button class="cu-btn" type="button" data-cu-back>Back</button><button class="cu-btn main" type="button" data-cu-confirm style="flex:1">Confirm cleanup · $1.00</button></div>';
  }

  // ---------------------------------------------------------------- rocket engine
  var els = {};
  ["cuRocket", "cuRumble", "cuGlow", "cuFlame", "cuTrail", "cuGhost1", "cuGhost2", "cuSparks", "cuFlash", "cuRing", "cuPadGlow", "cuSmoke", "cuStars", "cuPuffs"].forEach(function (id) { els[id] = $(id); });
  var NS = "http://www.w3.org/2000/svg";
  var E = { phase: "idle", t0: 0, raf: 0, B: 1.41, C: 1.45, heat: 0, abortHeat: 0, lastPuff: 0, lit: false, finish: null, lite: false, lastNow: 0, dts: [] };
  var FLIGHT_H = 820;
  Array.prototype.forEach.call(els.cuSmoke.querySelectorAll(".cu-puff"), function (c) { c.setAttribute("data-d", c.style.animationDelay || "0s"); });

  function setT(el, v) { el.setAttribute("transform", v); }
  function flame(sx, sy, op) { setT(els.cuFlame, "translate(0 14) scale(" + sx.toFixed(3) + " " + sy.toFixed(3) + ") translate(0 -14)"); els.cuFlame.setAttribute("opacity", op.toFixed(3)); }
  function flicker(t) { return (Math.sin(t * 37) + Math.sin(t * 23 + 1) + Math.sin(t * 53 + 2)) / 3; }

  function resetScene() {
    cancelAnimationFrame(E.raf);
    E.phase = "idle"; E.lit = false; E.heat = 0;
    setT(els.cuRocket, "translate(0 0) scale(1)");
    els.cuRocket.removeAttribute("visibility");
    setT(els.cuRumble, "translate(0 0)");
    els.cuGlow.setAttribute("opacity", "0");
    flame(.5, .1, 0);
    els.cuTrail.setAttribute("opacity", "0");
    ["cuGhost1", "cuGhost2"].forEach(function (g) { els[g].setAttribute("opacity", "0"); els[g].removeAttribute("transform"); });
    els.cuSparks.setAttribute("opacity", "0"); els.cuSparks.classList.remove("on");
    els.cuFlash.setAttribute("opacity", "0");
    els.cuPadGlow.setAttribute("opacity", "0");
    els.cuRing.classList.remove("go");
    els.cuSmoke.setAttribute("class", "cu-smoke");
    Array.prototype.forEach.call(els.cuSmoke.querySelectorAll(".cu-puff"), function (c) { c.style.animationDelay = c.getAttribute("data-d"); c.style.animationPlayState = ""; });
    setT(els.cuStars, "translate(0 0)");
    while (els.cuPuffs.firstChild) els.cuPuffs.removeChild(els.cuPuffs.firstChild);
    svg.style.transform = "";
    stage.classList.remove("is-prep", "is-lit", "is-done", "is-error");
  }

  function applyHeat(h, t) {
    var f = flicker(t), amp = reducedMotion() ? 0 : (0.15 + 1.6 * h);
    setT(els.cuRumble, "translate(" + (Math.sin(t * 70) * amp * .6 + Math.sin(t * 41) * amp * .4).toFixed(2) + " " + (Math.sin(t * 57) * amp * .5).toFixed(2) + ") rotate(" + (Math.sin(t * 63) * amp * .12).toFixed(3) + ")");
    els.cuGlow.setAttribute("opacity", Math.max(0, .06 + .74 * h + f * .05).toFixed(3));
    els.cuGlow.setAttribute("r", (38 + 16 * h).toFixed(1));
    flame(.55 + .32 * h, Math.max(.05, .1 + .5 * h + f * .06 * h), Math.min(1, .15 + .85 * h));
    els.cuPadGlow.setAttribute("opacity", (.55 * h).toFixed(3));
    els.cuSparks.setAttribute("opacity", h > .22 ? "1" : "0");
    if (h > .2) els.cuSparks.classList.add("on"); else els.cuSparks.classList.remove("on");
    if (h > .1) els.cuSmoke.classList.add("gather");
    if (h > .55) els.cuSmoke.classList.add("gather2");
  }

  function spawnPuff(y, s, staticAge) {
    if (staticAge == null && (reducedMotion() || els.cuPuffs.childNodes.length > 16)) return;
    var c = document.createElementNS(NS, "circle");
    c.setAttribute("class", "cu-trailpuff");
    c.setAttribute("cx", (200 + (Math.random() - .5) * 8).toFixed(1));
    c.setAttribute("cy", y.toFixed(1));
    c.setAttribute("r", ((5 + Math.random() * 6) * Math.max(.5, s)).toFixed(1));
    c.style.transformBox = "fill-box"; c.style.transformOrigin = "center";
    els.cuPuffs.appendChild(c);
    if (staticAge != null) {   // frozen frame for the scrub helper: draw the puff at its current age
      var k = Math.min(1, staticAge / .9);
      c.style.opacity = (.5 * (1 - k)).toFixed(3); c.style.transform = "scale(" + (.5 + 2.3 * k).toFixed(2) + ")";
      return;
    }
    var a = c.animate ? c.animate([{ opacity: .5, transform: "scale(.5)" }, { opacity: 0, transform: "scale(2.8) translate(" + ((Math.random() - .5) * 30).toFixed(0) + "px,10px)" }], { duration: 900, easing: "ease-out" }) : null;
    if (a) a.onfinish = function () { if (c.parentNode) c.parentNode.removeChild(c); };
    else if (c.parentNode) c.parentNode.removeChild(c);
  }

  function frame(now) {
    if (E.phase === "prep" && E.lastNow) { E.dts.push(now - E.lastNow); if (E.dts.length > 60) E.dts.shift(); }
    E.lastNow = now;
    var t = Math.max(0, (now - E.t0) / 1000);   // rAF timestamps may precede performance.now() taken at launch
    if (E.phase === "prep") {
      E.heat = 1 - Math.pow(1 - Math.min(1, t / 2.1), 2);
      applyHeat(E.heat, t);
    } else if (E.phase === "abort") {
      var h = Math.max(0, E.abortHeat * (1 - t / .6));
      applyHeat(h, t);
      if (t >= .6) { E.phase = "idle"; els.cuSparks.classList.remove("on"); els.cuSmoke.classList.remove("gather", "gather2"); return; }
    } else if (E.phase === "launch") {
      launchFrame(t);
    }
    if (E.phase !== "idle" && E.phase !== "done") E.raf = requestAnimationFrame(frame);
  }

  function launchFrame(t) {
    var reduced = reducedMotion();
    var T = reduced ? 1.1 : E.B + E.C, u = Math.min(1, t / T);
    var y = -FLIGHT_H * Math.pow(u, 2.2), s = 1 - .72 * Math.pow(u, 1.6);
    setT(els.cuRocket, "translate(0 " + y.toFixed(2) + ") scale(" + s.toFixed(4) + ")");
    var f = flicker(t), k = 1 - Math.pow(1 - Math.min(1, t / .35), 3);
    var sy = (.7 + 1.8 * k) * (1 + f * .08) * (1 + .4 * Math.max(0, Math.min(1, (t - E.B) / E.C)));
    flame(1 + .6 * k, sy, 1);
    els.cuGlow.setAttribute("opacity", (.95 - .35 * u).toFixed(3));
    els.cuGlow.setAttribute("r", "58");
    var amp = reduced ? 0 : 1.4 * Math.max(0, 1 - t / .9);
    setT(els.cuRumble, "translate(" + (Math.sin(t * 80) * amp).toFixed(2) + " " + (Math.sin(t * 61) * amp * .6).toFixed(2) + ")");
    els.cuFlash.setAttribute("opacity", Math.max(0, (1 - t / .55) * .95).toFixed(3));
    els.cuPadGlow.setAttribute("opacity", Math.max(0, 1 - t / 1.6).toFixed(3));
    // exhaust trail grows behind the rocket, then thins out as it leaves
    var tl = Math.min(1, t / 1.2), tin = Math.min(1, Math.max(0, (t - .12) / .45)), tout = 1 - Math.max(0, (u - .82) / .18);
    setT(els.cuTrail, "translate(0 16) scale(1 " + (.15 + tl).toFixed(3) + ") translate(0 -16)");
    els.cuTrail.setAttribute("opacity", (tin * tout * .95).toFixed(3));
    if (!reduced && !E.lite) {
      var vel = Math.min(1, u * 1.6);
      setT(els.cuGhost1, "translate(0 " + (16 * vel).toFixed(1) + ")"); els.cuGhost1.setAttribute("opacity", (.24 * vel * tout).toFixed(3));
      setT(els.cuGhost2, "translate(0 " + (34 * vel).toFixed(1) + ")"); els.cuGhost2.setAttribute("opacity", (.12 * vel * tout).toFixed(3));
      var sh = 3.2 * Math.pow(Math.max(0, 1 - t / .9), 2);
      svg.style.transform = sh > .05 ? "translate(" + (Math.sin(t * 90) * sh).toFixed(2) + "px," + (Math.cos(t * 73) * sh).toFixed(2) + "px)" : "";
      setT(els.cuStars, "translate(0 " + (70 * u * u).toFixed(1) + ")");
      if (t > .2 && t < T - .35 && performance.now() - E.lastPuff > 85) { E.lastPuff = performance.now(); spawnPuff(446 + y + 16 * s, s); }
    }
    if (t >= T) finishLaunch();
  }

  function finishLaunch() {
    if (E.phase !== "launch") return;
    E.phase = "settle";
    els.cuRocket.setAttribute("visibility", "hidden");
    els.cuSmoke.classList.add("fade");
    svg.style.transform = "";
    var done = E.finish; E.finish = null;
    setTimeout(function () { E.phase = "done"; if (done) done(); }, reducedMotion() ? 120 : 380);
  }

  function startPrep() {
    resetScene();
    stage.classList.add("is-prep");
    E.phase = "prep"; E.t0 = performance.now(); E.lastNow = 0; E.dts = []; E.lite = false;
    E.raf = requestAnimationFrame(frame);
  }
  function startLaunch(onDone) {
    E.abortHeat = E.heat;
    // Adaptive quality: if this device struggled during the preparation, skip the optional extras
    // (ghost trails, screen shake, parallax stars, trail puffs). Rocket, flame, smoke and sound stay.
    var dts = E.dts.slice(5);
    E.lite = dts.length >= 12 && dts.reduce(function (a, b) { return a + b; }, 0) / dts.length > 21;
    Array.prototype.forEach.call(els.cuSmoke.querySelectorAll(".cu-puff.b"), function (c, i) { c.style.display = E.lite && i % 2 ? "none" : ""; });
    var d = (window.SolSound && SolSound.duration("cleanup")) || 1.41;   // real clip length, not a guess
    E.B = Math.max(1, Math.min(2.2, d));
    E.finish = onDone;
    E.t0 = performance.now(); E.phase = "launch"; E.lastPuff = 0;
    stage.classList.add("is-lit");
    els.cuSmoke.classList.remove("gather", "gather2");
    void els.cuSmoke.getBoundingClientRect();
    els.cuSmoke.classList.add("burst");
    els.cuRing.classList.add("go");
    cancelAnimationFrame(E.raf);
    E.raf = requestAnimationFrame(frame);
  }
  function startAbort() {
    E.abortHeat = E.heat; E.t0 = performance.now(); E.phase = "abort";
    cancelAnimationFrame(E.raf);
    E.raf = requestAnimationFrame(frame);
  }

  // Debug/QA: render the launch frozen at time t (seconds after ignition). Used by the browser checks
  // so frames can be inspected deterministically instead of racing screenshots against the animation.
  function scrub(t, phase) {
    cancelAnimationFrame(E.raf);
    resetScene();
    stage.hidden = false;
    document.documentElement.classList.add("cu-stage-open");
    if (phase === "prep") { E.phase = "prep"; applyHeat(Math.min(1, t / 2.1), t); E.phase = "frozen"; return; }
    E.B = Math.max(1, Math.min(2.2, (window.SolSound && SolSound.duration("cleanup")) || 1.41));
    stage.classList.add("is-lit");
    els.cuSmoke.classList.add("burst");
    Array.prototype.forEach.call(els.cuSmoke.querySelectorAll(".cu-puff.b"), function (c) {
      c.style.animationDelay = (parseFloat(c.getAttribute("data-d")) - t) + "s"; c.style.animationPlayState = "paused";
    });
    if (t > .02) els.cuRing.classList.add("go");
    E.phase = "launch";
    launchFrame(t);
    var T = E.B + E.C;
    for (var a = .2; a < Math.min(t, T - .35); a += .085) {
      var u = a / T; spawnPuff(446 - FLIGHT_H * Math.pow(u, 2.2) + 16 * (1 - .72 * Math.pow(u, 1.6)), 1 - .72 * Math.pow(u, 1.6), t - a);
    }
    E.phase = "frozen";
    cancelAnimationFrame(E.raf);
  }

  // ---------------------------------------------------------------- stage UI
  function setPanel(html) { panel.innerHTML = html; }
  function panelPrep(n) {
    setPanel('<span class="cu-eyebrow">TOKEN CLEANUP</span><h2 id="cuStageTitle">Preparing launch…</h2>' +
      "<p>Verifying <b>" + n + (n === 1 ? " token" : " tokens") + "</b> with the server. Your demo SOL isn't charged unless the cleanup is confirmed.</p>" +
      '<div class="cu-load" role="progressbar" aria-label="Processing cleanup"><i></i></div>');
  }
  function panelIgnite() {
    setPanel('<span class="cu-eyebrow">TOKEN CLEANUP</span><h2 id="cuStageTitle">Ignition!</h2><p>The server confirmed your cleanup. Launching…</p><div class="cu-load"><i></i></div>');
  }
  function panelSuccess(d) {
    var chips = d.cleaned.slice(0, 8).map(function (c) { return '<span class="cu-chip">' + esc(c.symbol) + "</span>"; }).join("");
    if (d.cleaned.length > 8) chips += '<span class="cu-chip">+' + (d.cleaned.length - 8) + " more</span>";
    setPanel('<span class="cu-eyebrow">COMPLETE</span><h2 id="cuStageTitle">Cleanup Successful</h2>' +
      '<div class="cu-statgrid"><div class="cu-stat"><span>Tokens cleaned</span><b>' + d.count + '</b></div><div class="cu-stat"><span>Demo fee charged</span><b>' + usd.format(d.fee_usd) + "</b></div>" +
      '<div class="cu-stat wide"><span>Fee in demo SOL</span><b>' + sol(d.fee_sol, 6) + " SOL · balance " + sol(d.balance_sol, 4) + " SOL</b></div></div>" +
      '<div class="cu-chips" style="margin:0;max-height:76px">' + chips + "</div>" +
      '<button class="cu-btn main" type="button" data-cu-finish>Back to portfolio</button>');
    var b = panel.querySelector("[data-cu-finish]"); if (b) b.focus({ preventScroll: true });
  }
  function panelError(msg, retryable) {
    stage.classList.add("is-error");
    setPanel('<span class="cu-eyebrow">NOT COMPLETED</span><h2 id="cuStageTitle">Cleanup didn\'t go through</h2><p>' + esc(msg) + '</p><p><b style="color:var(--txt)">No demo fee was charged.</b></p>' +
      '<div class="cu-actions" style="display:flex;gap:10px;flex-wrap:wrap"><button class="cu-btn" type="button" data-cu-finish style="flex:1">Close</button>' +
      (retryable ? '<button class="cu-btn main" type="button" data-cu-again style="flex:1">Back to selection</button>' : "") + "</div>");
    var b = panel.querySelector("[data-cu-again],[data-cu-finish]"); if (b) b.focus({ preventScroll: true });
  }
  function closeStage() {
    resetScene();
    stage.hidden = true;
    document.documentElement.classList.remove("cu-stage-open");
    if (root.hidden) lock(false);
    S.busy = false;
  }

  // ---------------------------------------------------------------- the confirmed flow
  async function confirmCleanup() {
    if (S.busy || !S.selected.size) return;
    S.busy = true;
    var items = picked(), cas = items.map(function (e) { return e.ca; });
    if (!S.key) S.key = newKey();
    var key = S.key;
    root.hidden = true;
    stage.hidden = false;
    document.documentElement.classList.add("cu-stage-open");
    lock(true);
    panelPrep(items.length);
    startPrep();
    var minPrep = sleep(reducedMotion() ? 700 : 1900);   // let the preparation read, never a fake delay on success
    var res = null, data = null, netError = false;
    try {
      res = await fetch("/api/cleanup", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ cas: cas, idempotency_key: key }) });
      data = await res.json().catch(function () { return null; });
    } catch (e) { netError = true; }
    await minPrep;
    if (!netError && res && res.ok && data && data.ok) {
      ignite(data);
      return;
    }
    // Failure: no launch, no success sound, no success wording.
    startAbort();
    var msg = netError ? "We couldn't reach the server, so the cleanup wasn't confirmed. You can retry safely; the same request can never be charged twice." :
      (data && data.error) || "The server declined the cleanup (HTTP " + (res && res.status) + ").";
    if (!netError) S.key = null;
    panelError(msg, true);
  }

  function ignite(data) {
    panelIgnite();
    if (window.SolSound) SolSound.play("cleanup", { id: "cleanup:" + data.batch_id });   // same tick as the flame burst
    startLaunch(function () {
      stage.classList.add("is-done");
      panelSuccess(data);
    });
    if (window.ME) { window.ME.sol = Number(data.balance_sol); if (window.paintBal) paintBal(); }
    document.dispatchEvent(new CustomEvent("cleanup-done", { detail: data }));
  }

  // ---------------------------------------------------------------- events
  openBtn.addEventListener("click", openSheet);
  root.addEventListener("click", function (e) {
    var t = e.target.closest("[data-cu-close],[data-cu-retry],[data-cu-all],[data-cu-review],[data-cu-back],[data-cu-confirm],.cu-row,#cuClose");
    if (!t) return;
    if (t.id === "cuClose" || t.hasAttribute("data-cu-close")) closeSheet();
    else if (t.hasAttribute("data-cu-retry")) load();
    else if (t.hasAttribute("data-cu-all")) {
      var lim = S.data.max_tokens;
      if (S.selected.size === Math.min(S.data.eligible.length, lim)) S.selected.clear();
      else { S.selected = new Set(S.data.eligible.slice(0, lim).map(function (x) { return x.ca; })); }
      S.key = null; renderSelect();
    } else if (t.hasAttribute("data-cu-review")) renderReview();
    else if (t.hasAttribute("data-cu-back")) renderSelect();
    else if (t.hasAttribute("data-cu-confirm")) confirmCleanup();
    else if (t.classList.contains("cu-row")) toggle(t.getAttribute("data-ca"));
  });
  stage.addEventListener("click", function (e) {
    var t = e.target.closest("[data-cu-finish],[data-cu-again]");
    if (!t) return;
    var again = t.hasAttribute("data-cu-again");
    closeStage();
    if (again) { root.hidden = false; lock(true); load(); }
    else if (S.opener && S.opener.focus) { try { S.opener.focus(); } catch (x) { /* ignore */ } }
  });
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    if (!stage.hidden) { if (stage.classList.contains("is-done") || stage.classList.contains("is-error")) closeStage(); return; }
    if (!root.hidden) closeSheet();
  });

  if (location.hash === "#cleanup") setTimeout(openSheet, 500);   // arriving from a locked token page
  window.SolCleanup = { open: openSheet, _state: S, _engine: E, _scrub: scrub, _prep: startPrep, _launch: startLaunch, _reset: resetScene };
})();

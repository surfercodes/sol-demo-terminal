/* SOL Demo — central sound manager.
 *
 * One place decides whether a sound may play (master switch + per-event switch),
 * de-duplicates events, avoids overlap, and survives autoplay restrictions.
 * Audio problems never throw into the app: every path ends in a quiet no-op.
 *
 * Event -> file (the same buy.mp3 intentionally serves four events, each with
 * its own preference):
 *   buy, sell, tip, cleanup -> buy.mp3
 *   notification            -> notification.mp3
 *   leaderboard             -> leaderboard-celebration.mp3
 */
(function () {
  "use strict";
  var BASE = "/static/sounds/";
  var VER = "1";
  var FILES = {
    buy: "buy.mp3", sell: "buy.mp3", tip: "buy.mp3", cleanup: "buy.mp3",
    notification: "notification.mp3", leaderboard: "leaderboard-celebration.mp3"
  };
  // Real durations measured from the supplied files (ffprobe); used only until the
  // browser has decoded the file and can report its own duration.
  var KNOWN_DURATION = { "buy.mp3": 1.4106, "notification.mp3": 1.0971, "leaderboard-celebration.mp3": 8.04 };
  var LABELS = {
    buy: "Buy successful", sell: "Sell successful", tip: "SOL tip successful",
    cleanup: "Rocket cleanup", notification: "New notification", leaderboard: "Leaderboard celebration"
  };
  var MIN_GAP_MS = { notification: 1500, leaderboard: 1500 };   // per-event cool-down
  // How long after the request a not-yet-decoded sound may still start. A celebration popup animates for
  // seconds, so a slightly late sound still belongs to it; a button-press blip does not.
  var LATE_MS = { leaderboard: 3000 };
  var DEFAULT_GAP_MS = 700;

  var prefs = { master: true, buy: true, sell: true, tip: true, cleanup: true, notification: true, leaderboard: true };
  var ctx = null, unlocked = false, started = false;
  var raw = {}, buffers = {}, decoding = {}, htmlAudio = {};
  var current = null;           // { event, file, stop(fadeMs) }
  var lastPlayAt = {}, recentIds = [];
  var log = [];

  function note(event, outcome, extra) {
    var entry = { t: Math.round(performance.now()), event: event, file: FILES[event] || null, outcome: outcome };
    if (extra) entry.info = extra;
    log.push(entry);
    if (log.length > 80) log.shift();
    return entry;
  }

  function enabled(event) { return !!prefs.master && prefs[event] !== false; }

  function setPrefs(next) {
    if (!next || typeof next !== "object") return;
    Object.keys(prefs).forEach(function (k) { if (typeof next[k] === "boolean") prefs[k] = next[k]; });
    if (!prefs.master) stop();
    else if (current && prefs[current.event] === false) stop();
  }

  // ---- loading -------------------------------------------------------------
  function fetchRaw(file) {
    if (!raw[file]) {
      raw[file] = fetch(BASE + file + "?v=" + VER, { cache: "force-cache" })
        .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.arrayBuffer(); })
        .catch(function (e) { delete raw[file]; throw e; });
    }
    return raw[file];
  }

  function decode(file) {
    if (buffers[file]) return Promise.resolve(buffers[file]);
    if (!ctx) return Promise.reject(new Error("no audio context"));
    if (!decoding[file]) {
      decoding[file] = fetchRaw(file).then(function (ab) {
        return new Promise(function (resolve, reject) {
          // The callback form is required by older Safari; the promise form by newer engines.
          var p = ctx.decodeAudioData(ab.slice(0), resolve, reject);
          if (p && typeof p.then === "function") p.then(resolve, reject);
        });
      }).then(function (buf) { buffers[file] = buf; return buf; })
        .catch(function (e) { delete decoding[file]; throw e; });
    }
    return decoding[file];
  }

  function preload() {
    if (started) return;
    started = true;
    var files = {};
    Object.keys(FILES).forEach(function (e) { files[FILES[e]] = 1; });
    Object.keys(files).forEach(function (f) { fetchRaw(f).catch(function () { /* retried on first play */ }); });
  }

  // ---- autoplay unlock (desktop Chrome/Safari, Android, iOS) -----------------
  function ensureContext() {
    if (ctx) return ctx;
    var AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    try { ctx = new AC({ latencyHint: "interactive" }); } catch (e) { try { ctx = new AC(); } catch (e2) { ctx = null; } }
    return ctx;
  }

  function unlock() {
    var c = ensureContext();
    if (!c) { unlocked = true; return; }
    var resumed = c.state === "running" ? Promise.resolve() : (c.resume ? c.resume() : Promise.resolve());
    Promise.resolve(resumed).then(function () {
      if (c.state !== "running") return;
      try {   // a silent one-sample buffer marks the context as user-activated on iOS
        var s = c.createBufferSource();
        s.buffer = c.createBuffer(1, 1, 22050);
        s.connect(c.destination);
        s.start(0);
      } catch (e) { /* ignore */ }
      unlocked = true;
      Object.keys(FILES).forEach(function (e) { decode(FILES[e]).catch(function () {}); });
      removeUnlockListeners();
    }).catch(function () { /* still locked: try again on the next gesture */ });
  }

  var UNLOCK_EVENTS = ["pointerdown", "touchend", "click", "keydown"];
  function removeUnlockListeners() {
    UNLOCK_EVENTS.forEach(function (n) { document.removeEventListener(n, unlock, true); });
  }
  UNLOCK_EVENTS.forEach(function (n) { document.addEventListener(n, unlock, { capture: true, passive: true }); });
  document.addEventListener("visibilitychange", function () {
    // iOS may move a context to "interrupted"; wake it when the page is visible again.
    if (document.visibilityState === "visible" && ctx && ctx.state !== "running" && unlocked) {
      try { ctx.resume(); } catch (e) { /* ignore */ }
    }
  });

  // ---- playback ----------------------------------------------------------------
  function stop(event, fadeMs) {
    if (!current) return;
    if (event && current.event !== event) return;
    var c = current;
    current = null;
    try { c.stop(fadeMs == null ? 60 : fadeMs); } catch (e) { /* already stopped */ }
  }

  function startWebAudio(event, file, buf) {
    var src = ctx.createBufferSource();
    var gain = ctx.createGain();
    src.buffer = buf;
    gain.gain.value = 1;
    src.connect(gain);
    gain.connect(ctx.destination);
    var handle = {
      event: event, file: file,
      stop: function (fadeMs) {
        try {
          var t = ctx.currentTime;
          gain.gain.cancelScheduledValues(t);
          gain.gain.setValueAtTime(gain.gain.value, t);
          gain.gain.linearRampToValueAtTime(0.0001, t + Math.max(0.02, fadeMs / 1000));
          src.stop(t + Math.max(0.03, fadeMs / 1000) + 0.02);
        } catch (e) { try { src.stop(); } catch (e2) { /* ignore */ } }
      }
    };
    src.onended = function () { if (current === handle) current = null; };
    src.start(0);
    current = handle;
    return handle;
  }

  function startHtmlAudio(event, file) {
    var a = htmlAudio[file];
    if (!a) { a = htmlAudio[file] = new Audio(BASE + file + "?v=" + VER); a.preload = "auto"; }
    try { a.pause(); a.currentTime = 0; } catch (e) { /* ignore */ }
    var handle = {
      event: event, file: file,
      stop: function (fadeMs) {
        var started = performance.now(), v0 = a.volume;
        (function step() {
          var k = Math.min(1, (performance.now() - started) / Math.max(30, fadeMs));
          try { a.volume = v0 * (1 - k); } catch (e) { /* ignore */ }
          if (k < 1) requestAnimationFrame(step);
          else { try { a.pause(); a.currentTime = 0; a.volume = v0; } catch (e) { /* ignore */ } }
        })();
      }
    };
    a.onended = function () { if (current === handle) current = null; };
    var p = a.play();
    if (p && p.catch) p.catch(function (err) { if (current === handle) current = null; note(event, "html-audio-blocked", String(err && err.name)); });
    current = handle;
    return handle;
  }

  function claimId(id) {
    if (!id) return true;
    if (recentIds.indexOf(id) !== -1) return false;
    recentIds.push(id);
    if (recentIds.length > 60) recentIds.shift();
    return true;
  }

  /**
   * play(event, { id, force })
   *  - id:    de-duplicates the same real-world event (e.g. "cleanup:42")
   *  - force: previews from Settings; ignores the per-event switch and cool-downs
   * Returns true when playback started right now.
   */
  function play(event, opts) {
    opts = opts || {};
    try {
      var file = FILES[event];
      if (!file) return false;
      if (!prefs.master) { note(event, "skipped:master-off"); return false; }
      if (!opts.force && prefs[event] === false) { note(event, "skipped:disabled"); return false; }
      var now = performance.now();
      if (!opts.force) {
        if (!claimId(opts.id)) { note(event, "skipped:duplicate", opts.id); return false; }
        var gap = MIN_GAP_MS[event] || DEFAULT_GAP_MS;
        if (lastPlayAt[event] != null && now - lastPlayAt[event] < gap) { note(event, "skipped:cooldown"); return false; }
      }
      // A quiet ping must never cut off a celebration; anything else replaces what is playing.
      if (current && event === "notification" && !opts.force) { note(event, "skipped:busy", current.event); return false; }
      var c = ensureContext();
      var begin = function () {
        stop(null, 40);
        lastPlayAt[event] = performance.now();
        if (c && buffers[file]) {
          startWebAudio(event, file, buffers[file]);
          note(event, "played:webaudio");
          return true;
        }
        if (c) {
          // Not decoded yet: start as soon as it is, but only if that is still "now".
          decode(file).then(function (buf) {
            if (performance.now() - now > (LATE_MS[event] || 600) || !enabled(event) && !opts.force) { note(event, "dropped:late"); return; }
            stop(null, 40);
            startWebAudio(event, file, buf);
            note(event, "played:webaudio-late");
          }).catch(function () {
            startHtmlAudio(event, file);
            note(event, "played:html-fallback");
          });
          return false;
        }
        startHtmlAudio(event, file);
        note(event, "played:html-audio");
        return true;
      };
      if (c && c.state !== "running") {
        // Suspended: the browser either allows a resume right now (autoplay permitted) or it never
        // settles until a gesture. Start only if it settles while this event is still "now"; never queue a stale sound.
        var pending = null;
        try { pending = c.resume(); } catch (e) { pending = null; }
        if (pending && pending.then) {
          pending.then(function () {
            if (c.state !== "running") { note(event, "skipped:locked", c.state); return; }
            if (performance.now() - now > (LATE_MS[event] || 600)) { note(event, "dropped:late-resume"); return; }
            if (!enabled(event) && !opts.force) { note(event, "skipped:disabled"); return; }
            begin();
          }, function () { note(event, "skipped:locked", c.state); });
        } else {
          note(event, "skipped:locked", c.state);
        }
        return false;
      }
      return begin();
    } catch (err) {
      note(event, "error", String(err && err.message));
      return false;
    }
  }

  function duration(event) {
    var file = FILES[event];
    if (!file) return 0;
    if (buffers[file]) return buffers[file].duration;
    var a = htmlAudio[file];
    if (a && isFinite(a.duration) && a.duration > 0) return a.duration;
    return KNOWN_DURATION[file] || 0;
  }

  // "Have I already announced this?" memory, persisted per user in localStorage so a
  // refresh or page change never replays a sound for something old.
  function seen(namespace, id, remember) {
    var user = (window.ME && window.ME.username) || "anon";
    var key = "sol.snd." + namespace + "." + user;
    var list = [];
    try { list = JSON.parse(localStorage.getItem(key) || "[]"); } catch (e) { list = []; }
    if (!Array.isArray(list)) list = [];
    var has = list.indexOf(String(id)) !== -1;
    if (!has && remember !== false) {
      list.push(String(id));
      if (list.length > 120) list = list.slice(-120);
      try { localStorage.setItem(key, JSON.stringify(list)); } catch (e) { /* storage unavailable */ }
    }
    return has;
  }

  function syncFromMe() { if (window.ME && window.ME.sounds) { setPrefs(window.ME.sounds); preload(); } }
  document.addEventListener("me", syncFromMe);
  if (window.ME_LOADED) syncFromMe();
  if ("requestIdleCallback" in window) requestIdleCallback(preload, { timeout: 4000 }); else setTimeout(preload, 1500);

  window.SolSound = {
    play: play, stop: stop, setPrefs: setPrefs, prefs: function () { return Object.assign({}, prefs); },
    enabled: enabled, duration: duration, seen: seen, labels: LABELS, files: FILES,
    isUnlocked: function () { return !!(ctx && ctx.state === "running") || (!ctx && unlocked); },
    log: log, _decoded: function () { return Object.keys(buffers); }
  };
})();

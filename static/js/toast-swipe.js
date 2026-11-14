/* Swipe a toast away: up, left or right (a plain tap also closes a normal message).
 * Works with mouse, touch and pen through Pointer Events. Uses the individual `translate`
 * property so it composes with the toast's own centring `transform` and its shake animation.
 */
(function () {
  "use strict";
  var el = document.getElementById("toast");
  if (!el || !window.PointerEvent) return;

  var drag = null, suppressClickUntil = 0;
  var DIST_X = 70, DIST_UP = 44, FLING = 0.45;   // px, px, px/ms

  function reduced() { return window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches; }

  function hide() {
    clearTimeout(window.toast && toast._t);
    el.classList.remove("show", "toast-action", "toast-drag");
    el.removeAttribute("role"); el.removeAttribute("tabindex"); el.removeAttribute("aria-label");
    delete el.dataset.href;
    el.style.translate = ""; el.style.opacity = ""; el.style.transition = "";
  }

  function resume() {
    // restart the countdown bar and the auto-hide timer after a cancelled drag
    el.classList.remove("toast-drag");
    el.classList.add("toast-restart");
    void el.offsetWidth;
    el.classList.remove("toast-restart");
    clearTimeout(toast._t);
    toast._t = setTimeout(hide, el.classList.contains("toast-action") ? 6000 : 2800);
  }

  function flyOut(dx, dy) {
    var w = Math.max(window.innerWidth, 400), h = el.offsetHeight + 120;
    var tx = dx, ty = dy;
    if (Math.abs(dx) >= Math.abs(dy)) { tx = (dx < 0 ? -1 : 1) * w; ty = Math.min(dy, 0); }
    else { ty = -h; }
    suppressClickUntil = performance.now() + 450;
    if (reduced()) { hide(); return; }
    el.style.transition = "translate .22s ease-out, opacity .22s ease-out";
    el.style.translate = tx + "px " + ty + "px";
    el.style.opacity = "0";
    setTimeout(hide, 230);
  }

  el.addEventListener("pointerdown", function (e) {
    if (!el.classList.contains("show") || (e.pointerType === "mouse" && e.button !== 0)) return;
    drag = { id: e.pointerId, x: e.clientX, y: e.clientY, t: performance.now(), dx: 0, dy: 0, moved: false, vx: 0, vy: 0, lx: e.clientX, ly: e.clientY, lt: performance.now() };
    clearTimeout(toast._t);                       // hold the message while the finger is on it
    el.classList.add("toast-drag");
    el.style.transition = "none";
    try { el.setPointerCapture(e.pointerId); } catch (x) { /* not capturable */ }
  });

  el.addEventListener("pointermove", function (e) {
    if (!drag || e.pointerId !== drag.id) return;
    var now = performance.now(), dt = Math.max(1, now - drag.lt);
    drag.vx = (e.clientX - drag.lx) / dt; drag.vy = (e.clientY - drag.ly) / dt;
    drag.lx = e.clientX; drag.ly = e.clientY; drag.lt = now;
    drag.dx = e.clientX - drag.x;
    drag.dy = e.clientY - drag.y;
    if (!drag.moved && Math.hypot(drag.dx, drag.dy) > 6) drag.moved = true;
    var ty = drag.dy < 0 ? drag.dy : drag.dy * 0.15;           // down only gives a little resistance
    el.style.translate = drag.dx + "px " + ty + "px";
    var travel = Math.max(Math.abs(drag.dx) / 220, -Math.min(0, drag.dy) / 120);
    el.style.opacity = String(Math.max(0.35, 1 - travel * 0.6));
    if (drag.moved) e.preventDefault();
  });

  function finish(e, cancelled) {
    if (!drag || e.pointerId !== drag.id) return;
    var d = drag; drag = null;
    try { el.releasePointerCapture(e.pointerId); } catch (x) { /* already released */ }
    var right = d.dx >= DIST_X || (d.vx > FLING && d.dx > 24);
    var left = d.dx <= -DIST_X || (d.vx < -FLING && d.dx < -24);
    var up = d.dy <= -DIST_UP || (d.vy < -FLING && d.dy < -20);
    if (!cancelled && (right || left || up)) {
      var horizontal = (right || left) && Math.abs(d.dx) >= Math.abs(d.dy) * 0.6;
      flyOut(horizontal ? d.dx : 0, horizontal ? Math.min(d.dy, 0) : d.dy);
      return;
    }
    // tap on a normal message closes it; an actionable toast keeps its own click behaviour
    if (!cancelled && !d.moved && !el.classList.contains("toast-action")) { suppressClickUntil = performance.now() + 450; hide(); return; }
    if (d.moved) suppressClickUntil = performance.now() + 450;
    el.style.transition = "translate .25s cubic-bezier(.2,1.2,.4,1), opacity .2s";
    el.style.translate = ""; el.style.opacity = "";
    setTimeout(function () { el.style.transition = ""; }, 280);
    resume();
  }
  el.addEventListener("pointerup", function (e) { finish(e, false); });
  el.addEventListener("pointercancel", function (e) { finish(e, true); });
  // a drag must never also count as a click on "Open coin"
  el.addEventListener("click", function (e) { if (performance.now() < suppressClickUntil) { e.stopImmediatePropagation(); e.preventDefault(); } }, true);
})();

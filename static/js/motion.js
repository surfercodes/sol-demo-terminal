/* SOL Demo Terminal — Stage 16 motion system
   Scroll-aware navigation, refined reveals, page transitions and touch polish.
   Lightweight, progressive-enhancement only, and respects reduced-motion. */
(() => {
  "use strict";

  const body = document.body;
  const root = document.documentElement;
  const motionPreference = window.matchMedia
    ? window.matchMedia("(prefers-reduced-motion: reduce)")
    : { matches: false };
  const reduceMotion = motionPreference.matches;

  // All real buttons, button-like links, and accessible button controls share
  // one press/release animation, including controls inserted after page load.
  const tapSelector = 'button:not(:disabled),input[type="button"]:not(:disabled),input[type="submit"]:not(:disabled),[role="button"],[role="link"],.cta2,.btn,.ab,.act,.mini,.mini-cta,.ibtn,.gear,.bal-chip,.bnav a,.nav nav a';
  let pressedControl = null;
  document.addEventListener("pointerdown", event => {
    const control = event.target.closest(tapSelector);
    if (!control || reduceMotion) return;
    pressedControl = control;
    control.classList.add("tap-pressed");
  }, { passive: true });
  function releaseControl() {
    if (!pressedControl) return;
    pressedControl.classList.remove("tap-pressed");
    pressedControl = null;
  }
  document.addEventListener("pointerup", releaseControl, { passive: true });
  document.addEventListener("pointercancel", releaseControl, { passive: true });
  window.addEventListener("blur", releaseControl);
  document.addEventListener("click", event => {
    const control = event.target.closest(tapSelector);
    if (!control || reduceMotion) return;
    control.classList.remove("tap-click");
    void control.offsetWidth;
    control.classList.add("tap-click");
    window.setTimeout(() => control.classList.remove("tap-click"), 380);
  });

  // --- Scroll progress + direction-aware header --------------------------------
  const progress = document.createElement("div");
  progress.className = "page-scroll-progress";
  progress.setAttribute("aria-hidden", "true");
  body.appendChild(progress);

  const topButton = document.createElement("button");
  topButton.className = "scroll-top";
  topButton.type = "button";
  topButton.setAttribute("aria-label", "Scroll to top");
  topButton.title = "Back to top";
  topButton.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 14 6-6 6 6"/></svg><span>Top</span>';
  body.appendChild(topButton);
  topButton.addEventListener("click", () => {
    window.scrollTo({ top: 0, behavior: reduceMotion ? "auto" : "smooth" });
  });

  let lastY = window.scrollY || 0;
  let scrollFrame = false;
  let scrollStopTimer = 0;
  let parallaxEls = [];
  if (!reduceMotion) {
    parallaxEls = Array.from(document.querySelectorAll(".hero .glow, .ab-hero .glow"));
  }

  function updateScroll() {
    const y = Math.max(0, window.scrollY || 0);
    const max = Math.max(0, root.scrollHeight - window.innerHeight);
    const ratio = max ? Math.min(1, y / max) : 0;
    const delta = y - lastY;

    progress.style.transform = `scaleX(${ratio})`;
    body.classList.toggle("has-scrolled", y > 14);
    body.classList.toggle("scrolling-down", delta > 1 && y > 90);
    body.classList.toggle("scrolling-up", delta < -1 && y > 90);
    body.classList.toggle("nav-compact", y > 90);
    topButton.classList.toggle("visible", y > 520);
    root.style.setProperty("--page-scroll", `${Math.round(ratio * 1000) / 10}%`);

    if (parallaxEls.length) {
      const offset = Math.min(58, y * 0.075);
      parallaxEls.forEach((el, i) => {
        el.style.setProperty("--parallax-y", `${Math.round(offset * (i % 2 ? -0.55 : 0.45))}px`);
      });
    }

    lastY = y;
    scrollFrame = false;
    clearTimeout(scrollStopTimer);
    body.classList.add("is-scrolling");
    scrollStopTimer = window.setTimeout(() => body.classList.remove("is-scrolling"), 150);
  }

  function requestScrollUpdate() {
    if (scrollFrame) return;
    scrollFrame = true;
    window.requestAnimationFrame(updateScroll);
  }
  window.addEventListener("scroll", requestScrollUpdate, { passive: true });
  window.addEventListener("resize", requestScrollUpdate, { passive: true });
  updateScroll();

  // --- Cross-page transitions + route loader ----------------------------------
  // Wait a beat before showing the overlay so quick local navigations stay smooth
  // without a flash. The destination page then uses the existing entrance reveal.
  const routeLoader = document.getElementById("routeLoader");
  let routeTimer = 0;
  document.addEventListener("click", event => {
    const link = event.target.closest("a[href]");
    if (!link || event.button !== 0 || event.metaKey || event.ctrlKey ||
        event.shiftKey || event.altKey || link.target || link.hasAttribute("download")) return;
    let destination;
    try { destination = new URL(link.href, window.location.href); } catch (_) { return; }
    if (destination.origin !== window.location.origin ||
        destination.pathname === window.location.pathname && destination.search === window.location.search ||
        link.href.includes("#")) return;
    window.setTimeout(() => {
      if (event.defaultPrevented) return;
      body.classList.add("page-leaving");
      routeTimer = window.setTimeout(() => {
        if (!routeLoader || event.defaultPrevented) return;
        routeLoader.hidden = false;
        routeLoader.setAttribute("aria-hidden", "false");
        requestAnimationFrame(() => routeLoader.classList.add("is-visible"));
      }, reduceMotion ? 0 : 150);
    }, 0);
  }, { capture: true });

  window.addEventListener("pageshow", () => {
    window.clearTimeout(routeTimer);
    body.classList.remove("page-leaving");
    if (routeLoader) {
      routeLoader.classList.remove("is-visible");
      routeLoader.hidden = true;
      routeLoader.setAttribute("aria-hidden", "true");
    }
  });

  // Add a small, clear interaction response to primary navigation controls.
  document.querySelectorAll(".nav nav a, .bnav a").forEach(link => {
    link.addEventListener("pointerdown", () => {
      link.classList.remove("nav-tap");
      void link.offsetWidth;
      link.classList.add("nav-tap");
      window.setTimeout(() => link.classList.remove("nav-tap"), 520);
    }, { passive: true });
  });

  // --- Reveal system -------------------------------------------------------------
  // Reveal page sections and smaller content groups; dynamic cards are observed too.
  if (reduceMotion || !("IntersectionObserver" in window)) return;

  const revealSelector = [
    "main > .blk", "main > .welcome", "main > .hero", "main > .search",
    "main > .stub", "main > #pfMain", "main > .lb-head", "main > .ab-hero",
    "main > .ab-stats", "main > .sec", "main > .cta-end",
    "#king", ".grid > .card:not(.enter)", ".hscroll > .card:not(.enter)",
    ".trades > .tr", ".trades > .empty", ".steps3 > .s3", ".hfeat > .hf",
    ".wl-grid > .stat", ".stats > .stat", ".astat", ".step", ".faq",
    ".tk-head", ".tk-snapshot > .tk-snap", ".chartbox", ".ctf", ".pos",
    ".profile-hero", ".profile-stat", ".profile-section", ".achievement-card",
    ".community-badge", ".profile-position", ".profile-trade", ".replay-hero",
    ".replay-card", ".profile-edit-card",
    ".stabs", ".press", ".miles > .mile", ".info", ".trade", ".pnl-dialog"
  ].join(",");

  const watched = new WeakSet();
  const observer = new IntersectionObserver(entries => {
    entries.forEach(entry => {
      if (!entry.isIntersecting) return;
      entry.target.classList.add("sr-visible");
      observer.unobserve(entry.target);
    });
  }, {
    root: null,
    rootMargin: "0px 0px -6% 0px",
    threshold: 0.07
  });

  function hiddenByAncestor(el) {
    return !!el.closest("[hidden], .off, [aria-hidden='true']");
  }

  function watch(el) {
    if (!(el instanceof Element) || watched.has(el) || hiddenByAncestor(el)) return;
    watched.add(el);
    const group = el.parentElement;
    if (group && el.matches(".card, .stat, .hf, .s3, .mile, .astat, .step, .faq, .tk-snap")) {
      const siblings = Array.from(group.children).filter(node => node.matches && node.matches(el.tagName.toLowerCase() + (el.classList.length ? "." + Array.from(el.classList).join(".") : "")));
      const index = Math.max(0, siblings.indexOf(el));
      el.style.setProperty("--sr-delay", `${Math.min(index, 6) * 55}ms`);
    }
    el.classList.add("sr-ready");
    observer.observe(el);
  }

  function scan(node) {
    if (!node || node.nodeType !== Node.ELEMENT_NODE && node !== document) return;
    if (node instanceof Element && node.matches(revealSelector)) watch(node);
    if (node.querySelectorAll) node.querySelectorAll(revealSelector).forEach(watch);
  }

  scan(document);

  // Token tabs, account panels and async-loaded lists can appear after page load.
  const mutations = new MutationObserver(records => {
    records.forEach(record => {
      if (record.type === "childList") {
        record.addedNodes.forEach(node => { if (node.nodeType === Node.ELEMENT_NODE) scan(node); });
      } else if (record.type === "attributes" &&
          (record.attributeName === "hidden" || record.attributeName === "class")) {
        scan(record.target);
      }
    });
  });
  mutations.observe(body, {
    childList: true,
    subtree: true,
    attributes: true,
    attributeFilter: ["hidden", "class"]
  });

  // Refresh the observer's collection after images, fonts and async content settle.
  window.addEventListener("load", () => scan(document), { once: true });
})();

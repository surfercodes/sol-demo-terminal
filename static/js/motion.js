/* SOL Demo Terminal — smooth scroll polish
   Lightweight, one-time reveal animations and a subtle page progress line.
   Respects the user's reduced-motion preference. */
(() => {
  "use strict";

  const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const revealSelector = [
    "main > .blk", "main > .welcome", "main > .hero", ".king", ".cta-end",
    ".card:not(.lb-row):not(.enter)", ".hf", ".s3", ".st-card", ".stat", ".podium",
    "body.tokpage .tk-head", "body.tokpage .chartbox", "body.tokpage .ctf",
    "body.tokpage .pos", "body.tokpage .stabs", "body.tokpage .sec:not(.off)",
    "body.tokpage .mile", "body.tokpage .press", "body.tokpage .info"
  ].join(",");

  // Progress indicator: gives a quiet sense of where the reader is on long pages.
  const progress = document.createElement("div");
  progress.className = "page-scroll-progress";
  progress.setAttribute("aria-hidden", "true");
  document.body.appendChild(progress);

  let progressQueued = false;
  const updateProgress = () => {
    if (progressQueued) return;
    progressQueued = true;
    requestAnimationFrame(() => {
      const max = document.documentElement.scrollHeight - window.innerHeight;
      const ratio = max > 0 ? Math.min(1, Math.max(0, window.scrollY / max)) : 0;
      progress.style.transform = `scaleX(${ratio})`;
      document.body.classList.toggle("has-scrolled", window.scrollY > 12);
      progressQueued = false;
    });
  };
  window.addEventListener("scroll", updateProgress, { passive: true });
  window.addEventListener("resize", updateProgress, { passive: true });
  updateProgress();

  if (reduceMotion || !("IntersectionObserver" in window)) return;

  const seen = new WeakSet();
  const observer = new IntersectionObserver(entries => {
    entries.forEach(entry => {
      if (!entry.isIntersecting) return;
      entry.target.classList.add("sr-visible");
      observer.unobserve(entry.target);
    });
  }, {
    root: null,
    rootMargin: "0px 0px -7% 0px",
    threshold: 0.08
  });

  function isHidden(el) {
    return !!el.closest("[hidden], .off");
  }

  function watch(el) {
    if (!(el instanceof Element) || seen.has(el) || isHidden(el)) return;
    seen.add(el);

    // A restrained cascade for grids and repeated cards; no delays on large sections.
    if (el.matches(".card, .stat, .hf, .s3, .mile")) {
      const siblings = el.parentElement ? Array.from(el.parentElement.children) : [];
      const index = Math.max(0, siblings.indexOf(el));
      el.style.setProperty("--sr-delay", `${Math.min(index, 5) * 48}ms`);
    }

    el.classList.add("sr-ready");
    observer.observe(el);
  }

  function scan(root) {
    if (!root) return;
    if (root instanceof Element && root.matches(revealSelector)) watch(root);
    if (root.querySelectorAll) root.querySelectorAll(revealSelector).forEach(watch);
  }

  scan(document);

  // Catch token cards loaded later, newly revealed positions, and switched tabs.
  const mutations = new MutationObserver(records => {
    records.forEach(record => {
      if (record.type === "childList") {
        record.addedNodes.forEach(node => {
          if (node.nodeType === Node.ELEMENT_NODE) scan(node);
        });
      } else if (record.type === "attributes") {
        // Only rescan elements whose visibility can change dynamically.
        // Ignore routine class updates (for example the body scroll state).
        if (record.attributeName === "hidden" ||
            (record.attributeName === "class" && record.target.matches(".sec, .pos"))) {
          scan(record.target);
        }
      }
    });
  });
  mutations.observe(document.body, {
    childList: true,
    subtree: true,
    attributes: true,
    attributeFilter: ["hidden", "class"]
  });
})();

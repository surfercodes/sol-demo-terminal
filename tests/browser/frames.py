"""Deterministic launch-frame captures: python tests/browser/frames.py  (server on :5055)"""
import os, sys
from playwright.sync_api import sync_playwright
sys.path.insert(0, os.path.dirname(__file__))
import run_checks as rc

SHOTS = os.environ.get("SHOTS", "shots")
VP = [("desktop-1440", 1440, 900, False), ("phone-390", 390, 844, True), ("land-844x390", 844, 390, True), ("phone-320", 320, 568, True)]
FRAMES = [("prep", .6, "prep"), ("prep-hot", 2.0, "prep"), ("t0.15", .15, None), ("t0.7", .7, None), ("t1.41", 1.41, None), ("t2.0", 2.0, None), ("t2.5", 2.5, None)]
only = os.environ.get("ONLY")
with sync_playwright() as p:
    b = p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
    for label, w, h, mobile in VP:
        if only and label not in only.split(","):
            continue
        user = rc.new_user("fr", 2, 0)
        ctx = rc.make_context(b, (w, h), mobile, user)
        page = ctx.new_page(); page.goto(rc.BASE + "/portfolio"); page.wait_for_selector("#cuOpen")
        page.evaluate("document.getElementById('cuStage').hidden = false; document.documentElement.classList.add('cu-lock')")
        for name, t, ph in FRAMES:
            page.evaluate("SolCleanup._scrub(%s, %s)" % (t, "'%s'" % ph if ph else "null"))
            page.wait_for_timeout(120)
            page.screenshot(path="%s/frame-%s-%s.png" % (SHOTS, label, name))
        ctx.close()
    b.close()
print("frames done")

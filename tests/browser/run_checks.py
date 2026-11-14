"""Real-browser checks (headless Chromium) against tests/browser/demo_server.py.

    python tests/browser/demo_server.py 5055 &
    python tests/browser/run_checks.py [suite ...]     # suites: smoke settings cleanup muted failure empty notify cele perf

Screenshots go to $SHOTS (default ./shots). Exit status is non-zero if any check fails.
"""
import json
import os
import sys
import time
import uuid

from playwright.sync_api import sync_playwright

BASE = os.environ.get("BASE", "http://127.0.0.1:5055")
OUT = os.environ.get("SHOTS", os.path.join(os.getcwd(), "shots"))
os.makedirs(OUT, exist_ok=True)
RESULTS = []

INSTR = """
window.__starts = [];
// brand-new accounts get a "first achievement" popup from the existing app; dismiss it like a user would
document.addEventListener("DOMContentLoaded", function () {
  var m = document.getElementById("achievementInfoModal");
  if (!m) return;
  new MutationObserver(function () {
    if (!m.hidden) { var b = document.getElementById("achievementInfoDone"); if (b) b.click(); }
  }).observe(m, { attributes: true, attributeFilter: ["hidden", "class", "style"] });
});
(function () {
  const s = AudioBufferSourceNode.prototype.start;
  AudioBufferSourceNode.prototype.start = function () {
    try { window.__starts.push({ t: performance.now(), dur: this.buffer ? this.buffer.duration : 0 }); } catch (e) {}
    return s.apply(this, arguments);
  };
  const p = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function () { window.__starts.push({ t: performance.now(), dur: 9, html: String(this.src) }); return p.apply(this, arguments); };
})();
"""

VIEWPORTS = [
    ("desktop-1440", 1440, 900, False), ("tablet-820", 820, 1180, True), ("tablet-768", 768, 1024, True),
    ("phone-390", 390, 844, True), ("phone-360", 360, 740, True), ("phone-320", 320, 568, True),
    ("land-844x390", 844, 390, True), ("land-667x375", 667, 375, True),
]


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(("  PASS " if cond else "  FAIL ") + name + (("  [" + str(detail) + "]") if detail and not cond else ""), flush=True)
    return cond


def post(url):
    import urllib.request
    return urllib.request.urlopen(urllib.request.Request(BASE + url, method="POST", data=b"")).read()


def new_user(prefix, n=3, live=1):
    name = prefix + uuid.uuid4().hex[:6]
    post("/__test__/seed?user=%s&n=%d&live=%d" % (name, n, live))
    return name


def make_context(browser, vp=(1280, 800), mobile=False, user=None):
    w, h = vp
    ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile,
                              device_scale_factor=2 if mobile else 1)
    ctx.add_init_script(INSTR)
    if user:
        r = ctx.request.post(BASE + "/api/login", data={"username": user, "password": "secret123"})
        assert r.ok, r.text()
    return ctx


def watch(page, errors):
    page.on("pageerror", lambda e: errors.append("pageerror: " + str(e)))
    page.on("console", lambda m: errors.append("console.error: " + m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)


def audio_starts(page, min_dur=0.5):
    return page.evaluate("window.__starts.filter(s => s.dur > %s)" % min_dur)


def snd_log(page, event=None):
    return page.evaluate("(window.SolSound ? SolSound.log : []).filter(e => !%s || e.event === %s)" % (
        json.dumps(bool(event)), json.dumps(event)))


def played(page, event):
    return len([e for e in snd_log(page, event) if str(e["outcome"]).startswith("played")])


def hscroll(page):
    return page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")


def inside(inner, outer, tol=1):
    return (inner["x"] >= outer["x"] - tol and inner["y"] >= outer["y"] - tol and
            inner["x"] + inner["width"] <= outer["x"] + outer["width"] + tol and
            inner["y"] + inner["height"] <= outer["y"] + outer["height"] + tol)


# ------------------------------------------------------------------ suites
def suite_smoke(browser):
    print("SUITE smoke: existing pages still load without JS errors")
    for label, vp, mobile in (("desktop", (1440, 900), False), ("phone", (390, 844), True)):
        ctx = make_context(browser, vp, mobile, user="demo")
        errors = []
        page = ctx.new_page()
        watch(page, errors)
        for path in ("/", "/portfolio", "/leaderboard", "/settings", "/about", "/discover"):
            page.goto(BASE + path, wait_until="domcontentloaded")
            page.wait_for_timeout(900)
            check("%s %s: no horizontal overflow" % (label, path), hscroll(page) <= 1, hscroll(page))
        check("%s: no JS errors across pages" % label, not errors, errors[:3])
        ctx.close()


def suite_settings(browser):
    print("SUITE settings: six independent sound switches + master, persistence")
    user = new_user("snd", 0, 0)
    ctx = make_context(browser, (1280, 900), False, user)
    page = ctx.new_page()
    errors = []
    watch(page, errors)
    page.goto(BASE + "/settings")
    page.wait_for_selector("#sndMaster:not([disabled])")
    keys = ["buy", "sell", "tip", "cleanup", "notification", "leaderboard"]
    check("master + six switches exist", page.locator("#soundList input[type=checkbox]").count() == 6 and page.locator("#sndMaster").count() == 1)
    check("all seven ON by default", page.locator("#sndMaster").is_checked() and all(page.locator("#snd-" + k).is_checked() for k in keys))
    page.screenshot(path=OUT + "/settings-desktop.png", full_page=True)

    def server():
        return ctx.request.get(BASE + "/api/settings").json()["sounds"]

    for k in keys:
        page.locator("label.switch:has(#snd-%s)" % k).click()
        page.wait_for_timeout(350)
        s = server()
        check("switching %s OFF leaves the other five ON" % k, (not s[k]) and all(s[o] for o in keys if o != k), s)
        live = page.evaluate("SolSound.prefs()")
        check("%s is applied to the live sound manager" % k, live[k] is False)
        page.locator("label.switch:has(#snd-%s)" % k).click()
        page.wait_for_timeout(350)
    # master off keeps individual choices
    page.locator("label.switch:has(#snd-sell)").click(); page.wait_for_timeout(300)
    page.locator("label.switch:has(#snd-cleanup)").click(); page.wait_for_timeout(300)
    page.locator("label.switch:has(#sndMaster)").click(); page.wait_for_timeout(400)
    check("master OFF disables the individual switches", all(page.locator("#snd-" + k).is_disabled() for k in keys))
    check("manager reports nothing enabled while master is OFF", not any(page.evaluate("SolSound.enabled('%s')" % k) for k in keys))
    page.screenshot(path=OUT + "/settings-muted.png", full_page=True)
    page.reload(); page.wait_for_selector("#sndMaster:not([disabled])")
    check("master OFF survives a refresh", not page.locator("#sndMaster").is_checked())
    ctx2 = make_context(browser, (390, 844), True)               # fresh browser profile, then log in again
    r = ctx2.request.post(BASE + "/api/login", data={"username": user, "password": "secret123"})
    s = ctx2.request.get(BASE + "/api/settings").json()["sounds"]
    check("preferences survive logout/login in a new browser", (s["master"], s["sell"], s["cleanup"], s["buy"]) == (False, False, False, True), s)
    page.locator("label.switch:has(#sndMaster)").click(); page.wait_for_timeout(400)
    s = server()
    check("master ON restores the previous individual choices", s["master"] and not s["sell"] and not s["cleanup"] and s["buy"] and s["tip"], s)
    check("restored choices are live in the sound manager", page.evaluate("[SolSound.enabled('buy'),SolSound.enabled('sell'),SolSound.enabled('cleanup')]") == [True, False, False])
    # preview button plays
    page.locator("[data-preview=buy]").click(); page.wait_for_timeout(500)
    check("preview button plays the buy sound", played(page, "buy") >= 1, snd_log(page))
    ctx2.close()
    check("settings page: no JS errors", not errors, errors[:3])
    ctx.close()
    # mobile look
    ctx = make_context(browser, (390, 844), True, user)
    page = ctx.new_page(); page.goto(BASE + "/settings"); page.wait_for_selector("#sndMaster:not([disabled])")
    page.locator("#stSounds").scroll_into_view_if_needed()
    check("settings: no horizontal overflow on phone", hscroll(page) <= 1)
    page.screenshot(path=OUT + "/settings-phone.png", full_page=True)
    ctx.close()


def open_and_select(page, count, shots=None, tag=""):
    page.click("#cuOpen")
    page.wait_for_selector(".cu-row", timeout=8000)
    if shots:
        page.screenshot(path="%s/%s-1-select.png" % (OUT, shots))
    rows = page.locator(".cu-row")
    for i in range(count):
        rows.nth(i).click()
    page.wait_for_timeout(200)
    if shots:
        page.screenshot(path="%s/%s-2-selected.png" % (OUT, shots))
    page.click("[data-cu-review]")
    page.wait_for_selector("[data-cu-confirm]")
    if shots:
        page.screenshot(path="%s/%s-3-review.png" % (OUT, shots))


def run_cleanup_flow(browser, label, vp, mobile, shots=True, hold_ms=5000):
    user = new_user("cu", 3, 2)
    ctx = make_context(browser, vp, mobile, user)
    page = ctx.new_page()
    errors = []
    watch(page, errors)

    post("/__test__/delay?ms=%d" % hold_ms)          # server holds the request so the preparation stage is observable
    page.goto(BASE + "/portfolio")
    page.wait_for_selector("#cuOpen")
    page.wait_for_selector(".pf-hero, #pfMain:not([hidden])")
    bal_before = ctx.request.get(BASE + "/api/me").json()["user"]["sol"]
    tag = label if shots else None
    open_and_select(page, 2, tag)
    check("%s: sheet has no horizontal overflow" % label, hscroll(page) <= 1, hscroll(page))
    sheet = page.locator("#cuSheet").bounding_box()
    check("%s: sheet fits the viewport" % label, sheet["x"] >= -1 and sheet["y"] >= -1 and sheet["x"] + sheet["width"] <= vp[0] + 1 and sheet["y"] + sheet["height"] <= vp[1] + 1, sheet)
    btn = page.locator("[data-cu-confirm]").bounding_box()
    check("%s: confirm button is a comfortable tap target (>=44px)" % label, btn["height"] >= 44 and btn["width"] >= 44, btn)
    check("%s: review states the flat $1 fee" % label, "$1.00" in page.locator("#cuBody").inner_text())
    page.click("[data-cu-confirm]")
    page.wait_for_selector("#cuStage:not([hidden])")
    page.wait_for_timeout(900)
    # checked first, before anything slow (screenshots) can let the server's answer arrive
    still_processing = page.evaluate("!document.getElementById('cuStage').classList.contains('is-done') && SolCleanup._engine.phase === 'prep'")
    check("%s: still preparing (server not answered yet): no success wording, no sound" % label,
          still_processing and "Cleanup Successful" not in page.locator("#cuPanel").inner_text() and played(page, "cleanup") == 0)
    if shots:
        page.screenshot(path="%s/%s-4-prep.png" % (OUT, label))
    scene = page.locator("#cuScene").bounding_box()
    rocket = page.locator("#cuRocket > use").last.bounding_box()
    card = page.locator(".cu-stage-card").bounding_box()
    check("%s: whole rocket is visible inside its scene before launch" % label, inside(rocket, scene), (rocket, scene))
    check("%s: stage card fits the viewport" % label, card["x"] >= -1 and card["y"] >= -1 and card["x"] + card["width"] <= vp[0] + 1 and card["y"] + card["height"] <= vp[1] + 1, card)
    check("%s: rocket is not oversized (<=45%% of scene height)" % label, rocket["height"] <= scene["height"] * 0.45, (rocket["height"], scene["height"]))
    check("%s: no horizontal overflow during preparation" % label, hscroll(page) <= 1)
    # wait for server confirmation → ignition
    page.wait_for_function("window.SolSound && SolSound.log.some(e => e.event==='cleanup' && String(e.outcome).startsWith('played'))", timeout=9000)
    t_play = page.evaluate("SolSound.log.filter(e=>e.event==='cleanup').pop().t")
    t_engine = page.evaluate("SolCleanup._engine.t0")
    starts = audio_starts(page)
    check("%s: buy.mp3 started once at ignition" % label, len(starts) == 1 and abs(starts[0]["dur"] - 1.4106) < 0.01, starts)
    check("%s: audio start and flame burst share the same moment (<60ms)" % label, abs(t_engine - starts[0]["t"]) < 60, (t_engine, starts[0]["t"]))
    page.wait_for_timeout(250)
    if shots:
        page.screenshot(path="%s/%s-5-ignition.png" % (OUT, label))
    page.wait_for_timeout(750)
    if shots:
        page.screenshot(path="%s/%s-6-liftoff.png" % (OUT, label))
    page.wait_for_timeout(500)
    if shots:
        page.screenshot(path="%s/%s-7-flight.png" % (OUT, label))
    r_mid = page.locator("#cuRocket > use").last.bounding_box()
    check("%s: rocket stays inside its scene while flying" % label, r_mid is None or r_mid["x"] >= scene["x"] - 40 and r_mid["x"] + r_mid["width"] <= scene["x"] + scene["width"] + 40, r_mid)
    page.wait_for_selector("#cuStage.is-done", timeout=9000)
    page.wait_for_timeout(1300)
    if shots:
        page.screenshot(path="%s/%s-8-success.png" % (OUT, label))
    text = page.locator("#cuPanel").inner_text()
    check("%s: success screen says Cleanup Successful / 2 tokens / $1.00" % label, "Cleanup Successful" in text and "2" in text and "$1.00" in text, text)
    done = page.locator("[data-cu-finish]").bounding_box()
    pan = page.locator("#cuPanel").bounding_box()
    check("%s: 'Back to portfolio' button visible and tappable" % label, done and done["height"] >= 44 and done["y"] + done["height"] <= vp[1] + 1 and done["y"] >= 0, done)
    check("%s: button is inside the panel's visible area (not scrolled away or clipped)" % label,
          done and inside(done, pan, 1), (done, pan))
    cardb = page.locator(".cu-stage-card").bounding_box()
    if mobile and vp[0] <= 640 and vp[0] < vp[1]:
        check("%s: phone stage fills the full screen height" % label, abs(cardb["height"] - vp[1]) <= 1 and abs(cardb["y"]) <= 1, cardb)
    check("%s: success summary shows fee, count and balance without scrolling" % label,
          page.evaluate("(() => { const p = document.getElementById('cuPanel'); return p.scrollHeight <= p.clientHeight + 2; })()"))
    check("%s: no horizontal overflow on the success screen" % label, hscroll(page) <= 1)
    page.click("[data-cu-finish]")
    page.wait_for_selector("#cuStage", state="hidden")
    page.wait_for_timeout(900)
    me = ctx.request.get(BASE + "/api/me").json()["user"]
    check("%s: balance dropped by exactly $1 in SOL (0.01)" % label, abs((bal_before - me["sol"]) - 0.01) < 1e-9, (bal_before, me["sol"]))
    pf = ctx.request.get(BASE + "/api/portfolio").json()
    syms = sorted(p["symbol"] for p in pf["positions"])
    check("%s: holdings updated (1 dead + 2 live left)" % label, len(syms) == 3 and sum(s.startswith("LIVE") for s in syms) == 2, syms)
    check("%s: history shows one CLEANUP row" % label, page.locator(".tag.cleanup").count() == 1)
    page.screenshot(path="%s/%s-9-back.png" % (OUT, label)) if shots else None
    check("%s: no JS errors" % label, not errors, errors[:3])
    post("/__test__/delay?ms=0")
    ctx.close()


def suite_cleanup(browser):
    print("SUITE cleanup: full flow at every viewport")
    only = os.environ.get("ONLY")
    for label, w, h, mobile in VIEWPORTS:
        if only and label not in only.split(","):
            continue
        print(" ", label)
        run_cleanup_flow(browser, label, (w, h), mobile)


def suite_muted(browser):
    print("SUITE muted: the rocket still completes with sound OFF")
    for variant in ("cleanup-switch-off", "master-off"):
        user = new_user("mu", 2, 0)
        ctx = make_context(browser, (1280, 800), False, user)
        ctx.request.post(BASE + "/api/settings", data={"sounds": {"cleanup": False} if variant == "cleanup-switch-off" else {"master": False}})
        page = ctx.new_page()
        errors = []
        watch(page, errors)
        page.goto(BASE + "/portfolio"); page.wait_for_selector("#cuOpen")
        open_and_select(page, 2)
        page.click("[data-cu-confirm]")
        page.wait_for_selector("#cuStage.is-done", timeout=15000)
        check("muted (%s): rocket launched and success shown" % variant, "Cleanup Successful" in page.locator("#cuPanel").inner_text())
        check("muted (%s): no audio started" % variant, len(audio_starts(page)) == 0, audio_starts(page))
        check("muted (%s): manager logged a skip" % variant, any("skipped" in e["outcome"] for e in snd_log(page, "cleanup")), snd_log(page, "cleanup"))
        check("muted (%s): no JS errors" % variant, not errors, errors[:3])
        ctx.close()
    # other switches OFF must NOT mute the rocket
    user = new_user("mu", 1, 0)
    ctx = make_context(browser, (1280, 800), False, user)
    ctx.request.post(BASE + "/api/settings", data={"sounds": {"buy": False, "sell": False, "tip": False}})
    page = ctx.new_page(); page.goto(BASE + "/portfolio"); page.wait_for_selector("#cuOpen")
    open_and_select(page, 1)
    page.click("[data-cu-confirm]"); page.wait_for_selector("#cuStage.is-done", timeout=15000)
    check("buy/sell/tip OFF does not silence the rocket", len(audio_starts(page)) == 1)
    ctx.close()


def suite_failure(browser):
    print("SUITE failure: rejected cleanup = no rocket, no sound, no charge")
    user = new_user("fl", 2, 0)
    ctx = make_context(browser, (1280, 800), False, user)
    page = ctx.new_page(); errors = []; watch(page, errors)
    page.goto(BASE + "/portfolio"); page.wait_for_selector("#cuOpen")
    before = ctx.request.get(BASE + "/api/me").json()["user"]["sol"]
    open_and_select(page, 2)
    page.route("**/api/cleanup", lambda r: r.fulfill(status=409, content_type="application/json", body=json.dumps({"error": "Simulated server rejection.", "code": "not_eligible"})) if r.request.method == "POST" else r.continue_())
    page.click("[data-cu-confirm]")
    page.wait_for_selector("#cuStage.is-error", timeout=9000)
    page.wait_for_timeout(900)
    text = page.locator("#cuPanel").inner_text()
    page.screenshot(path=OUT + "/failure-desktop.png")
    check("failure: error state with server message", "Simulated server rejection." in text and "didn't go through" in text, text)
    check("failure: says no fee was charged", "No demo fee was charged" in text)
    check("failure: no 'Cleanup Successful' and no is-done class", "Cleanup Successful" not in text and not page.evaluate("document.getElementById('cuStage').classList.contains('is-done')"))
    check("failure: no success sound", len(audio_starts(page)) == 0 and played(page, "cleanup") == 0)
    check("failure: rocket never launched (still on the pad)", page.evaluate("SolCleanup._engine.phase") in ("idle", "abort"))
    after = ctx.request.get(BASE + "/api/me").json()["user"]["sol"]
    check("failure: balance untouched", before == after, (before, after))
    page.click("[data-cu-again]"); page.wait_for_selector(".cu-row")
    check("failure: 'Back to selection' returns to the list", page.locator(".cu-row").count() == 2)
    page.keyboard.press("Escape")
    # network failure keeps the same idempotency key so a retry is safe
    page.unroute("**/api/cleanup")
    page.route("**/api/cleanup", lambda r: r.abort() if r.request.method == "POST" else r.continue_())
    page.click("#cuOpen"); page.wait_for_selector(".cu-row")
    page.locator(".cu-row").nth(0).click(); page.click("[data-cu-review]"); page.click("[data-cu-confirm]")
    page.wait_for_selector("#cuStage.is-error", timeout=9000)
    check("network failure: honest wording, retry offered", "couldn't reach the server" in page.locator("#cuPanel").inner_text())
    key1 = page.evaluate("SolCleanup._state.key")
    page.unroute("**/api/cleanup")
    page.click("[data-cu-again]"); page.wait_for_selector(".cu-row")
    check("network failure: the idempotency key is kept for a safe retry", bool(key1) and page.evaluate("SolCleanup._state.key") == key1)
    page.locator(".cu-row").nth(0).click if False else None
    check("failure: no JS errors", not errors, errors[:3])
    ctx.close()
    # real server-side rejection: insufficient balance
    ctx = make_context(browser, (390, 844), True, "broke")
    page = ctx.new_page(); page.goto(BASE + "/portfolio"); page.wait_for_selector("#cuOpen")
    open_and_select(page, 1)
    page.click("[data-cu-confirm]"); page.wait_for_selector("#cuStage.is-error", timeout=12000)
    page.wait_for_timeout(700)
    text = page.locator("#cuPanel").inner_text()
    page.screenshot(path=OUT + "/failure-insufficient-phone.png")
    check("insufficient balance: clear message from the server", "Not enough demo SOL" in text and "Nothing was charged" in text, text)
    check("insufficient balance: broke user still has 0.004 SOL and both tokens",
          ctx.request.get(BASE + "/api/me").json()["user"]["sol"] == 0.004 and len(ctx.request.get(BASE + "/api/portfolio").json()["positions"]) == 2)
    check("insufficient balance: no sound", len(audio_starts(page)) == 0)
    ctx.close()


def suite_empty(browser):
    print("SUITE empty: eligibility and empty state")
    ctx = make_context(browser, (390, 844), True, "empty")
    page = ctx.new_page(); page.goto(BASE + "/portfolio"); page.wait_for_selector("#cuOpen")
    page.click("#cuOpen"); page.wait_for_selector(".cu-empty")
    check("empty state explains there is nothing to clean up", "Nothing to clean up" in page.locator("#cuBody").inner_text())
    page.screenshot(path=OUT + "/empty-phone.png")
    ctx.close()
    ctx = make_context(browser, (390, 844), True, "demo")
    page = ctx.new_page(); page.goto(BASE + "/portfolio"); page.wait_for_selector("#cuOpen")
    page.click("#cuOpen"); page.wait_for_selector(".cu-row")
    names = page.locator(".cu-meta b").all_inner_texts()
    check("only dead/drained tokens listed (8), never LIVE or FLAKY", len(names) == 8 and not any(n.startswith("LIVE") or n == "FLAKY" for n in names), names)
    check("unverified holding is called out, not listed", "couldn't be verified" in page.locator("#cuBody").inner_text())
    page.click("[data-cu-all]")
    check("select all selects every eligible token", page.locator(".cu-row[aria-checked=true]").count() == 8)
    check("selected counter + flat fee in footer", "8 selected" in page.locator("#cuFoot").inner_text() and "$1.00" in page.locator("#cuFoot").inner_text())
    page.click("[data-cu-all]")
    check("clear selection deselects all and disables Review", page.locator(".cu-row[aria-checked=true]").count() == 0 and page.locator("[data-cu-review]").is_disabled())
    page.locator(".cu-row").nth(0).click(); page.locator(".cu-row").nth(0).click()
    check("a token can be selected and deselected again", page.locator(".cu-row[aria-checked=true]").count() == 0)
    page.screenshot(path=OUT + "/list-phone.png")
    page.click(".cu-foot [data-cu-close]")
    check("cancel closes the sheet without launching anything", page.locator("#cuRoot").is_hidden() and page.locator("#cuStage").is_hidden())
    ctx.close()
    # > 50 eligible: select-all caps at 50
    ctx = make_context(browser, (1280, 900), False, "rich")
    page = ctx.new_page(); page.goto(BASE + "/portfolio"); page.wait_for_selector("#cuOpen")
    page.click("#cuOpen"); page.wait_for_selector(".cu-row")
    page.click("[data-cu-all]")
    check("select-all is capped at 50 tokens per cleanup", page.locator(".cu-row[aria-checked=true]").count() == 50)
    page.screenshot(path=OUT + "/list-50-desktop.png")
    ctx.close()


def suite_notify(browser):
    print("SUITE notify: notification + tip sounds")
    a = new_user("na", 0, 0)
    b = new_user("nb", 0, 0)
    sender = make_context(browser, (1280, 800), False, b)
    # tip A before A opens the app: this is an OLD notification when A loads the page
    r = sender.request.post(BASE + "/api/tip", data={"recipient": a, "amount": 0.01, "currency": "sol", "request_id": uuid.uuid4().hex})
    check("setup: tip delivered to recipient", r.ok, r.text())
    ctx = make_context(browser, (1280, 800), False, a)
    page = ctx.new_page(); errors = []; watch(page, errors)
    page.goto(BASE + "/portfolio")
    page.wait_for_selector("#tipReceivedModal:not([hidden])", timeout=8000)
    page.wait_for_timeout(600)
    check("old pending tip: popup shows but plays NO notification sound", played(page, "notification") == 0, snd_log(page))
    page.click("#tipReceivedCloseX"); page.wait_for_timeout(500)
    # a brand-new tip arrives while the page is open
    sender.request.post(BASE + "/api/tip", data={"recipient": a, "amount": 0.02, "currency": "sol", "request_id": uuid.uuid4().hex})
    page.evaluate("pollIncomingTips()")
    page.wait_for_selector("#tipReceivedModal:not([hidden])", timeout=8000)
    page.wait_for_timeout(500)
    check("genuinely new tip: notification.mp3 plays once", played(page, "notification") == 1 and len(audio_starts(page)) == 1, snd_log(page))
    st = audio_starts(page)
    check("notification uses the 1.097s notification file", st and abs(st[0]["dur"] - 1.0971) < 0.01, st)
    page.evaluate("pollIncomingTips()"); page.wait_for_timeout(500)
    check("polling again does not replay the same notification", played(page, "notification") == 1)
    page.click("#tipReceivedCloseX"); page.wait_for_timeout(500)
    page.reload(); page.wait_for_timeout(1500)
    check("refresh: no notification sound for already-delivered tips", played(page, "notification") == 0)
    # notification switch OFF → silent
    ctx.request.post(BASE + "/api/settings", data={"sounds": {"notification": False}})
    page.reload(); page.wait_for_timeout(800)
    sender.request.post(BASE + "/api/tip", data={"recipient": a, "amount": 0.03, "currency": "sol", "request_id": uuid.uuid4().hex})
    page.evaluate("pollIncomingTips()")
    page.wait_for_selector("#tipReceivedModal:not([hidden])", timeout=8000)
    page.wait_for_timeout(500)
    check("notification switch OFF: new tip is silent", len(audio_starts(page)) == 0 and any(e["outcome"] == "skipped:disabled" for e in snd_log(page, "notification")), snd_log(page))
    page.click("#tipReceivedCloseX"); page.wait_for_timeout(300)
    ctx.request.post(BASE + "/api/settings", data={"sounds": {"notification": True}})
    # tip success sound (sender flow through the real UI)
    sctx = make_context(browser, (390, 844), True, b)
    sp = sctx.new_page(); serr = []; watch(sp, serr)
    sp.goto(BASE + "/profile/" + a); sp.wait_for_timeout(1200)
    sp.click("body"); sp.evaluate("openTipModal(%s)" % json.dumps(a))
    sp.fill("#tipAmount", "0.01"); sp.wait_for_timeout(300)
    sp.click("#tipSend")
    sp.wait_for_selector("#tipSentModal:not([hidden])", timeout=8000)
    sp.wait_for_timeout(500)
    check("successful SOL tip plays buy.mp3 as the receipt appears", played(sp, "tip") == 1 and len(audio_starts(sp)) == 1, snd_log(sp))
    sp.screenshot(path=OUT + "/tip-sent-phone.png")
    check("tip flow: no JS errors", not serr, serr[:3])
    # failed tip: no sound
    sp.click("#tipSentDone"); sp.evaluate("openTipModal(%s)" % json.dumps(a))
    sp.fill("#tipAmount", "99999"); sp.click("#tipSend"); sp.wait_for_timeout(900)
    check("failed tip (insufficient balance) stays silent", played(sp, "tip") == 1)
    sctx.close()
    # bell: another trader's public activity → ping after the next 30s refresh
    post("/__test__/activity")                 # an existing item = the baseline a real, busy feed always has
    page.goto(BASE + "/portfolio"); page.wait_for_timeout(2500)
    base_n = played(page, "notification")
    check("bell: items already in the feed at page load stay silent", base_n == 0, snd_log(page, "notification"))
    post("/__test__/activity")
    print("   (waiting for the 30s bell refresh…)", flush=True)
    page.wait_for_function("SolSound.log.some(e => e.event==='notification' && String(e.outcome).startsWith('played'))", timeout=45000)
    check("new community activity in the bell pings once", played(page, "notification") == base_n + 1)
    check("notifications: no JS errors", not errors, errors[:3])
    ctx.close(); sender.close()


def suite_cele(browser):
    print("SUITE cele: leaderboard celebration sound")
    u = new_user("lc", 0, 0)
    ctx = make_context(browser, (1280, 800), False, u)
    page = ctx.new_page(); errors = []; watch(page, errors)
    page.goto(BASE + "/leaderboard"); page.wait_for_timeout(800)
    post("/__test__/reward?user=" + u)
    page.goto(BASE + "/portfolio")
    page.wait_for_selector("#celeModal:not([hidden])", timeout=8000)
    page.wait_for_timeout(500)
    st = audio_starts(page)
    check("new celebration plays leaderboard-celebration.mp3 once", played(page, "leaderboard") == 1 and len(st) == 1 and abs(st[0]["dur"] - 8.04) < 0.02, (snd_log(page), st))
    page.screenshot(path=OUT + "/celebration-desktop.png")
    page.click("#celeClose"); page.wait_for_timeout(500)
    page.reload(); page.wait_for_timeout(1500)
    check("refresh after it was shown: no popup and no sound", page.locator("#celeModal").is_hidden() and played(page, "leaderboard") == 0)
    page.goto(BASE + "/leaderboard"); page.wait_for_timeout(1200)
    check("revisiting the leaderboard does not replay it", played(page, "leaderboard") == 0)
    # popup reappears (server never got the ack) but the sound must not repeat
    ctx2 = make_context(browser, (1280, 800), False, u)
    p2 = ctx2.new_page()
    p2.route("**/api/rewards/seen", lambda r: r.abort())
    post("/__test__/reward?user=" + u)
    p2.goto(BASE + "/portfolio"); p2.wait_for_selector("#celeModal:not([hidden])", timeout=8000); p2.wait_for_timeout(500)
    first = played(p2, "leaderboard")
    p2.reload(); p2.wait_for_selector("#celeModal:not([hidden])", timeout=8000); p2.wait_for_timeout(600)
    check("same unacknowledged celebration: sound once, not again after refresh", first == 1 and played(p2, "leaderboard") == 0, (first, snd_log(p2)))
    # switch OFF → silent
    ctx2.request.post(BASE + "/api/settings", data={"sounds": {"leaderboard": False}})
    post("/__test__/reward?user=" + u)
    p3 = ctx2.new_page(); p3.route("**/api/rewards/seen", lambda r: r.abort())
    p3.goto(BASE + "/portfolio"); p3.wait_for_selector("#celeModal:not([hidden])", timeout=8000); p3.wait_for_timeout(500)
    check("leaderboard switch OFF: silent celebration", len(audio_starts(p3)) == 0)
    check("celebration: no JS errors", not errors, errors[:3])
    ctx2.close(); ctx.close()


def suite_perf(browser):
    print("SUITE perf: frame pacing under 4x CPU throttle (phone viewport)")
    user = new_user("pf", 3, 0)
    ctx = make_context(browser, (390, 844), True, user)
    page = ctx.new_page()
    cdp = ctx.new_cdp_session(page)
    page.goto(BASE + "/portfolio"); page.wait_for_selector("#cuOpen")
    open_and_select(page, 3)
    cdp.send("Emulation.setCPUThrottlingRate", {"rate": 4})
    page.evaluate("""() => { window.__f = []; let last = performance.now(); (function tick(n){ window.__f.push(n-last); last=n; if(!window.__stop) requestAnimationFrame(tick); })(last); }""")
    page.click("[data-cu-confirm]")
    page.wait_for_selector("#cuStage.is-done", timeout=30000)
    frames = page.evaluate("window.__stop = true; window.__f.slice(2)")
    cdp.send("Emulation.setCPUThrottlingRate", {"rate": 1})
    frames.sort()
    p95 = frames[int(len(frames) * 0.95) - 1]
    avg = sum(frames) / len(frames)
    print("   frames=%d avg=%.1fms p95=%.1fms worst=%.1fms" % (len(frames), avg, p95, frames[-1]))
    # Headless Chromium rasterises in software, so this is a pessimistic proxy for a low-end phone.
    check("4x-throttled phone: average frame <= 34ms (>=30fps)", avg <= 34, avg)
    check("4x-throttled phone: p95 frame <= 70ms", p95 <= 70, p95)
    ctx.close()


def suite_trade(browser):
    """Drives the REAL token.js doTrade() with a stubbed /api/trade, because live market data is
    unreachable offline. The success popup, the sound hook and the failure path are the genuine code."""
    print("SUITE trade: buy / sell success sounds, failures and pending stay silent")
    user = new_user("tr", 0, 0)
    ctx = make_context(browser, (390, 844), True, user)
    page = ctx.new_page(); errors = []; watch(page, errors)
    ca = ("424242" + "".join(__import__("string").ascii_letters[:50]))[:44].replace("l", "m").replace("I", "J").replace("O", "P")
    page.goto(BASE + "/token/" + ca); page.wait_for_selector("#act"); page.wait_for_timeout(800)
    page.evaluate("""() => {
      window.__flash = [];
      new MutationObserver(() => { if (document.querySelector('#tradeStage .fill-card')) window.__flash.push({t: performance.now(), badge: document.querySelector('#tradeStage .fill-badge').textContent}); })
        .observe(document.getElementById('tradeStage'), { childList: true });
      T = { ca: %s, name: 'Test Token', pair: 'PAIRxx', symbol: 'TST', price: 0.01, mcap: 100000, liq: 50000, fdv: 100000, quote_executable: true, quote_stale: false };
      const real = window.api;
      window.__next = null; window.__delay = 0;
      window.api = async (u, b) => { if (u !== '/api/trade') return real(u, b); await new Promise(r => setTimeout(r, window.__delay)); return window.__next; };
    }""".replace("%s", json.dumps(ca)))
    buy = {"ok": True, "data": {"side": "buy", "symbol": "TST", "tokens": 1000, "sol": 0.1, "usd": 10, "price": 0.01, "balance_sol": 0.9, "holding": 1000,
                                  "cost_sol": 0.1, "cost_usd": 10, "sl_pct": None, "tp_pct": None, "mcap": 100000, "liq": 50000, "fdv": 100000, "pair": "PAIRxx", "sol_price": 100}}
    sell = {"ok": True, "data": {"side": "sell", "symbol": "TST", "tokens": 1000, "sol": 0.12, "usd": 12, "price": 0.012, "balance_sol": 1.02, "holding": 0,
                                   "pnl_sol": 0.02, "pnl_pct": 20, "sol_price": 100, "entry_mcap": 90000, "mcap": 110000, "pair": "PAIRxx"}}
    run = "doTrade({ca: %s, pair: 'PAIRxx', side: '%s', quote_id: 'q1', idempotency_key: 'k'}, document.getElementById('act'), document.getElementById('tradeBox'))"

    def trade(result, side, delay=0):
        page.evaluate("window.__next = %s; window.__delay = %d" % (json.dumps(result), delay))
        n0 = len(page.evaluate("window.__flash")); a0 = len(audio_starts(page))
        page.evaluate(run % (json.dumps(ca), side))
        return n0, a0

    # pending: nothing plays while the server has not answered
    page.evaluate("window.__next = %s; window.__delay = 1500" % json.dumps(buy))
    page.evaluate("(" + "() => { window.__p = " + run % (json.dumps(ca), "buy") + " }" + ")()")
    page.wait_for_timeout(700)
    check("buy pending: no sound and no success popup while processing", len(audio_starts(page)) == 0 and len(page.evaluate("window.__flash")) == 0)
    page.wait_for_function("window.__flash.length > 0", timeout=8000)
    page.wait_for_timeout(400)
    fl, st = page.evaluate("window.__flash"), audio_starts(page)
    check("buy success: BUY FILLED popup + buy.mp3 (1.41s)", fl and fl[0]["badge"] == "BUY FILLED" and len(st) == 1 and abs(st[0]["dur"] - 1.4106) < 0.01, (fl, st))
    check("buy success: sound starts in the same moment as the popup (<80ms)", fl and st and abs(st[0]["t"] - fl[0]["t"]) < 80, (fl, st))
    check("buy success logged as the buy event", played(page, "buy") == 1 and played(page, "sell") == 0, snd_log(page))
    page.wait_for_timeout(1500)
    # sell success
    n0, a0 = trade(sell, "sell")
    page.wait_for_function("window.__flash.length > %d" % n0, timeout=8000); page.wait_for_timeout(400)
    st = audio_starts(page)
    check("sell success: SELL FILLED popup + exactly one more buy.mp3 start", page.evaluate("window.__flash")[-1]["badge"] == "SELL FILLED" and len(st) == a0 + 1 and played(page, "sell") == 1, snd_log(page))
    page.wait_for_timeout(1500)
    # failed / rejected trade: silent
    n0, a0 = trade({"ok": False, "data": {"error": "Quote expired"}}, "buy")
    page.wait_for_timeout(900)
    check("rejected trade: no sound, no success popup", len(audio_starts(page)) == a0 and len(page.evaluate("window.__flash")) == n0)
    # independence: Buy OFF must not silence Sell
    ctx.request.post(BASE + "/api/settings", data={"sounds": {"buy": False}})
    page.reload(); page.wait_for_selector("#act"); page.wait_for_timeout(1500)
    page.evaluate("""() => { window.__flash = []; new MutationObserver(() => { if (document.querySelector('#tradeStage .fill-card')) window.__flash.push({t: performance.now(), badge: document.querySelector('#tradeStage .fill-badge').textContent}); }).observe(document.getElementById('tradeStage'), { childList: true });
      T = { ca: %s, name: 'Test Token', pair: 'PAIRxx', symbol: 'TST', price: 0.01, mcap: 100000, liq: 50000, fdv: 100000, quote_executable: true, quote_stale: false };
      const real = window.api; window.__next = null; window.__delay = 0;
      window.api = async (u, b) => { if (u !== '/api/trade') return real(u, b); return window.__next; }; }""".replace("%s", json.dumps(ca)))
    n0, a0 = trade(buy, "buy"); page.wait_for_function("window.__flash.length > 0", timeout=8000); page.wait_for_timeout(500)
    check("Buy switch OFF: buy popup shows but stays silent", len(audio_starts(page)) == 0 and any(e["outcome"] == "skipped:disabled" for e in snd_log(page, "buy")), snd_log(page))
    page.wait_for_timeout(1500)
    n0, a0 = trade(sell, "sell"); page.wait_for_function("window.__flash.length > 1", timeout=8000); page.wait_for_timeout(500)
    check("Buy OFF does not disable Sell (still plays)", len(audio_starts(page)) == 1 and played(page, "sell") == 1, snd_log(page))
    check("trade page: no JS errors", not errors, errors[:3])
    ctx.close()


def _toast_visible(page):
    return page.evaluate("document.getElementById('toast').classList.contains('show')")


def _mouse_drag(page, dx, dy, steps=8, pause=0):
    box = page.locator("#toast").bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y); page.mouse.down()
    for i in range(1, steps + 1):
        page.mouse.move(x + dx * i / steps, y + dy * i / steps)
        if pause:
            page.wait_for_timeout(pause)
    page.mouse.up()


def _touch_swipe(cdp, page, dx, dy, steps=8, step_ms=16):
    box = page.locator("#toast").bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
    for i in range(1, steps + 1):
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x + dx * i / steps, "y": y + dy * i / steps}]})
        page.wait_for_timeout(step_ms)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})


def suite_toast(browser):
    print("SUITE toast: swipe up / left / right to dismiss")
    ctx = make_context(browser, (1280, 800), False)
    page = ctx.new_page(); errors = []; watch(page, errors)
    page.goto(BASE + "/about"); page.wait_for_timeout(800)

    def show(msg="Hello from a toast"):
        page.evaluate("toast(%s)" % json.dumps(msg)); page.wait_for_function("document.getElementById('toast').classList.contains('show')"); page.wait_for_timeout(450)

    for name, dx, dy in (("left", -160, 0), ("right", 160, 4), ("up", 6, -90)):
        show(); _mouse_drag(page, dx, dy); page.wait_for_timeout(500)
        check("mouse swipe %s dismisses the toast" % name, not _toast_visible(page))
    show(); _mouse_drag(page, 30, -8); page.wait_for_timeout(500)
    check("a short drag (30px) springs back and keeps the toast", _toast_visible(page) and page.evaluate("getComputedStyle(document.getElementById('toast')).translate") in ("none", "0px", "0px 0px"))
    page.wait_for_timeout(3300)
    check("…and it still hides itself afterwards", not _toast_visible(page))
    show(); _mouse_drag(page, 0, 160); page.wait_for_timeout(500)
    check("dragging DOWN does not dismiss", _toast_visible(page))
    page.wait_for_timeout(3300)
    show("Another message"); _mouse_drag(page, -50, 0, steps=3, pause=0); page.wait_for_timeout(500)
    check("a quick flick (50px, fast) dismisses", not _toast_visible(page))
    show("Trade failed: please try again")        # error styling + shake animation must not block dragging
    check("error toast has the error style", page.evaluate("document.getElementById('toast').classList.contains('toast-err')"))
    _mouse_drag(page, 170, 0); page.wait_for_timeout(500)
    check("error toast (shake animation) can be swiped too", not _toast_visible(page))
    show("Tap me")
    box = page.locator("#toast").bounding_box(); page.mouse.click(box["x"] + 40, box["y"] + box["height"] / 2); page.wait_for_timeout(450)
    check("tapping a normal toast closes it", not _toast_visible(page))
    show("Fresh one")
    check("a new toast after a swipe appears normally (no leftover offset)", _toast_visible(page) and page.evaluate("getComputedStyle(document.getElementById('toast')).opacity") == "1")
    page.wait_for_timeout(3300)
    # actionable toast: tap still opens the coin, a swipe must not
    page.evaluate("""() => { const t = document.getElementById('toast'); t.textContent = '⚡ $TST is gaining traction · Open coin'; t.dataset.href = '/leaderboard'; t.classList.add('toast-action','show'); }""")
    page.wait_for_timeout(450); _mouse_drag(page, -170, 0); page.wait_for_timeout(700)
    check("swiping an action toast dismisses it without opening the link", not _toast_visible(page) and page.url.endswith("/about"), page.url)
    page.evaluate("""() => { const t = document.getElementById('toast'); t.textContent = 'Open coin'; t.dataset.href = '/leaderboard'; t.classList.add('toast-action','show'); }""")
    page.wait_for_timeout(450); box = page.locator("#toast").bounding_box(); page.mouse.click(box["x"] + 60, box["y"] + box["height"] / 2)
    page.wait_for_url("**/leaderboard", timeout=5000)
    check("tapping an action toast still opens its link", page.url.endswith("/leaderboard"))
    check("toast swipe: no JS errors (desktop)", not errors, errors[:3])
    ctx.close()
    # real touch events on a phone
    ctx = make_context(browser, (390, 844), True)
    page = ctx.new_page(); errors = []; watch(page, errors)
    page.goto(BASE + "/about"); page.wait_for_timeout(800)
    cdp = ctx.new_cdp_session(page)
    for name, dx, dy in (("left", -150, 0), ("right", 150, 0), ("up", 0, -100)):
        show(); _touch_swipe(cdp, page, dx, dy); page.wait_for_timeout(600)
        check("touch swipe %s dismisses the toast on a phone" % name, not _toast_visible(page))
    show(); page.screenshot(path=OUT + "/toast-phone.png")
    _touch_swipe(cdp, page, 24, 0); page.wait_for_timeout(500)
    check("tiny touch drag keeps the toast", _toast_visible(page))
    check("toast swipe: no horizontal overflow while swiping", hscroll(page) <= 1)
    check("toast swipe: no JS errors (phone)", not errors, errors[:3])
    ctx.close()


def suite_sellock(browser):
    print("SUITE sellock: token page shows Sell locked at 95%+ down and links to Clean Up")
    user = new_user("sl", 3, 0)
    ctx = make_context(browser, (390, 844), True, user)
    page = ctx.new_page(); errors = []; watch(page, errors)
    ca = "4343434ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijk"
    page.goto(BASE + "/token/" + ca); page.wait_for_selector("#act"); page.wait_for_timeout(900)
    check("lock threshold is delivered by the server (95)", page.evaluate("window.SELL_LOCK_PCT") == 95)
    setup = """(price) => { T = { ca: %s, name: 'Test', pair: 'PAIRxx', symbol: 'TST', price: price, mcap: 1e5, liq: 5e4, quote_executable: true, quote_stale: false };
      HOLD = 1000; POS = { tokens: 1000, cost_usd: 10, cost_sol: 0.1 }; mode = 'sell'; $('amt').value = '100'; updateTrade(); }""" % json.dumps(ca)
    page.evaluate(setup, 0.0004)      # entry is $0.01 -> 96% down
    check("down 96%: lock notice visible", page.locator("#sellLock").is_visible())
    check("down 96%: sell button disabled and says why", page.locator("#act").is_disabled() and "Clean Up" in page.locator("#actTxt").inner_text(), page.locator("#actTxt").inner_text())
    page.screenshot(path=OUT + "/sell-locked-phone.png")
    page.evaluate(setup, 0.0005)      # exactly 95% down
    check("exactly 95% down is locked", page.locator("#sellLock").is_visible())
    page.evaluate(setup, 0.0006)      # 94% down
    check("94% down is NOT locked (normal sell flow)", page.locator("#sellLock").is_hidden() and not page.locator("#act").is_disabled() and "Clean Up" not in page.locator("#actTxt").inner_text())
    page.evaluate(setup, 0.0004)
    page.evaluate("mode = 'buy'; updateTrade()")
    check("Buy tab is unaffected by the lock", page.locator("#sellLock").is_hidden() and not page.locator("#act").is_disabled())
    page.evaluate(setup, 0.0004)       # the page's own refresh loop may overwrite T; restate it, then follow the link at once
    page.evaluate("document.querySelector('#sellLock a').click()")
    page.wait_for_url("**/portfolio#cleanup"); page.wait_for_selector("#cuRoot:not([hidden])", timeout=8000)
    check("'Open Clean Up' lands on the portfolio with the Clean Up sheet open", page.locator("#cuSheet").is_visible())
    check("sell lock: no JS errors", not errors, errors[:3])
    ctx.close()


SUITES = {"smoke": suite_smoke, "settings": suite_settings, "cleanup": suite_cleanup, "muted": suite_muted,
          "failure": suite_failure, "empty": suite_empty, "notify": suite_notify, "cele": suite_cele, "perf": suite_perf, "trade": suite_trade, "toast": suite_toast, "sellock": suite_sellock}

if __name__ == "__main__":
    wanted = sys.argv[1:] or list(SUITES)
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
        for name in wanted:
            try:
                SUITES[name](browser)
            except Exception as exc:                 # a crashed suite is a failure, never a silent skip
                import traceback; traceback.print_exc()
                check("suite %s ran to completion" % name, False, repr(exc)[:300])
        browser.close()
    failed = [r for r in RESULTS if not r[1]]
    print("\n%d checks, %d passed, %d failed" % (len(RESULTS), len(RESULTS) - len(failed), len(failed)))
    for n, _, d in failed:
        print("FAILED:", n, d)
    sys.exit(1 if failed else 0)

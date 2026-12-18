"""The page's JavaScript, driven in headless Chromium (Playwright). Skipped when there's no Playwright or no browser.

Each test fails without the fix from the PR #36 review it names (Dexter D#, Miguel M-).
"""

import json
import time

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

from tests.job_hunt.test_dashboard_api import NOW, _serve, _with_cv, _with_letter  # noqa: E402


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:   # no browser installed
            pytest.skip(f"no Chromium for Playwright: {e}")
        yield b
        b.close()


@pytest.fixture
def env(tmp_path, browser):
    server, site = _serve(tmp_path)
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    posts, dialogs, errors = [], [], []
    page.on("request", lambda r: posts.append((r.url.replace(site.base, ""), r.post_data)) if r.method == "POST" else None)
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    yield site, page, posts, dialogs, errors
    page.close()
    server.shutdown()


def _wait(page, expr, timeout=6000):
    """Poll a JS expression with evaluate(): the page's CSP forbids eval, which wait_for_function uses."""
    end = time.time() + timeout / 1000
    while time.time() < end:
        if page.evaluate(expr):
            return
        page.wait_for_timeout(50)
    raise AssertionError(f"timed out waiting for: {expr}")


def _open(site, page, pid, pane="job", tab="review"):
    page.goto(f"{site.base}/#tab={tab}&job={pid}&pane={pane}")
    page.wait_for_selector("#detail h2")


def _label_posts(posts):
    return [p for p in posts if p[0].endswith("/label")]


# --- D3: a background refresh never touches the letter box or fires shortcuts -------------------------------------------------

def test_a_job_finishing_while_typing_a_letter_keeps_the_text_the_focus_and_the_keys_quiet(env):
    site, page, posts, dialogs, errors = env
    a = site.ids[0]
    _with_letter(site)
    s = site.store()
    s.queue_action("p", "make_pdf", a, now=NOW)
    s.close()
    _open(site, page, a, "letter")
    page.wait_for_selector("#ltext")
    page.click("#ltext")
    page.keyboard.type(" and then some")
    s = site.store()
    s.finish_action(s.conn.execute("SELECT id FROM bot_actions").fetchone()[0], "done", None, now=NOW)
    s.close()
    _wait(page, "document.querySelector('#toast') && document.querySelector('#toast').textContent.includes('done')", 9000)
    assert page.evaluate("document.activeElement.id") == "ltext"   # focus was not stolen by the redraw
    page.keyboard.type("a1d")   # would be Applied, Not interested and Draft CV if they were shortcuts
    assert page.locator("#ltext").input_value().endswith(" and then some" + "a1d")
    assert _label_posts(posts) == [] and not any(p[0].endswith("/queue") for p in posts)
    page.click("h2")   # focus leaves the box: the letter is still open and touched, so keys stay quiet
    page.keyboard.press("a")
    page.keyboard.press("j")
    page.wait_for_timeout(300)
    assert _label_posts(posts) == [] and page.locator("#detail h2").inner_text() == "Sound Designer"


# --- D4 / M-I5: text typed while a save is in flight stays unsaved -----------------------------------------------------------

def test_text_typed_during_a_save_stays_dirty_and_is_not_lost(env):
    site, page, posts, dialogs, errors = env
    a = site.ids[0]
    _, letter = _with_letter(site)
    _open(site, page, a, "letter")
    page.wait_for_selector("#ltext")

    held = []   # the save request is held until the test lets it go

    page.route(f"**/api/jobs/{a}/letter", lambda route: held.append(route) if route.request.method == "POST" and not held else route.continue_())
    page.fill("#ltext", "Hello")
    page.click("#lsave")
    page.click("#ltext")
    page.keyboard.type(" world")   # typed while the save request waits
    _wait(page, "true")
    assert len(held) == 1
    held[0].continue_()
    _wait(page, "document.querySelector('#lmsg').textContent.includes('Saved')", 9000)
    assert page.locator("#ltext").input_value() == "Hello world"
    assert page.locator("#lsave").is_enabled()   # still unsaved
    assert "isn't saved yet" in page.locator("#lmsg").inner_text()
    text = letter.read_text(encoding="utf-8")
    assert "\nHello\n" in text and "Hello world" not in text
    page.click("#lsave")   # the second save uses the new sha and goes through
    _wait(page, "document.querySelector('#lmsg').textContent.startsWith('Saved.')", 9000)
    assert "Hello world" in letter.read_text(encoding="utf-8") and page.locator("#lsave").is_disabled()


# --- M-I5: leaving with unsaved edits asks in the page --------------------------------------------------------------------------

def test_leaving_a_job_or_tab_with_unsaved_letter_edits_asks_in_the_page(env):
    site, page, posts, dialogs, errors = env
    a, b, c = site.ids
    _with_letter(site)
    _open(site, page, a, "letter")
    page.wait_for_selector("#ltext")
    page.fill("#ltext", "Only on screen")
    page.click(f".row[data-sel='{c}']")
    assert page.locator("#leave").is_visible() and page.locator("#detail h2").inner_text() == "Sound Designer"
    page.click("[data-act=keepediting]")
    assert page.locator("#leave").is_hidden() and page.locator("#ltext").input_value() == "Only on screen"
    page.click(".tab[data-tab=applied]")
    assert page.locator("#leave").is_visible()
    page.click("[data-act=keepediting]")
    page.click(f".row[data-sel='{c}']")
    page.click("[data-act=discard]")
    _wait(page, f"document.querySelector('#detail h2') && document.querySelector('#detail h2').textContent === 'Tools Programmer'")
    assert dialogs == []   # never a browser confirm()


def test_no_prompt_when_the_letter_is_clean(env):
    site, page, posts, dialogs, errors = env
    a, b, c = site.ids
    _with_letter(site)
    _open(site, page, a, "letter")
    page.wait_for_selector("#ltext")
    page.click(f".row[data-sel='{c}']")
    _wait(page, "(document.querySelector('#detail h2') || {}).textContent === 'Tools Programmer'")
    assert page.locator("#leave").is_hidden()


# --- D5: a double-click can't confirm a paid redraft ---------------------------------------------------------------------------

def test_a_double_click_on_redraft_does_not_confirm_and_confirm_waits_before_it_works(env):
    site, page, posts, dialogs, errors = env
    a = site.ids[0]
    _with_cv(site)
    _open(site, page, a, "cv")
    page.wait_for_selector("[data-act=cvredraft]")
    page.dblclick("[data-act=cvredraft]")   # click 1 arms; click 2 lands where Confirm is not yet enabled
    page.wait_for_timeout(900)
    assert not any(p[0].endswith("/cv/redraft") for p in posts)
    page.click("[data-act=cancelconfirm]")
    assert page.locator("[data-act=cvredraft]").count() == 1   # back to the plain button
    page.click("[data-act=cvredraft]")
    assert page.locator("[data-act=cvredraftgo]").is_disabled()   # not yet
    page.locator("[data-act=cvredraftgo]").click(force=True)
    page.wait_for_timeout(100)
    assert not any(p[0].endswith("/cv/redraft") for p in posts)
    _wait(page, "!document.querySelector('[data-act=cvredraftgo]').disabled", 3000)
    page.click("[data-act=cvredraftgo]")
    _wait(page, "document.querySelector('#toast').textContent.includes('kept in .versions')", 9000)
    assert sum(1 for p in posts if p[0].endswith("/cv/redraft")) == 1


# --- D8: a key acts on the job it was pressed on ---------------------------------------------------------------------------------

def test_a_key_pressed_before_the_next_job_loads_never_marks_a_different_job(env):
    site, page, posts, dialogs, errors = env
    a, b, c = site.ids   # list order: b (9), a (7), c (5)
    _open(site, page, b)
    page.wait_for_selector("#detail h2:has-text('Audio Engineer')")

    def slow_a(route):
        time.sleep(1.0)
        route.continue_()

    page.route(f"**/api/jobs/{a}", slow_a)
    page.keyboard.press("j")   # a starts loading, slowly
    page.keyboard.press("a")   # meant for a
    page.keyboard.press("j")   # c loads at once and becomes the job on screen
    page.wait_for_timeout(1800)
    assert _label_posts(posts) == []
    s = site.store()
    assert [s.status_of(x) for x in (a, b, c)] == ["new", "new", "new"]
    s.close()


# --- D9: the star request carries the state asked for ------------------------------------------------------------------------------

def test_starring_from_a_stale_view_asks_for_starred_not_a_flip(env):
    site, page, posts, dialogs, errors = env
    a = site.ids[0]
    _open(site, page, a)
    page.wait_for_selector(f".row[data-sel='{a}'] .star")
    s = site.store()
    s.set_star(a, True, now=NOW)   # starred elsewhere (the phone): this page still shows an empty star
    s.close()
    page.click(f".row[data-sel='{a}'] .star")
    page.wait_for_timeout(500)
    star = [p for p in posts if p[0].endswith("/star")]
    assert len(star) == 1 and json.loads(star[0][1]) == {"starred": True}
    s = site.store()
    assert s.is_starred(a) is True
    s.close()


# --- M-L2: a bookmark with an object key in it ------------------------------------------------------------------------------------

@pytest.mark.parametrize("tab", ["constructor", "__proto__", "toString"])
def test_a_crafted_tab_in_the_url_hash_falls_back_to_to_review(env, tab):
    site, page, posts, dialogs, errors = env
    page.goto(f"{site.base}/#tab={tab}")
    page.wait_for_selector(".row")
    assert page.locator(".tab[aria-selected=true]").get_attribute("data-tab") == "review"
    assert len(page.locator(".row").all()) == 3


# --- D6: the page says why a job can't be marked ------------------------------------------------------------------------------------

def test_an_expired_job_says_it_cant_be_marked_instead_of_offering_buttons(env):
    site, page, posts, dialogs, errors = env
    c = site.ids[2]
    s = site.store()
    s.set_status(c, "expired", origin="db", now=NOW)
    s.close()
    _open(site, page, c, tab="all")
    page.wait_for_selector("#detail h2")
    assert "can't be marked" in page.locator("#detail").inner_text()
    assert page.locator("[data-act=applied]").count() == 0


# --- CSP: the PDF still shows and nothing the page does is blocked -------------------------------------------------------------------

def test_the_csp_blocks_nothing_the_page_needs(env):
    site, page, posts, dialogs, errors = env
    a = site.ids[0]
    _with_cv(site, pdf=True)
    _open(site, page, a, "cv")
    page.wait_for_selector("iframe.pdf")
    page.wait_for_timeout(500)
    assert not [e for e in errors if "Content Security Policy" in e or "Refused" in e], errors

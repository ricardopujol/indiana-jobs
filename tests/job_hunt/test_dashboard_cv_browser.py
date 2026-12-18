"""The CV tab's editor in headless Chromium (Playwright): the form, the live preview, Save, Back to version, the list
labels. Skipped when there's no Playwright or no browser."""

import json

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

from tests.job_hunt.test_dashboard_api import NOW, _serve  # noqa: E402
from tests.job_hunt.test_dashboard_browser import _wait  # noqa: E402
from tests.job_hunt.test_dashboard_cv import (  # noqa: E402,F401  (render_env and fake_pdf are fixtures)
    _drafted, _with_old_pdf, fake_pdf, render_env)
from tests.test_cv_edit import (  # noqa: E402
    LOCK, STEM, _adapted_dict, _master, _supplemental, _write)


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
def env(tmp_path, browser, render_env):
    server, site = _serve(tmp_path)
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    posts, errors = [], []
    page.on("request", lambda r: posts.append((r.url.replace(site.base, ""), r.post_data)) if r.method == "POST" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    yield site, page, posts, errors
    page.close()
    server.shutdown()


def _open(site, page, pid, pane="job", tab="review"):
    """As test_dashboard_browser._open, with room for a loaded machine (the page has no subresources to wait for)."""
    page.goto(f"{site.base}/#tab={tab}&job={pid}&pane={pane}", wait_until="domcontentloaded", timeout=90000)
    page.wait_for_selector("#detail h2", timeout=90000)


def _first_bullet(page):
    return page.locator("#cvform textarea[data-cvtext]").first


def test_the_form_loads_typing_updates_the_preview_and_save_then_back_to_version(env):
    site, page, posts, errors = env
    a = site.ids[0]
    folder = _drafted(site)
    _open(site, page, a, "cv")
    page.wait_for_selector("#cvform textarea[data-cvtext]")
    box = _first_bullet(page)
    original = box.input_value()
    assert original in page.locator("#cvprev").inner_text()
    box.click()
    page.keyboard.press("Control+End")
    page.keyboard.type(" Live edit.")
    assert original + " Live edit." in page.locator("#cvprev").inner_text()   # the preview follows the typing
    assert page.evaluate("document.activeElement.dataset.cvtext") is not None   # the box wasn't rebuilt
    page.keyboard.type("a1d")   # in a box: text, never shortcuts
    assert not [p for p in posts if p[0].endswith(("/label", "/queue"))]
    page.click("#cvsave")
    _wait(page, "document.querySelector('#cvmsg').textContent.startsWith('Saved')", 30000)
    saved = json.loads((folder / "adapted.json").read_text(encoding="utf-8"))
    assert original + " Live edit.a1d" in json.dumps(saved["adapted"])
    assert page.locator("#cvrestore").inner_text() == "Back to version 1"
    page.click("#cvrestore")
    _wait(page, "document.querySelector('#cvmsg').textContent.startsWith('Back to version 1')", 30000)
    assert _first_bullet(page).input_value() == original
    assert "Live edit" not in page.locator("#cvprev").inner_text()
    assert page.locator("#cvver option").count() == 2
    assert errors == []


def test_the_locked_sentence_is_shown_read_only(env):
    site, page, posts, errors = env
    _drafted(site)
    _open(site, page, site.ids[0], "cv")
    page.wait_for_selector("#cvform .locked")
    assert LOCK in page.locator("#cvform .locked").inner_text()
    boxes = page.locator("#cvform textarea")
    assert all(LOCK not in boxes.nth(i).input_value() for i in range(boxes.count()))
    page.fill("#cvsum-pre", "Before. ")
    assert page.locator("#cvprev").inner_text().count(LOCK) == 1


def test_hide_and_move_change_the_preview_and_hidden_text_comes_back(env):
    site, page, posts, errors = env
    _drafted(site)
    _open(site, page, site.ids[0], "cv")
    page.wait_for_selector("#cvform textarea[data-cvtext]")
    first, second = (page.locator("#cvform textarea[data-cvtext]").nth(i).input_value() for i in (0, 1))
    page.locator("#cvform [data-cvmove][data-d='1']").first.click()
    prev = page.locator("#cvprev").inner_text()
    assert prev.index(second) < prev.index(first)
    hide = page.locator("#cvform .cvbl li button[data-cvtog]").first
    hide.click()
    assert second not in page.locator("#cvprev").inner_text()
    page.locator("#cvform .cvbl li.off button[data-cvtog]").first.click()
    assert second in page.locator("#cvprev").inner_text()
    assert page.locator("#cvsave").is_enabled()


def test_a_value_from_the_draft_is_text_in_the_preview_never_markup(env):
    site, page, posts, errors = env
    _drafted(site)
    _open(site, page, site.ids[0], "cv")
    page.wait_for_selector("#cvform textarea[data-cvtext]")
    box = _first_bullet(page)
    box.fill('<img src=x id=pwned onerror="document.title=1">')
    assert page.locator("#pwned").count() == 0 and "<img src=x" in page.locator("#cvprev").inner_text()


def test_the_list_labels_a_drafted_cv_and_an_old_draft_shows_no_pdf_yet(env):
    site, page, posts, errors = env
    a = site.ids[0]
    _drafted(site, editable=False)
    _open(site, page, a, "cv")
    page.wait_for_selector(".row .cvl")
    assert page.locator(f".row[data-sel='{a}'] .cvl").inner_text().split() == ["CV", "drafted"]
    assert "No PDF yet." in page.locator("#cvtop").inner_text()
    assert page.locator("#cvtop [data-what=make_pdf]").count() == 1 and page.locator("#cvtop [data-act=cvredraft]").count() == 1
    assert page.locator("#cvtop a[href$='/cv']").count() == 1   # the DOCX download


def test_leaving_with_unsaved_cv_edits_asks_in_the_page(env):
    site, page, posts, errors = env
    a, b, c = site.ids
    _drafted(site)
    _open(site, page, a, "cv")
    page.wait_for_selector("#cvform textarea[data-cvtext]")
    _first_bullet(page).fill("Only on screen")
    page.click(f".row[data-sel='{c}']")
    assert page.locator("#leave").is_visible() and "CV" in page.locator("#leavemsg").inner_text()
    page.click("[data-act=discard]")
    _wait(page, f"document.querySelector('#detail h2') && document.querySelector('#detail h2').textContent !== 'Sound Designer'")


def test_a_stale_save_says_reload_and_writes_nothing(env):
    site, page, posts, errors = env
    folder = _drafted(site)
    _open(site, page, site.ids[0], "cv")
    page.wait_for_selector("#cvform textarea[data-cvtext]")
    raw = folder / "adapted.json"
    raw.write_text(raw.read_text(encoding="utf-8") + "\n", encoding="utf-8")   # changed on disk since the form loaded
    before = raw.read_bytes()
    _first_bullet(page).fill("From an old tab")
    page.click("#cvsave")
    _wait(page, "document.querySelector('[data-act=cvreload]') && document.querySelector('[data-act=cvreload]').textContent === 'Reload the draft'", 15000)
    assert "reload" in page.locator("#cvmsg").inner_text().lower() and raw.read_bytes() == before


# --- PR #37 review fixes -----------------------------------------------------------------------------------------------

def _frame_src(page):
    return page.locator("#cvprev iframe").get_attribute("src")


def test_in_pdf_mode_save_and_back_to_version_reload_the_pdf_frame(env, fake_pdf):
    """Dexter 2: the frame shows the PDF that was just made, not the one from before the save."""
    site, page, posts, errors = env
    a = site.ids[0]
    folder = _drafted(site)
    _with_old_pdf(site, folder)
    _open(site, page, a, "cv")
    page.wait_for_selector("#cvform textarea[data-cvtext]")
    page.click("[data-act=cvshow][data-what=pdf]")
    page.wait_for_selector("#cvprev iframe")
    first = _frame_src(page)
    _first_bullet(page).fill("Saved in PDF mode.")
    page.click("#cvsave")
    _wait(page, "document.querySelector('#cvmsg').textContent.startsWith('Saved')", 30000)
    _wait(page, f"(document.querySelector('#cvprev iframe')||{{}}).getAttribute && document.querySelector('#cvprev iframe').getAttribute('src') !== {json.dumps(first)}", 15000)
    second = _frame_src(page)
    page.click("#cvrestore")
    _wait(page, "document.querySelector('#cvmsg').textContent.startsWith('Back to version')", 30000)
    _wait(page, f"document.querySelector('#cvprev iframe') && document.querySelector('#cvprev iframe').getAttribute('src') !== {json.dumps(second)}", 15000)


def test_a_refused_save_gives_the_form_back_even_after_a_rerender_during_the_request(env):
    """Dexter 3: the fieldset that's re-enabled is the one on the page, not one a re-render replaced."""
    site, page, posts, errors = env
    a = site.ids[0]
    _drafted(site)
    _open(site, page, a, "cv")
    page.wait_for_selector("#cvform textarea[data-cvtext]")
    held = []
    page.route(f"**/api/jobs/{a}/cv", lambda route: held.append(route) if route.request.method == "POST" else route.continue_())
    _first_bullet(page).fill("Will be refused.")
    page.click("#cvsave")
    _wait(page, "true")
    end = 0
    while not held and end < 100:
        page.wait_for_timeout(50)
        end += 1
    assert held and _first_bullet(page).is_disabled()   # the fieldset locks its fields
    page.click(f".row[data-sel='{a}'] [data-star]")   # re-renders the detail while the save waits
    _wait(page, f"!!document.querySelector('.row[data-sel=\"{a}\"] .star.on')")
    held[0].fulfill(status=400, content_type="application/json",
                    body=json.dumps({"error": "The edits are invalid.", "errors": [{"loc": ["summary", "text"], "msg": "bad"}]}))
    _wait(page, "document.querySelector('#cvmsg').textContent.includes('invalid')", 15000)
    assert not _first_bullet(page).is_disabled()
    _first_bullet(page).fill("Fixed.")
    assert _first_bullet(page).input_value() == "Fixed."


def test_after_back_to_version_the_preview_uses_that_versions_header(env):
    """Dexter 4: a restored version brings its own master, and the preview follows it."""
    site, page, posts, errors = env
    a = site.ids[0]
    folder = _drafted(site)
    view = site.api(f"/api/jobs/{a}/cv")[1]
    edits = {k: v for k, v in view.items() if k not in ("versions", "page", "limits")}
    edits["summary"] = {**view["summary"], "text": view["summary"]["text"] + " More."}
    assert site.api(f"/api/jobs/{a}/cv", edits)[0] == 200
    v1 = folder / ".versions" / "adapted.1.json"
    data = json.loads(v1.read_text(encoding="utf-8"))
    data["master"]["personal_info"]["name"] = "Version One Name"
    v1.write_text(json.dumps(data, indent=2), encoding="utf-8")
    _open(site, page, a, "cv")
    page.wait_for_selector("#cvrestore")
    assert page.locator("#cvprev .cvname").inner_text() == "Jamie Rivera"
    page.click("#cvrestore")
    _wait(page, "document.querySelector('#cvmsg').textContent.startsWith('Back to version 1')", 30000)
    assert page.locator("#cvprev .cvname").inner_text() == "Version One Name"


def test_the_caps_count_characters_like_the_server_and_include_an_edited_hidden_bullet(env):
    """Dexter 6: 600 astral letters are 600 characters; a 1001-character bullet hidden after editing is still refused."""
    site, page, posts, errors = env
    a = site.ids[0]
    folder = _drafted(site)
    _open(site, page, a, "cv")
    page.wait_for_selector("#cvform textarea[data-cvtext]")
    _first_bullet(page).fill("\U0001D400" * 600)
    page.click("#cvsave")
    _wait(page, "document.querySelector('#cvmsg').textContent.startsWith('Saved')", 30000)
    assert "\U0001D400" * 600 in (folder / "adapted.json").read_text(encoding="utf-8")
    saves = len([p for p in posts if p[0].endswith("/cv")])
    _first_bullet(page).fill("x" * 1001)
    page.locator("#cvform .cvbl li button[data-cvtog]").first.click()   # hide it
    page.click("#cvsave")
    _wait(page, "document.querySelector('#cvmsg').textContent.includes('over the limit')")
    assert len([p for p in posts if p[0].endswith("/cv")]) == saves


HOSTILE = '<img src=x class=pwn onerror="window.__pwned=1"><script>window.__pwned=1</script>'


def test_hostile_strings_from_adapted_json_and_the_store_are_only_ever_text(env):
    """Miguel 5: every field the form and the preview show from the draft, and the list row from the store."""
    site, page, posts, errors = env
    a = site.ids[0]
    master, adapted, supplemental = _master(), _adapted_dict(), _supplemental()
    master["personal_info"]["name"] = "Name " + HOSTILE
    master["personal_info"]["title"] = "Title " + HOSTILE
    master["personal_info"]["location"]["city"] = "City " + HOSTILE
    for exp in master["work_experience"]:
        exp["company"], exp["role"], exp["start_date"] = "Co " + HOSTILE, "Role " + HOSTILE, "2016 " + HOSTILE
        exp["location"] = "Loc " + HOSTILE
        exp["transferable_bullets"] = ["Transferable " + HOSTILE] if exp.get("transferable_bullets") else []
        for pr in exp.get("projects", []):
            pr["title"] = "Project " + HOSTILE
    master["technical_skills"]["scripting"] = ["Skill " + HOSTILE, *master["technical_skills"]["scripting"]]
    for ss in master["soft_skills"]:
        ss["category"], ss["description"] = "Soft " + HOSTILE, "Desc " + HOSTILE
    master["education"][0].update(institution="School " + HOSTILE, degree="Degree " + HOSTILE)
    supplemental["credits"][1]["title"] = "Credit " + HOSTILE
    adapted["skill_labels"] = {"engines": "Label " + HOSTILE}
    adapted["summary_text"] = adapted["summary_text"] + " " + HOSTILE
    folder = site.tmp / "state" / "drafts" / "001 - Acme - Sound Designer"
    _write(folder, master, adapted, supplemental)
    s = site.store()
    s.save_draft(a, state="done", now=NOW,
                 docx_path=str(folder / f"{STEM}.docx"))
    s.set_draft_folder(a, str(folder))
    s.conn.execute("UPDATE postings SET title = ?, company = ? WHERE id = ?", ("Title " + HOSTILE, "Co " + HOSTILE, a))
    s.conn.commit()
    s.close()
    _open(site, page, a, "cv")
    # Renamed companies and projects give their bullets new ids, so every bullet shows as hidden here: wait for the
    # form itself (its summary box), not for a bullet box.
    _wait(page, "!!(document.querySelector('#cvform textarea') || document.querySelector('#detail .err'))", 90000)
    assert page.locator("#cvform textarea").count(), page.locator("#detail").inner_text()[:500]
    page.wait_for_timeout(300)
    assert page.locator("img, script.pwn, .pwn").count() == 0
    assert page.evaluate("window.__pwned") is None
    shown = page.locator("#detail").inner_text() + page.locator("#list").inner_text()
    for word in ("Name ", "Co ", "Project ", "Skill ", "Soft ", "School ", "Credit ", "LABEL "):
        assert word + "<img" in shown or word + "<IMG" in shown, word
    assert errors == []

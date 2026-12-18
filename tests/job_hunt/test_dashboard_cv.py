"""The dashboard's CV tab: the editable form (GET), Save (POST, rerender with a PDF in the request), Back to version,
and what the job list says about a job's CV."""

import hashlib
import json
import sqlite3

import pytest

from src import rerender, sources
from src.job_hunt.store import Store
from src.renderer import ensure_default_template
from tests.job_hunt.test_dashboard_api import NOW, _add, _serve
from tests.test_cv_edit import STEM, _adapted_dict, _master, _supplemental, _write


@pytest.fixture
def render_env(monkeypatch, tmp_path):
    """rerender with a real default template, a config with one banned phrase, and no LibreOffice."""
    template = tmp_path / "tpl" / "default.docx"
    ensure_default_template(template)
    config = {"paths": {"template": str(template)}, "content_policy": {"banned_phrases": ["synergy"]}}
    monkeypatch.setattr(sources, "load_config", lambda: config)
    monkeypatch.setattr(sources, "project_root", lambda: tmp_path)
    monkeypatch.setattr(rerender, "find_soffice", lambda: None)
    return config


@pytest.fixture
def fake_pdf(monkeypatch):
    """A LibreOffice stand-in: writes a one-page 'PDF' next to the DOCX."""
    def to_pdf(docx, out):
        out.write_bytes(b"%PDF-1.4 fake")
        return out
    monkeypatch.setattr(rerender, "find_soffice", lambda: "soffice")
    monkeypatch.setattr(rerender, "docx_to_pdf", to_pdf)
    monkeypatch.setattr(rerender, "count_pdf_pages", lambda p: 1)


@pytest.fixture
def site(tmp_path, render_env):
    server, s = _serve(tmp_path)
    yield s
    server.shutdown()


@pytest.fixture
def no_lock_site(tmp_path, render_env):
    server, s = _serve(tmp_path, lock=False)
    yield s
    server.shutdown()


def _drafted(site, pid=None, *, editable=True):
    """A drafted job: its folder under the allowed root, with an adapted.json unless editable=False."""
    folder = site.tmp / "state" / "drafts" / "001 - Acme - Sound Designer"
    if editable:
        _write(folder, _master(), _adapted_dict(), _supplemental())
    else:
        folder.mkdir(parents=True)
    docx = folder / f"{STEM}.docx"
    docx.write_text("docx")
    s = site.store()
    s.save_draft(pid or site.ids[0], state="done", now=NOW, docx_path=str(docx))
    s.set_draft_folder(pid or site.ids[0], str(folder))
    s.close()
    return folder


def _queue(site):
    s = site.store()
    rows = [(r["action"], r["payload"]) for r in s.conn.execute("SELECT action, payload FROM bot_actions ORDER BY id")]
    s.close()
    return rows


def _edit_summary(view, text):
    edits = {k: v for k, v in view.items() if k != "versions"}
    edits["summary"] = {**view["summary"], "text": text}
    return edits


# --- GET: the form's fields ------------------------------------------------------------------------------------------

def test_get_cv_returns_the_editable_view_and_what_the_preview_needs(site):
    a = site.ids[0]
    _drafted(site)
    code, data = site.api(f"/api/jobs/{a}/cv")
    assert code == 200
    assert len(data["revision"]) == 64 and data["versions"] == []
    assert [c["name"] for c in data["companies"]] == ["Pixelpond Studios", "Cieloluz Games", "Driftwood Audio"]
    assert data["limits"] == {"bullet": 1000, "summary": 3000}
    page = data["page"]
    assert page["name"] and isinstance(page["companies"], dict)
    assert page["companies"]["2"]["dates"].startswith("2016")
    assert page["companies"]["1"]["transferable_bullets"] == ["Shipped audio for a VR title."]


def test_get_cv_is_404_without_a_draft_and_without_adapted_json(site):
    a = site.ids[0]
    code, data = site.api(f"/api/jobs/{a}/cv")
    assert code == 404 and data["error"]
    _drafted(site, editable=False)
    code, data = site.api(f"/api/jobs/{a}/cv")
    assert code == 404 and "Redraft" in data["error"]


def test_get_cv_refuses_a_folder_outside_the_allowed_roots(site):
    a = site.ids[0]
    outside = site.tmp / "elsewhere"
    _write(outside, _master(), _adapted_dict(), _supplemental())
    s = site.store()
    s.save_draft(a, state="done", now=NOW, docx_path=str(outside / f"{STEM}.docx"))
    s.set_draft_folder(a, str(outside))
    s.close()
    assert site.api(f"/api/jobs/{a}/cv")[0] == 404


def test_get_cv_says_so_when_adapted_json_is_damaged(site):
    a = site.ids[0]
    folder = _drafted(site)
    (folder / "adapted.json").write_text("{not json", encoding="utf-8")
    code, data = site.api(f"/api/jobs/{a}/cv")
    assert code == 422 and data["error"]


# --- POST: Save --------------------------------------------------------------------------------------------------------

def test_save_rerenders_versions_the_old_draft_queues_the_commit_and_returns_the_fresh_view(site):
    a = site.ids[0]
    folder = _drafted(site)
    view = site.api(f"/api/jobs/{a}/cv")[1]
    code, out = site.api(f"/api/jobs/{a}/cv", _edit_summary(view, "A brand new summary line."))
    assert code == 200 and out["ok"] is True
    saved = json.loads((folder / "adapted.json").read_text(encoding="utf-8"))
    assert saved["adapted"]["summary_text"] == "A brand new summary line."
    assert (folder / ".versions" / "adapted.1.json").is_file() and (folder / f"{STEM}.docx").stat().st_size > 100
    assert out["view"]["revision"] != view["revision"] and [v["n"] for v in out["view"]["versions"]] == [1]
    assert out["view"]["summary"]["text"] == "A brand new summary line."
    assert out["kept_version"] == 1 and out["pdf"] is False
    assert any("LibreOffice" in w for w in out["warnings"])   # no PDF here: said, not an error
    assert _queue(site) == [("vault_commit", "saved the CV edits")]


def test_save_against_an_older_revision_is_a_409_and_writes_nothing(site):
    a = site.ids[0]
    folder = _drafted(site)
    view = site.api(f"/api/jobs/{a}/cv")[1]
    before = (folder / "adapted.json").read_bytes()
    stale = _edit_summary(view, "Mine.")
    stale["revision"] = "0" * 64
    code, out = site.api(f"/api/jobs/{a}/cv", stale)
    assert code == 409 and out["stale"] is True and "reload" in out["error"].lower()
    assert (folder / "adapted.json").read_bytes() == before and not (folder / ".versions").exists()
    assert _queue(site) == []


def test_a_second_save_with_the_first_forms_revision_is_refused(site):
    a = site.ids[0]
    _drafted(site)
    view = site.api(f"/api/jobs/{a}/cv")[1]
    assert site.api(f"/api/jobs/{a}/cv", _edit_summary(view, "First."))[0] == 200
    code, out = site.api(f"/api/jobs/{a}/cv", _edit_summary(view, "Second, from an old tab."))
    assert code == 409 and out["stale"] is True


def test_save_with_invalid_edits_is_a_400_with_the_field_errors_and_writes_nothing(site):
    a = site.ids[0]
    folder = _drafted(site)
    view = site.api(f"/api/jobs/{a}/cv")[1]
    edits = _edit_summary(view, view["summary"]["text"])
    edits["companies"][0]["projects"][0]["bullets"][0]["text"] = "x" * 1001
    before = (folder / "adapted.json").read_bytes()
    code, out = site.api(f"/api/jobs/{a}/cv", edits)
    assert code == 400 and out["errors"] and any("too long" in e["msg"] for e in out["errors"])
    assert (folder / "adapted.json").read_bytes() == before and _queue(site) == []


def test_a_banned_phrase_in_his_own_edit_is_reported_but_saved(site):
    a = site.ids[0]
    folder = _drafted(site)
    view = site.api(f"/api/jobs/{a}/cv")[1]
    code, out = site.api(f"/api/jobs/{a}/cv", _edit_summary(view, "Pure synergy, every day."))
    assert code == 200 and any("synergy" in e.lower() for e in out["errors"])
    assert "synergy" in json.loads((folder / "adapted.json").read_text(encoding="utf-8"))["adapted"]["summary_text"]


def test_save_makes_the_pdf_and_the_job_then_shows_it(site, fake_pdf):
    a = site.ids[0]
    folder = _drafted(site)
    view = site.api(f"/api/jobs/{a}/cv")[1]
    code, out = site.api(f"/api/jobs/{a}/cv", _edit_summary(view, "With a PDF."))
    assert code == 200 and out["pdf"] is True and out["pages"] == 1
    assert (folder / f"{STEM}.pdf").read_bytes() == b"%PDF-1.4 fake"
    job = site.api(f"/api/jobs/{a}")[1]
    assert job["cv"]["pdf"] is True and job["files"]["pdf"] is True
    assert site.get(f"/pdf/{a}")[0] == 200


def test_save_without_an_editable_draft_is_a_404(site):
    a = site.ids[0]
    _drafted(site, editable=False)
    code, _ = site.api(f"/api/jobs/{a}/cv", {"revision": "0" * 64})
    assert code == 404 and _queue(site) == []


def test_save_needs_the_vault_lock_configured(no_lock_site):
    site = no_lock_site
    a = site.ids[0]
    folder = _drafted(site)
    view = site.api(f"/api/jobs/{a}/cv")[1]
    before = (folder / "adapted.json").read_bytes()
    assert site.api(f"/api/jobs/{a}/cv", _edit_summary(view, "No lock."))[0] == 503
    assert (folder / "adapted.json").read_bytes() == before


def test_a_cv_save_that_isnt_json_is_refused(site):
    a = site.ids[0]
    _drafted(site)
    assert site.api(f"/api/jobs/{a}/cv", "summary=x", ctype="application/x-www-form-urlencoded")[0] == 415


# --- POST: Back to version n -------------------------------------------------------------------------------------------

def test_back_to_version_restores_that_draft_as_a_new_version(site):
    a = site.ids[0]
    folder = _drafted(site)
    view = site.api(f"/api/jobs/{a}/cv")[1]
    original = view["summary"]["text"]
    out = site.api(f"/api/jobs/{a}/cv", _edit_summary(view, "Changed my mind later."))[1]
    code, back = site.api(f"/api/jobs/{a}/cv/restore", {"n": 1, "revision": out["view"]["revision"]})
    assert code == 200 and back["ok"] is True
    assert back["view"]["summary"]["text"] == original
    assert [v["n"] for v in back["view"]["versions"]] == [2, 1]   # going back is itself undoable
    assert json.loads((folder / "adapted.json").read_text(encoding="utf-8"))["adapted"]["summary_text"] == original
    assert _queue(site)[-1] == ("vault_commit", "put the CV back to version 1")


def test_back_to_version_checks_the_revision_the_number_and_that_it_exists(site):
    a = site.ids[0]
    folder = _drafted(site)
    view = site.api(f"/api/jobs/{a}/cv")[1]
    rev = site.api(f"/api/jobs/{a}/cv", _edit_summary(view, "Edited."))[1]["view"]["revision"]
    before = (folder / "adapted.json").read_bytes()
    code, out = site.api(f"/api/jobs/{a}/cv/restore", {"n": 1, "revision": view["revision"]})
    assert code == 409 and out["stale"] is True
    assert site.api(f"/api/jobs/{a}/cv/restore", {"n": 99, "revision": rev})[0] == 404
    for bad in ("1", 0, -1, True, None, 1.0):
        assert site.api(f"/api/jobs/{a}/cv/restore", {"n": bad, "revision": rev})[0] == 400
    assert site.api(f"/api/jobs/{a}/cv/restore", {"n": 1})[0] == 400
    assert (folder / "adapted.json").read_bytes() == before
    assert [p for p, _ in _queue(site)] == ["vault_commit"]   # only the save's


# --- the list says when a CV exists ------------------------------------------------------------------------------------

def test_the_list_says_drafted_pdf_and_editable(site, fake_pdf):
    a, b, c = site.ids
    _drafted(site)
    jobs = {j["id"]: j for j in site.api("/api/jobs?tab=review")[1]["jobs"]}
    assert (jobs[a]["draft"], jobs[a]["editable"], jobs[a]["pdf"]) == (True, True, False)
    assert (jobs[b]["draft"], jobs[b]["editable"], jobs[b]["pdf"]) == (False, False, False)
    view = site.api(f"/api/jobs/{a}/cv")[1]
    site.api(f"/api/jobs/{a}/cv", _edit_summary(view, "Now with a PDF."))
    jobs = {j["id"]: j for j in site.api("/api/jobs?tab=review")[1]["jobs"]}
    assert jobs[a]["pdf"] is True


def test_the_list_does_not_call_an_old_draft_editable(site):
    a = site.ids[0]
    _drafted(site, editable=False)
    job = next(j for j in site.api("/api/jobs?tab=review")[1]["jobs"] if j["id"] == a)
    assert job["draft"] is True and job["editable"] is False and job["pdf"] is False


def test_a_save_that_couldnt_make_a_new_pdf_stops_the_list_claiming_one(site):
    a = site.ids[0]
    folder = _drafted(site)
    old_pdf = folder / f"{STEM}.pdf"
    old_pdf.write_bytes(b"%PDF old")
    s = site.store()
    s.save_pdf(a, pdf_path=str(old_pdf), pages=2, now=NOW)
    s.close()
    view = site.api(f"/api/jobs/{a}/cv")[1]
    out = site.api(f"/api/jobs/{a}/cv", _edit_summary(view, "No LibreOffice this time."))[1]
    assert out["pdf"] is False and not old_pdf.exists()   # the stale PDF went into .versions
    job = next(j for j in site.api("/api/jobs?tab=review")[1]["jobs"] if j["id"] == a)
    assert job["pdf"] is False
    s = site.store()
    assert s.row(a)["pdf_path"] is None   # NULL, so the PDF pass makes it again when one was asked for
    s.close()


# --- the page ------------------------------------------------------------------------------------------------------------

def test_the_page_mounts_the_cv_form_and_labels_the_list(site):
    text = site.get("/")[2].decode()
    assert 'id="cvform"' in text and "/cv/restore" in text and "Back to version" in text
    assert "CV drafted" in text and "Editable" in text
    assert text.count("<script") == 1


# --- after the render: honest answers, no orphan commit requests (PR #37 review) ---------------------------------------

def _with_old_pdf(site, folder):
    old_pdf = folder / f"{STEM}.pdf"
    old_pdf.write_bytes(b"%PDF old")
    s = site.store()
    s.save_pdf(site.ids[0], pdf_path=str(old_pdf), pages=2, now=NOW)
    s.close()
    return old_pdf


def _listed(site, pid):
    return next(j for j in site.api("/api/jobs?tab=review")[1]["jobs"] if j["id"] == pid)


def test_a_database_error_after_the_render_says_saved_and_the_record_is_healed_on_the_next_open(site, monkeypatch):
    """Dexter 1 / Miguel 4: the files changed, so the answer can't be "Nothing was changed"."""
    a = site.ids[0]
    folder = _drafted(site)
    old_pdf = _with_old_pdf(site, folder)
    view = site.api(f"/api/jobs/{a}/cv")[1]

    def boom(*args, **kw):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Store, "_set_pdf", boom)
    code, out = site.api(f"/api/jobs/{a}/cv", _edit_summary(view, "Saved while the database was busy."))
    assert code == 200 and out["ok"] is True
    assert any("database was busy" in w for w in out["warnings"]) and "Nothing was changed" not in json.dumps(out)
    assert not old_pdf.exists() and "database was busy" in (folder / "adapted.json").read_text(encoding="utf-8")
    monkeypatch.undo()
    assert _listed(site, a)["pdf"] is True   # the row is still stale here...
    assert site.api(f"/api/jobs/{a}/cv")[0] == 200   # ...and opening the CV tab corrects it
    assert _listed(site, a)["pdf"] is False
    s = site.store()
    assert s.row(a)["pdf_path"] is None
    s.close()


def test_opening_the_tab_records_the_drafts_own_pdf_when_the_row_has_none(site):
    a = site.ids[0]
    folder = _drafted(site)
    (folder / f"{STEM}.pdf").write_bytes(b"%PDF")
    assert site.api(f"/api/jobs/{a}/cv")[0] == 200
    s = site.store()
    assert s.row(a)["pdf_path"] == str(folder / f"{STEM}.pdf")
    s.close()


def test_a_failed_render_changes_nothing_and_queues_no_commit(site, render_env):
    """Dexter 5: no commit message is left behind for a save that rolled back."""
    a = site.ids[0]
    folder = _drafted(site)
    view = site.api(f"/api/jobs/{a}/cv")[1]
    before = (folder / "adapted.json").read_bytes()
    render_env["paths"]["template"] = str(site.tmp / "no-such-template.docx")
    code, out = site.api(f"/api/jobs/{a}/cv", _edit_summary(view, "Never rendered."))
    assert code == 500 and "Nothing was changed" in out["error"]
    assert (folder / "adapted.json").read_bytes() == before and not (folder / ".versions").exists()
    assert _queue(site) == []


def test_a_render_already_running_on_the_folder_is_a_503_and_changes_nothing(site):
    a = site.ids[0]
    folder = _drafted(site)
    view = site.api(f"/api/jobs/{a}/cv")[1]
    (folder / rerender.LOCK_NAME).write_text("other")
    before = (folder / "adapted.json").read_bytes()
    code, out = site.api(f"/api/jobs/{a}/cv", _edit_summary(view, "Blocked."))
    assert code == 503 and out["error"]
    assert (folder / "adapted.json").read_bytes() == before and _queue(site) == []


def test_a_save_whose_read_back_fails_still_says_saved(site, monkeypatch):
    a = site.ids[0]
    folder = _drafted(site)
    view = site.api(f"/api/jobs/{a}/cv")[1]

    def boom(saved):
        raise KeyError("broken")

    monkeypatch.setattr("src.job_hunt.dashboard._cv_page", boom)
    code, out = site.api(f"/api/jobs/{a}/cv", _edit_summary(view, "Read back fails."))
    assert code == 200 and out["view"] is None and any("Reload" in w for w in out["warnings"])
    assert "Read back fails." in (folder / "adapted.json").read_text(encoding="utf-8")
    assert _queue(site) == [("vault_commit", "saved the CV edits")]
    code, out = site.api(f"/api/jobs/{a}/cv")   # a GET that hits the same bug is a JSON 500 (Miguel 2)
    assert code == 500 and "KeyError" in out["error"]


def test_an_unexpected_error_is_a_json_500_not_a_dropped_connection(site, monkeypatch):
    """Miguel 2."""
    a = site.ids[0]
    folder = _drafted(site)
    view = site.api(f"/api/jobs/{a}/cv")[1]

    def boom(folder, edits):
        raise ValueError("a bug")

    monkeypatch.setattr("src.cv_edit.apply_edits", boom)
    before = (folder / "adapted.json").read_bytes()
    code, out = site.api(f"/api/jobs/{a}/cv", _edit_summary(view, "x"))
    assert code == 500 and "ValueError" in out["error"]
    assert (folder / "adapted.json").read_bytes() == before and _queue(site) == []


def test_post_refuses_a_folder_outside_the_allowed_roots(site):
    a = site.ids[0]
    outside = site.tmp / "elsewhere"
    _write(outside, _master(), _adapted_dict(), _supplemental())
    s = site.store()
    s.save_draft(a, state="done", now=NOW, docx_path=str(outside / f"{STEM}.docx"))
    s.set_draft_folder(a, str(outside))
    s.close()
    before = (outside / "adapted.json").read_bytes()
    rev = hashlib.sha256(before).hexdigest()
    assert site.api(f"/api/jobs/{a}/cv", {"revision": rev})[0] == 404
    assert site.api(f"/api/jobs/{a}/cv/restore", {"n": 1, "revision": rev})[0] == 404
    assert (outside / "adapted.json").read_bytes() == before and _queue(site) == []


def test_back_to_a_damaged_version_is_a_400_and_changes_nothing(site):
    a = site.ids[0]
    folder = _drafted(site)
    view = site.api(f"/api/jobs/{a}/cv")[1]
    rev = site.api(f"/api/jobs/{a}/cv", _edit_summary(view, "Edited."))[1]["view"]["revision"]
    (folder / ".versions" / "adapted.1.json").write_text("{damaged", encoding="utf-8")
    before = (folder / "adapted.json").read_bytes()
    code, out = site.api(f"/api/jobs/{a}/cv/restore", {"n": 1, "revision": rev})
    assert code == 400 and out["error"]
    assert (folder / "adapted.json").read_bytes() == before
    assert [w for _, w in _queue(site)] == ["saved the CV edits"]


# --- one definition of editable (Miguel 3) -----------------------------------------------------------------------------

def test_a_damaged_adapted_json_is_not_editable_anywhere_and_can_be_redrafted(site):
    a = site.ids[0]
    folder = _drafted(site)
    (folder / "adapted.json").write_text('{"schema": 1}', encoding="utf-8")
    assert _listed(site, a)["editable"] is False
    assert site.api(f"/api/jobs/{a}")[1]["cv"]["editable"] is False
    assert site.api(f"/api/jobs/{a}/cv")[0] == 422
    assert site.api(f"/api/jobs/{a}/cv/redraft", {"confirm": True})[0] == 200   # Redraft to edit isn't refused


def test_a_draft_outside_the_roots_is_not_editable_in_the_list(site):
    a = site.ids[0]
    outside = site.tmp / "elsewhere"
    _write(outside, _master(), _adapted_dict(), _supplemental())
    s = site.store()
    s.save_draft(a, state="done", now=NOW, docx_path=str(outside / f"{STEM}.docx"))
    s.set_draft_folder(a, str(outside))
    s.close()
    assert _listed(site, a)["editable"] is False


def test_store_save_pdf_none_clears_the_path_so_the_pdf_pass_picks_it_up(tmp_path):
    s = Store(tmp_path / "hunt.db")
    a = _add(s, 1, "Sound Designer")
    s.save_draft(a, state="done", now=NOW, docx_path=str(tmp_path / "cv.docx"))
    s.conn.execute("UPDATE drafts SET pdf_requested = 1 WHERE posting_id = ?", (a,))
    s.conn.commit()
    s.save_pdf(a, pdf_path=str(tmp_path / "cv.pdf"), pages=2, now=NOW)
    assert s.row(a)["pdf_path"] == str(tmp_path / "cv.pdf") and s.pdf_queue() == []
    s.save_pdf(a, pdf_path=None, pages=None, now=NOW)
    assert s.row(a)["pdf_path"] is None and s.row(a)["pdf_pages"] is None
    assert [r["id"] for r in s.pdf_queue()] == [a]
    s.close()

"""Dashboard v2: the JSON endpoints behind the one page (list, labels, stars, live status, PDF, letter, redrafts)."""

import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from src.job_hunt.dashboard import make_handler
from src.job_hunt.models import Posting
from src.job_hunt.store import Store
from src.job_hunt.vault_edit import vault_lock

NOW = datetime(2026, 11, 8, 12, tzinfo=timezone.utc)
FRONT = "---\ntags:\n  - cover-letter\n---\n\n"
FOOT = "\n\n---\n\nDraft by model: 40 words.\nPosting: <https://a.test/1>\n"
LETTER = "Jamie Rivera\nr@x.test\nVancouver\n\nHi Acme team,\n\nI make rewards feel good."


def _add(store, i, title, score=7, company="Acme", favorite=0):
    pid = store.add_posting(Posting(title=title, company=company, url=f"https://a.test/{i}", source="t",
                                    description="Wwise <b>x</b>", location="Remote", work_type="Remote",
                                    track="audio"), run_date="2026-11-08", now=NOW + timedelta(minutes=i))
    store.conn.execute(
        "INSERT INTO scores (posting_id, score, model_score, why, seniority, seniority_quote, location, location_quote,"
        " archetype, unreal_focus, unreal_experience_required, unreal_quote, tools_hit, gate, flags, favorite, scorer,"
        " scored_at) VALUES (?, ?, ?, 'why', 'mid', '', 'Remote', '', 'a', 0, '', '', '[]', 'kept', '[\"remote\"]', ?, 's', ?)",
        (pid, score, score, favorite, NOW.isoformat()))
    store.conn.commit()
    return pid


class Site:
    def __init__(self, base, db, tmp, ids):
        self.base, self.db, self.tmp, self.ids = base, db, tmp, ids
        self.lock = str(tmp / "job-hunt.lock")

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path) as r:
                body = r.read()
                return r.status, r.headers, body
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def api(self, path, body=None, method=None, ctype="application/json"):
        data = None if body is None and method != "POST" else (json.dumps(body or {}).encode() if ctype == "application/json"
                                                                  else str(body or "").encode())
        req = urllib.request.Request(self.base + path, data=data, method=method or ("POST" if data is not None else "GET"),
                                     headers={"Content-Type": ctype} if data is not None else {})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, raw

    def store(self):
        return Store(self.db)


def _serve(tmp_path, *, lock=True, checker=None):
    db = tmp_path / "state" / "hunt.db"
    db.parent.mkdir()
    store = Store(db)
    ids = [_add(store, 1, "Sound Designer", 7), _add(store, 2, "Audio Engineer", 9), _add(store, 3, "Tools Programmer", 5)]
    store.close()
    lock_path = str(tmp_path / "job-hunt.lock") if lock else None
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(db, [tmp_path / "state"], lock_path=lock_path,
                                                                 letter_checker=checker,
                                                                 drafts_dir=tmp_path / "state" / "drafts"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, Site(f"http://127.0.0.1:{server.server_port}", db, tmp_path, ids)


@pytest.fixture
def site(tmp_path):
    server, s = _serve(tmp_path)
    yield s
    server.shutdown()


@pytest.fixture
def no_lock_site(tmp_path):
    server, s = _serve(tmp_path, lock=False)
    yield s
    server.shutdown()


def _job_folder(site):
    folder = site.tmp / "state" / "drafts" / "001 - Acme - Sound Designer"
    folder.mkdir(parents=True)
    return folder


def _with_letter(site, pid=None):
    folder = _job_folder(site)
    letter = folder / "Cover Letter - Acme.md"
    letter.write_text(FRONT + LETTER + FOOT, encoding="utf-8", newline="\n")
    s = site.store()
    s.set_draft_folder(pid or site.ids[0], str(folder))
    s.close()
    return folder, letter


def _real_adapted(folder):
    """A real saved draft's adapted.json (the cv_edit fixtures)."""
    from tests.test_cv_edit import _adapted_dict, _master, _supplemental, _write
    _write(folder, _master(), _adapted_dict(), _supplemental())


def _with_cv(site, pid=None, *, adapted=False, pdf=False):
    folder = _job_folder(site) if not (site.tmp / "state" / "drafts").exists() else next((site.tmp / "state" / "drafts").iterdir())
    docx = folder / "Jamie Rivera CV - Audio.docx"
    docx.write_text("docx")
    (folder / "Jamie Rivera CV - Audio.warnings.log").write_text("warn")
    if adapted:
        _real_adapted(folder)
    s = site.store()
    s.save_draft(pid or site.ids[0], state="done", now=NOW, docx_path=str(docx))
    s.set_draft_folder(pid or site.ids[0], str(folder))
    if pdf:
        (folder / "Jamie Rivera CV - Audio.pdf").write_bytes(b"%PDF-1.4 fake")
        s.save_pdf(pid or site.ids[0], pdf_path=str(folder / "Jamie Rivera CV - Audio.pdf"), pages=2, now=NOW)
    s.close()
    return folder, docx


# --- the list ----------------------------------------------------------------------------------------------------------

def test_the_list_is_sorted_by_score_and_counts_every_tab(site):
    a, b, c = site.ids
    code, data = site.api("/api/jobs?tab=review")
    assert code == 200 and data["tab"] == "review"
    assert [j["title"] for j in data["jobs"]] == ["Audio Engineer", "Sound Designer", "Tools Programmer"]
    assert data["counts"] == {"review": 3, "applied": 0, "skipped": 0, "all": 3} and data["starred"] == 0
    site.api(f"/api/jobs/{a}/label", {"label": "applied"})
    site.api(f"/api/jobs/{c}/label", {"label": "skipped"})
    code, data = site.api("/api/jobs?tab=review")
    assert data["counts"] == {"review": 1, "applied": 1, "skipped": 1, "all": 3}
    assert [j["id"] for j in site.api("/api/jobs?tab=applied")[1]["jobs"]] == [a]
    assert [j["id"] for j in site.api("/api/jobs?tab=all")[1]["jobs"]] == [b, a, c]


def test_to_review_shows_starred_jobs_first_by_score_then_the_rest(site):
    a, b, c = site.ids   # scores 7, 9, 5
    site.api(f"/api/jobs/{c}/star", {"starred": True})
    site.api(f"/api/jobs/{a}/star", {"starred": True})
    _, data = site.api("/api/jobs?tab=review")
    assert [j["id"] for j in data["jobs"]] == [a, c, b]   # starred (7, 5), then the unstarred 9
    assert [j["starred"] for j in data["jobs"]] == [True, True, False] and data["starred"] == 2
    _, every = site.api("/api/jobs?tab=all")   # other tabs keep the plain order; the star is only a marker
    assert [j["id"] for j in every["jobs"]] == [b, a, c]
    assert {j["id"]: j["starred"] for j in every["jobs"]} == {a: True, b: False, c: True}


def test_the_scorers_favorite_is_a_marker_only_and_never_pins(tmp_path):
    server, s = _serve(tmp_path)
    try:
        store = s.store()
        store.conn.execute("UPDATE scores SET favorite = 1 WHERE posting_id = ?", (s.ids[2],))
        store.conn.commit()
        store.close()
        _, data = s.api("/api/jobs?tab=review")
        assert [j["id"] for j in data["jobs"]] == [s.ids[1], s.ids[0], s.ids[2]]
        assert {j["id"]: j["favorite"] for j in data["jobs"]} == {s.ids[0]: False, s.ids[1]: False, s.ids[2]: True}
        assert all(j["starred"] is False for j in data["jobs"])
    finally:
        server.shutdown()


def test_search_filters_by_title_or_company_and_does_not_change_the_counts(site):
    _, data = site.api("/api/jobs?tab=review&q=audio")
    assert [j["title"] for j in data["jobs"]] == ["Audio Engineer"] and data["counts"]["review"] == 3
    _, data = site.api("/api/jobs?tab=all&q=%25%27%3Bdrop")   # LIKE wildcards and quotes are just text
    assert data["jobs"] == []


def test_a_skipped_job_lists_its_reason(site):
    a = site.ids[0]
    site.api(f"/api/jobs/{a}/label", {"label": "skipped", "reasons": ["pay", "bogus", "dead"], "text": "x" * 600})
    _, data = site.api("/api/jobs?tab=skipped")
    assert data["jobs"][0]["reason"] == "Posting expired or dead link; Pay too low; " + "x" * 500


# --- labels, undo, stars -----------------------------------------------------------------------------------------------

def test_label_returns_a_token_and_undo_with_that_token_puts_it_back(site):
    a = site.ids[0]
    code, out = site.api(f"/api/jobs/{a}/label", {"label": "applied"})
    assert code == 200 and out["ok"] and isinstance(out["token"], int)
    s = site.store()
    assert s.status_of(a) == "applied"
    s.close()
    code, undone = site.api(f"/api/jobs/{a}/undo", {"token": out["token"]})
    assert code == 200 and undone["ok"]
    s = site.store()
    assert s.status_of(a) == "new" and s.label_token(a) is None
    s.close()


def test_undo_with_a_stale_token_does_nothing(site):
    a = site.ids[0]
    _, first = site.api(f"/api/jobs/{a}/label", {"label": "applied"})
    site.api(f"/api/jobs/{a}/undo", {"token": first["token"]})
    _, second = site.api(f"/api/jobs/{a}/label", {"label": "skipped"})
    code, out = site.api(f"/api/jobs/{a}/undo", {"token": first["token"]})   # the first label's token
    assert code == 200 and out["ok"] is False
    s = site.store()
    assert s.status_of(a) == "skipped"
    s.close()
    assert site.api(f"/api/jobs/{a}/undo", {})[0] == 400   # no token at all


def test_marking_twice_is_reported_and_changes_nothing(site):
    a = site.ids[0]
    site.api(f"/api/jobs/{a}/label", {"label": "applied"})
    code, out = site.api(f"/api/jobs/{a}/label", {"label": "skipped"})
    assert code == 200 and out["ok"] is False and "Already" in out["notice"]
    s = site.store()
    assert s.status_of(a) == "applied"
    s.close()


def test_other_reason_saves_the_text_and_the_reason_chips_save_their_codes(site):
    a, b, _ = site.ids
    site.api(f"/api/jobs/{a}/label", {"label": "skipped", "reasons": ["other"], "text": "Wants Unity"})
    site.api(f"/api/jobs/{b}/label", {"label": "skipped", "reasons": ["location"]})
    s = site.store()
    assert json.loads(s.row(a)["label_reason"]) == {"reasons": ["other"], "text": "Wants Unity"}
    assert json.loads(s.row(b)["label_reason"]) == {"reasons": ["location"], "text": ""}
    s.close()


def test_an_unknown_label_and_an_unknown_job_are_refused(site):
    assert site.api(f"/api/jobs/{site.ids[0]}/label", {"label": "deleted"})[0] == 400
    assert site.api("/api/jobs/999/label", {"label": "applied"})[0] == 404
    assert site.api("/api/jobs/abc/label", {"label": "applied"})[0] == 404


def test_a_post_that_isnt_json_is_refused_so_another_web_page_cant_press_the_buttons(site):
    a = site.ids[0]
    assert site.api(f"/api/jobs/{a}/label", "label=applied", ctype="application/x-www-form-urlencoded")[0] == 415
    assert site.api(f"/api/jobs/{a}/label", "label=applied", ctype="text/plain")[0] == 415
    s = site.store()
    assert s.status_of(a) == "new"
    s.close()


def test_star_set_toggle_and_it_survives_applied_and_undo(site):
    a = site.ids[0]
    assert site.api(f"/api/jobs/{a}/star", {})[1]["starred"] is True   # no value: toggle
    assert site.api(f"/api/jobs/{a}/star", {})[1]["starred"] is False
    assert site.api(f"/api/jobs/{a}/star", {"starred": True})[1]["starred"] is True
    assert site.api(f"/api/jobs/{a}/star", {"starred": True})[1]["starred"] is True   # idempotent
    _, label = site.api(f"/api/jobs/{a}/label", {"label": "applied"})
    assert site.api(f"/api/jobs/{a}")[1]["starred"] is True
    assert site.api("/api/jobs?tab=applied")[1]["jobs"][0]["starred"] is True
    site.api(f"/api/jobs/{a}/undo", {"token": label["token"]})
    assert site.api(f"/api/jobs/{a}")[1]["starred"] is True


# --- the job, its actions and live status ------------------------------------------------------------------------------

def test_the_detail_carries_what_the_page_shows(site):
    a = site.ids[0]
    code, job = site.api(f"/api/jobs/{a}")
    assert code == 200
    assert (job["title"], job["company"], job["score"], job["why"], job["flags"]) == ("Sound Designer", "Acme", 7, "why", ["remote"])
    assert job["description"] == "Wwise <b>x</b>" and job["url"] == "https://a.test/1"
    assert job["label"] is None and job["token"] is None and job["files"] == {"cv": False, "pdf": False, "cover": False}
    assert job["cv"]["state"] == "none" and job["cv"]["editable"] is False and job["actions"] == []


def test_queue_puts_the_action_in_the_bot_queue_once(site):
    a = site.ids[0]
    assert site.api(f"/api/jobs/{a}/queue", {"action": "draft_cv"})[1]["queued"] is True
    s = site.store()
    assert [(r["action"], r["posting_id"]) for r in s.queued_actions()] == [("draft_cv", a)]
    s.close()
    assert site.api(f"/api/jobs/{a}/queue", {"action": "make_pdf"})[1]["queued"] is True
    assert site.api(f"/api/jobs/{a}/queue", {"action": "vault_commit"})[0] == 400   # bookkeeping isn't a button
    assert site.api(f"/api/jobs/{a}/queue", {"action": "rm -rf"})[0] == 400


def test_status_shows_each_action_its_state_and_a_failure_with_its_error(site):
    a = site.ids[0]
    s = site.store()
    s.queue_action("1", "draft_cv", a, now=NOW)
    s.queue_action("2", "make_pdf", a, now=NOW + timedelta(minutes=1))
    s.queue_action("3", "draft_cover_letter", a, now=NOW + timedelta(minutes=2))
    s.claim_action(2, now=NOW)
    s.finish_action(3, "failed", "banned phrase: x", now=NOW)
    s.queue_action("4", "vault_commit", a, now=NOW, payload="x")
    s.close()
    code, st = site.api(f"/api/jobs/{a}/status")
    assert code == 200 and st["busy"] is True
    by_action = {x["action"]: x for x in st["actions"]}
    assert set(by_action) == {"draft_cv", "make_pdf", "draft_cover_letter"}   # no bookkeeping row
    assert (by_action["draft_cv"]["state"], by_action["make_pdf"]["state"]) == ("queued", "running")
    assert by_action["draft_cover_letter"]["state"] == "failed" and by_action["draft_cover_letter"]["error"] == "banned phrase: x"
    assert by_action["draft_cv"]["label"] == "Draft CV"


def test_status_is_not_busy_when_everything_finished_and_lists_the_files_that_now_exist(site):
    a = site.ids[0]
    s = site.store()
    s.queue_action("1", "draft_cv", a, now=NOW)
    s.close()
    assert site.api(f"/api/jobs/{a}/status")[1]["files"] == {"cv": False, "pdf": False, "cover": False}
    _with_cv(site, pdf=True)
    s = site.store()
    s.finish_action(1, "done", None, now=NOW)
    s.close()
    _, st = site.api(f"/api/jobs/{a}/status")
    assert st["busy"] is False and st["files"] == {"cv": True, "pdf": True, "cover": False}


def test_a_failed_cv_draft_shows_the_drafts_own_error_too(site):
    a = site.ids[0]
    s = site.store()
    s.save_draft(a, state="failed", now=NOW, error="validation errors")
    s.close()
    _, job = site.api(f"/api/jobs/{a}")
    assert job["cv"]["state"] == "failed" and job["cv"]["error"] == "validation errors"


# --- the job's folder name, for the PC's "Open folder" link --------------------------------------------------------------

def test_a_done_draft_gives_its_folder_name_only_never_the_server_path(site):
    a = site.ids[0]
    assert site.api(f"/api/jobs/{a}")[1]["folder"] is None          # no draft yet
    _with_cv(site)
    folder = site.api(f"/api/jobs/{a}")[1]["folder"]
    assert folder == "001 - Acme - Sound Designer" and "/" not in folder and "\\" not in folder


def test_the_folder_name_is_none_when_the_folder_is_missing_or_outside_the_roots(site):
    a, b = site.ids[0], site.ids[1]
    s = site.store()
    s.set_draft_folder(a, str(site.tmp / "state" / "drafts" / "002 - gone"))          # inside a root, but missing
    outside = site.tmp / "elsewhere" / "003 - Acme - Outside"
    outside.mkdir(parents=True)
    s.set_draft_folder(b, str(outside))                                               # exists, but not in a root
    s.close()
    assert site.api(f"/api/jobs/{a}")[1]["folder"] is None
    assert site.api(f"/api/jobs/{b}")[1]["folder"] is None


def test_the_folder_name_is_none_unless_the_folder_sits_directly_in_the_drafts_dir(site):
    # Dexter #4 / Miguel G7: the PC mirrors only the drafts dir's children, so any other folder would be a dead link.
    a, b = site.ids[0], site.ids[1]
    elsewhere = site.tmp / "state" / "other" / "002 - Acme - Elsewhere"
    elsewhere.mkdir(parents=True)
    drafts = site.tmp / "state" / "drafts"
    drafts.mkdir(parents=True)
    s = site.store()
    s.set_draft_folder(a, str(elsewhere))           # inside an allowed root, but not in the drafts dir
    s.set_draft_folder(b, str(drafts))              # the drafts dir itself
    s.close()
    assert site.api(f"/api/jobs/{a}")[1]["folder"] is None
    assert site.api(f"/api/jobs/{b}")[1]["folder"] is None


def test_without_a_drafts_dir_no_folder_name_is_given(tmp_path):
    from src.job_hunt.dashboard import _folder_name
    folder = tmp_path / "drafts" / "001 - Acme - Sound Designer"
    folder.mkdir(parents=True)
    row = {"draft_folder": str(folder), "docx_path": None}
    assert _folder_name(row, [tmp_path], tmp_path / "drafts") == "001 - Acme - Sound Designer"
    assert _folder_name(row, [tmp_path], None) is None
    assert _folder_name(row, [tmp_path / "elsewhere"], tmp_path / "drafts") is None   # drafts dir outside the roots


def test_the_dashboard_command_serves_with_the_vaults_drafts_dir(tmp_path, monkeypatch):
    import src.job_hunt.dashboard as dashboard
    from src.job_hunt.cli import dashboard_cmd
    seen = {}
    monkeypatch.setenv("JOB_HUNT_VAULT_ROOT", str(tmp_path))
    monkeypatch.setattr(dashboard, "serve", lambda *a, **kw: seen.update(kw))
    root = Path(__file__).resolve().parents[2]
    dashboard_cmd(host="127.0.0.1", port=8090, config=root / "config" / "job_hunt" / "hunt.example.yaml")
    assert seen["drafts_dir"] == tmp_path / "Job Hunt" / "CV drafts"


def test_a_file_in_place_of_the_folder_gives_no_folder_name(site):
    a = site.ids[0]
    drafts = site.tmp / "state" / "drafts"
    drafts.mkdir(parents=True)
    (drafts / "004 - a file").write_text("x")
    s = site.store()
    s.set_draft_folder(a, str(drafts / "004 - a file"))
    s.close()
    assert site.api(f"/api/jobs/{a}")[1]["folder"] is None


# --- the PDF inside the page ---------------------------------------------------------------------------------------------

def test_the_pdf_is_served_inline_for_the_iframe(site):
    a = site.ids[0]
    _with_cv(site, pdf=True)
    code, headers, body = site.get(f"/pdf/{a}")
    assert code == 200 and body == b"%PDF-1.4 fake"
    assert headers["Content-Type"] == "application/pdf" and headers["Content-Disposition"].startswith("inline")
    assert headers["X-Content-Type-Options"] == "nosniff"


def test_the_pdf_is_404_when_missing_unknown_or_outside_the_allowed_roots(site):
    a = site.ids[0]
    assert site.get(f"/pdf/{a}")[0] == 404 and site.get("/pdf/999")[0] == 404 and site.get("/pdf/abc")[0] == 404
    outside = site.tmp / "secret.pdf"
    outside.write_bytes(b"%PDF secret")
    s = site.store()
    s.save_draft(a, state="done", now=NOW, docx_path=str(site.tmp / "state" / "x.docx"))
    s.save_pdf(a, pdf_path=str(outside), pages=1, now=NOW)
    s.close()
    assert site.get(f"/pdf/{a}")[0] == 404   # in the database, but not inside a root: never served


def test_a_docx_without_a_pdf_is_reported_so_the_tab_can_offer_make_pdf(site):
    a = site.ids[0]
    _with_cv(site)
    _, job = site.api(f"/api/jobs/{a}")
    assert job["cv"]["state"] == "done" and job["cv"]["docx"] is True and job["cv"]["pdf"] is False
    assert site.get(f"/pdf/{a}")[0] == 404


def test_a_draft_with_adapted_json_is_editable_and_one_without_is_not(site):
    a = site.ids[0]
    _with_cv(site)
    assert site.api(f"/api/jobs/{a}")[1]["cv"]["editable"] is False
    folder = next((site.tmp / "state" / "drafts").iterdir())
    (folder / "adapted.json").write_text("{}")   # there, but not a saved draft: not editable
    assert site.api(f"/api/jobs/{a}")[1]["cv"]["editable"] is False
    _real_adapted(folder)
    assert site.api(f"/api/jobs/{a}")[1]["cv"]["editable"] is True


# --- the cover letter -----------------------------------------------------------------------------------------------------

def test_the_letter_is_read_without_its_frontmatter_and_footer(site):
    a = site.ids[0]
    assert site.api(f"/api/jobs/{a}/letter")[1]["exists"] is False
    _with_letter(site)
    code, out = site.api(f"/api/jobs/{a}/letter")
    assert code == 200 and out["exists"] and out["text"] == LETTER and len(out["sha"]) == 64


def test_save_writes_the_text_back_keeping_frontmatter_and_footer_and_queues_the_commit(site):
    a = site.ids[0]
    _, letter = _with_letter(site)
    _, opened = site.api(f"/api/jobs/{a}/letter")
    code, out = site.api(f"/api/jobs/{a}/letter", {"text": "Hi Acme team,\n\nNew words.", "sha": opened["sha"]})
    assert code == 200 and out["ok"] and out["sha"] != opened["sha"]
    assert letter.read_text(encoding="utf-8") == FRONT + "Hi Acme team,\n\nNew words." + FOOT
    s = site.store()
    commits = [(r["action"], r["payload"]) for r in s.queued_actions()]
    s.close()
    assert commits == [("vault_commit", "saved the cover letter")]
    assert [p.name for p in letter.parent.iterdir()] == [letter.name]   # no temp file left


def test_save_shows_the_checks_but_never_blocks(tmp_path):
    def checker(text, row):
        return {"errors": ["banned phrase: synergy"], "warnings": ["semicolon: use a period"], "words": 3}

    server, s = _serve(tmp_path, checker=checker)
    try:
        _, letter = _with_letter(s)
        sha = s.api(f"/api/jobs/{s.ids[0]}/letter")[1]["sha"]
        code, out = s.api(f"/api/jobs/{s.ids[0]}/letter", {"text": "Hi; synergy now", "sha": sha})
        assert code == 200 and out["ok"] is True
        assert out["errors"] == ["banned phrase: synergy"] and out["warnings"] == ["semicolon: use a period"]
        assert "synergy now" in letter.read_text(encoding="utf-8")   # saved anyway
        assert s.api(f"/api/jobs/{s.ids[0]}/letter")[1]["errors"] == ["banned phrase: synergy"]
    finally:
        server.shutdown()


def test_save_over_a_letter_that_changed_on_disk_is_refused(site):
    a = site.ids[0]
    _, letter = _with_letter(site)
    _, opened = site.api(f"/api/jobs/{a}/letter")
    letter.write_text(letter.read_text(encoding="utf-8").replace("Hi Acme", "Hello Acme"), encoding="utf-8")
    code, out = site.api(f"/api/jobs/{a}/letter", {"text": "mine", "sha": opened["sha"]})
    assert code == 409 and "changed" in out["error"]
    assert "Hello Acme" in letter.read_text(encoding="utf-8")


def test_save_without_a_letter_file_is_a_404(site):
    assert site.api(f"/api/jobs/{site.ids[0]}/letter", {"text": "x", "sha": "0" * 64})[0] == 404


def test_vault_writes_wait_for_the_job_hunt_lock_and_say_so_when_its_held(site):
    a = site.ids[0]
    _, letter = _with_letter(site)
    before = letter.read_bytes()
    sha = site.api(f"/api/jobs/{a}/letter")[1]["sha"]
    with vault_lock(site.lock):   # a run is writing the vault
        code, out = site.api(f"/api/jobs/{a}/letter", {"text": "mine", "sha": sha})
    assert code == 503 and "try again" in out["error"].lower()
    assert letter.read_bytes() == before
    assert site.api(f"/api/jobs/{a}/letter", {"text": "mine", "sha": sha})[0] == 200   # free again


def test_without_the_lock_configured_the_dashboard_will_not_write_the_vault(no_lock_site):
    a = no_lock_site.ids[0]
    _, letter = _with_letter(no_lock_site)
    before = letter.read_bytes()
    code, out = no_lock_site.api(f"/api/jobs/{a}/letter", {"text": "mine", "sha": "0" * 64})
    assert code == 503 and "JOB_HUNT_LOCK" in out["error"]
    assert letter.read_bytes() == before
    assert no_lock_site.api(f"/api/jobs/{a}/letter/redraft", {"confirm": True})[0] == 503
    assert letter.exists()
    # labels and stars are database writes and still work
    assert no_lock_site.api(f"/api/jobs/{a}/star", {})[0] == 200


def test_redraft_moves_the_letter_into_versions_then_queues_a_new_one(site):
    a = site.ids[0]
    folder, letter = _with_letter(site)
    code, out = site.api(f"/api/jobs/{a}/letter/redraft", {"confirm": True})
    assert code == 200 and out["ok"]
    assert not letter.exists()
    kept = folder / ".versions" / "Cover Letter - Acme.1.md"
    assert kept.read_text(encoding="utf-8") == FRONT + LETTER + FOOT   # nothing lost
    s = site.store()
    queue = [(r["action"], r["payload"]) for r in s.queued_actions()]
    s.close()
    assert queue == [("draft_cover_letter", None), ("vault_commit", "moved the cover letter to .versions and asked for a new one")]


def test_redraft_needs_confirmation_a_letter_and_no_draft_already_running(site):
    a = site.ids[0]
    assert site.api(f"/api/jobs/{a}/letter/redraft", {"confirm": True})[0] == 404   # nothing to redraft
    folder, letter = _with_letter(site)
    assert site.api(f"/api/jobs/{a}/letter/redraft", {})[0] == 400
    assert letter.exists()
    s = site.store()
    s.queue_action("w", "draft_cover_letter", a, now=NOW)
    s.close()
    assert site.api(f"/api/jobs/{a}/letter/redraft", {"confirm": True})[0] == 409
    assert letter.exists() and not (folder / ".versions").exists()


# --- redraft a CV draft that has no adapted.json ----------------------------------------------------------------------------

def test_redraft_to_edit_moves_the_old_draft_aside_and_queues_a_fresh_one(site):
    a = site.ids[0]
    folder, docx = _with_cv(site, pdf=True)
    (folder / "Cover Letter - Acme.md").write_text("letter")
    code, out = site.api(f"/api/jobs/{a}/cv/redraft", {"confirm": True})
    assert code == 200 and out["ok"]
    assert sorted(p.name for p in folder.iterdir() if p.is_file()) == ["Cover Letter - Acme.md"]   # the letter stays
    kept = sorted(p.name for p in (folder / ".versions").iterdir())
    assert kept == ["Jamie Rivera CV - Audio.1.docx", "Jamie Rivera CV - Audio.1.pdf", "Jamie Rivera CV - Audio.warnings.1.log"]
    assert (folder / ".versions" / "Jamie Rivera CV - Audio.1.docx").read_text() == "docx"
    s = site.store()
    queue = [(r["action"], r["payload"]) for r in s.queued_actions()]
    assert queue[0] == ("draft_cv", None) and queue[1][0] == "vault_commit" and "CV" in queue[1][1]
    assert s.row(a)["draft_folder"] == str(folder)   # the new draft joins the same job folder
    s.close()


def test_redraft_to_edit_remembers_the_old_folder_when_none_was_stored(site):
    a = site.ids[0]
    folder, docx = _with_cv(site)
    s = site.store()
    s.conn.execute("UPDATE postings SET draft_folder = '' WHERE id = ?", (a,))
    s.conn.commit()
    s.close()
    assert site.api(f"/api/jobs/{a}/cv/redraft", {"confirm": True})[0] == 200
    s = site.store()
    assert s.row(a)["draft_folder"] == str(folder)
    s.close()


def test_redraft_to_edit_refuses_without_confirmation_or_when_the_draft_is_already_editable(site):
    a = site.ids[0]
    folder, docx = _with_cv(site, adapted=True)
    assert site.api(f"/api/jobs/{a}/cv/redraft", {})[0] == 400
    code, out = site.api(f"/api/jobs/{a}/cv/redraft", {"confirm": True})
    assert code == 409 and "editable" in out["error"]
    assert docx.exists() and not (folder / ".versions").exists()


def test_redraft_to_edit_refuses_with_no_draft_or_one_already_queued(site):
    a = site.ids[0]
    assert site.api(f"/api/jobs/{a}/cv/redraft", {"confirm": True})[0] == 404
    folder, docx = _with_cv(site)
    s = site.store()
    s.queue_action("w", "draft_cv", a, now=NOW)
    s.close()
    assert site.api(f"/api/jobs/{a}/cv/redraft", {"confirm": True})[0] == 409
    assert docx.exists()


# --- the page and the old links --------------------------------------------------------------------------------------------

def test_the_page_is_one_html_document_with_inline_script(site):
    code, headers, body = site.get("/")
    text = body.decode()
    assert code == 200 and headers["Content-Type"].startswith("text/html")
    assert text.count("<script") == 1 and "/api/jobs" in text and "location.hash" in text
    assert site.get("/?tab=applied")[0] == 200   # an old bookmark still opens the page


def test_the_page_links_the_job_folder_through_the_pcs_jobhunt_handler_with_the_name_url_encoded(site):
    code, headers, body = site.get("/")
    text = body.decode()
    assert "Open folder" in text
    assert "jobhunt://open/${esc(encodeURIComponent(j.folder))}" in text and "if(j.folder)" in text
    assert "navigate-to" not in headers["Content-Security-Policy"]   # the CSP leaves a link's navigation alone


def test_an_old_job_link_opens_the_page_on_that_job(site):
    a = site.ids[0]

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kw):
            return None

    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.build_opener(NoRedirect).open(f"{site.base}/job/{a}")
    assert e.value.code == 303 and e.value.headers["Location"] == f"/#job={a}"


def test_unknown_routes_are_404(site):
    for path in ("/nope", "/api/nope", "/api/jobs/999", "/api/jobs/abc/status", "/api/jobs/1/nope"):
        assert site.get(path)[0] == 404


def test_a_scorer_favorite_under_score_4_still_shows_in_to_review_unpinned(tmp_path):
    server, s = _serve(tmp_path)
    try:
        store = s.store()
        low = _add(store, 9, "Low Favorite", 3, favorite=1)
        _add(store, 10, "Low Plain", 3)   # score 3, not a favorite: stays hidden
        store.close()
        _, data = s.api("/api/jobs?tab=review")
        titles = [j["title"] for j in data["jobs"]]
        assert "Low Favorite" in titles and "Low Plain" not in titles
        assert titles[-1] == "Low Favorite" and data["starred"] == 0   # sorted by score, not pinned
        assert data["counts"]["review"] == 4 and data["counts"]["all"] == 4
        assert s.api(f"/api/jobs/{low}")[1]["favorite"] is True
    finally:
        server.shutdown()

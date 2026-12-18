"""Fixes from the review of PR #36 (Dexter D#, Miguel M-): each test fails without its fix."""

import hashlib
import http.client
import json
import logging
import sqlite3
import threading
import urllib.error
import urllib.request
from datetime import timedelta

import pytest

from src.job_hunt import vault_edit
from src.job_hunt.dashboard import host_allowed
from src.job_hunt.store import Store
from src.job_hunt.telegram_bot import run_queue
from tests.job_hunt.test_bot import FakeApi, _ctx
from tests.job_hunt.test_dashboard_api import (
    FOOT, FRONT, LETTER, NOW, _add, _serve, _with_cv, _with_letter, site,  # noqa: F401  (site is a fixture)
)


def _raw(site, method, path, *, host=None, body=None, headers=None):
    """A request with full control over the Host header and the body (urllib sets both for you)."""
    port = int(site.base.rsplit(":", 1)[1])
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    conn.putheader("Host", host if host is not None else f"127.0.0.1:{port}")
    for k, v in (headers or {}).items():
        conn.putheader(k, v)
    if body is not None:
        conn.putheader("Content-Length", str(len(body)))
    conn.endheaders(body)
    resp = conn.getresponse()
    data = resp.read()
    out = (resp.status, dict(resp.getheaders()), data)
    conn.close()
    return out


# --- D1 / M-B1: the old form routes are gone ----------------------------------------------------------------------------

@pytest.mark.parametrize("action", ["applied", "skipped", "undo", "draft_cv", "draft_cover_letter", "make_pdf"])
@pytest.mark.parametrize("ctype", ["application/x-www-form-urlencoded", None])
def test_a_form_post_to_the_old_routes_is_refused_and_changes_nothing(site, action, ctype):
    a = site.ids[0]
    s = site.store()
    s.label_if_new(site.ids[1], "applied", origin="telegram", now=NOW)   # something for a stray undo to remove
    s.close()
    headers = {"Content-Type": ctype} if ctype else {}
    code, _, _ = _raw(site, "POST", f"/job/{a}/{action}", body=b"text=x&reason=pay", headers=headers)
    assert code in (404, 405)
    s = site.store()
    assert s.queued_actions() == [] and s.status_of(a) == "new" and s.status_of(site.ids[1]) == "applied"
    s.close()


# --- D2: a redraft the work pass refuses never leaves state=done with no files -------------------------------------------

def test_redraft_to_edit_never_leaves_a_done_draft_with_missing_files(site):
    a = site.ids[0]
    folder, docx = _with_cv(site, pdf=True)
    s = site.store()
    s.record_spend(ts=NOW, run_id="x", model="claude-haiku-5-5", label="l", input_tokens=1, output_tokens=1, cost_usd=55.0)
    s.close()
    assert site.api(f"/api/jobs/{a}/cv/redraft", {"confirm": True})[0] == 200
    _, job = site.api(f"/api/jobs/{a}")
    assert job["cv"]["state"] == "failed" and job["cv"]["docx"] is False and "redraft" in job["cv"]["error"]
    s = site.store()
    row = s.row(a)
    assert (row["draft_state"], row["docx_path"], row["pdf_path"]) == ("failed", None, None)
    run_queue(_ctx(s, FakeApi(), drafter=lambda r: None))   # the soft cap refuses
    assert s.row(a)["draft_state"] == "failed"
    s.close()
    _, job = site.api(f"/api/jobs/{a}")
    assert job["cv"]["state"] == "failed" and any(x["state"] == "failed" and "soft cap" in x["error"] for x in job["actions"])
    assert (folder / ".versions" / "Jamie Rivera CV - Audio.1.docx").exists()
    assert site.api(f"/api/jobs/{a}/queue", {"action": "draft_cv"})[1]["queued"] is True   # the page's retry button works


def test_a_database_failure_during_a_redraft_puts_the_files_back_and_answers_json(site, monkeypatch):
    a = site.ids[0]
    folder, docx = _with_cv(site, pdf=True)
    _, letter = (folder, folder / "Cover Letter - Acme.md")
    letter.write_text(FRONT + LETTER + FOOT, encoding="utf-8", newline="\n")
    real = Store._insert_action

    def boom(self, *a, **k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Store, "_insert_action", boom)
    code, out = site.api(f"/api/jobs/{a}/cv/redraft", {"confirm": True})
    assert code == 503 and "database" in out["error"].lower()
    code, out = site.api(f"/api/jobs/{a}/letter/redraft", {"confirm": True})
    assert code == 503 and "database" in out["error"].lower()
    monkeypatch.setattr(Store, "_insert_action", real)
    assert docx.exists() and (folder / "Jamie Rivera CV - Audio.pdf").exists() and letter.exists()
    assert not (folder / ".versions").exists() or not any((folder / ".versions").iterdir())
    s = site.store()
    assert s.queued_actions() == [] and s.row(a)["draft_state"] == "done" and s.row(a)["docx_path"] == str(docx)
    s.close()


def test_a_database_failure_while_saving_a_letter_changes_nothing_and_answers_json(site, monkeypatch):
    a = site.ids[0]
    _, letter = _with_letter(site)
    before = letter.read_bytes()
    _, opened = site.api(f"/api/jobs/{a}/letter")

    def boom(self, *a, **k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Store, "_insert_action", boom)
    code, out = site.api(f"/api/jobs/{a}/letter", {"text": "mine", "sha": opened["sha"]})
    assert code == 503 and "database" in out["error"].lower() and letter.read_bytes() == before


def test_a_read_that_hits_a_database_error_answers_json_not_a_dropped_connection(site, monkeypatch):
    def boom(*a, **k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("src.job_hunt.dashboard.list_payload", boom)
    code, out = site.api("/api/jobs")
    assert code == 503 and "error" in out


def test_a_file_error_does_not_claim_nothing_was_changed(site, monkeypatch):
    a = site.ids[0]
    _, letter = _with_letter(site)
    _, opened = site.api(f"/api/jobs/{a}/letter")

    def boom(*a, **k):
        raise OSError("disk gone")

    monkeypatch.setattr("src.job_hunt.dashboard.vault_edit.save_letter", boom)
    code, out = site.api(f"/api/jobs/{a}/letter", {"text": "mine", "sha": opened["sha"]})
    assert code == 500 and "nothing was changed" not in out["error"] and "OSError" in out["error"]


# --- D6: jobs the store would refuse to label don't sit in To review ------------------------------------------------------

def test_an_expired_match_is_only_in_all_and_the_page_can_say_why_it_cant_be_marked(site):
    a, b, c = site.ids
    s = site.store()
    s.set_status(c, "expired", origin="db", now=NOW)
    s.close()
    _, review = site.api("/api/jobs?tab=review")
    assert c not in [j["id"] for j in review["jobs"]] and review["counts"]["review"] == 2
    _, every = site.api("/api/jobs?tab=all")
    assert c in [j["id"] for j in every["jobs"]] and every["counts"]["all"] == 3
    assert site.api(f"/api/jobs/{c}")[1]["status"] == "expired"


# --- D7 / M-I1: Host header and framing -----------------------------------------------------------------------------------

@pytest.mark.parametrize("host,ok", [("localhost", True), ("localhost:8090", True), ("127.0.0.1:8090", True), ("127.0.0.1", True),
                                     ("[::1]", True), ("[::1]:8090", True), ("LOCALHOST:1", True), ("evil.example:8090", False),
                                     ("localhost.evil.example", False), ("127.0.0.1.evil.test", False), ("", False),
                                     (None, False), ("[::1", False), ("localhost:abc", False), ("10.0.0.5:8090", False)])
def test_host_allowed(host, ok):
    assert host_allowed(host) is ok


def test_a_request_with_a_foreign_host_is_refused_on_get_and_post(site):
    a = site.ids[0]
    assert _raw(site, "GET", "/api/jobs", host="evil.example:8090")[0] == 421
    assert _raw(site, "GET", "/", host="evil.example:8090")[0] == 421
    assert _raw(site, "GET", f"/pdf/{a}", host="evil.example:8090")[0] == 421
    code, _, _ = _raw(site, "POST", f"/api/jobs/{a}/star", host="evil.example:8090", body=b'{"starred": true}',
                      headers={"Content-Type": "application/json"})
    assert code == 421
    s = site.store()
    assert s.is_starred(a) is False
    s.close()
    port = site.base.rsplit(":", 1)[1]
    assert _raw(site, "GET", "/api/jobs", host=f"localhost:{port}")[0] == 200


def test_the_page_cant_be_framed_and_scripts_stay_on_the_page(site):
    _, headers, _ = _raw(site, "GET", "/")
    csp = headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "object-src 'self'" in csp
    assert headers["X-Frame-Options"] == "DENY"
    assert "https:" not in csp and "*" not in csp


def test_the_pdf_can_be_framed_by_the_page_but_not_by_others(site):
    a = site.ids[0]
    _with_cv(site, pdf=True)
    _, headers, _ = _raw(site, "GET", f"/pdf/{a}")
    assert headers["X-Frame-Options"] == "SAMEORIGIN" and "frame-ancestors 'self'" in headers["Content-Security-Policy"]
    assert _raw(site, "GET", "/api/jobs")[1]["X-Content-Type-Options"] == "nosniff"


# --- M-I3 / D12: sha is required, and text and sha come from one read -----------------------------------------------------

def test_saving_a_letter_without_the_sha_is_refused(site):
    a = site.ids[0]
    _, letter = _with_letter(site)
    before = letter.read_bytes()
    assert site.api(f"/api/jobs/{a}/letter", {"text": "mine"})[0] == 400
    assert site.api(f"/api/jobs/{a}/letter", {"text": "mine", "sha": 5})[0] == 400
    assert letter.read_bytes() == before


def test_the_letter_and_its_sha_come_from_one_read_of_the_file(tmp_path, monkeypatch):
    path = tmp_path / "Cover Letter - Acme.md"
    path.write_text(FRONT + LETTER + FOOT, encoding="utf-8", newline="\n")
    reads = []
    real_bytes, real_text = type(path).read_bytes, type(path).read_text
    monkeypatch.setattr(type(path), "read_bytes", lambda self, *a, **k: (reads.append("bytes"), real_bytes(self, *a, **k))[1])
    monkeypatch.setattr(type(path), "read_text", lambda self, *a, **k: (reads.append("text"), real_text(self, *a, **k))[1])
    text, sha = vault_edit.read_letter_and_sha(path)
    assert len(reads) == 1 and text == LETTER and sha == hashlib.sha256(real_bytes(path)).hexdigest()


# --- D10 / M-L4: the duplicate check is atomic ----------------------------------------------------------------------------

def test_a_burst_of_queue_presses_leaves_one_open_action(site):
    a = site.ids[0]
    results = []

    def press():
        results.append(site.api(f"/api/jobs/{a}/queue", {"action": "draft_cv"})[1]["queued"])

    threads = [threading.Thread(target=press) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    s = site.store()
    assert results.count(True) == 1 and len(s.queued_actions()) == 1
    s.close()


def test_queue_if_none_open_is_false_while_one_is_open_and_true_after_it_finishes(tmp_path):
    s = Store(tmp_path / "q.db")
    pid = _add(s, 1, "J")
    assert s.queue_if_none_open("1", "draft_cv", pid, now=NOW) is True
    assert s.queue_if_none_open("2", "draft_cv", pid, now=NOW) is False
    s.finish_action(s.queued_actions()[0]["id"], "failed", "x", now=NOW)
    assert s.queue_if_none_open("3", "draft_cv", pid, now=NOW) is True


# --- D11: two openers migrating the same column ---------------------------------------------------------------------------

def test_adding_a_column_another_process_just_added_is_not_an_error(tmp_path):
    s = Store(tmp_path / "m.db")
    s._add_column("bot_actions", "payload", "TEXT", have=set())   # a snapshot taken before the other opener's ALTER
    assert "payload" in {r[1] for r in s.conn.execute("PRAGMA table_info(bot_actions)")}
    with pytest.raises(sqlite3.OperationalError):
        s._add_column("no_such_table", "c", "TEXT", have=set())   # any other failure still raises


# --- M-L1: ids and Content-Length ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("bad", ["²", "9" * 5000, "99999999999999999999", "1.5", "-1"])
def test_odd_ids_are_a_404_never_a_traceback(site, bad):
    from urllib.parse import quote
    bad = quote(bad)
    assert _raw(site, "GET", f"/api/jobs/{bad}")[0] == 404
    assert _raw(site, "GET", f"/pdf/{bad}")[0] == 404
    assert _raw(site, "GET", f"/dl/{bad}/cv")[0] == 404


@pytest.mark.parametrize("length", ["-5", "abc", "99999999999"])
def test_a_bad_content_length_is_a_400(site, length):
    port = int(site.base.rsplit(":", 1)[1])
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest("POST", f"/api/jobs/{site.ids[0]}/star", skip_host=True)
    conn.putheader("Host", f"127.0.0.1:{port}")
    conn.putheader("Content-Type", "application/json")
    conn.putheader("Content-Length", length)
    conn.endheaders()
    resp = conn.getresponse()
    assert resp.status in (400, 413)
    conn.close()


# --- M-L3: a broken checker is logged -------------------------------------------------------------------------------------

def test_a_checker_that_crashes_is_logged_and_the_page_gets_a_warning(tmp_path, caplog):
    def checker(text, row):
        raise RuntimeError("voice file missing")

    server, s = _serve(tmp_path, checker=checker)
    try:
        _with_letter(s)
        with caplog.at_level(logging.ERROR):
            _, out = s.api(f"/api/jobs/{s.ids[0]}/letter")
        assert out["warnings"] == ["The checks couldn't run."]
        assert any("voice file missing" in (r.exc_text or "") for r in caplog.records)
    finally:
        server.shutdown()


# --- M-L5: the letter splice round trip -------------------------------------------------------------------------------------

from hypothesis import HealthCheck, given, settings, strategies as st  # noqa: E402

_text = st.text(alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\r\x00"), max_size=200)
_rules = st.lists(st.sampled_from(["a", "b c", "---", "\n", "\n---\n", "  ", "ñ"]), max_size=12).map("".join)


@pytest.mark.parametrize("shape", ["full", "frontmatter_only", "footer_only", "bare"])
@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(body=st.one_of(_text, _rules))
def test_what_you_save_is_what_you_read_back(tmp_path_factory, shape, body):
    path = tmp_path_factory.mktemp("rt") / "Cover Letter - X.md"
    path.write_text({"full": FRONT + "old" + FOOT, "frontmatter_only": FRONT + "old\n", "footer_only": "old" + FOOT,
                     "bare": "old\n"}[shape], encoding="utf-8", newline="\n")
    vault_edit.save_letter(path, body)
    assert vault_edit.read_letter(path) == body.strip()
    vault_edit.save_letter(path, vault_edit.read_letter(path))   # a second save changes nothing
    again = path.read_bytes()
    vault_edit.save_letter(path, vault_edit.read_letter(path))
    assert path.read_bytes() == again and vault_edit.read_letter(path) == body.strip()

"""The work pass records WHY an action failed (the dashboard shows it) and ignores the dashboard's bookkeeping action."""

from src.job_hunt.cover_letter import CoverLetterOutcome
from src.job_hunt.drafter import DraftOutcome
from src.job_hunt.telegram_bot import run_queue
from src.pdf_export import PdfExportError
from tests.job_hunt.test_bot import NOW, FakeApi, _ctx, _queue, _store


def _state(store):
    row = store.conn.execute("SELECT state, note FROM bot_actions ORDER BY id DESC").fetchone()
    return row["state"], row["note"]


def test_a_cv_draft_that_fails_is_failed_with_its_error(tmp_path):
    store, (pid,) = _store(tmp_path)
    _queue(store, pid, "draft_cv")
    run_queue(_ctx(store, FakeApi(), drafter=lambda row: DraftOutcome("failed", error="validation errors")))
    assert _state(store) == ("failed", "validation errors")


def test_a_cv_draft_that_works_is_done_with_no_note(tmp_path):
    store, (pid,) = _store(tmp_path)
    docx = tmp_path / "cv.docx"
    docx.write_text("x")
    _queue(store, pid, "draft_cv")
    run_queue(_ctx(store, FakeApi(), drafter=lambda row: DraftOutcome("done", docx_path=str(docx))))
    assert _state(store) == ("done", None)


def test_a_missing_drafter_fails_the_action_with_the_reason(tmp_path):
    store, (pid,) = _store(tmp_path)
    _queue(store, pid, "draft_cv")
    run_queue(_ctx(store, FakeApi(), drafter=None))
    state, note = _state(store)
    assert state == "failed" and "drafter isn't available" in note


def test_a_cover_letter_that_fails_is_failed_with_its_error(tmp_path):
    store, (pid,) = _store(tmp_path)
    _queue(store, pid, "draft_cover_letter")
    run_queue(_ctx(store, FakeApi(), cover_letter=lambda row: CoverLetterOutcome("failed", error="banned phrase: x")))
    assert _state(store) == ("failed", "banned phrase: x")


def test_a_cover_letter_that_works_is_done(tmp_path):
    store, (pid,) = _store(tmp_path)
    _queue(store, pid, "draft_cover_letter")
    run_queue(_ctx(store, FakeApi(), cover_letter=lambda row: CoverLetterOutcome("done", text="Hi")))
    assert _state(store) == ("done", None)


def test_a_pdf_that_fails_is_failed_with_the_reason(tmp_path):
    store, (pid,) = _store(tmp_path)
    docx = tmp_path / "cv.docx"
    docx.write_text("x")
    store.save_draft(pid, state="done", now=NOW, docx_path=str(docx))

    def broken(docx, pdf):
        raise PdfExportError("LibreOffice crashed")

    _queue(store, pid, "make_pdf")
    run_queue(_ctx(store, FakeApi(), converter=broken))
    state, note = _state(store)
    assert state == "failed" and "LibreOffice crashed" in note


def test_a_spend_cap_refusal_fails_the_action(tmp_path):
    store, (pid,) = _store(tmp_path)
    store.record_spend(ts=NOW, run_id="x", model="claude-haiku-5-5", label="l", input_tokens=1, output_tokens=1,
                       cost_usd=55.0)
    _queue(store, pid, "draft_cover_letter")
    run_queue(_ctx(store, FakeApi(), cover_letter=lambda row: CoverLetterOutcome("done", text="Hi")))
    state, note = _state(store)
    assert state == "failed" and "soft cap" in note


def test_a_vault_commit_is_done_and_says_nothing_on_telegram(tmp_path):
    store, (pid,) = _store(tmp_path)
    store.queue_action("v1", "vault_commit", pid, now=NOW, payload="saved the cover letter")
    api = FakeApi()
    assert run_queue(_ctx(store, api)) == 1
    assert api.messages == [] and api.documents == []
    assert _state(store) == ("done", None)


def test_the_pass_writes_the_commit_words_of_the_dashboard_changes_it_finished(tmp_path):
    store, (pid,) = _store(tmp_path)
    note = tmp_path / "commit-message"
    store.queue_action("v1", "vault_commit", pid, now=NOW, payload="saved the cover letter")
    store.queue_action("v2", "vault_commit", pid, now=NOW, payload="saved the cover letter")   # same words twice
    store.queue_action("v3", "vault_commit", pid, now=NOW, payload="moved the old CV draft to .versions")
    run_queue(_ctx(store, FakeApi(), commit_message_path=note))
    assert note.read_text(encoding="utf-8") == "dashboard saved the cover letter; moved the old CV draft to .versions"


def test_no_dashboard_change_means_no_message_file_and_a_stale_one_is_removed(tmp_path):
    store, (pid,) = _store(tmp_path)
    note = tmp_path / "commit-message"
    note.write_text("dashboard left over from a crashed pass", encoding="utf-8")
    store.queue_action("c1", "draft_cover_letter", pid, now=NOW)
    run_queue(_ctx(store, FakeApi(), commit_message_path=note, cover_letter=lambda row: CoverLetterOutcome("done", text="Hi")))
    assert not note.exists()

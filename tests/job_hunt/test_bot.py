"""The Telegram listener: it queues button presses from the owner's chat only, and runs each action once.

The Bot API is faked here: no real Telegram call, no LLM call.
"""

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.job_hunt.cover_letter import CoverLetterOutcome
from src.job_hunt.drafter import DraftOutcome
from src.job_hunt.http import FetchError, FixtureFetch, Response
from src.job_hunt.models import Posting
from src.job_hunt.spend import SpendGuard, SpendStopped
from src.job_hunt.store import Store
from src.job_hunt.telegram_bot import (
    ActionContext, BotApi, BotApiError, poll, poll_once, run_queue,
)
from src.pdf_export import PdfExportError
from tests.job_hunt.test_pipeline import _cfg

NOW = datetime(2026, 11, 8, 12, tzinfo=timezone.utc)
CHAT = "42"


def _p(i=1, **over):
    base = dict(title=f"Sound Designer {i}", company="Acme", url=f"https://a.test/{i}", source="test",
                description="Wwise " * 80, location="Remote", work_type="Remote", track="audio")
    base.update(over)
    return Posting(**base)


def _cb(update_id, data, *, cb_id=None, sender=42, chat=None):
    return {"update_id": update_id, "callback_query": {
        "id": cb_id or f"cb{update_id}", "from": {"id": sender}, "data": data,
        "message": {"message_id": 9, "chat": {"id": sender if chat is None else chat}}}}


class FakeApi:
    """Records what the bot would send. `batches` are the answers to getUpdates, in order."""

    def __init__(self, *batches):
        self.batches, self.offsets = list(batches), []
        self.answers, self.messages, self.documents = [], [], []
        self.fail_answers = False

    def get_updates(self, offset=None, timeout=50):
        self.offsets.append(offset)
        if not self.batches:
            return []
        batch = self.batches.pop(0)
        if isinstance(batch, Exception):
            raise batch
        return batch

    def answer_callback(self, callback_id, text=""):
        if self.fail_answers:
            raise BotApiError("answerCallbackQuery: HTTP 400")
        self.answers.append((callback_id, text))

    def send_message(self, chat_id, text, reply_markup=None):
        self.messages.append((chat_id, text, reply_markup))

    def send_document(self, chat_id, path, caption="", reply_markup=None):
        self.documents.append((chat_id, Path(path), caption, reply_markup))


def _ctx(store, api, tmp_path=None, **over):
    cfg = _cfg()
    base = dict(store=store, api=api, chat_id=CHAT, guard=SpendGuard(store, cfg.budget, cfg.pricing, run_id="b", now=NOW),
                now=lambda: NOW, drafter=None, converter=None, count_pages=lambda p: 2, cover_letter=None,
                rerender=lambda: None)
    base.update(over)
    return ActionContext(**base)


def _store(tmp_path, n=1):
    store = Store(tmp_path / "h.db")
    ids = [store.add_posting(_p(i), run_date="2026-11-08", now=NOW) for i in range(1, n + 1)]
    return store, ids


def _queue(store, pid, action, cb_id="c1"):
    assert store.queue_action(cb_id, action, pid, now=NOW)


# --- the Bot API wrapper ---------------------------------------------------------------------------------------------

def test_get_updates_asks_for_callbacks_with_the_offset_and_a_long_timeout():
    fetch = FixtureFetch({"POST https://api.telegram.org/botTOKEN/getUpdates":
                          Response(200, json.dumps({"ok": True, "result": [{"update_id": 5}]}))})
    assert BotApi("TOKEN", fetch).get_updates(offset=7, timeout=50) == [{"update_id": 5}]
    assert fetch.calls[0][2] == {"offset": 7, "timeout": 50, "allowed_updates": ["callback_query"]}


def test_an_api_error_never_shows_the_token():
    def down(*a, **k):
        raise FetchError("POST https://api.telegram.org/botTOKEN/getUpdates: refused")

    for fetch in (down, FixtureFetch({"POST https://api.telegram.org/botTOKEN/getUpdates": Response(500, "x")}),
                  FixtureFetch({"POST https://api.telegram.org/botTOKEN/getUpdates":
                                Response(200, '{"ok": false, "description": "Conflict: other getUpdates"}')})):
        with pytest.raises(BotApiError) as err:
            BotApi("TOKEN", fetch).get_updates()
        assert "TOKEN" not in str(err.value) and err.value.__cause__ is None


def test_answer_message_and_document_calls(tmp_path):
    ok = Response(200, '{"ok": true, "result": true}')
    fetch = FixtureFetch({"POST https://api.telegram.org/botTOKEN/answerCallbackQuery": ok,
                          "POST https://api.telegram.org/botTOKEN/sendMessage": ok})
    uploads = []
    doc = tmp_path / "cv.docx"
    doc.write_bytes(b"x")
    api = BotApi("TOKEN", fetch, upload=lambda url, fields, field, path: uploads.append((url, fields, field, path)) or ok)
    api.answer_callback("cb1", "Drafting…")
    api.send_message("42", "hello", reply_markup={"inline_keyboard": []})
    api.send_document("42", doc, caption="CV", reply_markup={"inline_keyboard": [[{"text": "Make PDF", "callback_data": "make_pdf:1"}]]})
    assert fetch.calls[0][2] == {"callback_query_id": "cb1", "text": "Drafting…"}
    assert fetch.calls[1][2]["chat_id"] == "42" and fetch.calls[1][2]["text"] == "hello"
    url, fields, field, path = uploads[0]
    assert url.endswith("/botTOKEN/sendDocument") and field == "document" and path == doc
    assert fields["chat_id"] == "42" and fields["caption"] == "CV"
    assert json.loads(fields["reply_markup"])["inline_keyboard"][0][0]["callback_data"] == "make_pdf:1"


# --- the store's queue and offset --------------------------------------------------------------------------------------

def test_the_offset_is_kept_in_the_store(tmp_path):
    store = Store(tmp_path / "h.db")
    assert store.bot_offset() is None
    store.set_bot_offset(11)
    store.set_bot_offset(15)
    assert Store(tmp_path / "h.db").bot_offset() == 15


def test_one_callback_queues_one_action_ever(tmp_path):
    store, (pid,) = _store(tmp_path)
    assert store.queue_action("cb1", "draft_cv", pid, now=NOW) is True
    assert store.queue_action("cb1", "draft_cv", pid, now=NOW) is False
    assert [r["action"] for r in store.queued_actions()] == ["draft_cv"]
    assert store.claim_action(store.queued_actions()[0]["id"]) is True
    assert store.claim_action(1) is False   # already running: never twice


# --- poll: who may press, what gets queued -----------------------------------------------------------------------------

def test_a_press_from_owner_is_queued_acknowledged_and_the_offset_saved(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = FakeApi([_cb(10, f"draft_cv:{pid}")])
    assert poll_once(store, api, chat_id=CHAT, now=NOW) == 1
    assert [(r["action"], r["posting_id"]) for r in store.queued_actions()] == [("draft_cv", pid)]
    assert api.answers == [("cb10", "Drafting…")]
    assert store.bot_offset() == 11
    poll_once(store, api, chat_id=CHAT, now=NOW)
    assert api.offsets == [None, 11]   # the next poll asks only for what's new


@pytest.mark.parametrize("action,said", [("draft_cv", "Drafting…"), ("draft_cover_letter", "Writing the letter…"),
                                         ("make_pdf", "Making the PDF…"), ("applied", "Saved"), ("skipped", "Saved")])
def test_every_action_is_answered_at_once(tmp_path, action, said):
    store, (pid,) = _store(tmp_path)
    api = FakeApi([_cb(1, f"{action}:{pid}")])
    poll_once(store, api, chat_id=CHAT, now=NOW)
    assert api.answers == [("cb1", said)]


def test_a_press_from_anyone_else_is_ignored_and_logged(tmp_path, caplog):
    store, (pid,) = _store(tmp_path)
    api = FakeApi([_cb(1, f"draft_cv:{pid}", sender=666), _cb(2, f"applied:{pid}", sender=666, chat=42)])
    with caplog.at_level(logging.WARNING):
        assert poll_once(store, api, chat_id=CHAT, now=NOW) == 0
    assert store.queued_actions() == [] and api.answers == [] and api.messages == []
    assert "666" in caplog.text and store.bot_offset() == 3   # still moves on, so it isn't read again


def test_other_updates_and_bad_data_queue_nothing(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = FakeApi([{"update_id": 1, "message": {"text": "hi", "chat": {"id": 42}, "from": {"id": 42}}},
                   _cb(2, "rm_rf:1"), _cb(3, "draft_cv:x"), _cb(4, "draft_cv:99999")])
    assert poll_once(store, api, chat_id=CHAT, now=NOW) == 0
    assert store.queued_actions() == []
    assert [a[0] for a in api.answers] == ["cb2", "cb3", "cb4"]   # each gets an answer so the spinner stops
    assert api.answers[2][1] == "I can't find that posting."


def test_a_duplicate_press_is_answered_but_queued_once(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = FakeApi([_cb(1, f"draft_cv:{pid}", cb_id="same"), _cb(2, f"draft_cv:{pid}", cb_id="same")])
    assert poll_once(store, api, chat_id=CHAT, now=NOW) == 1
    assert len(store.queued_actions()) == 1 and api.answers[1] == ("same", "Already on it")


def test_a_failed_answer_does_not_lose_the_queued_action(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = FakeApi([_cb(1, f"draft_cv:{pid}")])
    api.fail_answers = True
    assert poll_once(store, api, chat_id=CHAT, now=NOW) == 1
    assert len(store.queued_actions()) == 1 and store.bot_offset() == 2


def test_poll_waits_out_an_api_error_and_stops_once_something_is_queued(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = FakeApi(BotApiError("getUpdates: HTTP 502"), [], [_cb(5, f"draft_cv:{pid}")], [_cb(6, f"make_pdf:{pid}")])
    naps = []
    queued = poll(store, api, chat_id=CHAT, now=lambda: NOW, sleep=naps.append, max_seconds=1000, clock=iter(range(0, 10 ** 6, 10)).__next__)
    assert queued == 1 and naps == [5]   # one retry pause after the 502, then it ran on to the press
    assert len(api.batches) == 1         # and it stopped there: the second press waits for the next poll


def test_poll_gives_up_after_its_time_with_nothing_queued(tmp_path):
    store, _ = _store(tmp_path)
    api = FakeApi()
    ticks = iter(range(0, 10 ** 6, 100))
    assert poll(store, api, chat_id=CHAT, now=lambda: NOW, sleep=lambda s: None, max_seconds=250,
                clock=lambda: next(ticks)) == 0


def test_polling_never_runs_an_action(tmp_path):
    """The lock rule: a press during the daily run is only queued; the work waits for the lock elsewhere."""
    store, (pid,) = _store(tmp_path)
    ran = []
    ctx = _ctx(store, FakeApi([_cb(1, f"draft_cv:{pid}")]), drafter=lambda row: ran.append(row) or DraftOutcome("failed", error="x"))
    poll_once(store, ctx.api, chat_id=CHAT, now=NOW)
    assert ran == [] and store.queued_actions()


# --- work: each action ------------------------------------------------------------------------------------------------

def _docx(tmp_path, name="001 - Acme - SD"):
    folder = tmp_path / "vault" / "Job Hunt" / "CV drafts" / name
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "cv.docx"
    path.write_bytes(b"docx")
    return path


def test_draft_cv_runs_the_drafter_saves_it_and_sends_the_docx_with_the_gaps(tmp_path):
    store, (pid,) = _store(tmp_path)
    docx = _docx(tmp_path)
    seen = []

    def drafter(row):
        seen.append(row["id"])
        return DraftOutcome("done", docx_path=str(docx), warnings_path=str(docx.with_suffix(".log")),
                            gaps=("No Unreal experience", "FMOD"))

    api = FakeApi()
    rerendered = []
    _queue(store, pid, "draft_cv")
    assert run_queue(_ctx(store, api, drafter=drafter, rerender=lambda: rerendered.append(1))) == 1
    assert seen == [pid] and rerendered == [1]
    row = store.row(pid)
    assert (row["draft_state"], row["docx_path"], row["draft_folder"]) == ("done", str(docx), str(docx.parent))
    assert json.loads(row["draft_gaps"]) == ["No Unreal experience", "FMOD"]
    chat, path, caption, markup = api.documents[0]
    assert (chat, path) == (CHAT, docx) and "Sound Designer 1" in caption
    assert markup["inline_keyboard"][0][0]["callback_data"] == f"make_pdf:{pid}"   # Make PDF appears once a draft exists
    text = api.messages[0][1]
    assert "No Unreal experience" in text and "FMOD" in text and "cover letter" in text.lower()


def test_a_thin_posting_is_drafted_when_he_chooses_it(tmp_path):
    store = Store(tmp_path / "h.db")
    pid = store.add_posting(_p(1, description="short"), run_date="2026-11-08", now=NOW, thin=True)
    docx = _docx(tmp_path)
    _queue(store, pid, "draft_cv")
    run_queue(_ctx(store, FakeApi(), drafter=lambda row: DraftOutcome("done", docx_path=str(docx))))
    assert store.row(pid)["draft_state"] == "done"


def test_a_cv_that_is_already_drafted_is_sent_again_without_paying_again(tmp_path):
    store, (pid,) = _store(tmp_path)
    docx = _docx(tmp_path)
    store.save_draft(pid, state="done", now=NOW, docx_path=str(docx), gaps=["FMOD"])
    api, ran = FakeApi(), []
    _queue(store, pid, "draft_cv")
    run_queue(_ctx(store, api, drafter=lambda row: ran.append(1)))
    assert ran == [] and api.documents[0][1] == docx and "FMOD" in api.messages[0][1]


def test_a_draft_with_no_gaps_says_so(tmp_path):
    store, (pid,) = _store(tmp_path)
    docx = _docx(tmp_path)
    api = FakeApi()
    _queue(store, pid, "draft_cv")
    run_queue(_ctx(store, api, drafter=lambda row: DraftOutcome("done", docx_path=str(docx), note="⚠ 3 pages")))
    text = api.messages[0][1]
    assert "No gaps" in text and "⚠ 3 pages" in text


def test_a_failed_draft_is_one_plain_line_and_is_recorded(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = FakeApi()
    _queue(store, pid, "draft_cv")
    run_queue(_ctx(store, api, drafter=lambda row: DraftOutcome("failed", error="validation errors")))
    assert api.documents == [] and len(api.messages) == 1
    assert api.messages[0][1] == "I couldn't draft the CV for Sound Designer 1 · Acme: validation errors"
    assert store.row(pid)["draft_state"] == "failed"


def test_the_spend_cap_stops_a_draft_and_says_so(tmp_path):
    store, (pid,) = _store(tmp_path)
    store.record_spend(ts=NOW, run_id="x", model="claude-haiku-5-5", label="l", input_tokens=1, output_tokens=1, cost_usd=55.0)
    api, ran = FakeApi(), []
    _queue(store, pid, "draft_cv")
    run_queue(_ctx(store, api, drafter=lambda row: ran.append(1)))
    assert ran == [] and "soft cap" in api.messages[0][1] and store.row(pid)["draft_state"] is None


def test_a_provider_refusal_stops_llm_work_and_says_so(tmp_path):
    store, (a, b) = _store(tmp_path, 2)
    api = FakeApi()
    calls = []

    def refusing(row):
        calls.append(row["id"])
        raise SpendStopped("Monthly limit reached ($60.00 of $60.00): LLM work stopped.")

    _queue(store, a, "draft_cv", "c1")
    _queue(store, b, "draft_cv", "c2")
    run_queue(_ctx(store, api, drafter=refusing))
    assert calls == [a]   # the guard stopped: the second one never calls the model
    assert all("LLM work stopped" in m[1] or "stopped" in m[1] for m in api.messages) and len(api.messages) == 2


def test_make_pdf_converts_the_current_docx_and_sends_it(tmp_path):
    store, (pid,) = _store(tmp_path)
    docx = _docx(tmp_path)
    store.save_draft(pid, state="done", now=NOW, docx_path=str(docx))
    converted = []

    def convert(src, target):
        converted.append((src, target))
        target.write_bytes(b"pdf")
        return target

    api = FakeApi()
    _queue(store, pid, "make_pdf")
    run_queue(_ctx(store, api, converter=convert))
    assert converted == [(docx, docx.with_suffix(".pdf"))]
    assert api.documents[0][1] == docx.with_suffix(".pdf")
    row = store.row(pid)
    assert row["pdf_path"] == str(docx.with_suffix(".pdf")) and row["pdf_pages"] == 2


def test_make_pdf_converts_again_so_his_edits_are_included(tmp_path):
    store, (pid,) = _store(tmp_path)
    docx = _docx(tmp_path)
    store.save_draft(pid, state="done", now=NOW, docx_path=str(docx))
    store.request_pdf(pid, now=NOW)
    store.save_pdf(pid, pdf_path=str(docx.with_suffix(".pdf")), pages=2, now=NOW)
    n = []
    _queue(store, pid, "make_pdf")
    run_queue(_ctx(store, FakeApi(), converter=lambda s, t: n.append(1) or t))
    assert n == [1]


def test_make_pdf_warns_when_it_runs_past_two_pages(tmp_path):
    store, (pid,) = _store(tmp_path)
    docx = _docx(tmp_path)
    store.save_draft(pid, state="done", now=NOW, docx_path=str(docx))
    api = FakeApi()
    _queue(store, pid, "make_pdf")
    run_queue(_ctx(store, api, converter=lambda s, t: t, count_pages=lambda p: 3))
    assert "3 pages" in api.documents[0][2]


@pytest.mark.parametrize("setup,line", [
    ("no_draft", "There's no CV draft for Sound Designer 1 · Acme yet. Tap Draft CV first."),
    ("no_soffice", "I can't make PDFs: LibreOffice isn't installed on the server."),
    ("export_fails", "I couldn't make the PDF for Sound Designer 1 · Acme: LibreOffice failed"),
    ("missing_file", "The CV draft file for Sound Designer 1 · Acme isn't on the server yet."),
])
def test_make_pdf_failures_are_one_plain_line(tmp_path, setup, line):
    store, (pid,) = _store(tmp_path)
    docx = _docx(tmp_path)
    if setup != "no_draft":
        store.save_draft(pid, state="done", now=NOW, docx_path=str(docx if setup != "missing_file" else tmp_path / "gone.docx"))

    def failing(src, target):
        raise PdfExportError("LibreOffice failed")

    converter = None if setup == "no_soffice" else failing
    api = FakeApi()
    _queue(store, pid, "make_pdf")
    run_queue(_ctx(store, api, converter=converter))
    assert [m[1] for m in api.messages] == [line] and api.documents == []



def test_draft_cover_letter_sends_the_file_and_its_text(tmp_path):
    store, (pid,) = _store(tmp_path)
    letter = tmp_path / "Cover Letter - Acme.md"
    letter.write_text("x", encoding="utf-8")
    api, seen = FakeApi(), []

    def generate(row):
        seen.append(row["id"])
        return CoverLetterOutcome("done", path=str(letter), text="Hi Acme team,\n\nI'm Jamie.", note="semicolon")

    _queue(store, pid, "draft_cover_letter")
    run_queue(_ctx(store, api, cover_letter=generate))
    assert seen == [pid] and api.documents[0][1] == letter
    assert "Hi Acme team," in api.messages[0][1]
    assert "semicolon" in api.messages[-1][1]


def test_a_failed_cover_letter_is_one_plain_line(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = FakeApi()
    _queue(store, pid, "draft_cover_letter")
    run_queue(_ctx(store, api, cover_letter=lambda row: CoverLetterOutcome("failed", error="a link outside the allowed list")))
    assert [m[1] for m in api.messages] == [
        "I couldn't write the cover letter for Sound Designer 1 · Acme: a link outside the allowed list"]


def test_a_cover_letter_respects_the_spend_cap(tmp_path):
    store, (pid,) = _store(tmp_path)
    store.record_spend(ts=NOW, run_id="x", model="claude-haiku-5-5", label="l", input_tokens=1, output_tokens=1, cost_usd=55.0)
    api, ran = FakeApi(), []
    _queue(store, pid, "draft_cover_letter")
    run_queue(_ctx(store, api, cover_letter=lambda row: ran.append(1)))
    assert ran == [] and "soft cap" in api.messages[0][1]


def test_a_missing_drafter_or_generator_is_a_plain_line(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = FakeApi()
    _queue(store, pid, "draft_cv", "c1")
    _queue(store, pid, "draft_cover_letter", "c2")
    run_queue(_ctx(store, api))   # neither is available this run
    assert len(api.messages) == 2 and all("can't" in m[1] for m in api.messages)


# --- work: once, in order, and survives a failure ----------------------------------------------------------------------

def test_each_action_runs_exactly_once(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = FakeApi()
    _queue(store, pid, "make_pdf")
    assert run_queue(_ctx(store, api)) == 1
    assert run_queue(_ctx(store, api)) == 0
    assert len(api.messages) == 1


def test_an_action_a_crash_left_running_is_never_run_again(tmp_path):
    store, (pid,) = _store(tmp_path)
    _queue(store, pid, "make_pdf")
    store.claim_action(store.queued_actions()[0]["id"])   # a crashed worker took it and never finished
    assert run_queue(_ctx(store, FakeApi())) == 0 and store.status_of(pid) == "new"


def test_a_crash_inside_one_action_fails_it_and_the_rest_still_run(tmp_path):
    store, (a, b) = _store(tmp_path, 2)
    api = FakeApi()
    _queue(store, a, "draft_cv", "c1")
    _queue(store, b, "make_pdf", "c2")

    def boom(row):
        raise KeyError("odd reply")

    assert run_queue(_ctx(store, api, drafter=boom)) == 2
    assert "no CV draft" in api.messages[1][1]
    assert api.messages[0][1] == "Something went wrong with Draft CV. The details are in the server log."
    states = {r["posting_id"]: r["state"] for r in store.conn.execute("SELECT posting_id, state FROM bot_actions")}
    assert states == {a: "failed", b: "failed"}   # b: no CV draft to make a PDF of, recorded as a failure too


def test_the_notes_are_rerendered_once_after_a_batch_and_not_at_all_when_idle(tmp_path):
    store, (a, b) = _store(tmp_path, 2)
    n = []
    ctx = _ctx(store, FakeApi(), rerender=lambda: n.append(1))
    run_queue(ctx)
    assert n == []
    _queue(store, a, "make_pdf", "c1")
    _queue(store, b, "make_pdf", "c2")
    run_queue(ctx)
    assert n == [1]


def test_a_failing_reply_does_not_stop_the_queue(tmp_path):
    store, (a, b) = _store(tmp_path, 2)

    class Mute(FakeApi):
        def send_message(self, *args, **kw):
            raise BotApiError("sendMessage: HTTP 500")

    _queue(store, a, "make_pdf", "c1")
    _queue(store, b, "make_pdf", "c2")
    assert run_queue(_ctx(store, Mute())) == 2
    assert store.conn.execute("SELECT COUNT(*) FROM bot_actions WHERE state IN ('done', 'failed')").fetchone()[0] == 2


def test_a_failing_rerender_does_not_lose_the_work_that_was_done(tmp_path):
    store, (pid,) = _store(tmp_path)
    _queue(store, pid, "draft_cover_letter")

    def broken():
        raise OSError("vault not writable")

    ctx = _ctx(store, FakeApi(), rerender=broken, cover_letter=lambda row: CoverLetterOutcome("done", text="Hi"))
    assert run_queue(ctx) == 1
    assert store.conn.execute("SELECT state FROM bot_actions").fetchone()[0] == "done"


# --- fix round: lazy tools and the stale-action sweep ---------------------------------------------------------------

from datetime import timedelta  # noqa: E402

from src.job_hunt.telegram_bot import ToolUnavailable  # noqa: E402


def test_an_action_stuck_running_is_failed_and_reported_once_and_never_run_again(tmp_path):
    store, (pid,) = _store(tmp_path)
    _queue(store, pid, "draft_cv")
    store.claim_action(store.queued_actions()[0]["id"], now=NOW - timedelta(hours=1))   # a worker died holding it
    api, ran = FakeApi(), []
    ctx = _ctx(store, api, drafter=lambda row: ran.append(1))
    assert run_queue(ctx) == 0 and ran == []
    assert [m[1].splitlines()[0] for m in api.messages] == ["That didn't finish (the server restarted). Tap again."]
    assert "Draft CV" in api.messages[0][1] and "Sound Designer 1" in api.messages[0][1]
    assert store.conn.execute("SELECT state FROM bot_actions").fetchone()[0] == "failed"
    run_queue(ctx)
    assert len(api.messages) == 1   # once per action


def test_a_recently_claimed_action_is_not_swept(tmp_path):
    store, (pid,) = _store(tmp_path)
    _queue(store, pid, "draft_cv")
    store.claim_action(store.queued_actions()[0]["id"], now=NOW - timedelta(minutes=5))
    api = FakeApi()
    run_queue(_ctx(store, api))
    assert api.messages == [] and store.conn.execute("SELECT state FROM bot_actions").fetchone()[0] == "running"


def test_the_sweep_age_is_a_setting(tmp_path):
    store, (pid,) = _store(tmp_path)
    _queue(store, pid, "make_pdf")
    store.claim_action(store.queued_actions()[0]["id"], now=NOW - timedelta(minutes=5))
    api = FakeApi()
    run_queue(_ctx(store, api, stale_after_minutes=3))
    assert len(api.messages) == 1


def test_a_tool_that_cannot_be_built_gives_its_reason_and_the_press_is_not_charged_as_a_draft(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = FakeApi()

    def unavailable(row):
        raise ToolUnavailable("the draft model 'x' has no price in hunt.yaml, so drafts are off until it's added")

    _queue(store, pid, "draft_cv")
    run_queue(_ctx(store, api, drafter=unavailable))
    assert api.messages[0][1] == ("I can't draft CVs right now: the draft model 'x' has no price in hunt.yaml, "
                                  "so drafts are off until it's added")
    assert store.row(pid)["draft_state"] is None


def test_a_cover_letter_tool_that_cannot_be_built_gives_its_reason(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = FakeApi()

    def unavailable(row):
        raise ToolUnavailable("its inputs are unreadable")

    _queue(store, pid, "draft_cover_letter")
    run_queue(_ctx(store, api, cover_letter=unavailable))
    assert api.messages[0][1] == "I can't write cover letters right now: its inputs are unreadable"


# --- fix round: fatal API errors, backoff, and which chat counts -----------------------------------------------------

from src.job_hunt.telegram_bot import BotFatalError  # noqa: E402


@pytest.mark.parametrize("status", [401, 403, 404, 409])
def test_a_dead_token_or_a_second_reader_is_fatal_not_retried_forever(tmp_path, status):
    store, _ = _store(tmp_path)
    api = FakeApi(BotApiError(f"getUpdates: Telegram answered HTTP {status}", status=status), [])
    with pytest.raises(BotFatalError) as err:
        poll(store, api, chat_id=CHAT, now=lambda: NOW, sleep=lambda s: None, max_seconds=100,
             clock=iter(range(0, 10 ** 6, 10)).__next__)
    assert str(status) in str(err.value) and len(api.batches) == 1   # it didn't go on asking


def test_the_api_error_carries_its_http_status(tmp_path):
    fetch = FixtureFetch({"POST https://api.telegram.org/botTOKEN/getUpdates": Response(409, "{}")})
    with pytest.raises(BotApiError) as err:
        BotApi("TOKEN", fetch).get_updates()
    assert err.value.status == 409 and "TOKEN" not in str(err.value)


def test_other_errors_back_off_longer_each_time_up_to_a_cap(tmp_path):
    store, _ = _store(tmp_path)
    boom = lambda: BotApiError("getUpdates: couldn't reach api.telegram.org")   # noqa: E731
    api = FakeApi(*[boom() for _ in range(8)])
    naps = []
    poll(store, api, chat_id=CHAT, now=lambda: NOW, sleep=naps.append, max_seconds=1000,
         clock=iter(range(0, 10 ** 6, 10)).__next__)
    assert naps[:6] == [5, 10, 20, 40, 60, 60] and max(naps) == 60


def test_a_good_poll_resets_the_backoff(tmp_path):
    store, _ = _store(tmp_path)
    api = FakeApi(BotApiError("x"), BotApiError("x"), [], BotApiError("x"))
    naps = []
    poll(store, api, chat_id=CHAT, now=lambda: NOW, sleep=naps.append, max_seconds=60,
         clock=iter(range(0, 10 ** 6, 10)).__next__)
    assert naps == [5, 10, 5]


def test_in_a_group_the_chat_id_is_what_counts(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = FakeApi([_cb(1, f"draft_cv:{pid}", sender=42, chat=-100777),                  # The owner in his group
                   _cb(2, f"draft_cv:{pid}", sender=555, chat=-100777),                  # a member of that group
                   _cb(3, f"make_pdf:{pid}", sender=42, chat=-100999)])                  # some other group
    assert poll_once(store, api, chat_id="-100777", now=NOW) == 2
    assert [a[0] for a in api.answers] == ["cb1", "cb2"]


def test_in_a_private_chat_both_the_chat_and_the_presser_must_be_his(tmp_path, caplog):
    store, (pid,) = _store(tmp_path)
    inaccessible = {"update_id": 4, "callback_query": {"id": "cb4", "from": {"id": 42}, "data": f"make_pdf:{pid}"}}
    api = FakeApi([_cb(1, f"draft_cv:{pid}", sender=42, chat=7),     # his id, but pressed in someone else's chat
                   _cb(2, f"draft_cv:{pid}", sender=7, chat=42),     # his chat, a stranger pressing
                   _cb(3, f"draft_cv:{pid}", sender=42, chat=42),
                   inaccessible])                                    # an old message Telegram no longer shows
    assert poll_once(store, api, chat_id=CHAT, now=NOW) == 2
    assert [a[0] for a in api.answers] == ["cb3", "cb4"]


# --- fix round: Applied / Not interested are applied at the press, with Undo ----------------------------------------

from src.job_hunt.digest import keyboard_for  # noqa: E402


class LabelApi(FakeApi):
    """Also records the posting's status at the moment each answer goes out, and the keyboard edits."""

    def __init__(self, store, pid, *batches):
        super().__init__(*batches)
        self.store, self.pid, self.edits, self.status_at_answer = store, pid, [], []

    def answer_callback(self, callback_id, text=""):
        self.status_at_answer.append(self.store.status_of(self.pid))
        super().answer_callback(callback_id, text)

    def edit_reply_markup(self, chat_id, message_id, reply_markup):
        self.edits.append((chat_id, message_id, reply_markup))


def _card_press(update_id, data, pid, *, markup=None, message_id=9):
    update = _cb(update_id, data)
    update["callback_query"]["message"]["message_id"] = message_id
    update["callback_query"]["message"]["reply_markup"] = markup if markup is not None else keyboard_for(pid, has_draft=True)
    return update


def _datas(markup):
    return [b["callback_data"] for row in markup["inline_keyboard"] for b in row]


@pytest.mark.parametrize("action,status,word", [("applied", "applied", "applied"), ("skipped", "skipped", "not interested")])
def test_a_label_is_applied_at_the_press_then_saved_is_said_with_an_undo(tmp_path, action, status, word):
    store, (pid,) = _store(tmp_path)
    api = LabelApi(store, pid, [_card_press(1, f"{action}:{pid}", pid)])
    assert poll_once(store, api, chat_id=CHAT, now=NOW) == 0          # no work pass needed for a label
    assert store.status_of(pid) == status and store.queued_actions() == []
    assert store.conn.execute("SELECT origin FROM status WHERE posting_id = ?", (pid,)).fetchone()[0] == "telegram"
    assert [r["label"] for r in store.label_rows()] == [status]
    assert api.answers == [("cb1", "Saved")] and api.status_at_answer == [status]    # "Saved" only after it's true
    chat, text, markup = api.messages[0]
    assert text == f"Marked {word}: Sound Designer 1 · Acme." and _datas(markup) == [f"undo:{pid}:{store.label_token(pid)}"]


def test_the_card_loses_its_stale_label_buttons_and_keeps_the_rest(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = LabelApi(store, pid, [_card_press(1, f"applied:{pid}", pid)])
    poll_once(store, api, chat_id=CHAT, now=NOW)
    chat, message_id, markup = api.edits[0]
    assert (chat, message_id) == (CHAT, 9)
    assert _datas(markup) == [f"draft_cv:{pid}", f"draft_cover_letter:{pid}", f"make_pdf:{pid}"]


def test_a_second_choice_is_answered_and_changes_nothing(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = LabelApi(store, pid, [_card_press(1, f"applied:{pid}", pid), _card_press(2, f"skipped:{pid}", pid)])
    poll_once(store, api, chat_id=CHAT, now=NOW)
    assert store.status_of(pid) == "applied"
    assert api.answers[1] == ("cb2", "Already marked applied")
    assert len(api.messages) == 1 and len(api.edits) == 1


def test_undo_restores_the_previous_status_and_the_card(tmp_path):
    store, (pid,) = _store(tmp_path)
    original = keyboard_for(pid, has_draft=False)
    api = LabelApi(store, pid, [_card_press(1, f"skipped:{pid}", pid, markup=original),
                                _card_press(2, f"undo:{pid}:1", pid, message_id=10, markup={"inline_keyboard": []})])
    poll_once(store, api, chat_id=CHAT, now=NOW)
    assert store.status_of(pid) == "new" and store.label_rows() == []
    assert api.answers[1] == ("cb2", "Undone")
    assert api.messages[1][1] == "Undone: Sound Designer 1 · Acme is back as new."
    assert api.edits[1][1] == 9 and api.edits[1][2] == original      # the original card's buttons are back
    # and it can be labelled again
    api2 = LabelApi(store, pid, [_card_press(3, f"applied:{pid}", pid)])
    poll_once(store, api2, chat_id=CHAT, now=NOW)
    assert store.status_of(pid) == "applied"


def test_an_old_undo_after_a_newer_label_changes_nothing(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = LabelApi(store, pid, [_card_press(1, f"skipped:{pid}", pid), _card_press(2, f"undo:{pid}:1", pid),
                                _card_press(3, f"applied:{pid}", pid), _card_press(4, f"undo:{pid}:1", pid)])
    poll_once(store, api, chat_id=CHAT, now=NOW)
    assert store.status_of(pid) == "applied" and [r["label"] for r in store.label_rows()] == ["applied"]
    assert api.answers[3] == ("cb4", "That was changed since: nothing undone.")
    assert len(api.messages) == 3                                       # nothing new was said for the stale press


def test_a_used_undo_pressed_again_says_there_is_nothing_to_undo(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = LabelApi(store, pid, [_card_press(1, f"applied:{pid}", pid), _card_press(2, f"undo:{pid}:1", pid),
                                _card_press(3, f"undo:{pid}:1", pid)])
    poll_once(store, api, chat_id=CHAT, now=NOW)
    assert api.answers[1] == ("cb2", "Undone") and api.answers[2] == ("cb3", "Nothing to undo")
    assert store.status_of(pid) == "new"


def test_an_undo_is_bound_to_its_own_label_not_to_a_later_identical_one(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = LabelApi(store, pid, [_card_press(1, f"skipped:{pid}", pid), _card_press(2, f"undo:{pid}:1", pid),
                                _card_press(3, f"skipped:{pid}", pid), _card_press(4, f"undo:{pid}:1", pid)])
    poll_once(store, api, chat_id=CHAT, now=NOW)
    assert api.answers[3] == ("cb4", "That was changed since: nothing undone.")
    assert store.status_of(pid) == "skipped" and [r["label"] for r in store.label_rows()] == ["skipped"]


def test_a_note_tick_label_is_not_undone_by_an_older_telegram_undo(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = LabelApi(store, pid, [_card_press(1, f"applied:{pid}", pid), _card_press(2, f"undo:{pid}:1", pid)])
    poll_once(store, api, chat_id=CHAT, now=NOW)
    assert store.label_if_new(pid, "applied", origin="note", now=NOW)     # he ticked it in the vault afterwards
    api2 = LabelApi(store, pid, [_card_press(3, f"undo:{pid}:1", pid)])
    poll_once(store, api2, chat_id=CHAT, now=NOW)
    assert store.status_of(pid) == "applied" and api2.answers == [("cb3", "That was changed since: nothing undone.")]


def test_a_legacy_undo_button_changes_nothing(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = LabelApi(store, pid, [_card_press(1, f"applied:{pid}", pid), _card_press(2, f"undo:{pid}", pid)])
    poll_once(store, api, chat_id=CHAT, now=NOW)
    assert store.status_of(pid) == "applied" and [r["label"] for r in store.label_rows()] == ["applied"]
    assert api.answers[1] == ("cb2", "This Undo is from an older version: use the newest one.")


def test_undo_with_nothing_to_undo_says_so(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = LabelApi(store, pid, [_card_press(1, f"undo:{pid}:1", pid)])
    poll_once(store, api, chat_id=CHAT, now=NOW)
    assert api.answers == [("cb1", "Nothing to undo")] and store.status_of(pid) == "new" and api.messages == []


def test_a_failed_card_edit_or_reply_never_undoes_the_label(tmp_path):
    store, (pid,) = _store(tmp_path)

    class Flaky(LabelApi):
        def edit_reply_markup(self, *a, **k):
            raise BotApiError("editMessageReplyMarkup: HTTP 400")

        def send_message(self, *a, **k):
            raise BotApiError("sendMessage: HTTP 500")

    poll_once(store, Flaky(store, pid, [_card_press(1, f"applied:{pid}", pid)]), chat_id=CHAT, now=NOW)
    assert store.status_of(pid) == "applied"


def test_a_label_press_on_a_missing_posting_is_answered_and_ignored(tmp_path):
    store, _ = _store(tmp_path)
    api = FakeApi([_cb(1, "applied:999")])
    poll_once(store, api, chat_id=CHAT, now=NOW)
    assert api.answers == [("cb1", "I can't find that posting.")]


def test_labels_are_not_queueable_actions(tmp_path):
    store, (pid,) = _store(tmp_path)
    with pytest.raises(ValueError):
        store.queue_action("c", "applied", pid, now=NOW)


# --- fix round: what he reads on his phone, and Telegram's 429 -----------------------------------------------------

def test_the_chat_copy_of_a_letter_has_no_markdown_bold_but_the_file_keeps_it(tmp_path):
    store, (pid,) = _store(tmp_path)
    letter = tmp_path / "Cover Letter - Acme.md"
    letter.write_text("**I make rewards feel good.** body", encoding="utf-8")
    api = FakeApi()
    _queue(store, pid, "draft_cover_letter")
    run_queue(_ctx(store, api, cover_letter=lambda row: CoverLetterOutcome(
        "done", path=str(letter), text="Hi Acme,\n\n1. **I make rewards feel good.** I did it.\n\nJamie")))
    assert "**" not in api.messages[0][1] and "1. I make rewards feel good. I did it." in api.messages[0][1]
    assert "**" in letter.read_text(encoding="utf-8")


def test_the_style_note_goes_out_as_the_one_human_line(tmp_path):
    store, (pid,) = _store(tmp_path)
    api = FakeApi()
    _queue(store, pid, "draft_cover_letter")
    run_queue(_ctx(store, api, cover_letter=lambda row: CoverLetterOutcome(
        "done", text="Hi", note="Check before sending: 2 places without contractions.")))
    assert api.messages[-1][1] == "Check before sending: 2 places without contractions."


def test_the_cap_message_does_not_talk_about_the_daily_scoring_run(tmp_path):
    store, (pid,) = _store(tmp_path)
    store.record_spend(ts=NOW, run_id="x", model="claude-haiku-5-5", label="l", input_tokens=1, output_tokens=1, cost_usd=55.0)
    api = FakeApi()
    _queue(store, pid, "draft_cv")
    run_queue(_ctx(store, api, drafter=lambda row: None))
    assert "soft cap" in api.messages[0][1] and "Scoring" not in api.messages[0][1]


def _flaky_fetch(*statuses):
    answers = list(statuses)
    calls = []

    def fetch(method, url, *, json_body=None, timeout=30.0, **k):
        calls.append(url)
        status, body = answers.pop(0)
        return Response(status, json.dumps(body))

    fetch.calls = calls
    return fetch


def test_a_429_waits_the_time_telegram_asks_and_tries_again():
    fetch = _flaky_fetch((429, {"ok": False, "parameters": {"retry_after": 3}}), (200, {"ok": True, "result": True}))
    naps = []
    BotApi("TOKEN", fetch, sleep=naps.append).send_message("42", "hi")
    assert naps == [3] and len(fetch.calls) == 2


def test_a_429_that_keeps_coming_fails_after_two_retries_and_the_wait_is_capped():
    fetch = _flaky_fetch(*[(429, {"ok": False, "parameters": {"retry_after": 500}})] * 3)
    naps = []
    with pytest.raises(BotApiError) as err:
        BotApi("TOKEN", fetch, sleep=naps.append).send_message("42", "hi")
    assert err.value.status == 429 and naps == [30, 30] and len(fetch.calls) == 3


def test_the_digest_retries_a_card_that_hit_the_rate_limit():
    from src.job_hunt.digest import Card, send_digest

    fetch = _flaky_fetch((429, {"ok": False, "parameters": {"retry_after": 1}}), (200, {"ok": True}), (200, {"ok": True}))
    naps = []
    send_digest([Card(text="card", keyboard={"inline_keyboard": []})], "summary", token="TOKEN", chat_id="42",
                fetch=fetch, sleep=naps.append)
    assert naps == [1] and len(fetch.calls) == 3


# --- the label write and the undo are each one conditional step ------------------------------------------------------

def test_label_if_new_writes_nothing_when_the_posting_is_not_new(tmp_path):
    store, (pid,) = _store(tmp_path)
    assert store.label_if_new(pid, "applied", origin="note", now=NOW)
    assert store.label_if_new(pid, "skipped", origin="telegram", now=NOW) is None
    assert store.status_of(pid) == "applied" and [r["label"] for r in store.label_rows()] == ["applied"]


class _FailsOn:
    """Wraps a connection so a statement that starts with `prefix` raises; everything else (and the transaction) is real."""

    def __init__(self, conn, prefix):
        self._conn, self._prefix = conn, prefix

    def execute(self, sql, *args):
        if sql.lstrip().upper().startswith(self._prefix):
            raise RuntimeError("boom")
        return self._conn.execute(sql, *args)

    def __enter__(self):
        return self._conn.__enter__()

    def __exit__(self, *exc):
        return self._conn.__exit__(*exc)


def test_a_failing_label_insert_rolls_the_status_back(tmp_path):
    store, (pid,) = _store(tmp_path)
    real = store.conn
    store.conn = _FailsOn(real, "INSERT")
    with pytest.raises(RuntimeError):
        store.label_if_new(pid, "applied", origin="note", now=NOW)
    store.conn = real
    assert store.status_of(pid) == "new" and store.label_rows() == []


def test_unlabel_if_is_one_transaction_so_status_and_label_cannot_disagree(tmp_path):
    store, (pid,) = _store(tmp_path)
    token = store.label_if_new(pid, "applied", origin="telegram", now=NOW)
    real = store.conn
    store.conn = _FailsOn(real, "UPDATE")                 # the status write fails after the label delete ran
    with pytest.raises(RuntimeError):
        store.unlabel_if(pid, token, now=NOW)
    store.conn = real
    assert store.status_of(pid) == "applied" and [r["label"] for r in store.label_rows()] == ["applied"]


def test_unlabel_if_only_removes_the_label_it_was_offered_for(tmp_path):
    store, (pid,) = _store(tmp_path)
    first = store.label_if_new(pid, "applied", origin="telegram", now=NOW)
    assert store.unlabel_if(pid, first, now=NOW) is True
    second = store.label_if_new(pid, "applied", origin="telegram", now=NOW)
    assert second != first
    assert store.unlabel_if(pid, first, now=NOW) is False and store.status_of(pid) == "applied"
    assert store.unlabel_if(pid, second, now=NOW) is True and store.status_of(pid) == "new" and store.label_rows() == []


def test_a_sent_files_caption_names_the_role_the_company_and_links_the_posting():
    from src.job_hunt.telegram_bot import _caption
    row = {"title": "Sound Designer", "company": "Aristocrat", "url": "https://gamejobs.co/Sound-Designer-at-Aristocrat-3813"}
    assert _caption("CV draft", row) == "CV draft: Sound Designer · Aristocrat\nhttps://gamejobs.co/Sound-Designer-at-Aristocrat-3813"
    assert _caption("PDF", row, " ⚠ 3 pages").splitlines()[0] == "PDF: Sound Designer · Aristocrat ⚠ 3 pages"
    assert _caption("PDF", {**row, "url": "javascript:alert(1)"}) == "PDF: Sound Designer · Aristocrat"

"""The Telegram listener for the digest's buttons.

Two halves, so a button press never races the daily run:

- `poll` long-polls getUpdates, answers each press at once ("Drafting…"), and QUEUES it in the store. It runs no
  action. Only presses from JOB_HUNT_TELEGRAM_CHAT_ID count; everything else is logged and ignored.
- `run_queue` runs the queued actions, one at a time, each exactly once. The VPS wrapper (deploy/vps/hunt.sh bot)
  calls it under the same lock as the daily run and the PDF pass, between a git pull and a git push.

Every reply is plain text. Every failure is one plain line. The bot token is never in an error message.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from src.job_hunt.cover_letter import CoverLetterOutcome
from src.job_hunt.digest import (
    ACTION_LABELS, TELEGRAM_LIMIT, callback_data, parse_callback_token, undo_callback,
)
from src.job_hunt.drafter import DraftOutcome
from src.job_hunt.http import Fetch, FetchError, Response, retry_after_seconds, urllib_upload
from src.job_hunt.note import MAX_PAGES
from src.job_hunt.spend import stop_reason_for
from src.job_hunt.store import Store
from src.pdf_export import PdfExportError

log = logging.getLogger(__name__)

POLL_TIMEOUT = 50          # seconds Telegram holds a getUpdates call open
RETRY_PAUSE = 5            # seconds to wait after an API error before asking again
Upload = Callable[[str, Mapping[str, str], str, Path], Response]   # (url, fields, file field, file) -> Response

ANSWERS = {
    "draft_cv": "Drafting…",
    "draft_cover_letter": "Writing the letter…",
    "make_pdf": "Making the PDF…",
}
LABEL_ACTIONS = ("applied", "skipped")   # applied at the press, in the poll, with no work pass
_STATUS_WORDS = {"applied": "applied", "skipped": "not interested", "expired": "expired"}


class ToolUnavailable(RuntimeError):
    """A tool (the CV drafter, the letter writer) can't be built this pass. The message says why, in plain words."""


class BotApiError(RuntimeError):
    """A Bot API call failed. The message never contains the bot token. `status` is the HTTP status, if there was one."""

    def __init__(self, message: str, status: Optional[int] = None) -> None:
        super().__init__(message)
        self.status = status


class BotFatalError(BotApiError):
    """Retrying can't help: the token was revoked (401, 403, 404) or something else reads the same bot's updates
    (409: a webhook or a second poller). The process exits non-zero so the unit's alert fires."""


FATAL_STATUSES = frozenset({401, 403, 404, 409})
MAX_BACKOFF = 60


class BotApi:
    """The few Bot API methods the listener uses. `fetch` is the one door to the network (tests fake it)."""

    def __init__(self, token: str, fetch: Fetch, upload: Upload = urllib_upload,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._token, self._fetch, self._upload, self._sleep = token, fetch, upload, sleep

    def _url(self, method: str) -> str:
        return f"https://api.telegram.org/bot{self._token}/{method}"

    def _result(self, method: str, response: Response) -> Any:
        if response.status != 200:
            raise BotApiError(f"{method}: Telegram answered HTTP {response.status}", status=response.status)
        try:
            data = response.json()
        except ValueError:
            raise BotApiError(f"{method}: Telegram's answer wasn't JSON") from None
        if not isinstance(data, dict) or not data.get("ok"):
            why = str(data.get("description", "not ok"))[:120] if isinstance(data, dict) else "not ok"
            raise BotApiError(f"{method}: {why}")
        return data.get("result")

    def _call(self, method: str, body: Mapping[str, Any], *, timeout: float = 30.0) -> Any:
        """POST a Bot API method. A 429 waits what Telegram asks (30 s at most) and tries again, twice at most."""
        for attempt in range(3):
            try:
                response = self._fetch("POST", self._url(method), json_body=dict(body), timeout=timeout)
            except FetchError:
                raise BotApiError(f"{method}: couldn't reach api.telegram.org") from None
            wait = retry_after_seconds(response)
            if wait is None or attempt == 2:
                return self._result(method, response)
            self._sleep(wait)
        raise AssertionError("unreachable")

    def get_updates(self, offset: Optional[int] = None, timeout: int = POLL_TIMEOUT) -> list[dict]:
        body: dict[str, Any] = {"offset": offset, "timeout": timeout, "allowed_updates": ["callback_query"]}
        if offset is None:
            body.pop("offset")
        result = self._call("getUpdates", body, timeout=timeout + 15)
        return [u for u in result if isinstance(u, dict)] if isinstance(result, list) else []

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})

    def send_message(self, chat_id: str, text: str, reply_markup: Optional[Mapping[str, Any]] = None) -> None:
        body: dict[str, Any] = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
        if reply_markup is not None:
            body["reply_markup"] = reply_markup
        self._call("sendMessage", body)

    def edit_reply_markup(self, chat_id: str, message_id: int, reply_markup: Mapping[str, Any]) -> None:
        self._call("editMessageReplyMarkup", {"chat_id": chat_id, "message_id": message_id,
                                              "reply_markup": dict(reply_markup)})

    def send_document(self, chat_id: str, path: Path, caption: str = "",
                      reply_markup: Optional[Mapping[str, Any]] = None) -> None:
        fields = {"chat_id": chat_id, "caption": caption[:1000]}
        if reply_markup is not None:
            fields["reply_markup"] = json.dumps(reply_markup)
        try:
            response = self._upload(self._url("sendDocument"), fields, "document", Path(path))
        except (FetchError, OSError):
            raise BotApiError("sendDocument: couldn't send the file") from None
        self._result("sendDocument", response)


# --- the listener: queue presses ---------------------------------------------------------------------------------------

def _answer(api: Any, callback_id: str, text: str) -> None:
    try:
        api.answer_callback(callback_id, text)
    except BotApiError as e:
        log.warning("couldn't answer a button press: %s", e)


def _from_the_owner(press: Mapping[str, Any], chat_id: str) -> bool:
    """Is this press from the configured chat? A private chat id (positive) needs the presser AND the chat to be his.
    A group or channel id (negative) is his own group: the chat is what counts, and any member of it may press."""
    sender = press.get("from") if isinstance(press.get("from"), dict) else {}
    message = press.get("message") if isinstance(press.get("message"), dict) else {}
    chat = message.get("chat") if isinstance(message.get("chat"), dict) else None
    if str(chat_id).startswith("-"):
        return chat is not None and str(chat.get("id")) == str(chat_id)
    return str(sender.get("id")) == str(chat_id) and (chat is None or str(chat.get("id")) == str(chat_id))


def _undo_keyboard(posting_id: int, token: int) -> dict[str, Any]:
    return {"inline_keyboard": [[{"text": ACTION_LABELS["undo"], "callback_data": undo_callback(posting_id, token)}]]}


def _without_label_buttons(markup: Any) -> Optional[dict[str, Any]]:
    """The card's keyboard minus Applied and Not interested (rows that end up empty go too)."""
    if not isinstance(markup, dict) or not isinstance(markup.get("inline_keyboard"), list):
        return None
    rows = [[b for b in row if str(b.get("callback_data", "")).split(":")[0] not in LABEL_ACTIONS]
            for row in markup["inline_keyboard"]]
    return {"inline_keyboard": [row for row in rows if row]}


def _try(api: Any, method: str, *args: Any, **kwargs: Any) -> None:
    """A reply or a card edit that fails is logged and never undoes the label already saved."""
    try:
        getattr(api, method)(*args, **kwargs)
    except BotApiError as e:
        log.warning("%s failed: %s", method, e)


def _plain_title(row: Any) -> str:
    return f"{row['title']} · {row['company']}"


def _label_press(store: Store, api: Any, press: Mapping[str, Any], row: Any, action: str, *, chat_id: str,
                 now: datetime) -> None:
    """Applied / Not interested: written to the database now (no LLM, no vault), THEN "Saved" is answered. The reply
    offers Undo, and the card loses its stale label buttons."""
    callback_id = str(press["id"])
    token = store.label_if_new(row["id"], action, origin="telegram", now=now)
    if token is None:
        current = store.status_of(row["id"]) or "new"
        _answer(api, callback_id, f"Already marked {_STATUS_WORDS.get(current, current)}")
        return
    _answer(api, callback_id, "Saved")
    _try(api, "send_message", chat_id, f"Marked {_STATUS_WORDS[action]}: {_plain_title(row)}.",
         reply_markup=_undo_keyboard(row["id"], token))
    message = press.get("message") if isinstance(press.get("message"), dict) else {}
    message_id, markup = message.get("message_id"), message.get("reply_markup")
    if isinstance(message_id, int) and isinstance(markup, dict):
        store.save_card(row["id"], message_id, json.dumps(markup))
        trimmed = _without_label_buttons(markup)
        if trimmed is not None:
            _try(api, "edit_reply_markup", chat_id, message_id, trimmed)


def _undo_press(store: Store, api: Any, press: Mapping[str, Any], row: Any, token: Optional[int], *,
                chat_id: str, now: datetime) -> None:
    """Undo the label this button was offered for, once. `token` is None on a button from before labels had tokens."""
    callback_id = str(press["id"])
    if token is None:
        _answer(api, callback_id, "This Undo is from an older version: use the newest one.")
        return
    if not store.unlabel_if(row["id"], token, now=now):
        # Nothing labelled any more: it was already undone. Labelled again since: this button belongs to an older label.
        _answer(api, callback_id, "Nothing to undo" if store.label_token(row["id"]) is None
                else "That was changed since: nothing undone.")
        return
    _answer(api, callback_id, "Undone")
    _try(api, "send_message", chat_id, f"Undone: {_plain_title(row)} is back as new.")
    card = store.take_card(row["id"])
    if card is not None:
        _try(api, "edit_reply_markup", chat_id, card[0], card[1])


def _handle_update(store: Store, api: Any, update: Mapping[str, Any], *, chat_id: str, now: datetime) -> int:
    """Handle one update's button press. Returns 1 if it queued an action for the work pass; labels and undo are
    applied right here and queue nothing."""
    press = update.get("callback_query")
    if not isinstance(press, dict):
        return 0
    if not _from_the_owner(press, chat_id):
        log.warning("ignored a button press from %s: not the owner's chat", (press.get("from") or {}).get("id"))
        return 0
    callback_id = str(press.get("id") or "")
    if not callback_id:
        return 0
    parsed = parse_callback_token(press.get("data"))
    if parsed is None:
        _answer(api, callback_id, "That button isn't one I know.")
        return 0
    action, posting_id, token = parsed
    row = store.row(posting_id)
    if row is None:
        _answer(api, callback_id, "I can't find that posting.")
        return 0
    if action in LABEL_ACTIONS:
        _label_press(store, api, press, row, action, chat_id=chat_id, now=now)
        return 0
    if action == "undo":
        _undo_press(store, api, press, row, token, chat_id=chat_id, now=now)
        return 0
    if store.queue_action(callback_id, action, posting_id, now=now):
        _answer(api, callback_id, ANSWERS[action])
        return 1
    _answer(api, callback_id, "Already on it")
    return 0


def poll_once(store: Store, api: Any, *, chat_id: str, now: datetime, timeout: int = POLL_TIMEOUT) -> int:
    """One getUpdates call. Queues the presses it holds and moves the stored offset past every update it read,
    so none is read twice. Returns how many actions it queued."""
    queued = 0
    for update in api.get_updates(offset=store.bot_offset(), timeout=timeout):
        queued += _handle_update(store, api, update, chat_id=chat_id, now=now)
        update_id = update.get("update_id")
        if isinstance(update_id, int):
            store.set_bot_offset(update_id + 1)
    return queued


def poll(store: Store, api: Any, *, chat_id: str, now: Callable[[], datetime],
         sleep: Callable[[float], None] = time.sleep, max_seconds: float = 240.0,
         clock: Callable[[], float] = time.monotonic, timeout: int = POLL_TIMEOUT) -> int:
    """Keep polling until a press is queued or `max_seconds` pass. Returns the actions queued (0 on a quiet spell).
    A network blink or a Telegram 5xx is waited out with a growing pause (5 s, doubling, 60 s at most). A revoked
    token or a second reader of the same bot (401, 403, 404, 409) raises BotFatalError: retrying can't fix it."""
    started = clock()
    failures = 0
    while clock() - started < max_seconds:
        try:
            queued = poll_once(store, api, chat_id=chat_id, now=now(), timeout=timeout)
        except BotApiError as e:
            if e.status in FATAL_STATUSES:
                raise BotFatalError(str(e), status=e.status) from None
            failures += 1
            log.warning("getUpdates failed (%s in a row): %s", failures, e)
            sleep(min(RETRY_PAUSE * 2 ** (failures - 1), MAX_BACKOFF))
            continue
        failures = 0
        if queued:
            return queued
    return 0


# --- the worker: run queued actions ------------------------------------------------------------------------------------

@dataclass
class ActionContext:
    store: Store
    api: Any
    chat_id: str
    guard: Any                                                    # SpendGuard
    now: Callable[[], datetime]
    drafter: Optional[Callable[[Any], DraftOutcome]]              # takes a store row; None: CV drafts are off
    converter: Optional[Callable[[Path, Path], Path]]             # (docx, pdf) -> pdf; None: no LibreOffice
    count_pages: Callable[[Path], int]
    cover_letter: Optional[Callable[[Any], CoverLetterOutcome]]   # takes a store row; None: letters are off
    rerender: Callable[[], None]                                  # re-render the day notes from the database
    stale_after_minutes: int = 15
    commit_message_path: Optional[Path] = None   # where hunt.sh finds the words for the dashboard's commit message


def _title(row: Any) -> str:
    return f"{row['title']} · {row['company']}"


def _caption(label: str, row: Any, extra: str = "") -> str:
    """A sent file's caption: what it is, the role and company, and the posting's link, so a file in the chat
    says which job it belongs to. Telegram caps captions at 1024 characters."""
    url = row["url"] if str(row["url"]).lower().startswith(("http://", "https://")) else ""
    return "\n".join(part for part in (f"{label}: {_title(row)}{extra}", url) if part)[:1024]


def _say(ctx: ActionContext, text: str, reply_markup: Optional[Mapping[str, Any]] = None) -> None:
    """Send a message; a failed reply never stops the queue."""
    for start in range(0, max(len(text), 1), TELEGRAM_LIMIT):
        try:
            ctx.api.send_message(ctx.chat_id, text[start:start + TELEGRAM_LIMIT],
                                 reply_markup=reply_markup if start == 0 else None)
        except BotApiError as e:
            log.warning("couldn't send a reply: %s", e)
            return


def _send_file(ctx: ActionContext, path: Path, caption: str, reply_markup: Optional[Mapping[str, Any]] = None) -> None:
    try:
        ctx.api.send_document(ctx.chat_id, path, caption=caption, reply_markup=reply_markup)
    except BotApiError as e:
        log.warning("couldn't send a file: %s", e)
        _say(ctx, f"I made the file but couldn't send it: {path.name}")


def _make_pdf_keyboard(posting_id: int) -> dict[str, Any]:
    return {"inline_keyboard": [[{"text": ACTION_LABELS["make_pdf"],
                                  "callback_data": callback_data("make_pdf", posting_id)}]]}


def _gaps_message(gaps: Sequence[str], note: Optional[str]) -> str:
    text = ("Gaps to cover in a cover letter:\n" + "\n".join(f"- {g}" for g in gaps)) if gaps \
        else "No gaps flagged for this posting."
    return text + (f"\n{note}" if note else "")


def _stored_gaps(row: Any) -> tuple[str, ...]:
    try:
        gaps = json.loads(row["draft_gaps"] or "[]")
    except ValueError:
        return ()
    return tuple(str(g) for g in gaps) if isinstance(gaps, list) else ()


def _refused(ctx: ActionContext) -> Optional[str]:
    """Say why and return the reason when drafting isn't allowed right now (the soft cap or a stop), else None."""
    if ctx.guard.can_draft():
        return None
    reason = (ctx.guard.drafts_paused_reason() or "LLM work is stopped for now.").replace(" Scoring carries on.", "")
    _say(ctx, reason)   # "Scoring carries on" is about the daily run, not a button press
    return reason


def _crash_line(ctx: ActionContext, error: BaseException, what: str) -> str:
    """Plain words for the phone; the exception itself goes to the log (it may carry text from a posting)."""
    reason = stop_reason_for(error)
    if reason is not None:
        ctx.guard.stop(reason)
        return reason
    return f"Something went wrong with {what}. The details are in the server log."


def _draft_cv(ctx: ActionContext, row: Any) -> Optional[str]:
    """Returns None when it worked, else the one-line reason it didn't (the work pass records it on the action)."""
    if row["draft_state"] == "done" and row["docx_path"] and Path(row["docx_path"]).is_file():
        docx = Path(row["docx_path"])
        _send_file(ctx, docx, _caption("CV draft (already made)", row), _make_pdf_keyboard(row["id"]))
        _say(ctx, _gaps_message(_stored_gaps(row), row["draft_error"]))
        return None
    if ctx.drafter is None:
        text = "I can't draft CVs right now: the drafter isn't available on the server."
        _say(ctx, text)
        return text
    if (why := _refused(ctx)):
        return why
    try:
        outcome = ctx.drafter(row)
    except ToolUnavailable as e:
        text = f"I can't draft CVs right now: {e}"
        _say(ctx, text)
        return text
    ctx.store.save_draft(row["id"], state=outcome.state, now=ctx.now(), docx_path=outcome.docx_path,
                         warnings_path=outcome.warnings_path,
                         error=outcome.note if outcome.state == "done" else outcome.error, gaps=outcome.gaps)
    if outcome.state != "done" or not outcome.docx_path:
        _say(ctx, f"I couldn't draft the CV for {_title(row)}: {outcome.error or 'no reason recorded'}")
        return outcome.error or "no reason recorded"
    docx = Path(outcome.docx_path)
    if not (row["draft_folder"] or ""):
        ctx.store.set_draft_folder(row["id"], str(docx.parent))
    _send_file(ctx, docx, _caption("CV draft", row), _make_pdf_keyboard(row["id"]))
    _say(ctx, _gaps_message(outcome.gaps, outcome.note))
    return None


def _make_pdf(ctx: ActionContext, row: Any) -> Optional[str]:
    def refuse(text: str) -> str:
        _say(ctx, text)
        return text

    if row["draft_state"] != "done" or not row["docx_path"]:
        return refuse(f"There's no CV draft for {_title(row)} yet. Tap Draft CV first.")
    docx = Path(row["docx_path"])
    if not docx.is_file():
        return refuse(f"The CV draft file for {_title(row)} isn't on the server yet.")
    if ctx.converter is None:
        return refuse("I can't make PDFs: LibreOffice isn't installed on the server.")
    try:
        pdf = ctx.converter(docx, docx.with_suffix(".pdf"))   # always from the DOCX as it is now: his edits count
    except PdfExportError as e:
        return refuse(f"I couldn't make the PDF for {_title(row)}: {e}")
    pages: Optional[int] = None
    try:
        pages = ctx.count_pages(pdf)
    except (OSError, ValueError):
        pass
    ctx.store.request_pdf(row["id"], now=ctx.now())
    ctx.store.save_pdf(row["id"], pdf_path=str(pdf), pages=pages, now=ctx.now())
    caption = _caption("PDF", row, f" ⚠ {pages} pages, over the {MAX_PAGES}-page rule" if pages and pages > MAX_PAGES else "")
    _send_file(ctx, Path(pdf), caption)
    return None


def _cover_letter(ctx: ActionContext, row: Any) -> Optional[str]:
    if ctx.cover_letter is None:
        text = "I can't write cover letters right now: the writer isn't available on the server."
        _say(ctx, text)
        return text
    if (why := _refused(ctx)):
        return why
    try:
        outcome = ctx.cover_letter(row)
    except ToolUnavailable as e:
        text = f"I can't write cover letters right now: {e}"
        _say(ctx, text)
        return text
    if outcome.state != "done":
        _say(ctx, f"I couldn't write the cover letter for {_title(row)}: {outcome.error or 'no reason recorded'}")
        return outcome.error or "no reason recorded"
    if outcome.path and Path(outcome.path).is_file():
        _send_file(ctx, Path(outcome.path), _caption("Cover letter", row))
    # The chat copy has no Markdown: the asterisks would show on the phone and be copied into a form. The file keeps them.
    _say(ctx, re.sub(r"\*\*(.+?)\*\*", r"\1", outcome.text or "(the letter is in the file)"))
    if outcome.note:
        _say(ctx, outcome.note)
    return None


def _dispatch(ctx: ActionContext, action: str, row: Any) -> Optional[str]:
    """Run one action. Returns None when it worked, else the reason it didn't."""
    if action == "draft_cv":
        return _draft_cv(ctx, row)
    if action == "make_pdf":
        return _make_pdf(ctx, row)
    if action == "draft_cover_letter":
        return _cover_letter(ctx, row)
    if action == "vault_commit":
        return None   # the dashboard already changed the vault; hunt.sh commits and pushes it after this pass
    raise ValueError(f"unknown action {action!r}")


def _report_stale(ctx: ActionContext) -> None:
    """Tell him, once per press, about presses a dead worker left running. They aren't run again."""
    now = ctx.now()
    for item in ctx.store.sweep_stale_actions(older_than=now - timedelta(minutes=ctx.stale_after_minutes), now=now):
        row = ctx.store.row(item["posting_id"])
        what = ACTION_LABELS.get(item["action"], item["action"])
        _say(ctx, "That didn't finish (the server restarted). Tap again.\n" + (f"{what}: {_title(row)}" if row else what))


def run_queue(ctx: ActionContext) -> int:
    """Run every queued action once, oldest first. Returns how many it ran. An action is claimed before it runs, so
    a crash leaves it `running` and it is never run a second time; one action's failure doesn't stop the rest."""
    _report_stale(ctx)
    ran = 0
    commit_words: list[str] = []
    if ctx.commit_message_path is not None:
        ctx.commit_message_path.unlink(missing_ok=True)   # one left by a pass that crashed isn't this pass's
    for item in ctx.store.queued_actions():
        if not ctx.store.claim_action(item["id"]):
            continue
        ran += 1
        state, note = "done", None
        try:
            row = ctx.store.row(item["posting_id"])
            if row is None:
                _say(ctx, "I can't find that posting.")
                state, note = "failed", "posting not found"
            else:
                why = _dispatch(ctx, item["action"], row)
                if why:
                    state, note = "failed", why[:300]
        except Exception as e:  # one bad action must not stop the others
            log.exception("action %s failed", item["id"])
            state, note = "failed", f"{type(e).__name__}: {str(e)[:200]}"
            _say(ctx, _crash_line(ctx, e, ACTION_LABELS.get(item["action"], "that")))
        ctx.store.finish_action(item["id"], state, note, now=ctx.now())
        if item["action"] == "vault_commit" and state == "done" and item["payload"] and item["payload"] not in commit_words:
            commit_words.append(item["payload"])
    if commit_words and ctx.commit_message_path is not None:
        try:
            ctx.commit_message_path.write_text("dashboard " + "; ".join(commit_words), encoding="utf-8", newline="\n")
        except OSError:
            log.exception("couldn't write the commit message for hunt.sh")
    if ran:
        try:
            ctx.rerender()
        except Exception:  # the labels and files are already saved; the next run re-renders the notes anyway
            log.exception("re-rendering the notes failed")
    return ran

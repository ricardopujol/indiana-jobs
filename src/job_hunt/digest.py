"""The Telegram digest: one card per top match, each with its buttons, then one summary message.

A card is plain text (titles never need Markdown escaping) plus an inline keyboard. A button's callback data is
`<action>:<posting id>`; the listener (telegram_bot.py) parses it back with `parse_callback`.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Mapping, Optional, Sequence

from src.job_hunt.http import Fetch, FetchError, retry_after_seconds
from src.job_hunt.note import NoteItem, application_text

# Telegram caps a message at 4096 characters (counted in UTF-16 units): stay well under.
TELEGRAM_LIMIT = 4000
CALLBACK_MAX = 64          # Telegram's limit on a button's callback data, in bytes
MAX_BUTTONS_PER_ROW = 2    # two big buttons per row read well on a phone

# action -> button label. The action is the first part of the callback data.
ACTION_LABELS = {
    "draft_cv": "Draft CV",
    "draft_cover_letter": "Draft cover letter",
    "applied": "Applied",
    "skipped": "Not interested",
    "make_pdf": "Make PDF",
    "undo": "Undo",   # callback data `undo:<posting id>:<label token>`: bound to the one label it was offered for
}
_CALLBACK = re.compile(r"([a-z_]+):([0-9]{1,15})(?::([0-9]{1,15}))?", re.ASCII)


class DigestSendError(RuntimeError):
    """The digest didn't reach Telegram. The message never contains the bot token."""


@dataclass(frozen=True)
class Card:
    text: str
    keyboard: Mapping[str, Any]   # Telegram's reply_markup: {"inline_keyboard": [[{text, callback_data}, ...], ...]}


def callback_data(action: str, posting_id: int) -> str:
    data = f"{action}:{posting_id}"
    if action not in ACTION_LABELS or len(data.encode()) > CALLBACK_MAX:
        raise ValueError(f"bad callback {data[:40]!r}")
    return data


def undo_callback(posting_id: int, token: int) -> str:
    return f"undo:{posting_id}:{token}"


def parse_callback(data: object) -> Optional[tuple[str, int]]:
    """(action, posting id) from a button's callback data, or None for anything that isn't exactly ours."""
    parsed = parse_callback_token(data)
    return None if parsed is None else parsed[:2]


def parse_callback_token(data: object) -> Optional[tuple[str, int, Optional[int]]]:
    """(action, posting id, label token) - the token only on an Undo, None on an old `undo:<id>` and on every
    other action; anything that isn't exactly ours is None."""
    if not isinstance(data, str) or len(data.encode()) > CALLBACK_MAX:
        return None
    m = _CALLBACK.fullmatch(data)
    if m is None or m.group(1) not in ACTION_LABELS:
        return None
    if m.group(3) is not None and m.group(1) != "undo":
        return None
    return m.group(1), int(m.group(2)), int(m.group(3)) if m.group(3) is not None else None


def keyboard_for(posting_id: int, *, has_draft: bool) -> dict[str, Any]:
    """The four actions, plus Make PDF once a CV draft exists."""
    actions = ["draft_cv", "draft_cover_letter", "applied", "skipped"] + (["make_pdf"] if has_draft else [])
    buttons = [{"text": ACTION_LABELS[a], "callback_data": callback_data(a, posting_id)} for a in actions]
    rows = [buttons[i:i + MAX_BUTTONS_PER_ROW] for i in range(0, len(buttons), MAX_BUTTONS_PER_ROW)]
    return {"inline_keyboard": rows}


OFF_TELEGRAM = ("unclear", "wrong", "pending")   # location_check values that never get a card


def select_top(matches: Sequence[NoteItem], *, min_score: int, limit: int) -> list[NoteItem]:
    """The matches that get a card: at the bar (judged before the rate-floor penalty), best first, at most `limit`.
    A match whose location the judge couldn't confirm (or found wrong, on a starred job) is dashboard only."""
    eligible = [m for m in matches if m.score is not None and m.score + m.floor_penalty >= min_score
                and m.location_check not in OFF_TELEGRAM]
    eligible.sort(key=lambda m: (-m.score, not m.favorite))   # stable: ties keep the note's order
    return eligible[:max(0, limit)]


def build_card(m: NoteItem, *, track_labels: Mapping[str, str] = {}) -> Card:
    star = " ⭐" if m.favorite else ""
    head = f"{m.score}/10{star} · {m.title} · {m.company}"
    if m.track in track_labels:
        head += f" · {track_labels[m.track]}"
    link = m.url if m.url.lower().startswith(("http://", "https://")) else ""
    note = f"✍ {application_text(m.application_code)}" if application_text(m.application_code) else ""
    text = "\n".join(part for part in (head, m.why, note, link) if part)
    if len(text) > TELEGRAM_LIMIT:
        text = text[:TELEGRAM_LIMIT - 1] + "…"
    return Card(text=text, keyboard=keyboard_for(m.posting_id, has_draft=bool(m.draft_link)))


def _matches(n: int, *, more: bool = False) -> str:
    return f"{n} {'more ' if more else ''}match{'' if n == 1 else 'es'}"


def build_summary(
    day: date,
    total: int,
    *,
    shown: int,
    month_spend: Optional[float],
    monthly_limit: float,
    new_postings: Optional[int] = None,
    scored: Optional[int] = None,
    notices: Sequence[str] = (),
) -> str:
    """The one message after the cards: the counts, how many matches only the dashboard shows, and the spend line."""
    spend = f"${month_spend:.2f}" if month_spend is not None else "unknown (spend ledger unreadable)"
    lines = [f"Job hunt {day.isoformat()}: {_matches(total)}"]
    more = total - shown
    if more > 0:
        lines.append(f"+{_matches(more, more=True)} on the dashboard" if shown else f"{_matches(more)} on the dashboard")
    if new_postings is not None and scored is not None:
        lines.append(f"{new_postings} new postings, {scored} scored")
    lines.append(f"Month spend: {spend} of ${monthly_limit:.2f}")
    lines += [f"! {notice[:300]}" for notice in notices]
    return "\n".join(lines)[:TELEGRAM_LIMIT]


def send_telegram(text: str, *, token: str, chat_id: str, fetch: Fetch,
                  reply_markup: Optional[Mapping[str, Any]] = None,
                  sleep: Callable[[float], None] = time.sleep) -> None:
    """Send one message. A 429 waits what Telegram asks (30 s at most) and tries again, twice at most."""
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body: dict[str, Any] = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if reply_markup is not None:
        body["reply_markup"] = reply_markup
    for attempt in range(3):
        try:
            r = fetch("POST", url, json_body=body)
        except FetchError:
            raise DigestSendError("couldn't reach api.telegram.org") from None
        wait = retry_after_seconds(r)
        if wait is not None and attempt < 2:
            sleep(wait)
            continue
        if r.status != 200:
            raise DigestSendError(f"Telegram answered HTTP {r.status}")
        return


def send_digest(cards: Sequence[Card], summary: str, *, token: str, chat_id: str, fetch: Fetch,
                sleep: Callable[[float], None] = time.sleep) -> None:
    """Every card with its keyboard, then the summary. A card that fails doesn't stop the rest: the first error is
    raised at the end (the summary still goes out, and the note has every match anyway)."""
    first: Optional[DigestSendError] = None
    for card in cards:
        try:
            send_telegram(card.text, token=token, chat_id=chat_id, fetch=fetch, reply_markup=card.keyboard, sleep=sleep)
        except DigestSendError as e:
            first = first or e
    try:
        send_telegram(summary, token=token, chat_id=chat_id, fetch=fetch, sleep=sleep)
    except DigestSendError as e:
        first = first or e
    if first is not None:
        raise first

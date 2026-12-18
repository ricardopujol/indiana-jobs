"""The daily vault note: render it from the store, and read the owner's ticks back.

The note is a projection of the database (frontmatter `source: job-hunt`).
Item ticks only move a posting out of `new`: `[x]` applied, `[-]` not
interested; both become labels. A ticked "make PDF" line queues a PDF of the
current DOCX. Any other disagreement goes to the database, and the next run
re-renders the note.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Collection, Iterable, Mapping, Optional, Sequence

from src.job_hunt.models import clean_application_code, is_upwork_url

if TYPE_CHECKING:
    from src.job_hunt.store import Store

log = logging.getLogger(__name__)

NOTE_PREFIX = "Job Hunt "
_BOX = {"new": " ", "applied": "x", "skipped": "-", "expired": "-"}
_CLAIM = {" ": "new", "x": "applied", "X": "applied", "-": "skipped"}
_ITEM_LINE = re.compile(r"^- \[(?P<box>[ xX-])\] .*%%jh:(?P<id>\d+)%%\s*$")
_PDF_LINE = re.compile(r"^\s+- \[(?P<box>[ xX])\] .*%%jhpdf:(?P<id>\d+)%%\s*$")
_DRAFT_LINE = re.compile(r"^\s+- \[(?P<box>[ xX])\] .*%%jhdraft:(?P<id>\d+)%%\s*$")
_PROPOSAL_LINE = re.compile(r"^\s+- \[(?P<box>[ xX])\] .*%%jhprop:(?P<id>\d+)%%\s*$")
GUARD_FLAG = "suspicious hidden or instruction-like text was flagged (posting_guard)"
WAITING_NOTE = "CV draft waits for the automation CV mode"
MAX_PAGES = 2


@dataclass(frozen=True)
class NoteItem:
    posting_id: int
    status: str
    title: str
    company: str
    url: str
    track: str = ""
    score: Optional[int] = None
    why: str = ""
    favorite: bool = False
    flags: tuple[str, ...] = ()
    draft_link: Optional[str] = None   # vault-relative path of the DOCX
    draft_note: Optional[str] = None   # why there's no draft, or a page-fit warning on a done one
    pdf_state: str = "none"            # none | requested | done
    pdf_link: Optional[str] = None
    pdf_note: Optional[str] = None
    gate_reason: Optional[str] = None  # set when a gate dropped it
    draft_hold: str = ""               # "hold" | "queued": a guard-flagged or thin match waits for "draft anyway"
    hold_reason: str = ""              # "guard" | "thin": why it is held
    application_code: str = ""         # a code word the source asks applicants to mention
    proposal_state: str = "none"       # none | offer | requested | done | failed (Upwork matches only)
    proposal_link: Optional[str] = None   # vault-relative path of the proposal file
    proposal_note: Optional[str] = None   # a done proposal's warning, or why a failed one failed
    floor_penalty: int = 0             # points the Upwork rate floor took off: the bar judges score + this
    dup_of: Optional[int] = None       # the id of the labelled posting this is another board's copy of
    gaps: tuple[str, ...] = ()         # what the CV draft couldn't cover (the cover letter's job)
    location_check: str = ""          # the location judge: '' (not judged) | ok | wrong | unclear


@dataclass(frozen=True)
class NoteContext:
    day: date
    previous_note: str
    profile_note: str
    tags: Sequence[str]
    month_spend: Optional[float]
    monthly_limit: float
    show_threshold: int = 6
    tracks: Sequence[tuple[str, str]] = ()   # (key, label) in config order
    learning_until: Optional[date] = None
    notices: Sequence[str] = ()
    info: Sequence[str] = ()   # plain lines under the spend line (not warnings)


def application_text(code: object, *, code_style: bool = False) -> str:
    """What to do when applying, from a code word. The tag RemoteOK also asks for is unique to whoever views the
    posting (it encodes the viewer), so it is never stored or shown: the one on the posting page is the right one."""
    word = clean_application_code(code)
    if not word:
        return ""
    shown = f"`{word}`" if code_style else word  # backticks: Obsidian leaves ==, __ and friends alone inside them
    return f"When applying, mention {shown} and the tag shown on the posting page"


def note_name(day: date) -> str:
    return f"{NOTE_PREFIX}{day.isoformat()}"


def note_day(stem: str) -> Optional[date]:
    if not stem.startswith(NOTE_PREFIX):
        return None
    try:
        return date.fromisoformat(stem[len(NOTE_PREFIX):])
    except ValueError:
        return None


def previous_note_name(notes_dir: Path, day: date) -> str:
    best: Optional[date] = None
    if notes_dir.is_dir():
        for path in notes_dir.glob(f"{NOTE_PREFIX}*.md"):
            d = note_day(path.stem)
            if d and d < day and (best is None or d > best):
                best = d
    return note_name(best or day - timedelta(days=1))


def _clean(text: object) -> str:
    """One line, no Obsidian comment markers: nothing can fake or split a tickable line."""
    return " ".join(str(text or "").replace("%%", "").split())


def _link_target(text: object) -> str:
    return _clean(text).replace("[", "").replace("]", "").replace("|", "")


def _url(text: object) -> str:
    """A link target: http(s) only (anything else is not linked at all), no whitespace, no angle brackets."""
    cleaned = "".join(str(text or "").split()).replace("<", "%3C").replace(">", "%3E")
    return cleaned if cleaned.lower().startswith(("http://", "https://")) else ""


def _vault_link(path_str: str, vault_root: Path) -> str:
    path = Path(path_str)
    try:
        return path.relative_to(vault_root).as_posix()
    except ValueError:
        return path.name


def _proposal_from_row(row: Mapping, *, vault_root: Path, threshold: int) -> tuple[str, Optional[str], Optional[str]]:
    """(state, link, note) of an Upwork match's proposal box."""
    status = row["proposal_status"]
    if status == "done":
        link = _vault_link(row["proposal_path"], vault_root) if row["proposal_path"] else None
        return "done", link, row["proposal_error"] or None
    if status == "failed":   # final: shown unticked, and ticking it again is how he pays for another try
        return "failed", None, row["proposal_error"] or "failed"
    if status == "requested":
        return "requested", None, None
    # Marked down, not hidden: the bar judges the score before the rate-floor penalty; a favourite always shows.
    # A thin posting (a snippet) gives the model nothing to answer, so it gets no box.
    if (is_upwork_url(row["url"]) and row["gate"] == "kept" and row["score"] is not None and not row["thin"]
            and (row["score"] + (row["floor_penalty"] or 0) >= threshold or row["favorite"])):
        return "offer", None, None
    return "none", None, None


def item_from_row(row: Mapping, *, vault_root: Path, draft_threshold: int,
                  waiting_tracks: Collection[str], max_draft_attempts: int = 0,
                  max_score_attempts: int = 0, proposal_threshold: Optional[int] = None) -> NoteItem:
    flags = list(json.loads(row["flags"])) if row["flags"] else []
    if (max_score_attempts and row["score"] is None and (row["score_failures"] or 0) >= max_score_attempts):
        flags.append(f"unscorable: scoring failed {row['score_failures']} times, so it isn't sent again")
    if row["guard_alarm"]:
        flags.append(GUARD_FLAG)
    link = note = None
    if row["draft_state"] == "done" and row["docx_path"]:
        link = _vault_link(row["docx_path"], vault_root)
        note = row["draft_error"] or None  # a done draft's page-fit warning (drafter: DraftOutcome.note)
    elif row["draft_state"] in ("failed", "skipped"):
        reason = row["draft_error"] or row["draft_state"]
        if (row["draft_state"] == "failed" and max_draft_attempts
                and (row["draft_attempts"] or 0) >= max_draft_attempts):
            reason = f"⚠ gave up after {row['draft_attempts']} attempts: {reason}"
        note = f"no CV draft: {reason}"
    elif (row["track"] in waiting_tracks and row["gate"] == "kept" and row["score"] is not None
          and row["score"] >= draft_threshold):
        note = WAITING_NOTE
    draft_hold = ""
    held_by = "guard" if row["guard_alarm"] else ("thin" if row["thin"] else "")
    if (held_by and link is None and row["gate"] == "kept" and row["score"] is not None
            and row["score"] >= draft_threshold and row["track"] not in waiting_tracks
            and row["draft_state"] not in ("done", "skipped")):
        draft_hold = "queued" if row["draft_anyway"] else "hold"
    pdf_state, pdf_link, pdf_note = "none", None, None
    if row["pdf_path"]:
        pdf_state, pdf_link = "done", _vault_link(row["pdf_path"], vault_root)
        if row["pdf_pages"] and row["pdf_pages"] > MAX_PAGES:
            pdf_note = f"⚠ {row['pdf_pages']} pages, over the {MAX_PAGES}-page rule"
    elif row["pdf_requested"]:
        pdf_state = "requested"
    proposal_state, proposal_link, proposal_note = _proposal_from_row(
        row, vault_root=vault_root,
        threshold=draft_threshold if proposal_threshold is None else proposal_threshold)
    return NoteItem(
        posting_id=row["id"], status=row["status"], title=row["title"], company=row["company"], url=row["url"],
        track=row["track"], score=row["score"], why=row["why"] or "", favorite=bool(row["favorite"]),
        flags=tuple(flags), draft_link=link, draft_note=note, pdf_state=pdf_state, pdf_link=pdf_link,
        pdf_note=pdf_note, gate_reason=row["gate_reason"] if row["gate"] == "dropped" else None,
        draft_hold=draft_hold, hold_reason=held_by if draft_hold else "",
        application_code=clean_application_code(row["application_code"]), floor_penalty=row["floor_penalty"] or 0,
        proposal_state=proposal_state, proposal_link=proposal_link, proposal_note=proposal_note,
        dup_of=_optional(row, "dup_of"), gaps=_gaps_from_row(row),
        location_check=_optional(row, "location_check") or "",
    )


def _optional(row: Mapping, key: str):
    """A column an older row (or a test's dict) may not have."""
    try:
        return row[key]
    except (KeyError, IndexError):
        return None


def _gaps_from_row(row: Mapping) -> tuple[str, ...]:
    raw = _optional(row, "draft_gaps")
    try:
        gaps = json.loads(raw) if raw else []
    except ValueError:
        return ()
    return tuple(str(g) for g in gaps) if isinstance(gaps, list) else ()


def render_item(it: NoteItem) -> list[str]:
    head = f"**{it.score}/10**" if it.score is not None else "**unscored**"
    if it.favorite:
        head += " ⭐"
    parts = [f"{head} {_clean(it.title)}".rstrip(), _clean(it.company) or "Unknown company"]
    if _url(it.url):
        parts.append(f"[posting](<{_url(it.url)}>)")
    docx = _link_target(it.draft_link) if it.draft_link else ""
    if docx:
        parts.append(f"[[{docx}|CV draft]]")
    if it.status == "expired":
        parts.append("expired")
    lines = [f"- [{_BOX[it.status]}] " + " · ".join(parts) + f" %%jh:{it.posting_id}%%"]
    detail = " ".join(p for p in (
        f"dup of labelled #{it.dup_of}: you already dealt with this job on another board." if it.dup_of else "",
        _clean(it.why),
        " ".join(f"⚠ {_clean(f)}" for f in it.flags),
        f"({_clean(it.draft_note)})" if it.draft_note else "",
    ) if p)
    if detail:
        lines.append(f"    - {detail}")
    apply_line = application_text(it.application_code, code_style=True)
    if apply_line:
        lines.append(f"    - ✍ {apply_line}")
    if it.draft_hold == "queued":
        lines.append(f"    - [x] draft anyway (queued) %%jhdraft:{it.posting_id}%%")
    elif it.draft_hold == "hold":
        why = ("the text is thin, so a CV would be adapted to a snippet: open the posting first, then tick"
               if it.hold_reason == "thin" else "the guard flagged this text, so no CV draft until you tick")
        lines.append(f"    - [ ] draft anyway ({why}) %%jhdraft:{it.posting_id}%%")
    if docx:
        if it.pdf_state == "done" and _link_target(it.pdf_link):
            extra = f" ({_clean(it.pdf_note)})" if it.pdf_note else ""
            lines.append(f"    - [x] PDF: [[{_link_target(it.pdf_link)}|PDF]]{extra} %%jhpdf:{it.posting_id}%%")
        elif it.pdf_state in ("requested", "done"):
            lines.append(f"    - [x] make PDF (queued for hunt pdf) %%jhpdf:{it.posting_id}%%")
        else:
            lines.append(f"    - [ ] make PDF %%jhpdf:{it.posting_id}%%")
    lines += _proposal_lines(it)
    return lines


def _proposal_lines(it: NoteItem) -> list[str]:
    mark = f"%%jhprop:{it.posting_id}%%"
    note = _clean(it.proposal_note)
    if it.proposal_state == "offer":
        return [f"    - [ ] draft proposal (about $0.05) {mark}"]
    if it.proposal_state == "requested":
        return [f"    - [x] draft proposal (queued for hunt pdf) {mark}"]
    if it.proposal_state == "done":
        link = _link_target(it.proposal_link) if it.proposal_link else ""
        extra = f" (⚠ {note})" if note else ""
        return [f"    - [x] proposal: [[{link}|Proposal]]{extra} {mark}" if link
                else f"    - [x] draft proposal (done, file not found){extra} {mark}"]
    if it.proposal_state == "failed":
        return [f"    - [ ] draft proposal (failed: {note or 'no reason recorded'} · tick to try again, about $0.05) {mark}"]
    return []


def _spend_line(ctx: NoteContext) -> str:
    if ctx.month_spend is None:
        return f"Month spend: unknown (spend ledger unreadable), limit ${ctx.monthly_limit:.2f}"
    return f"Month spend: ${ctx.month_spend:.2f} of ${ctx.monthly_limit:.2f}"


def _lines(items: Iterable[NoteItem]) -> list[str]:
    return [ln for it in items for ln in render_item(it)]


def render_note(ctx: NoteContext, items: Sequence[NoteItem]) -> str:
    kept = [i for i in items if not i.gate_reason]
    dropped = [i for i in items if i.gate_reason]
    dups = [i for i in kept if i.dup_of]   # a labelled job's copy from another board: never a match
    kept = [i for i in kept if not i.dup_of]
    matches = [i for i in kept if i.score is not None
               and (i.score + i.floor_penalty >= ctx.show_threshold or i.favorite)]
    below = dups + [i for i in kept if i.score is not None and i not in matches]
    unscored = [i for i in kept if i.score is None]

    out = ["---", "source: job-hunt", f"date: {ctx.day.isoformat()}", "tags:", *[f"  - {t}" for t in ctx.tags],
           "---", "", f"# {note_name(ctx.day)}", "",
           f"Previous: [[{ctx.previous_note}]] · Profile: [[{ctx.profile_note}]]", "", _spend_line(ctx)]
    if ctx.learning_until:
        out.append(f"Learning month: showing {ctx.show_threshold}+ until {ctx.learning_until.isoformat()}."
                   " Tick [x] applied or [-] not interested: every tick teaches the scorer.")
    out += [_clean(line) for line in ctx.info]
    out.append("")
    for notice in ctx.notices:
        out += [f"> [!warning] {_clean(notice)}", ""]

    out += [f"## Matches ({len(matches)})", ""]
    if not matches:
        out.append("No matches today.")
    labels = dict(ctx.tracks)
    order = [k for k, _ in ctx.tracks] + sorted({i.track for i in matches} - set(labels))
    for key in order:
        group = [i for i in matches if i.track == key]
        if group:
            out += [f"### {_clean(labels.get(key, key or 'Other'))} ({len(group)})", "", *_lines(group), ""]
    if below:
        out += ["", f"## Below {ctx.show_threshold}/10 ({len(below)})", "", *_lines(below)]
    if unscored:
        out += ["", f"## Not scored yet ({len(unscored)})", "", *_lines(unscored)]
    if dropped:
        out += ["", f"## Dropped by the gates ({len(dropped)})", ""]
        out += [f"- {_clean(i.title) or 'Untitled'} · {_clean(i.company) or 'Unknown company'} · dropped: "
                f"{_clean(i.gate_reason)}" for i in dropped]
    return "\n".join(out) + "\n"


def parse_ticks(text: str) -> dict[int, str]:
    ticks: dict[int, str] = {}
    for line in text.splitlines():
        m = _ITEM_LINE.match(line)
        if m:
            ticks[int(m.group("id"))] = _CLAIM[m.group("box")]
    return ticks


def parse_pdf_ticks(text: str) -> set[int]:
    return {int(m.group("id")) for m in map(_PDF_LINE.match, text.splitlines()) if m and m.group("box") in "xX"}


def parse_draft_ticks(text: str) -> set[int]:
    return {int(m.group("id")) for m in map(_DRAFT_LINE.match, text.splitlines()) if m and m.group("box") in "xX"}


def parse_proposal_ticks(text: str) -> set[int]:
    return {int(m.group("id")) for m in map(_PROPOSAL_LINE.match, text.splitlines()) if m and m.group("box") in "xX"}


def apply_proposal_ticks(store: "Store", posting_ids: Iterable[int], *, now: datetime) -> int:
    return sum(store.request_proposal(pid, now=now) for pid in posting_ids)


def apply_draft_ticks(store: "Store", posting_ids: Iterable[int], *, now: datetime) -> int:
    return sum(store.request_draft(pid, now=now) for pid in posting_ids)


def box_for(status: str) -> str:
    """The checkbox character a note line carries for this status."""
    return _BOX[status]


def apply_ticks(store: "Store", ticks: Mapping[int, str], *, now: datetime) -> int:
    """A tick moves a posting out of `new` and labels it; on any other disagreement the DB wins.

    A box that still shows what the note was last rendered with isn't a tick: the owner didn't touch it. Without this,
    a Telegram Undo made after a render would be reverted by the stale box on the next pass."""
    applied = 0
    for posting_id, claim in ticks.items():
        if claim == "new":
            continue
        rendered = store.rendered_box(posting_id)
        if rendered is not None and _CLAIM.get(rendered) == claim:
            log.info("ignored the box of #%s: it's as rendered, not a new tick", posting_id)
            continue
        applied += store.label_if_new(posting_id, claim, origin="note", now=now) is not None
    return applied


def apply_pdf_ticks(store: "Store", posting_ids: Iterable[int], *, now: datetime) -> int:
    return sum(store.request_pdf(pid, now=now) for pid in posting_ids)


def write_note(notes_dir: Path, day: date, text: str) -> Path:
    notes_dir.mkdir(parents=True, exist_ok=True)
    path = notes_dir / f"{note_name(day)}.md"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)
    return path

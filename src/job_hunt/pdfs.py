"""`hunt pdf`: PDFs from each approved draft's current DOCX (possibly edited by the owner), and the Upwork
proposals he ticked "draft proposal" on.

It never regenerates or overwrites a DOCX. The PDF goes next to it, with the
same name. Requests come from ticked "make PDF" lines in the note; a failure
leaves the request queued for the next `hunt pdf`. The owner's edits can push a
DOCX past the 2-page rule, so the page count is reported and the note warns.
The same pass drafts the ticked proposals (proposals.py), under the same spend guard and soft cap.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from src.job_hunt.config import HuntConfig, local_day
from src.job_hunt.note import MAX_PAGES
from src.job_hunt.pipeline import read_ticks, render_notes, show_threshold_for
from src.job_hunt.proposals import Proposer, make_proposals
from src.job_hunt.spend import SpendGuard
from src.job_hunt.store import LedgerUnreadable, Store, month_of
from src.pdf_export import PdfExportError

Converter = Callable[[Path, Path], Path]   # (docx, target pdf) -> the PDF written
PageCounter = Callable[[Path], int]
# Builds the proposal drafter only when a proposal is queued: (the drafter or None, notices for the console).
ProposerFactory = Callable[[], tuple[Optional[Proposer], list[str]]]


@dataclass
class PdfReport:
    queued: int = 0
    made: int = 0
    over_page_limit: int = 0
    failed: list[str] = field(default_factory=list)
    proposals_queued: int = 0
    proposals_made: int = 0
    proposals_failed: list[str] = field(default_factory=list)
    proposals_paused_reason: Optional[str] = None
    pdfs_skipped: int = 0   # PDFs waiting because there is no LibreOffice on this machine
    notices: list[str] = field(default_factory=list)


def make_pdfs(store: Store, *, convert: Converter, count_pages: PageCounter, now: datetime) -> PdfReport:
    report = PdfReport()
    queue = store.pdf_queue()
    report.queued = len(queue)
    for row in queue:
        docx = Path(row["docx_path"])
        if not docx.exists():
            report.failed.append(f"{row['title']} · {row['company']}: DOCX missing at {docx}")
            continue
        try:
            produced = convert(docx, docx.with_suffix(".pdf"))
        except PdfExportError as e:
            report.failed.append(f"{row['title']} · {row['company']}: {e}")
            continue
        pages: Optional[int] = None
        try:
            pages = count_pages(produced)
        except (OSError, ValueError):
            pass
        store.save_pdf(row["id"], pdf_path=str(produced), pages=pages, now=now)
        report.made += 1
        report.over_page_limit += bool(pages and pages > MAX_PAGES)
    return report


def run_pdf(cfg: HuntConfig, store: Store, *, notes_dir: Path, vault_root: Path, now: datetime,
            convert: Optional[Converter], count_pages: PageCounter, make_proposer: Optional[ProposerFactory] = None,
            guard: Optional[SpendGuard] = None) -> PdfReport:
    """One pass: read the ticks, make the PDFs, draft the proposals, read the ticks again, re-render the notes.
    `convert=None` (no LibreOffice here) skips only the PDFs, with a notice; ticks and proposals still run."""
    day = local_day(cfg, now)
    since = day - timedelta(days=cfg.rerender_days)
    read_ticks(store, notes_dir, since=since, now=now)
    if convert is None:
        report = PdfReport()
        report.pdfs_skipped = len(store.pdf_queue())
        report.notices.append("LibreOffice not found (install it or set CV_PIPELINE_SOFFICE): PDFs are skipped this pass"
                              f"{f', {report.pdfs_skipped} waiting' if report.pdfs_skipped else ''}.")
    else:
        report = make_pdfs(store, convert=convert, count_pages=count_pages, now=now)
    waiting = store.proposal_queue()
    report.proposals_queued = len(waiting)
    if waiting and make_proposer is not None and guard is not None:
        proposer, notices = make_proposer()
        report.notices += notices
        if proposer is not None:
            made = make_proposals(store, proposer, guard, now=now)
            report.proposals_made, report.proposals_failed = made.made, made.failed
            report.proposals_paused_reason = made.paused_reason
    # Drafting takes minutes: a tick he made meanwhile is read now, so the full re-render below can't undo it.
    read_ticks(store, notes_dir, since=since, now=now)
    rerender_notes(cfg, store, notes_dir=notes_dir, vault_root=vault_root, now=now)
    return report


def rerender_notes(cfg: HuntConfig, store: Store, *, notes_dir: Path, vault_root: Path, now: datetime) -> None:
    """Re-render the day notes from the database (today's notices kept), after something changed a posting."""
    day = local_day(cfg, now)
    threshold, until = show_threshold_for(cfg, store, day, record=False)
    try:
        spend: Optional[float] = store.month_spend(month_of(now))
    except LedgerUnreadable:
        spend = None
    last = store.last_run() or {}
    notices = last.get("notices", []) if last.get("day") == day.isoformat() else []
    render_notes(store, cfg, day=day, notes_dir=notes_dir, vault_root=vault_root, month_spend=spend,
                 show_threshold=threshold, learning_until=until, notices=notices, dry_run=False)

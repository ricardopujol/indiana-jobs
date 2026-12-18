import hashlib
from datetime import timedelta
from pathlib import Path

from src.job_hunt.pdfs import run_pdf
from src.job_hunt.store import Store
from src.pdf_export import PdfExportError
from tests.job_hunt.test_pipeline import NOW, _cfg, _run


def _drafted_vault(tmp_path):
    """A run, with real (fake-content) DOCX files where the drafts point."""
    store = Store(tmp_path / "h.db")
    _run(store, tmp_path)
    for row in store.conn.execute("SELECT posting_id, docx_path FROM drafts WHERE docx_path IS NOT NULL"):
        target = Path(row["docx_path"])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"PK\x03\x04 edited by the owner " + str(row["posting_id"]).encode())
    return store


def _tick_pdf(tmp_path, posting_id):
    path = tmp_path / "vault" / "Job Hunt" / "Job Hunt 2026-11-07.md"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace(f"    - [ ] make PDF %%jhpdf:{posting_id}%%", f"    - [x] make PDF %%jhpdf:{posting_id}%%"),
                    encoding="utf-8")
    return path


class StubLibreOffice:
    def __init__(self, pages=2, fail=False):
        self.calls, self.pages, self.fail = [], pages, fail

    def convert(self, docx, target):
        self.calls.append(docx)
        if self.fail:
            raise PdfExportError("LibreOffice not found")
        target.write_bytes(b"%PDF-1.4 fake")
        return target

    def count(self, pdf):
        return self.pages


def _pdf(store, tmp_path, lo, now=NOW + timedelta(hours=1)):
    return run_pdf(_cfg(), store, notes_dir=tmp_path / "vault" / "Job Hunt", vault_root=tmp_path / "vault",
                   now=now, convert=lo.convert, count_pages=lo.count)


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_converts_only_ticked_drafts_and_leaves_the_docx_untouched(tmp_path):
    store = _drafted_vault(tmp_path)
    docx1, docx4 = (Path(store.row(i)["docx_path"]) for i in (1, 4))
    before = (_sha(docx1), _sha(docx4))
    note = _tick_pdf(tmp_path, 1)
    lo = StubLibreOffice()
    report = _pdf(store, tmp_path, lo)
    assert (report.queued, report.made, report.failed) == (1, 1, [])
    assert lo.calls == [docx1]
    assert (_sha(docx1), _sha(docx4)) == before
    assert docx1.with_suffix(".pdf").exists() and not docx4.with_suffix(".pdf").exists()
    assert "    - [x] PDF: [[Job Hunt/CV drafts/Riot Games - Senior Sound Designer/cv.pdf|PDF]] %%jhpdf:1%%" in note.read_text(encoding="utf-8")


def test_is_idempotent(tmp_path):
    store = _drafted_vault(tmp_path)
    _tick_pdf(tmp_path, 1)
    lo = StubLibreOffice()
    _pdf(store, tmp_path, lo)
    again = _pdf(store, tmp_path, lo, now=NOW + timedelta(hours=2))
    assert (again.queued, again.made) == (0, 0) and len(lo.calls) == 1


def test_over_two_pages_is_flagged_in_the_note(tmp_path):
    """The owner's edits can push the DOCX past the 2-page rule; the PDF step is where that shows."""
    store = _drafted_vault(tmp_path)
    note = _tick_pdf(tmp_path, 1)
    report = _pdf(store, tmp_path, StubLibreOffice(pages=3))
    assert report.over_page_limit == 1 and "3 pages, over the 2-page rule" in note.read_text(encoding="utf-8")


def test_a_missing_docx_or_a_converter_failure_is_reported_and_retried_next_time(tmp_path):
    store = _drafted_vault(tmp_path)
    _tick_pdf(tmp_path, 1)
    failing = _pdf(store, tmp_path, StubLibreOffice(fail=True))
    assert failing.made == 0 and "LibreOffice not found" in failing.failed[0]
    Path(store.row(1)["docx_path"]).unlink()
    missing = _pdf(store, tmp_path, StubLibreOffice(), now=NOW + timedelta(hours=2))
    assert missing.made == 0 and "DOCX missing" in missing.failed[0]


# --- the same 10-minute pass drafts the proposals ticked in the note ----------------------------------------------------

from src.job_hunt.drafter import DraftOutcome  # noqa: E402
from src.job_hunt.proposals import AllowedLink, ProposalContext, draft_proposal  # noqa: E402
from src.job_hunt.spend import SpendGuard, SpendStopped  # noqa: E402
from src.job_hunt.config import Budget  # noqa: E402
from tests.job_hunt.test_pipeline import _note, _prop_line, _tick_proposal, _upwork_run  # noqa: E402

PORTFOLIO = AllowedLink("Portfolio", "https://jamie-rivera.example.com/")
MUSIC = AllowedLink("Music", "https://jamie-rivera.example.com/music")
LATER = NOW + timedelta(hours=1)


class ReplyClient:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), 0

    def call_json(self, **kwargs):
        self.calls += 1
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, BaseException):
            raise reply
        return reply


def _proposal_vault(tmp_path):
    store = Store(tmp_path / "h.db")
    _upwork_run(store, tmp_path)
    _tick_proposal(tmp_path)
    return store


def _ctx(tmp_path, client):
    return ProposalContext(client=client, system_prompt="S", brief="b", cv_facts="{}", links=[PORTFOLIO, MUSIC], voice="v",
                           banned_phrases=["AAA"], drafts_dir=tmp_path / "vault" / "Job Hunt" / "CV drafts",
                           profile_note="Jamie Rivera - Professional Experience", tags=("job-hunt", "career", "x"),
                           model="claude-sonnet-5-5")


def _proposal_pass(store, tmp_path, client, *, cfg=None, now=LATER, wrap=None, soffice=True):
    cfg = cfg or _cfg()
    guard = SpendGuard(store, cfg.budget, cfg.pricing, run_id="p", now=now)
    ctx = _ctx(tmp_path, client)

    def draft(row):
        return draft_proposal(row, ctx, on_folder=lambda pid, folder: store.set_draft_folder(pid, folder))

    lo = StubLibreOffice()
    return run_pdf(cfg, store, notes_dir=tmp_path / "vault" / "Job Hunt", vault_root=tmp_path / "vault", now=now,
                   convert=lo.convert if soffice else None, count_pages=lo.count, guard=guard,
                   make_proposer=lambda: ((wrap(draft) if wrap else draft), []))


GOOD = {"proposal": " ".join(["word"] * 115) + " https://jamie-rivera.example.com/ https://jamie-rivera.example.com/music Fit?"}


def test_a_ticked_proposal_is_drafted_written_and_linked_in_the_note(tmp_path):
    store = _proposal_vault(tmp_path)
    client = ReplyClient(GOOD)
    report = _proposal_pass(store, tmp_path, client)
    assert (report.proposals_queued, report.proposals_made, report.proposals_failed) == (1, 1, [])
    row = store.row(1)
    path = Path(row["proposal_path"])
    assert row["proposal_status"] == "done" and path.name == "Proposal - Upwork.md" and path.exists()
    assert path.parent == Path(row["docx_path"]).parent        # next to the CV draft
    assert _prop_line(tmp_path) == [
        "    - [x] proposal: [[Job Hunt/CV drafts/Indie Co - Game Sound Designer/Proposal - Upwork.md|Proposal]]"
        " %%jhprop:1%%"]
    assert "[x] proposal:" in _note(tmp_path)


def test_a_second_pass_does_not_draft_or_pay_again(tmp_path):
    store = _proposal_vault(tmp_path)
    client = ReplyClient(GOOD)
    _proposal_pass(store, tmp_path, client)
    again = _proposal_pass(store, tmp_path, client, now=LATER + timedelta(minutes=10))
    assert (again.proposals_queued, again.proposals_made) == (0, 0) and client.calls == 1


def test_an_unticked_box_drafts_nothing(tmp_path):
    store = Store(tmp_path / "h.db")
    _upwork_run(store, tmp_path)
    client = ReplyClient(GOOD)
    report = _proposal_pass(store, tmp_path, client)
    assert report.proposals_queued == 0 and client.calls == 0


def test_a_failed_proposal_costs_two_calls_once_and_is_never_retried_by_a_later_pass(tmp_path):
    """Dexter 6: the worst case is the two Sonnet calls of one pass; only a fresh tick pays for more."""
    store = _proposal_vault(tmp_path)
    client = ReplyClient({"proposal": "too short"})
    report = _proposal_pass(store, tmp_path, client)
    assert report.proposals_made == 0 and client.calls == 2 and "words" in report.proposals_failed[0]
    (line,) = _prop_line(tmp_path)
    assert line.startswith("    - [ ] draft proposal (failed: ") and "tick to try again" in line
    for minutes in (10, 20, 30):
        later = _proposal_pass(store, tmp_path, client, now=LATER + timedelta(minutes=minutes))
        assert later.proposals_queued == 0
    assert client.calls == 2


def test_ticking_a_failed_proposal_again_asks_for_one_more_try(tmp_path):
    store = _proposal_vault(tmp_path)
    _proposal_pass(store, tmp_path, ReplyClient({"proposal": "too short"}))
    note = tmp_path / "vault" / "Job Hunt" / "Job Hunt 2026-11-07.md"
    note.write_text(note.read_text(encoding="utf-8").replace("- [ ] draft proposal (failed", "- [x] draft proposal (failed"),
                    encoding="utf-8")
    fixed = _proposal_pass(store, tmp_path, ReplyClient(GOOD), now=LATER + timedelta(minutes=10))
    assert fixed.proposals_made == 1 and store.row(1)["proposal_status"] == "done"


def test_the_soft_cap_pauses_proposals_and_leaves_them_queued(tmp_path):
    store = _proposal_vault(tmp_path)
    cfg = _cfg()
    cfg = cfg.model_copy(update={"budget": Budget(monthly_limit_usd=60.0, soft_cap_usd=0.05, draft_reserve_usd=0.30)})
    client = ReplyClient(GOOD)
    report = _proposal_pass(store, tmp_path, client, cfg=cfg)
    assert report.proposals_made == 0 and client.calls == 0 and "soft cap" in report.proposals_paused_reason
    assert store.row(1)["proposal_status"] == "requested"


def test_a_provider_refusal_stops_the_pass_and_leaves_the_proposal_queued(tmp_path):
    store = _proposal_vault(tmp_path)
    report = _proposal_pass(store, tmp_path, ReplyClient(SpendStopped("Monthly limit reached")))
    assert report.proposals_made == 0 and "Monthly limit reached" in report.proposals_paused_reason
    assert store.row(1)["proposal_status"] == "requested" and store.row(1)["proposal_attempts"] == 0


def test_without_a_proposer_the_pass_leaves_proposals_queued_and_pdfs_still_work(tmp_path):
    store = _proposal_vault(tmp_path)
    lo = StubLibreOffice()
    report = _pdf(store, tmp_path, lo)
    assert report.proposals_queued == 1 and report.proposals_made == 0
    assert store.row(1)["proposal_status"] == "requested"


def test_a_proposer_that_breaks_costs_that_proposal_not_the_pass(tmp_path):
    store = _proposal_vault(tmp_path)

    def breaking(draft):
        def run(row):
            raise KeyError("odd row")
        return run

    report = _proposal_pass(store, tmp_path, ReplyClient(GOOD), wrap=breaking)
    assert report.proposals_made == 0 and "KeyError" in report.proposals_failed[0]
    assert store.row(1)["proposal_status"] == "failed"


# --- Dexter 7: a tick made while the pass is drafting is not lost by the re-render ---------------------------------------

def test_a_tick_made_during_the_pass_survives_the_final_rerender(tmp_path):
    store = _proposal_vault(tmp_path)
    note = tmp_path / "vault" / "Job Hunt" / "Job Hunt 2026-11-07.md"

    def ticks_while_drafting(draft):
        def run(row):
            note.write_text(note.read_text(encoding="utf-8").replace("- [ ] **", "- [x] **", 1), encoding="utf-8")
            return draft(row)
        return run

    assert store.status_of(1) == "new"
    _proposal_pass(store, tmp_path, ReplyClient(GOOD), wrap=ticks_while_drafting)
    assert store.status_of(1) == "applied"                       # read just before the re-render, so it is kept
    assert [ln for ln in note.read_text(encoding="utf-8").splitlines() if "%%jh:1%%" in ln][0].startswith("- [x] ")


# --- Dexter 11: a missing LibreOffice skips only the PDF part --------------------------------------------------------

def test_without_libreoffice_proposals_still_run_and_the_pdfs_wait(tmp_path):
    store = _proposal_vault(tmp_path)
    store.conn.execute("UPDATE drafts SET pdf_requested = 1 WHERE posting_id = 1")
    store.conn.commit()
    client = ReplyClient(GOOD)
    report = _proposal_pass(store, tmp_path, client, soffice=False)
    assert report.proposals_made == 1 and client.calls == 1
    assert report.made == 0 and report.pdfs_skipped == 1 and any("LibreOffice" in n for n in report.notices)
    assert len(store.pdf_queue()) == 1                            # still queued for when LibreOffice is back


# --- Dexter 10 / Miguel I7: one folder per job ------------------------------------------------------------------------

def test_a_cv_draft_made_after_the_proposal_joins_the_proposals_folder(tmp_path):
    store = Store(tmp_path / "h.db")
    _upwork_run(store, tmp_path, score=5)           # shown in the learning month, below the draft bar: no CV draft
    assert store.row(1)["draft_state"] is None and store.row(1)["docx_path"] is None
    _tick_proposal(tmp_path)
    _proposal_pass(store, tmp_path, ReplyClient(GOOD))
    folder = Path(store.row(1)["proposal_path"]).parent
    assert store.row(1)["draft_folder"] == str(folder)
    store.conn.execute("UPDATE scores SET score = 8")             # now it clears the draft bar
    store.conn.commit()
    seen = []

    def cv_drafter(row):
        seen.append(row["draft_folder"])
        return DraftOutcome("skipped", error="stub")

    _upwork_run(store, tmp_path, now=LATER + timedelta(hours=1), drafter=cv_drafter)
    assert seen == [str(folder)]                                  # the CV drafter is told which folder to use


def test_a_cv_draft_made_first_gives_its_folder_to_the_posting(tmp_path):
    store = Store(tmp_path / "h.db")
    _upwork_run(store, tmp_path)
    row = store.row(1)
    assert row["docx_path"] and row["draft_folder"] == str(Path(row["docx_path"]).parent)

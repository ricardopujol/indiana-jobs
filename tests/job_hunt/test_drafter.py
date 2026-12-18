from pathlib import Path

import anthropic
import httpx
import pytest
import typer
from docx.opc.exceptions import PackageNotFoundError

from src.cli import AdaptOutcome
from src.job_hunt.drafter import DraftPaths, draft_posting
from src.job_hunt.sources.tims import NO_DESC_PLACEHOLDER
from src.llm_client import LLMError

_REQ = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
PATHS = DraftPaths(master_cv=Path("m.json"), supplemental=Path("s.json"), outputs_dir=Path("out"))


def _row(**over):
    base = {"id": 7, "title": "Senior Sound Designer", "company": "Acme", "location": "Remote", "track": "audio",
            "work_type": "Remote", "url": "https://a.test/1", "description": "Design sound in Wwise."}
    base.update(over)
    return base


def _draft(row, adapt_fn, **kw):
    return draft_posting(row, adapt_fn=adapt_fn, client="client", paths=PATHS, **kw)


def test_done_records_paths_and_never_asks_for_a_pdf(tmp_path):
    seen = {}
    folder = tmp_path / "001 - Acme - Senior Sound Designer"

    def fake_adapt(jd_text, **kw):
        seen["jd_text"], seen["kw"] = jd_text, kw
        return AdaptOutcome(job_folder=folder, docx_path=folder / "cv.docx", pdf_path=None,
                            warnings_path=folder / "cv.warnings.log")

    out = _draft(_row(), fake_adapt)
    assert (out.state, out.docx_path) == ("done", str(folder / "cv.docx"))
    for piece in ("Senior Sound Designer", "Acme", "https://a.test/1", "Design sound in Wwise."):
        assert piece in seen["jd_text"]
    # DOCX only, but the two-page rule still applies (a throwaway PDF measures it)
    assert seen["kw"] == {"company": "Acme", "role": "Senior Sound Designer", "client": "client",
                          "master_cv_path": Path("m.json"), "supplemental_experience_path": Path("s.json"),
                          "outputs_dir": Path("out"), "fit_pages": True}
    assert "pdf" not in seen["kw"]


def test_long_company_and_role_names_are_capped_before_they_become_a_folder_name():
    """Miguel S7: an over-260-character Windows path fails and burns a draft attempt."""
    seen = {}

    def fake_adapt(jd_text, **kw):
        seen.update(kw)
        return AdaptOutcome(job_folder=Path("f"), docx_path=Path("f/cv.docx"), pdf_path=None, warnings_path=Path("f/w"))

    out = _draft(_row(title="T" * 500, company="C" * 500), fake_adapt)
    assert out.state == "done" and len(seen["role"]) <= 80 and len(seen["company"]) <= 80


def test_page_fit_warnings_come_back_as_a_note_but_trim_logs_do_not():
    def fake_adapt(jd_text, **kw):
        return AdaptOutcome(job_folder=Path("f"), docx_path=Path("f/cv.docx"), pdf_path=None, warnings_path=Path("f/w"),
                            fit_notes=["Dropped bullet x to fit 2 pages",
                                       "CV is still 3 pages after trimming; cut content by hand.",
                                       "⚠ LibreOffice not found: the DOCX wasn't checked against the 2-page limit."])

    out = _draft(_row(), fake_adapt)
    assert out.state == "done"
    assert "still 3 pages" in out.note and "LibreOffice" in out.note and "Dropped bullet" not in out.note


def test_a_draft_that_fits_has_no_note():
    def fake_adapt(jd_text, **kw):
        return AdaptOutcome(job_folder=Path("f"), docx_path=Path("f/cv.docx"), pdf_path=None, warnings_path=Path("f/w"))

    assert _draft(_row(), fake_adapt).note is None


def test_track_options_reach_adapt():
    seen = {}

    def fake_adapt(jd_text, **kw):
        seen.update(kw)
        return AdaptOutcome(job_folder=Path("f"), docx_path=Path("f/cv.docx"), pdf_path=None, warnings_path=Path("f/w"))

    _draft(_row(track="ai_automation"), fake_adapt, track_options={"ai_automation": {"title": "Automation Specialist"}})
    assert seen["title"] == "Automation Specialist"


@pytest.mark.parametrize("description", ["", "   ", NO_DESC_PLACEHOLDER])
def test_no_description_is_skipped_without_calling_adapt(description):
    def must_not_run(*a, **k):
        raise AssertionError("adapt ran")

    out = _draft(_row(description=description), must_not_run)
    assert out.state == "skipped" and "no description" in out.error


def test_adapt_exit_code_becomes_failed():
    def exits(*a, **k):
        raise typer.Exit(code=3)

    out = _draft(_row(), exits)
    assert out.state == "failed" and "exit code 3" in out.error


def test_bad_parameter_and_llm_error_become_failed():
    def bad(*a, **k):
        raise typer.BadParameter("master_cv not found at X")

    def boom(*a, **k):
        raise LLMError("Could not parse JSON")

    assert "master_cv not found" in _draft(_row(), bad).error
    assert _draft(_row(), boom).state == "failed"


@pytest.mark.parametrize("exc", [
    RuntimeError("boom"), KeyError("model"), Exception("plain"), TypeError("odd reply"),
    PackageNotFoundError("Package not found at 'data/templates/default.docx'"),
])
def test_any_unexpected_exception_from_adapt_becomes_a_failed_draft(exc):
    """Miguel B2 / Dexter 3: a crashing adapt costs one draft, never the run."""
    def crashes(*a, **k):
        raise exc

    out = _draft(_row(), crashes)
    assert out.state == "failed" and type(exc).__name__ in out.error


def test_a_spend_stop_mid_draft_propagates_and_is_not_recorded_as_a_failed_attempt():
    from src.job_hunt.spend import SpendStopped

    def stopped(*a, **k):
        raise SpendStopped("Monthly limit reached")

    with pytest.raises(SpendStopped):
        _draft(_row(), stopped)


def test_provider_refusal_propagates_so_the_run_stops():
    def refused(*a, **k):
        raise anthropic.BadRequestError("Your credit balance is too low.", response=httpx.Response(400, request=_REQ), body=None)

    with pytest.raises(anthropic.BadRequestError):
        _draft(_row(), refused)


def test_other_api_error_becomes_failed():
    def odd(*a, **k):
        raise anthropic.BadRequestError("max_tokens too large", response=httpx.Response(400, request=_REQ), body=None)

    out = _draft(_row(), odd)
    assert out.state == "failed" and "BadRequestError" in out.error


def test_a_folder_stored_on_the_posting_is_handed_to_adapt_so_the_cv_joins_the_proposal(tmp_path):
    """Dexter 10 / Miguel I7: the design says the CV draft and the Upwork proposal share a folder."""
    seen = {}
    shared = tmp_path / "012 - Acme - Senior Sound Designer"

    def fake_adapt(jd_text, **kw):
        seen.update(kw)
        return AdaptOutcome(job_folder=shared, docx_path=shared / "cv.docx", pdf_path=None, warnings_path=shared / "w")

    assert _draft(_row(draft_folder=str(shared)), fake_adapt).state == "done"
    assert seen["job_folder"] == shared
    seen.clear()
    _draft(_row(draft_folder=""), fake_adapt)
    _draft(_row(), fake_adapt)
    assert "job_folder" not in seen                                  # no stored folder: adapt numbers a new one


def test_the_adapters_gaps_come_back_with_the_draft():
    def fake_adapt(jd_text, **kw):
        return AdaptOutcome(job_folder=Path("f"), docx_path=Path("f/cv.docx"), pdf_path=None, warnings_path=Path("f/w"),
                            gaps=["No Unreal experience", "FMOD"])

    assert _draft(_row(), fake_adapt).gaps == ("No Unreal experience", "FMOD")


def test_a_draft_without_gaps_has_none():
    def fake_adapt(jd_text, **kw):
        return AdaptOutcome(job_folder=Path("f"), docx_path=Path("f/cv.docx"), pdf_path=None, warnings_path=Path("f/w"))

    assert _draft(_row(), fake_adapt).gaps == ()

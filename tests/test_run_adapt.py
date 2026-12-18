"""run_adapt: the adapt pipeline callable without the CLI (job-hunt drafts)."""

from __future__ import annotations

import json
from pathlib import Path

from src.schema import AdaptedCV, Language, ParsedJD, RoleArchetype

FIXTURES = Path(__file__).parent / "fixtures"


def _setup(monkeypatch, tmp_path, config=None):
    from src import cli

    adapted = AdaptedCV.model_validate(json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8")))
    parsed = ParsedJD(job_title="Sound Designer", role_archetype=RoleArchetype.implementation,
                      language=Language.en, raw_jd_hash="0" * 64)
    seen = {}
    if config is None:
        config = {"paths": {
            "master_cv": str(FIXTURES / "sample_master_cv.json"),
            "supplemental_experience": str(tmp_path / "none.json"),
            "template": str(tmp_path / "missing-template.docx"),
            "outputs_dir": str(tmp_path / "outputs"),
        }}
    monkeypatch.setattr(cli, "_load_config", lambda: config)

    def fake_parse(jd_text, **kw):
        seen["jd_text"], seen["parse_client"] = jd_text, kw.get("client")
        return parsed

    def fake_adapt(*a, **kw):
        seen["adapt_client"] = kw.get("client")
        return adapted

    monkeypatch.setattr(cli, "parse_jd", fake_parse)
    monkeypatch.setattr(cli, "adapt_cv", fake_adapt)
    return cli, seen


def test_run_adapt_uses_the_given_client_and_text(monkeypatch, tmp_path):
    cli, seen = _setup(monkeypatch, tmp_path)

    def no_client(**_):
        raise AssertionError("run_adapt built its own client")

    monkeypatch.setattr(cli, "LLMClient", no_client)
    client = object()
    out = cli.run_adapt("Sound Designer at Acme", company="Acme", role="Sound Designer", dry_run=True, client=client)
    assert seen == {"jd_text": "Sound Designer at Acme", "parse_client": client, "adapt_client": client}
    assert out.docx_path is None and out.pdf_path is None
    assert out.job_folder.name == "001 - Acme - Sound Designer"


def test_run_adapt_renders_a_docx_and_no_pdf_by_default(monkeypatch, tmp_path):
    cli, _ = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "LLMClient", lambda **_: object())
    out = cli.run_adapt("jd", company="Acme", role="Sound Designer")
    assert out.docx_path is not None and out.docx_path.exists() and out.docx_path.suffix == ".docx"
    assert out.pdf_path is None
    assert out.docx_path.parent == out.job_folder == out.warnings_path.parent


def test_run_adapt_path_overrides_beat_config_yaml(monkeypatch, tmp_path):
    cli, _ = _setup(monkeypatch, tmp_path, config={})
    monkeypatch.setattr(cli, "LLMClient", lambda **_: object())
    out = cli.run_adapt(
        "jd", company="Acme", role="Sound Designer",
        master_cv_path=FIXTURES / "sample_master_cv.json",
        supplemental_experience_path=tmp_path / "none.json",
        outputs_dir=tmp_path / "vault" / "Job Hunt" / "CV drafts",
    )
    assert out.job_folder.parent == tmp_path / "vault" / "Job Hunt" / "CV drafts" and out.docx_path.exists()


def test_a_second_draft_is_a_new_folder(monkeypatch, tmp_path):
    cli, _ = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "LLMClient", lambda **_: object())
    first = cli.run_adapt("jd", company="Acme", role="Sound Designer")
    second = cli.run_adapt("jd", company="Acme", role="Sound Designer")
    assert first.docx_path != second.docx_path and first.docx_path.exists()


# --- the drafts model: Sonnet 5.5 takes no `temperature` --------------------------

def test_adapts_own_client_for_the_configured_model_sends_no_temperature(monkeypatch, tmp_path):
    """config.yaml's llm.model is claude-sonnet-5-5, which answers 400 to any `temperature`.

    Runs the real LLMClient that run_adapt builds from config.yaml, with the SDK stubbed to record the kwargs.
    """
    import types

    import pytest
    import typer
    import yaml

    from src import cli, llm_client

    model = yaml.safe_load((Path(__file__).parents[1] / "config.yaml").read_text(encoding="utf-8"))["llm"]["model"]
    assert model == "claude-sonnet-5-5"
    sent = []

    class _Messages:
        def create(self, **kwargs):
            sent.append(kwargs)
            reply = '{"job_title": "Sound Designer", "role_archetype": "implementation", "language": "en"}'
            return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text=reply)],
                                         usage=types.SimpleNamespace(input_tokens=5, output_tokens=5))

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(llm_client.anthropic, "Anthropic", lambda api_key: types.SimpleNamespace(messages=_Messages()))
    monkeypatch.setattr(cli, "_load_config", lambda: {
        "llm": {"model": model, "temperature": 0.2},   # the config's temperature must not reach a 5.x model
        "paths": {"master_cv": str(FIXTURES / "sample_master_cv.json"),
                  "supplemental_experience": str(tmp_path / "none.json"),
                  "template": str(tmp_path / "missing-template.docx"), "outputs_dir": str(tmp_path / "outputs")}})
    with pytest.raises(typer.Exit):  # the stub's reply isn't a CV, so the adapt stage gives up after the parse stage
        cli.run_adapt("Sound Designer at Acme", company="Acme", role="Sound Designer", dry_run=True)
    assert len(sent) >= 1
    assert all(call["model"] == model and "temperature" not in call for call in sent)


# --- the two-page rule for DOCX-only drafts (hub amendment 1) -------------------

def _fake_pdf_tools(cli, monkeypatch, pages):
    """A LibreOffice stand-in: docx_to_pdf writes a placeholder PDF, count_pdf_pages walks `pages`."""
    counts = iter(pages)
    made = []

    def fake_docx_to_pdf(docx, target, **_):
        Path(target).write_bytes(b"%PDF-fake")
        made.append(Path(target))
        return Path(target)

    monkeypatch.setattr(cli, "find_soffice", lambda: Path("soffice"))
    monkeypatch.setattr(cli, "docx_to_pdf", fake_docx_to_pdf)
    monkeypatch.setattr(cli, "count_pdf_pages", lambda path: next(counts))
    return made


def test_fit_pages_trims_with_a_throwaway_pdf_and_delivers_only_the_docx(monkeypatch, tmp_path):
    cli, _ = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "LLMClient", lambda **_: object())
    made = _fake_pdf_tools(cli, monkeypatch, pages=[3, 2])
    out = cli.run_adapt("jd", company="Acme", role="Sound Designer", fit_pages=True)
    assert out.pdf_path is None and len(made) == 2
    assert not list(out.job_folder.glob("*.pdf")) and not any(p.exists() for p in made)
    assert out.docx_path.exists() and any("to fit 2 pages" in n for n in out.fit_notes)
    assert "to fit 2 pages" in out.warnings_path.read_text(encoding="utf-8")


def test_fit_pages_with_a_cv_that_already_fits_adds_no_notes(monkeypatch, tmp_path):
    cli, _ = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "LLMClient", lambda **_: object())
    _fake_pdf_tools(cli, monkeypatch, pages=[2])
    out = cli.run_adapt("jd", company="Acme", role="Sound Designer", fit_pages=True)
    assert out.fit_notes == [] and out.pdf_path is None and not list(out.job_folder.glob("*.pdf"))


def test_fit_pages_without_libreoffice_delivers_the_docx_untrimmed_with_a_warning(monkeypatch, tmp_path):
    cli, _ = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "LLMClient", lambda **_: object())
    monkeypatch.setattr(cli, "find_soffice", lambda: None)
    out = cli.run_adapt("jd", company="Acme", role="Sound Designer", fit_pages=True)
    assert out.docx_path.exists() and out.pdf_path is None
    assert len(out.fit_notes) == 1 and out.fit_notes[0].startswith("⚠") and "LibreOffice" in out.fit_notes[0]


def test_fit_pages_is_off_by_default_so_libreoffice_is_never_asked(monkeypatch, tmp_path):
    cli, _ = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "LLMClient", lambda **_: object())

    def boom():
        raise AssertionError("find_soffice was called")

    monkeypatch.setattr(cli, "find_soffice", boom)
    assert cli.run_adapt("jd", company="Acme", role="Sound Designer").fit_notes == []


def test_a_given_job_folder_is_used_instead_of_a_new_numbered_one(monkeypatch, tmp_path):
    """The job hunt shares one folder between a posting's Upwork proposal and its CV draft."""
    cli, _ = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "LLMClient", lambda **_: object())
    shared = tmp_path / "vault" / "Job Hunt" / "CV drafts" / "012 - Indie Co - Game Sound Designer"
    shared.mkdir(parents=True)
    (shared / "Proposal - Upwork.md").write_text("proposal", encoding="utf-8")
    out = cli.run_adapt("jd", company="Acme", role="Sound Designer", job_folder=shared,
                        outputs_dir=tmp_path / "vault" / "Job Hunt" / "CV drafts",
                        master_cv_path=FIXTURES / "sample_master_cv.json",
                        supplemental_experience_path=tmp_path / "none.json")
    assert out.job_folder == shared and out.docx_path.parent == shared and out.docx_path.exists()
    assert (shared / "Proposal - Upwork.md").read_text(encoding="utf-8") == "proposal"
    assert [p.name for p in shared.parent.iterdir()] == [shared.name]            # no second numbered folder

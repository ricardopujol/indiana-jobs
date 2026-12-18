"""adapted.json (saved by run_adapt) and rerender (rebuild the DOCX/PDF from it)."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest
from docx import Document

from src.pdf_export import find_soffice
from src.renderer import ensure_default_template
from src.schema import AdaptedCV, Language, ParsedJD, RoleArchetype

FIXTURES = Path(__file__).parent / "fixtures"


def _ai(title: str) -> dict:
    return {"title": title, "role": "Builder", "year": 2025, "bullets": [f"{title} bullet one", f"{title} bullet two"]}


def _setup(monkeypatch, tmp_path, banned=None, ai_titles=None, select=None):
    from src import cli, sources

    adapted = AdaptedCV.model_validate(json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8")))
    if select is not None:
        adapted = adapted.model_copy(update={"selected_ai_projects_in_order": select})
    parsed = ParsedJD(job_title="Sound Designer", role_archetype=RoleArchetype.implementation,
                      language=Language.en, raw_jd_hash="0" * 64)
    template = tmp_path / "tpl" / "default.docx"
    ensure_default_template(template)
    supplemental = tmp_path / "supplemental.json"
    if ai_titles is not None:
        supplemental.write_text(json.dumps({"ai_projects": [_ai(t) for t in ai_titles]}), encoding="utf-8")
    config = {
        "paths": {
            "master_cv": str(FIXTURES / "sample_master_cv.json"),
            "supplemental_experience": str(supplemental),
            "template": str(template),
            "outputs_dir": str(tmp_path / "outputs"),
        },
        "content_policy": {"banned_phrases": banned or []},
    }
    monkeypatch.setattr(cli, "_load_config", lambda: config)
    monkeypatch.setattr(sources, "load_config", lambda: config)
    monkeypatch.setattr(cli, "parse_jd", lambda jd_text, **kw: parsed)
    monkeypatch.setattr(cli, "adapt_cv", lambda *a, **kw: adapted.model_copy(deep=True))
    monkeypatch.setattr(cli, "LLMClient", lambda **_: object())
    return cli


def _run(cli):
    return cli.run_adapt("jd", company="Acme", role="Sound Designer")


def _docx_text(path: Path) -> str:
    doc = Document(str(path))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.extend(cell.text for cell in row.cells)
    return "\n".join(parts)


def _read(job_folder: Path) -> dict:
    return json.loads((job_folder / "adapted.json").read_text(encoding="utf-8"))


def _edit_summary(job_folder: Path, text: str) -> None:
    data = _read(job_folder)
    data["adapted"]["summary_text"] = text
    (job_folder / "adapted.json").write_text(json.dumps(data), encoding="utf-8")


def _versions(job_folder: Path) -> list[str]:
    d = job_folder / ".versions"
    return sorted(p.name for p in d.iterdir()) if d.exists() else []


def _no_leftovers(job_folder: Path) -> None:
    assert not [p.name for p in job_folder.iterdir() if p.name.startswith((".rerender-", ".tmp-"))]
    assert not (job_folder / ".rerender.lock").exists()


# --- run_adapt saves adapted.json ---------------------------------------------

def test_run_adapt_writes_adapted_json_that_round_trips(monkeypatch, tmp_path):
    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    path = out.job_folder / "adapted.json"
    assert out.adapted_path == path and path.exists()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema"] == 1 and set(data) == {"schema", "adapted", "master", "supplemental", "render"}
    assert AdaptedCV.model_validate(data["adapted"]) == AdaptedCV.model_validate(
        json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8")))
    render = data["render"]
    assert render["file_stem"] == out.docx_path.stem and render["docx"] == out.docx_path.name
    assert render["include_music_link"] is False and "role_title" in render
    assert render["language"] == "en" and render["archetype"] == "implementation"
    assert render["master_source"] == "tests/fixtures/sample_master_cv.json"
    assert len(render["template_sha256"]) == 64 and len(render["docx_sha256"]) == 64
    assert "master_cv" not in render and "supplemental_experience" not in render   # no machine paths to resolve
    assert data["master"]["personal_info"]["name"] == "Jamie Rivera"
    assert data["supplemental"] is None                                           # the explicit "none"


def test_dry_run_does_not_write_adapted_json(monkeypatch, tmp_path):
    cli = _setup(monkeypatch, tmp_path)
    out = cli.run_adapt("jd", company="Acme", role="Sound Designer", dry_run=True)
    assert out.adapted_path is None
    assert not (out.job_folder / "adapted.json").exists()


def test_adapted_json_holds_the_page_trimmed_cv(monkeypatch, tmp_path):
    """fit_to_pages trims the AdaptedCV in place; the saved file must be the trimmed one."""
    cli = _setup(monkeypatch, tmp_path)

    def fake_fit(adapted, master, render_pages):
        adapted.summary_text = "TRIMMED SUMMARY"
        return type("R", (), {"notes": ["trimmed"]})()

    monkeypatch.setattr(cli, "find_soffice", lambda: Path("soffice"))
    monkeypatch.setattr(cli, "fit_to_pages", fake_fit)
    out = cli.run_adapt("jd", company="Acme", role="Sound Designer", fit_pages=True)
    assert _read(out.job_folder)["adapted"]["summary_text"] == "TRIMMED SUMMARY"


def test_a_failed_adapted_json_save_never_fails_the_draft(monkeypatch, tmp_path):
    """Dexter 10 / Miguel S7: a sidecar failure after the DOCX exists must not raise (a paid re-draft)."""
    cli = _setup(monkeypatch, tmp_path)

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(cli, "save_adapted_json", boom)
    out = _run(cli)
    assert out.docx_path.exists() and out.adapted_path is None
    assert "adapted.json wasn't saved" in out.warnings_path.read_text(encoding="utf-8")


def test_adapted_json_is_written_atomically(monkeypatch, tmp_path):
    """A crash mid-write must leave the old file, not a truncated one."""
    from src import rerender as mod

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    before = (out.job_folder / "adapted.json").read_bytes()

    def boom(src, dst):
        raise OSError("killed")

    monkeypatch.setattr(mod.os, "replace", boom)
    with pytest.raises(OSError):
        mod._atomic_write(out.job_folder / "adapted.json", "{partial")
    assert (out.job_folder / "adapted.json").read_bytes() == before
    assert not [p for p in out.job_folder.iterdir() if p.name.startswith(".tmp-")]


# --- Dexter 1 / 8: the draft is self-contained --------------------------------------

def test_rerender_after_a_summary_edit_keeps_the_same_ai_projects_when_the_vault_file_changes(monkeypatch, tmp_path):
    """Dexter's case: a new AI project is prepended to today's supplemental; indices must not shift."""
    from src.rerender import rerender

    cli = _setup(monkeypatch, tmp_path, ai_titles=["Alpha Proj", "Beta Proj", "Gamma Proj"], select=[0, 2])
    out = _run(cli)
    first = _docx_text(out.docx_path)
    assert "Alpha Proj" in first and "Gamma Proj" in first and "Beta Proj" not in first
    (tmp_path / "supplemental.json").write_text(
        json.dumps({"ai_projects": [_ai(t) for t in ["Newest Proj", "Alpha Proj", "Beta Proj", "Gamma Proj"]]}),
        encoding="utf-8")
    _edit_summary(out.job_folder, "Only the summary changed.")
    rerender(out.job_folder, pdf=False)
    text = _docx_text(out.docx_path)
    assert "Only the summary changed." in text
    assert "Alpha Proj" in text and "Gamma Proj" in text and "Newest Proj" not in text and "Beta Proj" not in text


def test_a_missing_supplemental_at_rerender_time_changes_nothing(monkeypatch, tmp_path):
    from src.rerender import rerender

    cli = _setup(monkeypatch, tmp_path, ai_titles=["Alpha Proj", "Beta Proj"], select=[1])
    out = _run(cli)
    (tmp_path / "supplemental.json").unlink()
    res = rerender(out.job_folder, pdf=False)
    assert "Beta Proj" in _docx_text(out.docx_path)
    assert not any("Supplemental experience" in w for w in res.warnings)


def test_rerender_does_not_read_the_vault_files_or_saved_paths(monkeypatch, tmp_path):
    from src import sources
    from src.rerender import rerender

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)

    def boom(*a, **k):
        raise AssertionError("rerender read a source file")

    monkeypatch.setattr(sources, "load_master_cv", boom)
    monkeypatch.setattr(sources, "load_supplemental_experience", boom)
    rerender(out.job_folder, pdf=False)


def test_a_changed_template_is_a_warning(monkeypatch, tmp_path):
    from src.rerender import rerender

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    tpl = tmp_path / "tpl" / "default.docx"
    tpl.write_bytes(tpl.read_bytes() + b"0")        # a different hash (python-docx ignores trailing bytes)
    res = rerender(out.job_folder, pdf=False)
    assert any("template changed" in w for w in res.warnings)


def test_a_missing_template_is_render_failed_and_creates_nothing(monkeypatch, tmp_path):
    from src.rerender import RenderFailed, rerender

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    tpl = tmp_path / "tpl" / "default.docx"
    tpl.unlink()
    before = _docx_text(out.docx_path)
    with pytest.raises(RenderFailed, match="template"):
        rerender(out.job_folder, pdf=False)
    assert not tpl.exists() and _docx_text(out.docx_path) == before and _versions(out.job_folder) == []


# --- rerender basics -----------------------------------------------------------------

def test_rerender_uses_the_edited_summary(monkeypatch, tmp_path):
    from src.rerender import rerender

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    _edit_summary(out.job_folder, "A brand new summary sentence.")
    res = rerender(out.job_folder, pdf=False)
    assert res.docx_path == out.docx_path and res.pdf_path is None
    assert "A brand new summary sentence." in _docx_text(out.docx_path)
    _no_leftovers(out.job_folder)


def test_an_unedited_rerender_gives_the_same_docx_text(monkeypatch, tmp_path):
    from src.rerender import rerender

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    before = _docx_text(out.docx_path)
    rerender(out.job_folder, pdf=False)
    assert _docx_text(out.docx_path) == before


def test_rerender_accepts_the_edited_content_as_a_dict_and_validates_before_writing(monkeypatch, tmp_path):
    from src.rerender import Invalid, rerender

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    saved = (out.job_folder / "adapted.json").read_bytes()
    content = dict(_read(out.job_folder)["adapted"], summary_text="From a dict.")
    rerender(out.job_folder, content, pdf=False)
    assert "From a dict." in _docx_text(out.docx_path)
    assert _read(out.job_folder)["adapted"]["summary_text"] == "From a dict."

    after_good = (out.job_folder / "adapted.json").read_bytes()
    with pytest.raises(Invalid) as e:
        rerender(out.job_folder, dict(content, summary_text=5), pdf=False)
    assert e.value.errors and e.value.errors[0]["loc"][0] == "adapted"
    with pytest.raises(Invalid):
        rerender(out.job_folder, dict(content, soft_skill_selected=[1]), pdf=False)   # a misspelled key
    assert (out.job_folder / "adapted.json").read_bytes() == after_good and saved != after_good
    assert len(_versions(out.job_folder)) == 2                                          # only the good save


def test_policy_problems_are_reported_not_blocking(monkeypatch, tmp_path):
    from src.rerender import rerender

    cli = _setup(monkeypatch, tmp_path, banned=["Triple Aye"])
    out = _run(cli)
    _edit_summary(out.job_folder, "A Triple Aye veteran since 1999.")
    res = rerender(out.job_folder, pdf=False)
    assert "Triple Aye" in _docx_text(out.docx_path)                       # rendered anyway
    assert "Banned phrase 'Triple Aye' found in summary_text." in res.errors
    assert not any("Triple Aye" in w for w in res.warnings)                # errors and warnings stay apart
    log = (out.job_folder / f"{out.docx_path.stem}.warnings.log").read_text(encoding="utf-8")
    assert "re-render" in log and "Triple Aye" in log                      # Dexter 11: the log is updated


# --- versions, order of operations, rollback -----------------------------------------

def test_versions_live_in_a_hidden_folder_and_pair_the_previous_state(monkeypatch, tmp_path):
    from src.rerender import rerender

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    original_json = (out.job_folder / "adapted.json").read_text(encoding="utf-8")
    original_text = _docx_text(out.docx_path)
    stem = out.docx_path.stem

    _edit_summary(out.job_folder, "First edit.")
    first = rerender(out.job_folder, pdf=False)
    v = out.job_folder / ".versions"
    assert first.previous_version == 1 and first.version_dir == v
    assert (v / "adapted.1.json").read_text(encoding="utf-8") == original_json   # the pre-edit content
    assert _docx_text(v / f"{stem}.1.docx") == original_text
    assert not list(out.job_folder.glob("adapted.*.json")) and not list(out.job_folder.glob("*.1.docx"))

    _edit_summary(out.job_folder, "Second edit.")
    second = rerender(out.job_folder, pdf=False)
    assert second.previous_version == 2
    assert json.loads((v / "adapted.2.json").read_text(encoding="utf-8"))["adapted"]["summary_text"] == "First edit."
    assert "First edit." in _docx_text(v / f"{stem}.2.docx") and "Second edit." in _docx_text(out.docx_path)


def test_the_next_version_is_the_highest_plus_one_never_a_gap(monkeypatch, tmp_path):
    from src.rerender import rerender

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    v = out.job_folder / ".versions"
    v.mkdir()
    (v / f"{out.docx_path.stem}.2.docx").write_bytes(b"x")     # only a partial pair survived
    assert rerender(out.job_folder, pdf=False).previous_version == 3


def test_a_locked_docx_rolls_back_and_is_a_render_failed(monkeypatch, tmp_path):
    """Word holds the DOCX open: os.replace raises PermissionError."""
    from src import rerender as mod

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    snap = {p.name: p.read_bytes() for p in out.job_folder.iterdir() if p.is_file()}
    real = os.replace

    def locked(src, dst):
        if str(dst).endswith(".docx"):
            raise PermissionError(32, "in use")
        return real(src, dst)

    monkeypatch.setattr(mod.os, "replace", locked)
    _edit_summary(out.job_folder, "Never lands.")
    edited = (out.job_folder / "adapted.json").read_bytes()
    with pytest.raises(mod.RenderFailed, match="Word"):
        mod.rerender(out.job_folder, pdf=False)
    assert _versions(out.job_folder) == [] and not (out.job_folder / ".versions").exists()
    assert (out.job_folder / "adapted.json").read_bytes() == edited
    assert out.docx_path.read_bytes() == snap[out.docx_path.name]
    _no_leftovers(out.job_folder)


def test_a_failure_after_the_docx_swap_restores_everything(monkeypatch, tmp_path):
    """The crash window between the DOCX replace and the snapshot write."""
    from src import rerender as mod

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    before = {p.name: p.read_bytes() for p in out.job_folder.iterdir() if p.is_file()}
    real = mod._atomic_write

    def flaky(path, text):
        if path.name == ".adapted.rendered.json":
            raise OSError("killed here")
        return real(path, text)

    monkeypatch.setattr(mod, "_atomic_write", flaky)
    with pytest.raises(mod.RenderFailed):
        mod.rerender(out.job_folder, dict(_read(out.job_folder)["adapted"], summary_text="E1"), pdf=False)
    after = {p.name: p.read_bytes() for p in out.job_folder.iterdir() if p.is_file()}
    assert after.keys() == before.keys() | ({f"{out.docx_path.stem}.warnings.log"} & after.keys())
    assert all(after[k] == before[k] for k in before) and _versions(out.job_folder) == []
    _no_leftovers(out.job_folder)
    monkeypatch.setattr(mod, "_atomic_write", real)
    mod.rerender(out.job_folder, dict(_read(out.job_folder)["adapted"], summary_text="E2"), pdf=False)
    v = out.job_folder / ".versions"
    assert json.loads((v / "adapted.1.json").read_text(encoding="utf-8"))["adapted"]["summary_text"] != "E1"


def test_a_missing_snapshot_warns_and_pairs_the_current_json(monkeypatch, tmp_path):
    from src.rerender import rerender

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    original = _read(out.job_folder)["adapted"]["summary_text"]
    (out.job_folder / ".adapted.rendered.json").unlink()
    res = rerender(out.job_folder, dict(_read(out.job_folder)["adapted"], summary_text="E1"), pdf=False)
    assert any(".adapted.rendered.json is missing" in w for w in res.warnings)
    kept = json.loads((out.job_folder / ".versions" / "adapted.1.json").read_text(encoding="utf-8"))
    assert kept["adapted"]["summary_text"] == original          # never the in-flight edit


def test_a_docx_edited_in_word_is_versioned_with_a_warning(monkeypatch, tmp_path):
    from src.rerender import rerender

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    doc = Document(str(out.docx_path))
    doc.add_paragraph("Typed into Word by hand.")
    doc.save(str(out.docx_path))
    _edit_summary(out.job_folder, "Later edit.")
    res = rerender(out.job_folder, pdf=False)
    assert any("Word edits" in w and "version 1" in w for w in res.warnings)
    assert "Typed into Word by hand." in _docx_text(out.job_folder / ".versions" / f"{out.docx_path.stem}.1.docx")
    # an untouched DOCX raises no such warning
    again = rerender(out.job_folder, pdf=False)
    assert not any("Word edits" in w for w in again.warnings)


def test_a_second_rerender_while_one_runs_is_busy_and_the_first_finishes(monkeypatch, tmp_path):
    from src import rerender as mod

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    inside, release = threading.Event(), threading.Event()
    real = mod.render_docx

    def slow(*a, **k):
        inside.set()
        release.wait(5)
        return real(*a, **k)

    monkeypatch.setattr(mod, "render_docx", slow)
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("res", mod.rerender(out.job_folder, pdf=False)))
    t.start()
    assert inside.wait(5)
    with pytest.raises(mod.Busy):
        mod.rerender(out.job_folder, pdf=False)
    release.set()
    t.join(10)
    assert box["res"].previous_version == 1 and _versions(out.job_folder) == [
        f"{out.docx_path.stem}.1.docx", "adapted.1.json"]
    _no_leftovers(out.job_folder)


def test_a_stale_lock_is_taken_over_and_a_fresh_one_blocks(monkeypatch, tmp_path):
    from src import rerender as mod

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    lock = out.job_folder / ".rerender.lock"
    lock.write_text("123")
    with pytest.raises(mod.Busy):
        mod.rerender(out.job_folder, pdf=False)
    old = time.time() - mod.LOCK_STALE_SECONDS - 5
    os.utime(lock, (old, old))
    mod.rerender(out.job_folder, pdf=False)
    assert not lock.exists()


# --- PDF -------------------------------------------------------------------------------

def _fake_soffice(monkeypatch, mod, pages=2, fail=False):
    def fake_docx_to_pdf(docx, target, **_):
        if fail:
            raise mod.PdfExportError("boom")
        Path(target).write_bytes(b"%PDF-new")
        return Path(target)

    monkeypatch.setattr(mod, "find_soffice", lambda: Path("soffice"))
    monkeypatch.setattr(mod, "docx_to_pdf", fake_docx_to_pdf)
    monkeypatch.setattr(mod, "count_pdf_pages", lambda path: pages)


def test_rerender_warns_over_two_pages_and_never_trims(monkeypatch, tmp_path):
    from src import rerender as mod

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    monkeypatch.setattr(cli, "fit_to_pages", lambda *a, **k: (_ for _ in ()).throw(AssertionError("trimmed")))
    _fake_soffice(monkeypatch, mod, pages=3)
    res = mod.rerender(out.job_folder, pdf=True)
    assert res.pages == 3 and res.pdf_path.read_bytes() == b"%PDF-new"
    assert any("3 pages" in w for w in res.warnings)


def test_default_pdf_mode_only_rebuilds_an_existing_pdf(monkeypatch, tmp_path):
    from src import rerender as mod

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    monkeypatch.setattr(mod, "find_soffice", lambda: (_ for _ in ()).throw(AssertionError("asked for soffice")))
    res = mod.rerender(out.job_folder)                       # no PDF existed: none is made
    assert res.pdf_path is None and not res.pdf_removed and not list(out.job_folder.glob("*.pdf"))

    (out.job_folder / f"{out.docx_path.stem}.pdf").write_bytes(b"%PDF-old")
    _fake_soffice(monkeypatch, mod)
    res = mod.rerender(out.job_folder)                       # one existed: rebuilt
    assert res.pdf_path.read_bytes() == b"%PDF-new"
    assert (out.job_folder / ".versions" / f"{out.docx_path.stem}.2.pdf").read_bytes() == b"%PDF-old"


@pytest.mark.parametrize("how", ["no_pdf_flag", "no_libreoffice", "export_fails"])
def test_an_old_pdf_is_never_left_beside_the_new_docx(monkeypatch, tmp_path, how):
    from src import rerender as mod

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    pdf = out.job_folder / f"{out.docx_path.stem}.pdf"
    pdf.write_bytes(b"%PDF-old")
    if how == "no_libreoffice":
        monkeypatch.setattr(mod, "find_soffice", lambda: None)
    elif how == "export_fails":
        _fake_soffice(monkeypatch, mod, fail=True)
    _edit_summary(out.job_folder, "New words.")
    res = mod.rerender(out.job_folder, pdf=False if how == "no_pdf_flag" else True)
    assert not pdf.exists() and res.pdf_path is None and res.pdf_removed
    assert any("PDF removed: stale; make it again" in w for w in res.warnings)
    assert (out.job_folder / ".versions" / f"{out.docx_path.stem}.1.pdf").read_bytes() == b"%PDF-old"


@pytest.mark.skipif(find_soffice() is None, reason="LibreOffice not installed")
def test_rerender_makes_a_real_pdf(monkeypatch, tmp_path):
    from src.rerender import rerender

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    res = rerender(out.job_folder, pdf=True)
    assert res.pdf_path is not None and res.pdf_path.exists() and res.pages >= 1
    _no_leftovers(out.job_folder)


# --- structured errors, validation ---------------------------------------------------------

def test_missing_folder_or_file_is_not_found(tmp_path):
    from src.rerender import NotFound, RerenderError, rerender

    with pytest.raises(NotFound):
        rerender(tmp_path / "nope", pdf=False)
    with pytest.raises(NotFound, match="adapted.json"):
        rerender(tmp_path, pdf=False)
    assert issubclass(NotFound, RerenderError)


def test_malformed_adapted_json_is_invalid_and_changes_nothing(monkeypatch, tmp_path):
    from src.rerender import Invalid, rerender

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    path = out.job_folder / "adapted.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(Invalid, match="adapted.json"):
        rerender(out.job_folder, pdf=False)
    data = {"schema": 1, "adapted": {"summary_text": 5}, "master": {}, "render": {}}
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(Invalid, match="adapted.json"):
        rerender(out.job_folder, pdf=False)
    assert _versions(out.job_folder) == []
    _no_leftovers(out.job_folder)


def test_a_damaged_adapted_json_can_still_take_explicit_content(monkeypatch, tmp_path):
    from src.rerender import rerender

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    content = dict(_read(out.job_folder)["adapted"], summary_text="Recovered.")
    (out.job_folder / "adapted.json").write_text("{broken", encoding="utf-8")
    rerender(out.job_folder, content, pdf=False)
    assert "Recovered." in _docx_text(out.docx_path) and _read(out.job_folder)["adapted"]["summary_text"] == "Recovered."


@pytest.mark.parametrize("schema", [True, 1.0, "1", 2, None])
def test_the_schema_must_be_the_int_one(monkeypatch, tmp_path, schema):
    from src.rerender import Invalid, rerender

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    data = _read(out.job_folder)
    data["schema"] = schema
    (out.job_folder / "adapted.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(Invalid, match="schema"):
        rerender(out.job_folder, pdf=False)


def test_unknown_top_level_keys_are_rejected(monkeypatch, tmp_path):
    from src.rerender import Invalid, rerender

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    data = _read(out.job_folder)
    data["extra"] = 1
    (out.job_folder / "adapted.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(Invalid, match="extra"):
        rerender(out.job_folder, pdf=False)


@pytest.mark.parametrize("stem", ["../../x", "a/b", "a\\b", "C:/x", "..", ".hidden", " pad", "", "a..b"])
def test_a_hostile_file_stem_is_refused_and_nothing_is_written_outside(monkeypatch, tmp_path, stem):
    from src.rerender import Invalid, rerender

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    data = _read(out.job_folder)
    data["render"]["file_stem"] = stem
    data["render"].pop("docx")
    (out.job_folder / "adapted.json").write_text(json.dumps(data), encoding="utf-8")
    before = sorted(p.name for p in tmp_path.rglob("*"))
    with pytest.raises(Invalid, match="file_stem"):
        rerender(out.job_folder, pdf=False)
    assert sorted(p.name for p in tmp_path.rglob("*")) == before


def test_a_non_boolean_music_link_flag_is_refused(monkeypatch, tmp_path):
    from src.rerender import Invalid, rerender

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    data = _read(out.job_folder)
    data["render"]["include_music_link"] = "false"
    (out.job_folder / "adapted.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(Invalid):
        rerender(out.job_folder, pdf=False)


def test_a_render_crash_is_render_failed_with_the_cause_and_cleans_up(monkeypatch, tmp_path):
    from src import rerender as mod

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)

    def boom(*a, **k):
        raise ValueError("template exploded")

    monkeypatch.setattr(mod, "render_docx", boom)
    with pytest.raises(mod.RenderFailed) as e:
        mod.rerender(out.job_folder, pdf=False)
    assert isinstance(e.value.__cause__, ValueError) and _versions(out.job_folder) == []
    _no_leftovers(out.job_folder)


def test_a_bad_config_is_render_failed(monkeypatch, tmp_path):
    from src import rerender as mod
    from src import sources

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)

    def bad():
        raise sources.SourceError("config.yaml couldn't be read")

    monkeypatch.setattr(sources, "load_config", bad)
    with pytest.raises(mod.RenderFailed, match="config.yaml"):
        mod.rerender(out.job_folder, pdf=False)


def test_rerender_imports_without_typer():
    import subprocess
    import sys

    code = "import sys, src.rerender; sys.exit(1 if 'typer' in sys.modules else 0)"
    root = Path(__file__).parents[1]
    assert subprocess.run([sys.executable, "-c", code], cwd=root).returncode == 0


# --- the command -------------------------------------------------------------------------------

def test_rerender_command_output_and_exit_codes(monkeypatch, tmp_path):
    from typer.testing import CliRunner

    cli = _setup(monkeypatch, tmp_path, banned=["Triple Aye"])
    out = _run(cli)
    _edit_summary(out.job_folder, "Edited via the command. Triple Aye.")
    result = CliRunner().invoke(cli.app, ["rerender", str(out.job_folder), "--no-pdf"])
    assert result.exit_code == 0, result.output
    assert "Edited via the command." in _docx_text(out.docx_path)
    flat = " ".join(result.output.split())
    assert "Re-rendered" in flat and "adapted.1.json" in flat and f"{out.docx_path.stem}.1.docx" in flat
    assert "Triple Aye" in flat

    path = out.job_folder / "adapted.json"
    path.write_text("{bad", encoding="utf-8")
    bad = CliRunner().invoke(cli.app, ["rerender", str(out.job_folder), "--no-pdf"])
    assert bad.exit_code == 3 and "adapted.json" in bad.output
    gone = CliRunner().invoke(cli.app, ["rerender", str(tmp_path / "nothing")])
    assert gone.exit_code == 2
    (out.job_folder / ".rerender.lock").write_text("1")
    assert CliRunner().invoke(cli.app, ["rerender", str(out.job_folder)]).exit_code == 5


def test_rerender_command_pdf_flag_is_three_state(monkeypatch, tmp_path):
    from typer.testing import CliRunner

    cli = _setup(monkeypatch, tmp_path)
    out = _run(cli)
    seen = []
    monkeypatch.setattr(cli, "rerender", lambda folder, pdf=None: seen.append(pdf) or (_ for _ in ()).throw(
        cli.NotFound("stop")))
    for args in (["--pdf"], ["--no-pdf"], []):
        CliRunner().invoke(cli.app, ["rerender", str(out.job_folder), *args])
    assert seen == [True, False, None]

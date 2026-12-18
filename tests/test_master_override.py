"""RESUME_ADAPTER_MASTER_CV points validate-cv, list-variants and adapt at
another master_cv.json without editing config.yaml."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from src import cli

FIXTURES = Path(__file__).parent / "fixtures"
ENV = "RESUME_ADAPTER_MASTER_CV"


def test_without_the_variable_the_config_path_is_used(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    assert cli._master_cv_path({"master_cv": "data/x.json"}) == cli._project_root() / "data" / "x.json"
    assert cli._master_cv_path({}) == cli._project_root() / "data" / "master_cv.json"


def test_a_blank_variable_is_ignored(monkeypatch):
    monkeypatch.setenv(ENV, "   ")
    assert cli._master_cv_path({"master_cv": "data/x.json"}) == cli._project_root() / "data" / "x.json"


def test_the_variable_wins_over_config(monkeypatch, tmp_path):
    target = tmp_path / "preview.json"
    monkeypatch.setenv(ENV, str(target))
    assert cli._master_cv_path({"master_cv": "data/x.json"}) == target


def test_validate_cv_reads_the_override(monkeypatch):
    monkeypatch.setattr(cli, "_load_config", lambda: {"paths": {"master_cv": "data/does_not_exist.json"}})
    monkeypatch.setenv(ENV, str(FIXTURES / "sample_master_cv.json"))
    result = CliRunner().invoke(cli.app, ["validate-cv"])
    assert result.exit_code == 0, result.output
    assert "Pixelpond" not in result.output and "valid" in result.output


def test_validate_cv_without_the_override_uses_the_config_path(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.setattr(cli, "_load_config", lambda: {"paths": {"master_cv": "data/does_not_exist.json"}})
    assert CliRunner().invoke(cli.app, ["validate-cv"]).exit_code != 0


def test_a_relative_override_resolves_against_the_project_root(monkeypatch):
    # paths.master_cv resolves against the project root; the override now does too.
    monkeypatch.setenv(ENV, "data/preview.json")
    assert cli._master_cv_path({}) == cli._project_root() / "data" / "preview.json"


def test_the_notice_names_the_override_and_is_absent_without_it(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    assert cli._master_override_notice() is None
    monkeypatch.setenv(ENV, "data/preview.json")
    notice = cli._master_override_notice()
    assert "using master CV from" in notice and "not config.yaml" in notice
    assert str(cli._project_root() / "data" / "preview.json") in notice


def test_adapt_prints_the_notice_and_writes_it_to_the_warnings_log(monkeypatch, tmp_path):
    from tests.test_ai_mode import _run_adapt_dry

    monkeypatch.setenv(ENV, str(FIXTURES / "sample_master_cv.json"))
    out = _run_adapt_dry(monkeypatch, tmp_path, archetype=cli.RoleArchetype.sound_design, dry_run=False)
    assert "using master CV from" in out
    log = next((tmp_path / "outputs").rglob("*.warnings.log")).read_text(encoding="utf-8")
    assert "using master CV from" in log and "sample_master_cv.json" in log

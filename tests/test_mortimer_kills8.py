"""Prescribed kills, part 8: the three small commands that have no test at all
(init, validate-cv, list-variants) - decorated, so mutmut cannot see them."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from src import cli

FIXTURES = Path(__file__).parent / "fixtures"
_BORDERS = str.maketrans("", "", "│┃┏┓┗┛┡┩└┘┌┐├┤┬┴┼─━╇╈╊╋┳┻")


def _raw():
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    return raw


def _run(monkeypatch, tmp_path, command, raw=None, config=None):
    master = tmp_path / "master.json"
    master.write_text(json.dumps(raw if raw is not None else _raw()), encoding="utf-8")
    cfg = {"paths": {"master_cv": str(master)}}
    cfg.update(config or {})
    monkeypatch.setattr(cli, "_load_config", lambda: cfg)
    return CliRunner().invoke(cli.app, [command])


def _flat(result):
    return " ".join(result.output.translate(_BORDERS).split())


def test_validate_cv_clean_master_prints_the_summary_table_and_exits_0(monkeypatch, tmp_path):
    r = _run(monkeypatch, tmp_path, "validate-cv")
    out = _flat(r)
    assert r.exit_code == 0 and "master_cv.json is valid." in out
    for row in ("Name Jamie Rivera", "Title Senior Game Audio Programmer", "Location Buenos Aires, Argentina",
                "Summary canonical + 1 variant(s)", "Work entries 2", "Projects (total) 2",
                "Responsibilities (total) 5", "Soft skills 3", "Certifications 1", "Languages English, Spanish"):
        assert row in out, row
    assert "scripting, audio_middleware" not in out        # keys are listed in the master's own order
    assert "audio_middleware, engines, scripting, spatial_audio" in out


def test_validate_cv_placeholders_exit_1(monkeypatch, tmp_path):
    raw = _raw()
    raw["professional_summary"]["highlights"].append("fill_me later")
    r = _run(monkeypatch, tmp_path, "validate-cv", raw)
    assert r.exit_code == 1 and "FILL_ME placeholders are still present." in _flat(r)


def test_validate_cv_duplicate_ids_exit_1(monkeypatch, tmp_path):
    raw = _raw()
    raw["work_experience"][0]["projects"][0]["responsibilities"] = [
        {"id": "dup_1", "text": "a"}, {"id": "dup_1", "text": "b"}, {"id": "ok_1", "text": "c"}]
    r = _run(monkeypatch, tmp_path, "validate-cv", raw)
    assert r.exit_code == 1 and "Duplicate responsibility ids: dup_1" in _flat(r)
    assert "Responsibilities (total) 5" in _flat(r)


def test_validate_cv_unknown_skill_rule_exit_1(monkeypatch, tmp_path):
    r = _run(monkeypatch, tmp_path, "validate-cv", None,
             {"content_policy": {"jd_gated_skills": {"Nope": ["x"]}}})
    assert r.exit_code == 1 and "jd_gated_skills: 'Nope'" in _flat(r)


def test_list_variants_previews_are_cut_at_200_characters(monkeypatch, tmp_path):
    raw = _raw()
    raw["professional_summary"]["summary_text"] = "a" * 201
    raw["professional_summary"]["variants"] = {"exact": "b" * 200, "long": "d" * 201, "short": "c" * 10}
    raw["professional_summary"]["locked_sentence"] = {}
    r = _run(monkeypatch, tmp_path, "list-variants", raw)
    out = "".join(r.output.translate(_BORDERS).split())
    assert r.exit_code == 0
    assert "a" * 197 + "..." in out and "a" * 198 not in out
    assert "b" * 200 in out and "b" * 200 + "..." not in out
    assert "d" * 197 + "..." in out and "d" * 198 not in out
    assert "c" * 10 in out and "summary_text" in out


def test_init_copies_env_example_writes_schema_and_template(monkeypatch, tmp_path):
    (tmp_path / ".env.example").write_text("KEY=1\n", encoding="utf-8")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(cli, "_project_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "_load_config", lambda: {})
    r = CliRunner().invoke(cli.app, ["init"])
    assert r.exit_code == 0, r.output
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "KEY=1\n"
    schema = json.loads((tmp_path / "data" / "master_cv.schema.json").read_text(encoding="utf-8"))
    assert schema["title"] == "MasterCV"
    assert (tmp_path / "data" / "templates" / "default.docx").exists()
    out = _flat(r)
    assert "No master_cv.json found" in out and "cv-pipeline init complete" in out
    (tmp_path / ".env").write_text("KEEP=2\n", encoding="utf-8")
    r = CliRunner().invoke(cli.app, ["init"])
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "KEEP=2\n" and "already exists" in _flat(r)

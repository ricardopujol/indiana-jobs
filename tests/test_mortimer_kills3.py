"""Prescribed kills, part 3: cli helpers and pdf_export."""

from __future__ import annotations

import io
import json
import os
import subprocess
import types
from pathlib import Path

import pytest
import typer
from rich.console import Console

from src import cli, pdf_export
from src.schema import AdaptedCV
from src.validator import ValidationReport
from tests.test_mortimer_kills import _adapted, _master


def _capture(monkeypatch, name="console"):
    buf = io.StringIO()
    monkeypatch.setattr(cli, name, Console(file=buf, width=200, force_terminal=False, color_system=None))
    return buf


# ----------------------------------------------------------------------- cli
def test_project_root_is_the_folder_above_the_package():
    assert cli._project_root() == Path(cli.__file__).resolve().parent.parent


def test_load_config_missing_empty_and_present(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "_project_root", lambda: tmp_path)
    assert cli._load_config() == {}
    (tmp_path / "config.yaml").write_text("", encoding="utf-8")
    assert cli._load_config() == {}
    (tmp_path / "config.yaml").write_text("a: 1\nname: Diseño\n", encoding="utf-8")
    assert cli._load_config() == {"a": 1, "name": "Diseño"}


def test_fs_safe_removes_illegal_characters_and_trailing_dots_only():
    assert cli._fs_safe('  a/b:c*?"<>|d. ') == "abcd"
    assert cli._fs_safe(".hidden...") == ".hidden"
    assert cli._fs_safe("MAX.") == "MAX"
    assert cli._fs_safe("A B") == "A B"


def test_next_output_number(tmp_path):
    assert cli._next_output_number(tmp_path / "nope") == 1
    assert cli._next_output_number(tmp_path) == 1
    (tmp_path / "000 - zero").mkdir()
    assert cli._next_output_number(tmp_path) == 1
    (tmp_path / "001 - a").mkdir()
    (tmp_path / "007 - b").mkdir()
    (tmp_path / "009 - a file, not a folder").write_text("x")
    (tmp_path / "12 - two digits").mkdir()
    (tmp_path / "abc").mkdir()
    assert cli._next_output_number(tmp_path) == 8


def test_load_master_cv_errors(tmp_path, monkeypatch):
    err = _capture(monkeypatch, "err_console")
    with pytest.raises(typer.BadParameter, match="master_cv not found at"):
        cli._load_master_cv(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(typer.Exit) as e:
        cli._load_master_cv(bad)
    assert e.value.exit_code == 2 and "not valid JSON" in err.getvalue()
    invalid = tmp_path / "invalid.json"
    invalid.write_text("{}", encoding="utf-8")
    with pytest.raises(typer.Exit) as e:
        cli._load_master_cv(invalid)
    assert e.value.exit_code == 2 and "failed schema validation" in err.getvalue()


def test_load_master_cv_reads_the_fixture_with_its_comment(tmp_path):
    p = Path(__file__).parent / "fixtures" / "sample_master_cv.json"
    assert cli._load_master_cv(p).personal_info.name == _master().personal_info.name


def test_load_supplemental_experience_notices(tmp_path):
    suffix = "; rendered without credits or AI projects."
    sup, note = cli._load_supplemental_experience(tmp_path / "x.json")
    assert sup.credits == [] and note == f"Supplemental experience not found at {tmp_path / 'x.json'}{suffix}"
    p = tmp_path / "s.json"
    p.write_text("[]", encoding="utf-8")
    assert cli._load_supplemental_experience(p)[1] == f"Supplemental experience at {p} isn't a JSON object{suffix}"
    p.write_bytes(b"\xff\xfe\x00")
    assert "not valid UTF-8 JSON" in cli._load_supplemental_experience(p)[1]
    p.write_text(json.dumps({"credits": [1, 2, 3, 4, 5]}), encoding="utf-8")
    sup, note = cli._load_supplemental_experience(p)
    assert note.count("Input should be") == 3   # first three errors only
    assert note.endswith(f"){suffix}")
    p.write_text(json.dumps({"ai_projects": [{"title": "T"}]}), encoding="utf-8")
    sup, note = cli._load_supplemental_experience(p)
    assert note is None and sup.ai_projects[0].title == "T"


def test_read_jd(monkeypatch, tmp_path):
    f = tmp_path / "jd.txt"
    f.write_text("from file", encoding="utf-8")
    assert cli._read_jd(str(f)) == "from file"
    assert cli._read_jd("inline text") == "inline text"
    monkeypatch.setattr(cli.sys, "stdin", types.SimpleNamespace(isatty=lambda: False, read=lambda: "piped"))
    assert cli._read_jd(None) == "piped" and cli._read_jd("-") == "piped"
    monkeypatch.setattr(cli.sys, "stdin", types.SimpleNamespace(isatty=lambda: True, read=lambda: "x"))
    for arg in (None, "-"):
        with pytest.raises(typer.BadParameter, match="--jd not provided and stdin is empty"):
            cli._read_jd(arg)


def test_render_validation_report_output(monkeypatch, tmp_path):
    out = _capture(monkeypatch)
    cli._render_validation_report(ValidationReport())
    assert "Validator: clean (0 errors, 0 warnings)." in out.getvalue()

    out = _capture(monkeypatch)
    cli._render_validation_report(ValidationReport(errors=["boom one"]))
    assert "Validation errors" in " ".join(out.getvalue().split()) and "boom one" in out.getvalue()

    out = _capture(monkeypatch)
    path = tmp_path / "deep" / "dir" / "warnings.txt"
    rep = ValidationReport(warnings=["w1", "w2"])
    cli._render_validation_report(rep, warnings_path=path)
    cli._render_validation_report(rep, warnings_path=path)            # parent already exists
    assert path.read_text(encoding="utf-8") == "w1\nw2\n"
    assert "2 warning(s)" in out.getvalue() and "warnings.txt" in out.getvalue()

    out = _capture(monkeypatch)
    cli._render_validation_report(rep)
    assert "2 warning(s):" in out.getvalue() and "• w1" in out.getvalue() and "• w2" in out.getvalue()


def test_render_diff_log_output(monkeypatch):
    out = _capture(monkeypatch)
    a = _adapted()
    a.diff_log, a.gaps = ["did a thing"], ["no Cubase"]
    cli._render_diff_log(a)
    text = out.getvalue()
    assert "Diff log" in text and "• did a thing" in text
    assert "Gaps (flag for cover letter):" in text and "• no Cubase" in text


# ---------------------------------------------------------------- pdf_export
def test_find_soffice_env_override_must_exist(monkeypatch, tmp_path):
    exe = tmp_path / "soffice-custom"
    exe.write_text("x")
    monkeypatch.setattr(pdf_export.shutil, "which", lambda n: None)
    monkeypatch.setattr(pdf_export, "_POSIX_CANDIDATES", [])
    monkeypatch.setattr(pdf_export, "_WINDOWS_CANDIDATES", [])  # a real install on Windows
    monkeypatch.setenv("CV_PIPELINE_SOFFICE", str(exe))
    assert pdf_export.find_soffice() == exe
    monkeypatch.setenv("CV_PIPELINE_SOFFICE", str(tmp_path / "missing"))
    assert pdf_export.find_soffice() is None
    monkeypatch.delenv("CV_PIPELINE_SOFFICE")
    assert pdf_export.find_soffice() is None


@pytest.mark.parametrize("name", ["soffice", "soffice.exe", "libreoffice"])
def test_find_soffice_searches_each_binary_name_on_the_path(monkeypatch, name):
    monkeypatch.delenv("CV_PIPELINE_SOFFICE", raising=False)
    monkeypatch.setattr(pdf_export.shutil, "which", lambda n: f"/opt/{n}" if n == name else None)
    assert pdf_export.find_soffice() == Path(f"/opt/{name}")


def test_find_soffice_known_locations_depend_on_the_os(monkeypatch, tmp_path):
    win, posix = tmp_path / "win.exe", tmp_path / "posix"
    win.write_text("x")
    posix.write_text("x")
    monkeypatch.delenv("CV_PIPELINE_SOFFICE", raising=False)
    monkeypatch.setattr(pdf_export.shutil, "which", lambda n: None)
    monkeypatch.setattr(pdf_export, "_WINDOWS_CANDIDATES", [str(win)])
    monkeypatch.setattr(pdf_export, "_POSIX_CANDIDATES", [str(posix)])
    monkeypatch.setattr(pdf_export, "os", types.SimpleNamespace(name="nt", environ=os.environ))
    assert pdf_export.find_soffice() == win
    monkeypatch.setattr(pdf_export, "os", types.SimpleNamespace(name="posix", environ=os.environ))
    assert pdf_export.find_soffice() == posix


def _fake_run(calls, write=True, returncode=0, stdout="", stderr=""):
    def run(cmd, **kw):
        calls.append((cmd, kw))
        if write:
            out = Path(cmd[cmd.index("--outdir") + 1])
            (out / (Path(cmd[-1]).stem + ".pdf")).write_bytes(b"%PDF new")
        return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr=stderr)
    return run


def test_docx_to_pdf_command_and_options(monkeypatch, tmp_path):
    docx = tmp_path / "cv.docx"
    docx.write_bytes(b"d")
    calls = []
    monkeypatch.setattr(pdf_export.subprocess, "run", _fake_run(calls))
    out = pdf_export.docx_to_pdf(docx, tmp_path / "a" / "b" / "final.docx", soffice=Path("/x/soffice"))
    cmd, kw = calls[0]
    assert cmd == [str(Path("/x/soffice")), "--headless", "--norestore", "--nolockcheck", "--nologo",
                   "--convert-to", "pdf", "--outdir", str(tmp_path / "a" / "b"), str(docx)]
    assert kw == {"capture_output": True, "text": True, "timeout": 60.0, "check": False}
    assert out == tmp_path / "a" / "b" / "final.pdf" and out.read_bytes() == b"%PDF new"
    assert not (tmp_path / "a" / "b" / "cv.pdf").exists()


def test_docx_to_pdf_keeps_the_file_when_it_is_already_named_right(monkeypatch, tmp_path):
    docx = tmp_path / "cv.docx"
    docx.write_bytes(b"d")
    monkeypatch.setattr(pdf_export.subprocess, "run", _fake_run([]))
    out = pdf_export.docx_to_pdf(docx, tmp_path / "cv.pdf", soffice=Path("/x/soffice"))
    assert out.name == "cv.pdf" and out.read_bytes() == b"%PDF new"


def test_docx_to_pdf_failures(monkeypatch, tmp_path):
    docx = tmp_path / "cv.docx"
    docx.write_bytes(b"d")
    with pytest.raises(pdf_export.PdfExportError, match="DOCX not found"):
        pdf_export.docx_to_pdf(tmp_path / "no.docx", tmp_path / "o.pdf", soffice=Path("s"))
    monkeypatch.setattr(pdf_export, "find_soffice", lambda: None)
    with pytest.raises(pdf_export.PdfExportError, match="LibreOffice not found.*CV_PIPELINE_SOFFICE"):
        pdf_export.docx_to_pdf(docx, tmp_path / "o.pdf")
    monkeypatch.setattr(pdf_export.subprocess, "run", _fake_run([], write=False, returncode=3, stdout="OUT", stderr="ERR"))
    with pytest.raises(pdf_export.PdfExportError, match=r"(?s)exited 3.*stdout: OUT.*stderr: ERR"):
        pdf_export.docx_to_pdf(docx, tmp_path / "o.pdf", soffice=Path("s"))

    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 5)
    monkeypatch.setattr(pdf_export.subprocess, "run", boom)
    with pytest.raises(pdf_export.PdfExportError, match="timed out after 5.0s"):
        pdf_export.docx_to_pdf(docx, tmp_path / "o.pdf", soffice=Path("s"), timeout_seconds=5.0)

"""Prescribed kills, part 4: exact console lines, UTF-8 pinning, error separators."""

from __future__ import annotations

import json
from pathlib import Path

from src import cli, cv_adapter
from src.validator import ValidationReport
from tests.test_mortimer_kills import _adapted
from tests.test_mortimer_kills3 import _capture


def test_clean_report_is_exactly_one_line(monkeypatch):
    out = _capture(monkeypatch)
    cli._render_validation_report(ValidationReport())
    assert out.getvalue().strip() == "Validator: clean (0 errors, 0 warnings)."


def test_error_table_has_the_exact_title_and_column_header(monkeypatch):
    out = _capture(monkeypatch)
    cli._render_validation_report(ValidationReport(errors=["boom one"]))
    lines = [ln.strip() for ln in out.getvalue().splitlines()]
    assert lines[0] == "Validation" and lines[1] == "errors"           # title wraps in the narrow table
    # Rich draws heavy header borders on Linux and light ones on a Windows console.
    assert any(ln in (f"{bar} message  {bar}") for ln in lines for bar in ("┃", "│"))


def test_error_table_folds_a_long_unbroken_message_instead_of_truncating_it(monkeypatch):
    import io
    from rich.console import Console

    buf = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buf, width=30, force_terminal=False, color_system=None))
    word = "x" * 60
    cli._render_validation_report(ValidationReport(errors=[word]))
    assert "".join(c for c in buf.getvalue() if c == "x") == word


def test_diff_log_headings_are_exact_lines(monkeypatch):
    out = _capture(monkeypatch)
    a = _adapted()
    a.diff_log, a.gaps = ["did a thing"], ["no Cubase"]
    cli._render_diff_log(a)
    lines = out.getvalue().splitlines()
    assert lines == ["Diff log", "  • did a thing", "Gaps (flag for cover letter):", "  • no Cubase"]


def test_supplemental_validation_notice_joins_errors_with_semicolons(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"credits": [1, 2, 3, 4]}), encoding="utf-8")
    note = cli._load_supplemental_experience(p)[1]
    assert note.count("; Input should be") == 2 and note.count("Input should be") == 3


def test_every_text_file_is_read_and_written_as_utf8(monkeypatch, tmp_path):
    seen = []
    real_read, real_write = Path.read_text, Path.write_text

    def read_text(self, *a, **kw):
        seen.append(kw.get("encoding", a[0] if a else None))
        return real_read(self, *a, **kw)

    def write_text(self, data, *a, **kw):
        seen.append(kw.get("encoding", a[0] if a else None))
        return real_write(self, data, *a, **kw)

    root = tmp_path / "root"
    root.mkdir()
    (root / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    supp = tmp_path / "s.json"
    supp.write_text("{}", encoding="utf-8")
    jd = tmp_path / "jd.txt"
    jd.write_text("jd", encoding="utf-8")
    master = Path(__file__).parent / "fixtures" / "sample_master_cv.json"
    monkeypatch.setattr(cli, "_project_root", lambda: root)
    _capture(monkeypatch)
    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(Path, "write_text", write_text)

    cli._load_config()
    cli._load_master_cv(master)
    cli._load_supplemental_experience(supp)
    cli._read_jd(str(jd))
    cli._render_validation_report(ValidationReport(warnings=["w"]), warnings_path=tmp_path / "w.txt")
    cv_adapter._load_system_prompt()

    assert len(seen) == 6
    assert all(str(e).lower() in ("utf-8", "utf8") for e in seen), seen

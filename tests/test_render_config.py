"""Render config parsing and the PDF export's stale-file guard (PR #1 review
Lows, 2026-10-03)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src import pdf_export
from src.renderer import RenderConfig
from src.schema import RoleArchetype


def test_an_unknown_render_key_is_an_error():
    # Miguel S6: a typo'd key was a silent no-op.
    with pytest.raises(ValueError, match="margn_top"):
        RenderConfig.from_dict({"margn_top": 0.4})


def test_an_unknown_ai_job_override_key_is_an_error():
    with pytest.raises(ValueError, match="section_space"):
        RenderConfig.from_dict({"ai_job_overrides": {"section_space": 6}})


@pytest.mark.parametrize("raw, expected", [
    (False, False), ("false", False), ("no", False), ("0", False),
    (True, True), ("true", True), ("yes", True),
])
def test_booleans_read_strings_as_written(raw, expected):
    # Miguel S6: a quoted "false" used to become True.
    assert RenderConfig.from_dict({"header_divider": raw}).header_divider is expected
    cfg = RenderConfig.from_dict({"ai_job_overrides": {"header_divider": raw}})
    assert cfg.for_job(RoleArchetype.ai_ml).header_divider is expected


def test_a_non_boolean_string_for_a_boolean_is_an_error():
    with pytest.raises(ValueError, match="header_divider"):
        RenderConfig.from_dict({"header_divider": "maybe"})


def test_numbers_still_coerce():
    cfg = RenderConfig.from_dict({"margin_top": "0.45", "section_letter_spacing": 20})
    assert cfg.margin_top == 0.45 and cfg.section_letter_spacing == 20


def test_a_conversion_that_writes_nothing_doesnt_return_an_old_pdf(monkeypatch, tmp_path):
    # Dexter L6: LibreOffice exiting 0 without writing left the last PDF in place.
    docx = tmp_path / "cv.docx"
    docx.write_bytes(b"docx")
    stale = tmp_path / "cv.pdf"
    stale.write_bytes(b"%PDF-1.4 old render")
    monkeypatch.setattr(
        pdf_export.subprocess, "run",
        lambda cmd, **_: subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""),
    )
    with pytest.raises(pdf_export.PdfExportError, match="no PDF was produced"):
        pdf_export.docx_to_pdf(docx, stale, soffice=Path("soffice"))

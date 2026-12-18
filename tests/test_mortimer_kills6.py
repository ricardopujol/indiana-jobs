"""Prescribed kills, part 6: the template is actually used; markdown is written as UTF-8."""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.style import WD_STYLE_TYPE

from src.renderer import render_docx, render_markdown
from tests.test_mortimer_kills5 import _rich


def test_docx_keeps_the_styles_of_an_existing_template(tmp_path):
    tpl = tmp_path / "tpl.docx"
    d = Document()
    d.styles.add_style("MortimerMarker", WD_STYLE_TYPE.PARAGRAPH)
    d.save(str(tpl))
    m, a, s = _rich()
    out = tmp_path / "out.docx"
    render_docx(m, a, tpl, out, supplemental=s)
    assert "MortimerMarker" in [st.name for st in Document(str(out)).styles]


def test_markdown_file_is_written_as_utf8(monkeypatch, tmp_path):
    m, a, s = _rich()
    out = tmp_path / "cv.md"
    text = render_markdown(m, a, out, supplemental=s)
    assert any(ord(ch) > 127 for ch in text)  # the content really is non-ASCII
    raw = out.read_bytes()
    assert raw.decode("utf-8").replace("\r\n", "\n") == text
    assert "—".encode("utf-8") in raw  # em dash is written as UTF-8, not cp1252

"""Renderer quirks exposed by Mortimer's goldens (2026-10-03): empty-year
markers, one-year ranges, and dates-only education sorting."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from docx import Document

from src.renderer import (
    _compose_edu_cert_rows, _format_year_range, _last_year_in, ensure_default_template,
    render_docx, render_markdown,
)
from src.schema import AdaptedCV, Certification, Education, MasterCV

FIXTURES = Path(__file__).parent / "fixtures"


def _master(**overrides) -> MasterCV:
    data = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    data.update(overrides)
    return MasterCV.model_validate(data)


def test_markdown_omits_the_year_marker_for_a_cert_without_a_year():
    master = _master(education=[], certifications=[{"name": "Plain Cert", "institution": "Acme"}])
    adapted = AdaptedCV.model_validate_json((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    text = render_markdown(master, adapted)
    assert "- **Plain Cert** _(Certification)_. Acme" in text
    assert "****" not in text


@pytest.mark.parametrize("start,end,expected", [
    (2012, 2012, "2012"),
    (2014, 2018, "2014–18"),
    (1999, 2003, "1999–2003"),
    (None, 2018, "2018"),
    (2014, None, "2014"),
    (None, None, ""),
])
def test_format_year_range_collapses_equal_years(start, end, expected):
    assert _format_year_range(start, end) == expected


def test_dates_only_education_sorts_by_the_last_year_in_the_string():
    master = _master(
        education=[
            Education(institution="Late", degree="Late", start_year=2020, end_year=2022),
            Education(institution="Berklee", degree="Dates Only", dates="2010 - 2011"),
        ],
        certifications=[Certification(name="Mid", year=2015)],
    )
    titles = [r.title for r in _compose_edu_cert_rows(master)]
    assert titles == ["Dates Only", "Mid", "Late"]


def test_education_with_no_year_anywhere_still_sorts_last():
    master = _master(
        education=[
            Education(institution="Nowhere", degree="Undated", dates="ongoing"),
            Education(institution="Early", degree="Early", end_year=2001),
        ],
        certifications=[],
    )
    titles = [r.title for r in _compose_edu_cert_rows(master)]
    assert titles == ["Early", "Undated"]


@pytest.mark.parametrize("dates,expected", [
    ("2010 - 2011", 2011),
    ("2018–21", 2021),
    ("2018-21", 2021),
    ("1998-03", 1998),  # tail earlier than the start is not a span; keep the 4-digit year
    ("2012", 2012),
    ("Spring 2012", 2012),
    ("ongoing", None),
    ("", None),
    ("2019 – present", None),
    ("2019 - Presente", None),
    ("2019 - actualidad", None),
    ("2019 - actual", None),
    ("2019 - ongoing", None),
    ("2019 - current", None),
    ("2019 - en curso", None),
    ("12345", None),
])
def test_last_year_in(dates, expected):
    assert _last_year_in(dates) == expected


def test_two_digit_tail_education_sorts_after_an_earlier_cert():
    master = _master(
        education=[Education(institution="E", degree="Span", dates="2018–21")],
        certifications=[Certification(name="Cert2020", year=2020)],
    )
    assert [r.title for r in _compose_edu_cert_rows(master)] == ["Cert2020", "Span"]


def test_end_year_wins_over_dates():
    master = _master(
        education=[Education(institution="E", degree="Both", dates="2001 - 2002", end_year=2019)],
        certifications=[Certification(name="Cert2010", year=2010)],
    )
    assert [r.title for r in _compose_edu_cert_rows(master)] == ["Cert2010", "Both"]


def test_unfinished_range_sorts_last():
    master = _master(
        education=[Education(institution="E", degree="Open", dates="2010 - present")],
        certifications=[Certification(name="Cert2024", year=2024)],
    )
    assert [r.title for r in _compose_edu_cert_rows(master)] == ["Cert2024", "Open"]


def test_whitespace_year_and_dates_behave_like_empty_in_markdown():
    master = _master(
        education=[Education(institution="E", degree="Blank", dates="  ")],
        certifications=[Certification(name="Plain Cert", year=" ")],
    )
    adapted = AdaptedCV.model_validate_json((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    text = render_markdown(master, adapted)
    assert "- **Plain Cert** _(Certification)_" in text
    assert "- **Blank** _(Degree)_" in text
    assert "** **" not in text


def test_whitespace_year_and_dates_have_no_leading_separator_in_docx(tmp_path):
    master = _master(
        education=[Education(institution="E", degree="Blank", dates="  ")],
        certifications=[Certification(name="Plain Cert", year=" ")],
    )
    adapted = AdaptedCV.model_validate_json((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    tpl = tmp_path / "t.docx"
    ensure_default_template(tpl)
    out = tmp_path / "o.docx"
    render_docx(master, adapted, tpl, out)
    texts = [p.text for p in Document(str(out)).paragraphs]
    assert "E  ·  Degree" in texts and "Certification" in texts
    assert not any(t.lstrip() != t or t.startswith("·") for t in texts if t)

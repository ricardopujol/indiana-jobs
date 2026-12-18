"""Schema round-trip and rejection tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.schema import (
    AdaptedCV,
    Language,
    MasterCV,
    ParsedJD,
    Responsibility,
    RoleArchetype,
    Seniority,
)


FIXTURES = Path(__file__).parent / "fixtures"


def _load_fixture(name: str) -> dict:
    raw = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    return raw


# --- MasterCV ---------------------------------------------------------------


def test_master_cv_round_trip():
    raw = _load_fixture("sample_master_cv.json")
    cv = MasterCV.model_validate(raw)
    out = cv.model_dump(mode="json")
    again = MasterCV.model_validate(out)
    assert again.model_dump(mode="json") == out


def test_master_cv_rejects_missing_personal_info():
    raw = _load_fixture("sample_master_cv.json")
    raw.pop("personal_info")
    with pytest.raises(ValidationError):
        MasterCV.model_validate(raw)


def test_master_cv_accepts_string_responsibilities_and_assigns_ids():
    """Author writes responsibilities as plain strings; loader assigns ids."""

    raw = _load_fixture("sample_master_cv.json")
    cv = MasterCV.model_validate(raw)
    ids = cv.all_responsibility_ids()
    assert "pixelpond_studios_stormcaller_001" in ids
    assert "cieloluz_games_tideglass_002" in ids
    assert all(rid for rid in ids), "every responsibility must end up with an id"


def test_master_cv_helpers():
    cv = MasterCV.model_validate(_load_fixture("sample_master_cv.json"))
    assert cv.find_responsibility("pixelpond_studios_stormcaller_001") is not None
    assert cv.find_responsibility("nope") is None
    assert "Wwise" in cv.all_technical_skills_flat()
    assert "Pixelpond Studios" in cv.all_companies()


def test_certification_year_accepts_int_and_str():
    raw = _load_fixture("sample_master_cv.json")
    raw["certifications"].append(
        {"name": "Some cert", "institution": "Issuer", "year": "2024"}
    )
    cv = MasterCV.model_validate(raw)
    assert cv.certifications[-1].year == "2024"
    assert cv.certifications[0].year == "2021"  # int → str


def test_certification_institution_aliases_to_issuer():
    raw = _load_fixture("sample_master_cv.json")
    cv = MasterCV.model_validate(raw)
    assert cv.certifications[0].issuer == "Audiokinetic"


def test_references_accepts_string():
    raw = _load_fixture("sample_master_cv.json")
    cv = MasterCV.model_validate(raw)
    assert cv.references == "Available upon request"


def test_company_level_responsibilities_supported():
    """Some entries have responsibilities at the company level (no projects)."""

    raw = _load_fixture("sample_master_cv.json")
    raw["work_experience"].append(
        {
            "company": "Solo Studio",
            "role": "Composer",
            "start_date": "2015",
            "end_date": "2018",
            "is_current": False,
            "projects": [],
            "responsibilities": [
                "Composed scores for documentary clients across genres."
            ],
        }
    )
    cv = MasterCV.model_validate(raw)
    last = cv.work_experience[-1]
    assert len(last.responsibilities) == 1
    assert last.responsibilities[0].id == "solo_studio_001"


# --- ParsedJD ---------------------------------------------------------------


def test_parsed_jd_round_trip():
    pj = ParsedJD(
        must_have_skills=["Wwise"],
        nice_to_have_skills=[],
        keywords_verbatim=["Wwise", "Unreal Engine 5"],
        role_archetype=RoleArchetype.implementation,
        seniority=Seniority.senior,
        tone_signals=["remote-first"],
        language=Language.en,
        red_flags=[],
        raw_jd_hash="a" * 64,
    )
    again = ParsedJD.model_validate(pj.model_dump(mode="json"))
    assert again == pj


def test_parsed_jd_rejects_unknown_archetype():
    with pytest.raises(ValidationError):
        ParsedJD.model_validate(
            {
                "must_have_skills": [],
                "nice_to_have_skills": [],
                "keywords_verbatim": [],
                "role_archetype": "spreadsheet_jockey",
                "seniority": "senior",
                "tone_signals": [],
                "language": "en",
                "raw_jd_hash": "a" * 64,
            }
        )


# --- AdaptedCV --------------------------------------------------------------


def test_adapted_cv_round_trip():
    raw = json.loads(
        (FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8")
    )
    adapted = AdaptedCV.model_validate(raw)
    again = AdaptedCV.model_validate(adapted.model_dump(mode="json"))
    assert again == adapted


def test_adapted_cv_requires_language():
    raw = json.loads(
        (FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8")
    )
    raw.pop("language")
    with pytest.raises(ValidationError):
        AdaptedCV.model_validate(raw)


def test_responsibility_model_round_trip():
    r = Responsibility(id="x_001", text="hello")
    again = Responsibility.model_validate(r.model_dump())
    assert again == r

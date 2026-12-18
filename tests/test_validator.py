"""Fabrication-detection unit tests."""

from __future__ import annotations

import json
from pathlib import Path

from src.schema import AdaptedCV, MasterCV
from src.validator import (
    check_no_fabricated_companies,
    check_no_fabricated_skills,
    check_project_indices,
    check_responsibility_ids_exist,
    check_rewrite_preserves_facts,
    check_soft_skills_in_range,
    check_summary_source_valid,
    validate_all,
)


FIXTURES = Path(__file__).parent / "fixtures"


def _load_master() -> MasterCV:
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    return MasterCV.model_validate(raw)


def _load_adapted() -> AdaptedCV:
    raw = json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    return AdaptedCV.model_validate(raw)


def test_clean_adapted_cv_is_valid():
    master = _load_master()
    adapted = _load_adapted()
    report = validate_all(adapted, master)
    assert report.errors == [], report.errors


def test_fabricated_skill_in_category_is_flagged():
    master = _load_master()
    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    bad.technical_skills_items_order["audio_middleware"] = ["MetaSound", "Wwise", "FMOD Studio"]
    errors = check_no_fabricated_skills(bad, master)
    assert any("Fabricated skill" in e and "MetaSound" in e for e in errors)


def test_dropping_a_skill_category_is_flagged():
    master = _load_master()
    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    bad.technical_skills_order = [
        c for c in bad.technical_skills_order if c != "spatial_audio"
    ]
    errors = check_no_fabricated_skills(bad, master)
    assert any("spatial_audio" in e and "missing" in e for e in errors)


def test_skill_items_must_be_a_permutation():
    master = _load_master()
    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    # Drop one item — no longer a permutation
    bad.technical_skills_items_order["scripting"] = ["Python", "C#"]
    errors = check_no_fabricated_skills(bad, master)
    assert any("permutation" in e for e in errors)


def test_invalid_company_index_is_flagged():
    master = _load_master()
    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    bad.experience_order[0].company_index = 99
    errors = check_no_fabricated_companies(bad, master)
    assert errors


def test_invalid_project_index_is_flagged():
    master = _load_master()
    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    bad.experience_order[0].projects_in_order[0].project_index = 9
    errors = check_project_indices(bad, master)
    assert any("project_index 9" in e for e in errors)


def test_unknown_responsibility_id_is_flagged():
    master = _load_master()
    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    bad.experience_order[0].projects_in_order[0].responsibility_ids_in_order.append(
        "ghost_999"
    )
    errors = check_responsibility_ids_exist(bad, master)
    assert any("ghost_999" in e for e in errors)


def test_unknown_summary_source_is_flagged():
    master = _load_master()
    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    bad.chosen_summary_source = "non_existent_variant"
    errors = check_summary_source_valid(bad, master)
    assert errors


def test_canonical_summary_source_is_accepted():
    master = _load_master()
    adapted = _load_adapted()
    assert check_summary_source_valid(adapted, master) == []


def test_variant_summary_source_is_accepted():
    master = _load_master()
    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    bad.chosen_summary_source = "vr_audio"  # exists in master fixture variants
    assert check_summary_source_valid(bad, master) == []


def test_company_order_reversed_is_flagged():
    from src.validator import check_company_order_preserved

    master = _load_master()
    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    # Swap companies: index 1 before index 0
    bad.experience_order[0].company_index = 1
    bad.experience_order[1].company_index = 0
    errors = check_company_order_preserved(bad, master)
    assert errors, "Reversed company order should be flagged"


def test_company_order_correct_passes():
    from src.validator import check_company_order_preserved

    master = _load_master()
    adapted = _load_adapted()
    errors = check_company_order_preserved(adapted, master)
    assert errors == []


def test_company_order_duplicate_index_is_flagged():
    from src.validator import check_company_order_preserved

    master = _load_master()
    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    # Reference company 0 twice — same as reordering from the sorted-set perspective.
    bad.experience_order[1].company_index = 0
    errors = check_company_order_preserved(bad, master)
    assert errors, "Duplicate company_index should be flagged"


def test_invalid_soft_skill_index_is_flagged():
    master = _load_master()
    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    bad.soft_skills_selected = [0, 99]
    errors = check_soft_skills_in_range(bad, master)
    assert any("99" in e for e in errors)


def test_missing_mandatory_soft_skill_is_flagged():
    from src.validator import check_mandatory_soft_skills_present

    master = _load_master()
    # Mark soft skill 0 as mandatory
    master.soft_skills[0].mandatory = True
    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    bad.soft_skills_selected = [1]  # missing index 0
    errors = check_mandatory_soft_skills_present(bad, master)
    assert any("index 0" in e for e in errors)


def test_present_mandatory_soft_skill_passes():
    from src.validator import check_mandatory_soft_skills_present

    master = _load_master()
    master.soft_skills[0].mandatory = True
    master.soft_skills[1].mandatory = True
    adapted = _load_adapted()
    # Fixture default: soft_skills_selected = [1, 0] — both mandatory present
    errors = check_mandatory_soft_skills_present(adapted, master)
    assert errors == []


def test_rewrite_introducing_new_proper_noun_is_flagged():
    master = _load_master()
    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    bad.experience_order[0].projects_in_order[0].responsibility_rewrites = {
        "pixelpond_studios_stormcaller_001": (
            "Owned Dolby Atmos integration for a live-service co-op shooter, "
            "reducing peak memory by 18%."
        )
    }
    warnings = check_rewrite_preserves_facts(bad, master)
    assert any("Dolby Atmos" in w for w in warnings)


def test_rewrite_keeping_company_context_terms_is_not_flagged():
    """Tools that appear elsewhere in the same company's data are allowed."""

    master = _load_master()
    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    # "Perforce" appears in the second responsibility's text and in technologies;
    # rewriting the first responsibility to mention Perforce is fine.
    bad.experience_order[0].projects_in_order[0].responsibility_rewrites = {
        "pixelpond_studios_stormcaller_001": (
            "Owned Wwise integration for a Perforce-managed live-service shooter; "
            "reduced peak memory by 18%."
        )
    }
    warnings = check_rewrite_preserves_facts(bad, master)
    assert not any("Perforce" in w for w in warnings), warnings


def test_rewrite_with_fabricated_number_is_flagged():
    master = _load_master()
    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    bad.experience_order[0].projects_in_order[0].responsibility_rewrites = {
        "pixelpond_studios_stormcaller_001": (
            "Owned Wwise integration for a live-service co-op shooter, "
            "reducing peak memory by 42%."
        )
    }
    warnings = check_rewrite_preserves_facts(bad, master)
    assert any("42%" in w for w in warnings)


def test_company_direct_responsibility_rewrites_are_validated():
    """Drift checks must also fire on direct (non-project) responsibilities."""

    master = _load_master()
    raw = json.loads(
        (FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8")
    )
    raw.pop("_comment", None)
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
    master = MasterCV.model_validate(raw)
    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    # Add an experience entry that rewrites the new direct responsibility,
    # introducing a fabricated tool.
    from src.schema import ExperienceAdaptation

    bad.experience_order.append(
        ExperienceAdaptation(
            company_index=2,
            projects_in_order=[],
            direct_responsibility_ids_in_order=["solo_studio_001"],
            direct_responsibility_rewrites={
                "solo_studio_001": "Composed scores using Cubase Pro 13 for documentary clients."
            },
        )
    )
    warnings = check_rewrite_preserves_facts(bad, master)
    assert any("Cubase" in w for w in warnings)


def test_banned_phrase_in_summary_is_flagged():
    from src.schema import ContentPolicy
    from src.validator import check_banned_phrases

    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    bad.summary_text = bad.summary_text + " I work on AAA-quality titles."
    errors = check_banned_phrases(bad, ContentPolicy(banned_phrases=["AAA"]))
    assert any("AAA" in e and "summary_text" in e for e in errors)


def test_banned_phrase_in_rewrite_is_flagged():
    from src.schema import ContentPolicy
    from src.validator import check_banned_phrases

    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    bad.experience_order[0].projects_in_order[0].responsibility_rewrites = {
        "pixelpond_studios_stormcaller_001": "Owned Wwise integration for an AAA title."
    }
    errors = check_banned_phrases(bad, ContentPolicy(banned_phrases=["AAA"]))
    assert any("AAA" in e and "rewrite" in e for e in errors)


def test_banned_phrase_check_is_case_insensitive():
    from src.schema import ContentPolicy
    from src.validator import check_banned_phrases

    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    bad.summary_text = "Worked on aaa-quality experiences."
    errors = check_banned_phrases(bad, ContentPolicy(banned_phrases=["AAA"]))
    assert errors


def test_validate_all_with_policy_blocks():
    from src.schema import ContentPolicy

    master = _load_master()
    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    bad.summary_text = bad.summary_text + " AAA experience."
    report = validate_all(bad, master, policy=ContentPolicy(banned_phrases=["AAA"]))
    assert any("AAA" in e for e in report.errors)
    assert not report.ok


def test_validate_all_aggregates_errors_and_warnings():
    master = _load_master()
    adapted = _load_adapted()
    bad = adapted.model_copy(deep=True)
    bad.experience_order[0].projects_in_order[0].responsibility_ids_in_order.append(
        "ghost_999"
    )  # error
    bad.experience_order[0].projects_in_order[0].responsibility_rewrites = {
        "pixelpond_studios_stormcaller_001": (
            "Owned Dolby Atmos integration for a live-service co-op shooter, "
            "reducing peak memory by 18%."
        )
    }  # warning
    report = validate_all(bad, master)
    assert report.errors and report.warnings
    assert not report.ok

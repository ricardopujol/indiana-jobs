"""Tests for the deterministic skill-order sanitizer in cv_adapter.

The model is told to reorder skills only, but sometimes injects a JD-relevant
skill that isn't in the master (e.g. 'Google Drive'). _sanitize_skill_order
rebuilds the skill fields as a strict permutation of the master so the
anti-fabrication validator never fails the run — while never inventing a skill.
"""

from __future__ import annotations

import json
from pathlib import Path

from src.cv_adapter import _sanitize_skill_order
from src.schema import AdaptedCV, MasterCV
from src.validator import check_no_fabricated_skills

FIXTURES = Path(__file__).parent / "fixtures"


def _load_master() -> MasterCV:
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    return MasterCV.model_validate(raw)


def _load_adapted() -> AdaptedCV:
    raw = json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    return AdaptedCV.model_validate(raw)


def test_fabricated_skill_is_dropped_and_logged():
    master = _load_master()
    adapted = _load_adapted()
    # Mirror the real failure: a non-master skill injected into a category.
    adapted.technical_skills_items_order["audio_middleware"] = [
        "Google Drive",  # fabricated
        "FMOD Studio",
        "Wwise",
    ]
    notes = _sanitize_skill_order(adapted, master)

    items = adapted.technical_skills_items_order["audio_middleware"]
    assert "Google Drive" not in items
    # Stays a permutation of the master (both real items present, no extras).
    assert sorted(items) == sorted(master.technical_skills["audio_middleware"])
    # Reordering hint preserved for the items that were valid.
    assert items[0] == "FMOD Studio"
    assert any("Google Drive" in n and "audio_middleware" in n for n in notes)
    # Validator now passes.
    assert check_no_fabricated_skills(adapted, master) == []


def test_omitted_master_skill_is_restored():
    master = _load_master()
    adapted = _load_adapted()
    # Model dropped 'Lua' from scripting — not a valid permutation.
    adapted.technical_skills_items_order["scripting"] = ["C#", "Python"]
    _sanitize_skill_order(adapted, master)

    items = adapted.technical_skills_items_order["scripting"]
    assert sorted(items) == sorted(master.technical_skills["scripting"])  # Lua restored
    assert items[:2] == ["C#", "Python"]  # model order kept; omitted appended after
    assert check_no_fabricated_skills(adapted, master) == []


def test_missing_category_is_restored():
    master = _load_master()
    adapted = _load_adapted()
    adapted.technical_skills_order = [
        c for c in adapted.technical_skills_order if c != "spatial_audio"
    ]
    adapted.technical_skills_items_order.pop("spatial_audio", None)
    _sanitize_skill_order(adapted, master)

    assert "spatial_audio" in adapted.technical_skills_order
    assert check_no_fabricated_skills(adapted, master) == []


def test_clean_input_is_unchanged_and_produces_no_notes():
    master = _load_master()
    adapted = _load_adapted()
    before_order = list(adapted.technical_skills_order)
    before_items = {k: list(v) for k, v in adapted.technical_skills_items_order.items()}
    notes = _sanitize_skill_order(adapted, master)

    assert notes == []
    assert adapted.technical_skills_order == before_order
    assert adapted.technical_skills_items_order == before_items

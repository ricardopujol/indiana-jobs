"""ai_ml stays byte-identical while the ai_automation mode is built (2026-11-07).

The goldens were written on the code before this mode existed: the adapter's
system prompt and user message for an ai_ml job, and the AdaptedCV adapt_cv
returns for a fixed model reply. They must hold with the automation data in
the master too, and the reviewed renderer goldens must still match.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src import cv_adapter
from src.renderer import RenderConfig, render_docx, render_markdown
from src.schema import (
    AdaptedCV, ContentPolicy, Language, MasterCV, ParsedJD, RoleArchetype, SupplementalExperience,
)
from tests.test_mortimer_kills5 import CONTACT_LINKS, _check_golden, _parts, _rich

FIXTURES = Path(__file__).parent / "fixtures"

# Fields the automation mode adds to AdaptedCV: left out of the golden dump
# (pydantic ignores excluded names that don't exist yet) and asserted empty.
AUTOMATION_FIELDS = {
    "ai_project_bullet_lists", "skill_groups", "skill_labels",
    "more_projects", "more_projects_links", "transferable_companies", "project_picks",
}

POLICY = ContentPolicy.model_validate({
    "banned_phrases": ["AAA", "AI Engineer"],
    "jd_gated_skills": {"Lua": ["Lua"]},
    "ai_jobs": {
        "hidden_skills": ["Ambisonics"], "never_in_top_3": ["spatial_audio"], "max_projects": 3,
        "fold_skills": {"Resonance Audio": "engines"},
    },
})
SUPPLEMENTAL = SupplementalExperience.model_validate({"ai_projects": [
    {"title": "Tidepool Pipeline", "year": 2026, "bullets": ["Orchestrated 9 LLM subagents.", "Built gates."], "tags": ["llm"]},
    {"title": "Northwind Atlas", "bullets": ["Hybrid retrieval with RRF."], "tags": ["rag"]},
    {"title": "Promptsmith", "bullets": ["Built a hub.", "Designed an eval."], "tags": ["agents"]},
    {"title": "Ledger Lens", "bullets": ["Built a CLI.", "Designed a validator."], "tags": ["llm"]},
]})
JD_TEXT = "Audio ML role. Python, Wwise."


def _with_automation_data(raw: dict) -> dict:
    """``raw`` plus what the automation mode adds to a master."""
    raw = json.loads(json.dumps(raw))
    ps = raw["professional_summary"]
    ps["mode_locked_sentences"] = {"ai_automation": {
        "en": "Building AI automation and LLM tools since 2026, after 6 years of game audio work.",
        "es": "Desarrollando automatización con IA y herramientas LLM desde 2026, tras 6 años de audio para videojuegos.",
    }}
    for i, exp in enumerate(raw["work_experience"][:2]):
        exp["transferable_bullets"] = [f"Transferable bullet {i}a.", f"Transferable bullet {i}b."]
    ps["variants"]["ai_automation"] = ps["mode_locked_sentences"]["ai_automation"]["en"] + " I build agents in Python."
    return raw


def _master(with_automation: bool) -> MasterCV:
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    return MasterCV.model_validate(_with_automation_data(raw) if with_automation else raw)


def _parsed() -> ParsedJD:
    return ParsedJD(
        job_title="Audio ML Engineer", role_archetype=RoleArchetype.ai_ml, language=Language.en,
        must_have_skills=["Python"], raw_jd_hash="0" * 64,
    )


def _model_reply() -> dict:
    payload = json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    payload["summary_text"] = "{{LOCKED}} I build Wwise tools."
    payload["technical_skills_order"] = ["spatial_audio", "scripting", "audio_middleware", "engines"]
    payload["selected_ai_projects_in_order"] = [3, 0, 1, 2]
    payload["ai_project_bullets"] = {"3": 1, "0": 0, "1": 0, "9": 0}
    return payload


def _capture(monkeypatch, with_automation: bool):
    seen: dict = {}

    def fake(**kw):
        seen.update(kw)
        return _model_reply()

    monkeypatch.setattr(cv_adapter, "call_claude_json", fake)
    adapted = cv_adapter.adapt_cv(
        _master(with_automation), _parsed(), policy=POLICY, supplemental=SUPPLEMENTAL, jd_text=JD_TEXT,
    )
    return seen, adapted


@pytest.mark.parametrize("with_automation", [False, True])
def test_ai_ml_system_prompt_is_unchanged(monkeypatch, with_automation):
    seen, _ = _capture(monkeypatch, with_automation)
    _check_golden("ai_ml_system_prompt.md", seen["system"])


@pytest.mark.parametrize("with_automation", [False, True])
def test_ai_ml_user_message_is_unchanged(monkeypatch, with_automation):
    seen, _ = _capture(monkeypatch, with_automation)
    _check_golden("ai_ml_user_message.txt", seen["prompt"])


@pytest.mark.parametrize("with_automation", [False, True])
def test_ai_ml_adapted_cv_is_unchanged(monkeypatch, with_automation):
    _, adapted = _capture(monkeypatch, with_automation)
    dumped = adapted.model_dump(mode="json", exclude=AUTOMATION_FIELDS)
    _check_golden("ai_ml_adapted.json", json.dumps(dumped, indent=2, ensure_ascii=False) + "\n")
    for name in AUTOMATION_FIELDS & set(AdaptedCV.model_fields):
        assert getattr(adapted, name) in ({}, []), name


def _rich_with_automation():
    m, a, s = _rich()
    return MasterCV.model_validate(_with_automation_data(m.model_dump(mode="json"))), a, s


def test_existing_markdown_goldens_ignore_automation_data():
    m, a, s = _rich_with_automation()
    _check_golden("rich_en.md", render_markdown(m, a, role_title="Custom Title", include_music_link=True, supplemental=s,
                                                config=RenderConfig.from_dict(CONTACT_LINKS)))
    a.language = Language.es
    _check_golden("rich_es.md", render_markdown(m, a, supplemental=s))


def test_existing_ai_ml_docx_golden_ignores_automation_data(tmp_path):
    m, a, s = _rich_with_automation()
    a.language = Language.es
    a.role_archetype = RoleArchetype.ai_ml
    cfg = RenderConfig.from_dict({**CONTACT_LINKS, "ai_job_overrides": {
        "body_size_pt": 9.0, "section_space_before": 4.0, "header_divider": False,
    }})
    out = tmp_path / "cv.docx"
    render_docx(m, a, tmp_path / "missing-template.docx", out, config=cfg, supplemental=s)
    doc_xml, rels = _parts(out)
    _check_golden("rich_es_ai.document.xml", doc_xml)
    _check_golden("rich_es_ai.rels.xml", rels)

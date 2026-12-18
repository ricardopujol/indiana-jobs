"""The ai_automation CV mode: non-audio AI and automation jobs.

Design: documentation/RESUMEADAPTER_JOB_HUNT_DESIGN.md, "The AI / automation
track". Plan: documentation/plans/CV_AUTOMATION_MODE_PLAN.md.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from src.schema import (
    AdaptedCV, ContentPolicy, Language, MasterCV, ParsedJD, RoleArchetype, SupplementalExperience,
)

# Each example builds a whole MasterCV, which trips the slow-input check under load.
_SLOW_INPUTS = settings(suppress_health_check=[HealthCheck.too_slow])

FIXTURES = Path(__file__).parent / "fixtures"

AUTO_EN = "Building AI automation and LLM tools since 2026, after 6 years of game audio work."
AUTO_ES = (
    "Desarrollando automatización con IA y herramientas LLM desde 2026, "
    "tras 6 años de audio para videojuegos."
)
AUTO_VARIANT = AUTO_EN + " I build agents and pipelines in Python with Claude Code."
TRANSFERABLE = {
    0: ["Shipped audio for two Quest titles and a live-service shooter.",
        "Built a Python asset validation pipeline for Wwise WorkUnits."],
    1: ["Delivered the sound and score for a Quest 3 launch title.",
        "Turned each director's brief into finished audio on deadline."],
}
EXTRA_SKILLS = {
    "llm_engineering": ["Claude API (Anthropic SDK)", "Prompt Engineering", "RAG (Hybrid FTS + Vector, RRF)"],
    "workflow": ["n8n", "Telegram Bots"],
    "software_engineering": ["FastAPI", "pytest"],
}
RULES_RAW = {
    "max_projects": 6,
    "skill_groups": [
        {"key": "ai_and_agents", "label": {"en": "AI & Agents", "es": "IA y agentes"},
         "items": ["Claude API (Anthropic SDK)", "Prompt Engineering", "RAG (Hybrid FTS + Vector, RRF)"]},
        {"key": "automation_and_integration", "label": {"en": "Automation & Integration"},
         "items": ["Python", "n8n", "Telegram Bots"]},
        {"key": "data_and_infrastructure", "label": {"en": "Data & Infrastructure"}, "items": ["FastAPI"]},
        {"key": "testing_and_quality", "label": {"en": "Testing & Quality"}, "items": ["pytest"]},
        {"key": "domain", "label": {"en": "Domain", "es": "Dominio"}, "items": ["Wwise", "Unity", "FMOD Studio"]},
    ],
    "more_projects_links": {"Portfolio": "https://p.example/", "GitHub": "https://github.com/x"},
}
POLICY = ContentPolicy.model_validate({
    "banned_phrases": ["AAA", "AI Engineer"],
    "jd_gated_skills": {"Claude API (Anthropic SDK)": ["Claude API", "Anthropic"]},
    "hidden_categories": ["software_engineering"],
    "ai_automation_jobs": RULES_RAW,
})
# Bullet counts per project: 3 has one bullet, 7 has none.
SUPP = SupplementalExperience.model_validate({"ai_projects": [
    {"title": f"Project {i}", "year": 2026, "context": f"ctx {i}",
     "bullets": [f"Built part {j} of project {i}." for j in range(n)], "tags": ["automation"]}
    for i, n in enumerate([2, 2, 3, 1, 2, 2, 2, 0])
]})
JD_TEXT = "Automation builder. n8n, Python, pytest, Wwise a plus."


def _raw_master(*, automation: bool = True, transferable: bool = True) -> dict:
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    raw["technical_skills"].update(json.loads(json.dumps(EXTRA_SKILLS)))
    if automation:
        ps = raw["professional_summary"]
        ps["mode_locked_sentences"] = {"ai_automation": {"en": AUTO_EN, "es": AUTO_ES}}
        ps["variants"]["ai_automation"] = AUTO_VARIANT
    if transferable:
        for i, bullets in TRANSFERABLE.items():
            raw["work_experience"][i]["transferable_bullets"] = list(bullets)
    return raw


def _master(**kw) -> MasterCV:
    return MasterCV.model_validate(_raw_master(**kw))


def _parsed(archetype: RoleArchetype = RoleArchetype.ai_automation, job_title: str = "Automation Engineer",
            language: Language = Language.en) -> ParsedJD:
    return ParsedJD(job_title=job_title, role_archetype=archetype, language=language, raw_jd_hash="0" * 64)


def _adapted(**updates) -> AdaptedCV:
    raw = json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    raw["role_archetype"] = "ai_automation"
    raw.update(updates)
    return AdaptedCV.model_validate(raw)


def test_parser_output_accepts_the_automation_archetype():
    parsed = ParsedJD.model_validate({"role_archetype": "ai_automation", "language": "en", "raw_jd_hash": "0" * 64})
    assert parsed.role_archetype == RoleArchetype.ai_automation


# ---------------------------------------------------------------------------
# Title
# ---------------------------------------------------------------------------

from src.job_rules import resolve_role_title  # noqa: E402


def test_automation_job_gets_the_fixed_title_whatever_the_posting_says():
    for title in ("AI Engineer", "Automation Builder", ""):
        parsed = _parsed(job_title=title)
        assert resolve_role_title(parsed, override=None, ai_title="Audio Engineer") == "AI Automation Specialist"


def test_configured_automation_title_is_used():
    parsed = _parsed()
    assert resolve_role_title(
        parsed, override=None, ai_title="Audio Engineer", automation_title="Workflow Automation Builder",
    ) == "Workflow Automation Builder"


def test_ai_ml_title_ignores_the_automation_title():
    parsed = _parsed(RoleArchetype.ai_ml)
    assert resolve_role_title(parsed, override=None, ai_title="Audio Engineer", automation_title="X") == "Audio Engineer"


def test_override_still_wins_on_automation_jobs():
    assert resolve_role_title(_parsed(), override="Sound Engineer", ai_title="Audio Engineer") == "Sound Engineer"


@pytest.mark.parametrize("configured,expected", [
    ("AI Automation Specialist", "AI Automation Specialist"),
    (None, "AI Automation Specialist"),
    ("Automation Builder", "Automation Builder"),
])
def test_adapt_renders_the_automation_title(monkeypatch, tmp_path, configured, expected):
    from tests.test_ai_mode import _run_adapt_dry

    master_file = tmp_path / "master_with_automation.json"  # the title is only fixed when the data is there
    raw = _raw_master(transferable=False)
    for category in EXTRA_SKILLS:  # the mocked adapter reply knows only the fixture's categories
        del raw["technical_skills"][category]
    master_file.write_text(json.dumps(raw), encoding="utf-8")
    monkeypatch.setenv("RESUME_ADAPTER_MASTER_CV", str(master_file))
    out = _run_adapt_dry(
        monkeypatch, tmp_path, archetype=RoleArchetype.ai_automation,
        job_title="Senior AI Engineer", config_extra={"ai_automation_role_title": configured},
    )
    assert f"_{expected}_" in out
    assert "Senior AI Engineer" not in out


# ---------------------------------------------------------------------------
# Locked sentence per mode
# ---------------------------------------------------------------------------

from src.schema import ProfessionalSummary  # noqa: E402

APPROVED_EN = ("Building AI automation and LLM tools since 2026, after {years:audio} years of "
               "technical audio work for games and small studios.")
APPROVED_ES = ("Desarrollando automatización con IA y herramientas LLM desde 2026, tras {years:audio} "
               "años de trabajo técnico en audio para videojuegos y estudios pequeños.")


def _ps_auto(**overrides) -> dict:
    ps = {
        "experience_since": {"audio": 2011, "game_audio": 2017, "ai": 2026},
        "summary_text": "Over {years:audio} years of experience in audio production. Wwise expert.",
        "locked_sentence": {
            "en": "Over {years:audio} years of experience in audio production.",
            "es": "Más de {years:audio} años de experiencia en producción de audio.",
        },
        "mode_locked_sentences": {"ai_automation": {"en": APPROVED_EN, "es": APPROVED_ES}},
        "variants": {"ai_automation": APPROVED_EN + " I build agents, pipelines and automations in Python."},
    }
    ps.update(overrides)
    return ps


def test_the_approved_automation_sentence_validates_and_resolves():
    from datetime import date

    n = date.today().year - 2011
    ps = ProfessionalSummary.model_validate(_ps_auto())
    en = ps.lock_for(RoleArchetype.ai_automation, "en")
    assert en == f"Building AI automation and LLM tools since 2026, after {n} years of technical audio work for games and small studios."
    assert ps.lock_for("ai_automation", "es").startswith("Desarrollando automatización con IA")
    assert f"tras {n} años" in ps.lock_for("ai_automation", "es")


def test_lock_for_keeps_the_default_lock_for_every_other_mode():
    ps = ProfessionalSummary.model_validate(_ps_auto())
    for mode in (None, RoleArchetype.ai_ml, "sound_design"):
        assert ps.lock_for(mode, "en") == ps.locked_sentence["en"]
    assert ps.lock_for(RoleArchetype.ai_automation, "fr") is None  # never falls back to the audio lock


def test_automation_lock_is_not_allowed_in_any_other_variant():
    ps = _ps_auto(variants={"vr_audio": APPROVED_EN + " VR audio."})
    with pytest.raises(ValidationError, match="'vr_audio' states time outside locked_sentence"):
        ProfessionalSummary.model_validate(ps)


def test_audio_lock_is_not_allowed_in_the_automation_variant():
    ps = _ps_auto(variants={"ai_automation": "Over {years:audio} years of experience in audio production. Agents."})
    with pytest.raises(ValidationError, match=r"mode_locked_sentences\['ai_automation'\]\['en'\]"):
        ProfessionalSummary.model_validate(ps)


def test_a_mode_lock_needs_english_and_agreeing_numbers():
    no_en = _ps_auto(mode_locked_sentences={"ai_automation": {"es": APPROVED_ES}}, variants={})
    with pytest.raises(ValidationError, match="needs an 'en' sentence"):
        ProfessionalSummary.model_validate(no_en)
    drift = _ps_auto(mode_locked_sentences={"ai_automation": {
        "en": APPROVED_EN, "es": APPROVED_ES.replace("desde 2026", "desde 2025")}})
    with pytest.raises(ValidationError, match=r"mode_locked_sentences\['ai_automation'\]\['es'\] states"):
        ProfessionalSummary.model_validate(drift)


def test_years_ai_placeholder_resolves_inside_a_mode_lock():
    from datetime import date

    locks = {"ai_automation": {"en": "Over {years:ai} years of AI work.", "es": "Más de {years:ai} años de trabajo en IA."}}
    ps = ProfessionalSummary.model_validate(_ps_auto(mode_locked_sentences=locks, variants={}))
    assert ps.lock_for("ai_automation", "en") == f"Over {date.today().year - 2026} years of AI work."


@settings(suppress_health_check=[HealthCheck.too_slow])
@given(year=st.integers(1900, 2099))
def test_property_a_year_outside_the_active_lock_always_errors(year):
    ps = _ps_auto(variants={"ai_automation": APPROVED_EN + f" Shipped my first agent in {year}."})
    with pytest.raises(ValidationError, match="states time outside"):
        ProfessionalSummary.model_validate(ps)


# ---------------------------------------------------------------------------
# The adapted summary's lock
# ---------------------------------------------------------------------------

from src.summary_guard import check_summary_time_words  # noqa: E402

LOCKED_AUDIO_EN = "Game audio implementer with 6 years shipping interactive titles across PC, console, and VR."


@pytest.mark.parametrize("archetype,text,errors", [
    (RoleArchetype.ai_automation, AUTO_EN + " I build agents.", 0),
    (RoleArchetype.ai_automation, LOCKED_AUDIO_EN + " I build agents.", 1),   # the audio lock isn't this mode's
    (RoleArchetype.ai_ml, AUTO_EN + " I build Wwise tools.", 1),              # and vice versa
    (RoleArchetype.ai_ml, LOCKED_AUDIO_EN + " I build Wwise tools.", 0),
    (None, LOCKED_AUDIO_EN, 0),
])
def test_summary_time_words_follow_the_active_mode(archetype, text, errors):
    adapted = _adapted(summary_text=text, chosen_summary_source="summary_text")
    adapted.role_archetype = archetype
    found = check_summary_time_words(adapted, _master())
    assert len(found) == errors, found
    if errors and archetype == RoleArchetype.ai_automation:
        assert "mode_locked_sentences['ai_automation']['en']" in found[0]


def test_spanish_automation_summary_uses_the_spanish_mode_lock():
    adapted = _adapted(summary_text=AUTO_ES + " Construyo agentes.", language="es")
    assert check_summary_time_words(adapted, _master()) == []


def test_placeholder_without_a_mode_lock_for_the_language_names_the_mode_slot():
    raw = _raw_master()
    del raw["professional_summary"]["mode_locked_sentences"]["ai_automation"]["es"]
    adapted = _adapted(summary_text="{{LOCKED}} Construyo agentes.", language="es")
    errors = check_summary_time_words(adapted, MasterCV.model_validate(raw))
    assert len(errors) == 1 and "mode_locked_sentences['ai_automation']['es']" in errors[0]


def test_adapter_fills_the_placeholder_with_the_mode_lock(monkeypatch):
    from src import cv_adapter

    payload = _auto_reply()
    payload["summary_text"] = "{{LOCKED}} I build agents."
    monkeypatch.setattr(cv_adapter, "call_claude_json", lambda **_: payload)
    adapted = cv_adapter.adapt_cv(_master(), _parsed(), policy=POLICY, supplemental=SUPP, jd_text=JD_TEXT)
    assert adapted.summary_text == AUTO_EN + " I build agents."


# ---------------------------------------------------------------------------
# Summary source
# ---------------------------------------------------------------------------

from src.validator import check_summary_source_valid  # noqa: E402


@pytest.mark.parametrize("archetype,source,ok", [
    (RoleArchetype.ai_automation, "ai_automation", True),
    (RoleArchetype.ai_automation, "summary_text", False),
    (RoleArchetype.ai_automation, "vr_audio", False),
    (RoleArchetype.ai_ml, "ai_automation", False),
    (None, "ai_automation", False),
    (RoleArchetype.ai_ml, "vr_audio", True),
    (RoleArchetype.sound_design, "summary_text", True),
])
def test_summary_source_follows_the_mode(archetype, source, ok):
    adapted = _adapted(chosen_summary_source=source)
    adapted.role_archetype = archetype
    assert (check_summary_source_valid(adapted, _master()) == []) is ok


# ---------------------------------------------------------------------------
# Master and policy data
# ---------------------------------------------------------------------------

from src.job_rules import unknown_skill_rules  # noqa: E402
from src.schema import AutomationJobRules  # noqa: E402


def test_transferable_bullets_parse_and_default_empty():
    master = _master()
    assert master.work_experience[0].transferable_bullets == TRANSFERABLE[0]
    assert _master(transferable=False).work_experience[0].transferable_bullets == []


def test_policy_parses_the_automation_rules():
    rules = POLICY.ai_automation_jobs
    assert rules.max_projects == 6
    assert [g.key for g in rules.skill_groups][:2] == ["ai_and_agents", "automation_and_integration"]
    assert rules.skill_groups[0].label == {"en": "AI & Agents", "es": "IA y agentes"}
    assert list(rules.more_projects_links) == ["Portfolio", "GitHub"]
    assert ContentPolicy().ai_automation_jobs == AutomationJobRules()


@pytest.mark.parametrize("groups,match", [
    ([{"key": "a", "label": {"en": "A"}}, {"key": "a", "label": {"en": "B"}}], "repeats key"),
    ([{"key": "a", "label": {"en": "A"}, "items": ["Wwise"]},
      {"key": "b", "label": {"en": "B"}, "items": ["Wwise"]}], "more than one group"),
    ([{"key": "a", "label": {"es": "A"}}], "needs an 'en' label"),
])
def test_bad_skill_groups_are_rejected(groups, match):
    with pytest.raises(ValidationError, match=match):
        AutomationJobRules.model_validate({"skill_groups": groups})


def test_validate_cv_flags_group_items_the_master_lacks():
    policy = ContentPolicy.model_validate({"ai_automation_jobs": {"skill_groups": [
        {"key": "domain", "label": {"en": "Domain"}, "items": ["Wwise", "Unreal Engine 4"]}]}})
    assert unknown_skill_rules(policy, _master()) == ["ai_automation_jobs.skill_groups['domain']: 'Unreal Engine 4'"]


def test_pending_skills_are_not_flagged_before_the_data_has_them():
    # Q1 (2026-11-07): Webhooks is the owner's, but its master entry lands after the merge.
    raw = {"skill_groups": [{"key": "a", "label": {"en": "A"}, "items": ["Wwise", "Webhooks"]}]}
    flagged = unknown_skill_rules(ContentPolicy.model_validate({"ai_automation_jobs": raw}), _master())
    assert flagged == ["ai_automation_jobs.skill_groups['a']: 'Webhooks'"]  # noqa: E501
    raw["pending_skills"] = ["Webhooks"]
    assert unknown_skill_rules(ContentPolicy.model_validate({"ai_automation_jobs": raw}), _master()) == []


def test_always_show_skills_must_exist_in_the_master():
    policy = ContentPolicy.model_validate({"ai_automation_jobs": {"always_show_skills": ["Nope"]}})
    assert unknown_skill_rules(policy, _master()) == ["ai_automation_jobs.always_show_skills: 'Nope'"]


def test_adapted_cv_automation_fields_default_empty_and_coerce_json_keys():
    from src.schema import AUTOMATION_BULLETS_PER_PROJECT

    assert AUTOMATION_BULLETS_PER_PROJECT == 2
    plain = _adapted()
    for name in ("ai_project_bullet_lists", "skill_groups", "skill_labels",
                 "more_projects", "more_projects_links", "transferable_companies"):
        assert getattr(plain, name) in ({}, []), name
    assert _adapted(ai_project_bullet_lists={"3": [1, 0]}).ai_project_bullet_lists == {3: [1, 0]}


# ---------------------------------------------------------------------------
# What the model sees
# ---------------------------------------------------------------------------

from src import automation_mode  # noqa: E402


@pytest.mark.parametrize("archetype", [a for a in RoleArchetype if a != RoleArchetype.ai_automation])
def test_other_modes_never_see_automation_data(archetype):
    view, exclude = automation_mode.prompt_view(_master(), archetype)
    dumped = json.dumps(view.model_dump(mode="json", exclude=exclude), ensure_ascii=False)
    for word in ("ai_automation", "mode_locked_sentences", "transferable_bullets", "since 2026"):
        assert word not in dumped, word
    assert view.professional_summary.locked_sentence["en"] == LOCKED_AUDIO_EN


def test_automation_view_swaps_in_its_lock_variant_and_past_jobs():
    view, exclude = automation_mode.prompt_view(_master(), RoleArchetype.ai_automation)
    dumped = view.model_dump(mode="json", exclude=exclude)
    ps = dumped["professional_summary"]
    assert ps["variants"] == {"ai_automation": AUTO_VARIANT}
    assert ps["locked_sentence"] == {"en": AUTO_EN, "es": AUTO_ES}
    assert "mode_locked_sentences" not in ps
    for i, exp in enumerate(dumped["work_experience"]):
        assert exp["projects"] == [] and exp["responsibilities"] == []
        assert exp["transferable_bullets"] == TRANSFERABLE[i]


def test_automation_view_keeps_past_jobs_without_transferable_bullets():
    view, _ = automation_mode.prompt_view(_master(transferable=False), RoleArchetype.ai_automation)
    assert view.work_experience[0].projects  # nothing to swap in, so the job stays whole


# ---------------------------------------------------------------------------
# Code-side rules
# ---------------------------------------------------------------------------

from src.validator import check_ai_project_bullet_lists  # noqa: E402  (Task 13)


def _rules():
    return POLICY.ai_automation_jobs


def test_skill_view_keeps_group_order_and_drops_hidden_unknown_and_empty():
    rules = AutomationJobRules.model_validate({"skill_groups": [
        {"key": "a", "label": {"en": "A"}, "items": ["Wwise", "Kubernetes", "Unity", "pytest"]},
        {"key": "b", "label": {"en": "B"}, "items": ["Terraform"]},
    ]})
    assert automation_mode.skill_view(_master(), rules, hidden={"Unity"}) == {"a": ["Wwise", "pytest"]}


def test_skill_view_drops_a_pending_skill_cleanly_while_the_data_lacks_it():
    # Q1 (2026-11-07): Webhooks is expected in Automation & integration once the data has it.
    rules = AutomationJobRules.model_validate({"pending_skills": ["Webhooks"], "skill_groups": [
        {"key": "auto", "label": {"en": "Auto"}, "items": ["n8n", "Webhooks"]}]})
    assert automation_mode.skill_view(_master(), rules) == {"auto": ["n8n"]}
    raw = _raw_master()
    raw["technical_skills"]["workflow"].append("Webhooks")
    assert automation_mode.skill_view(MasterCV.model_validate(raw), rules) == {"auto": ["n8n", "Webhooks"]}


def test_claude_api_is_exempt_from_the_posting_gate_on_automation_jobs_only():
    # Q3 (2026-11-07): "Claude API" always shows on automation CVs; the gate stays elsewhere.
    from src import cv_adapter

    gated = cv_adapter._hidden_for_job(_master(), _parsed(), POLICY, JD_TEXT)
    assert "Claude API (Anthropic SDK)" in gated  # today's rule, untouched
    rules = AutomationJobRules.model_validate({
        "always_show_skills": ["Claude API (Anthropic SDK)"],
        "skill_groups": [{"key": "ai", "label": {"en": "AI"}, "items": ["Claude API (Anthropic SDK)", "Prompt Engineering"]}],
    })
    # (the exemption itself is applied in adapt_cv; test_claude_api_always_shows_... covers it end to end)
    ml = cv_adapter._hidden_for_job(_master(), _parsed(RoleArchetype.ai_ml), POLICY, JD_TEXT)
    assert "Claude API (Anthropic SDK)" in ml


def test_skill_labels_fall_back_to_english():
    assert automation_mode.skill_labels(_rules(), "es")["ai_and_agents"] == "IA y agentes"
    assert automation_mode.skill_labels(_rules(), "es")["testing_and_quality"] == "Testing & Quality"


def _applied(**updates):
    master, adapted = _master(), _adapted(**updates)
    skills = automation_mode.skill_view(master, _rules())
    notes = automation_mode.apply_rules(adapted, master, SUPP, _rules(), skills)
    return adapted, notes


def test_groups_come_in_their_fixed_order_and_get_their_labels():
    adapted, _ = _applied(
        technical_skills_order=["domain", "ai_and_agents"],
        technical_skills_items_order={"domain": ["Unity"], "ai_and_agents": ["Prompt Engineering"]},
    )
    assert adapted.technical_skills_order == ["ai_and_agents", "domain"]
    assert adapted.skill_labels == {"ai_and_agents": "AI & Agents", "domain": "Domain"}
    assert "testing_and_quality" in adapted.skill_groups  # the full view, for the validator


def test_six_projects_two_bullets_each_and_the_rest_on_one_line():
    adapted, notes = _applied(
        selected_ai_projects_in_order=[7, 6, 5, 4, 3, 2, 1, 0],
        ai_project_bullet_lists={"6": [1, 0], "5": [1, 1, 9], "2": [2, 0, 1], "9": [0]},
        ai_project_bullets={"4": 1},
    )
    assert adapted.selected_ai_projects_in_order == [7, 6, 5, 4, 3, 2]
    assert adapted.ai_project_bullet_lists == {7: [], 6: [1, 0], 5: [1, 0], 4: [1, 0], 3: [0], 2: [2, 0]}
    assert adapted.ai_project_bullets == {}
    assert adapted.more_projects == [0, 1]
    assert adapted.more_projects_links == {"Portfolio": "https://p.example/", "GitHub": "https://github.com/x"}
    assert "Kept the first 6 selected AI projects (automation job)" in notes
    assert any("project(s) 9" in n for n in notes)


def test_past_jobs_show_only_their_transferable_bullets():
    adapted, _ = _applied()
    assert adapted.transferable_companies == [0, 1]
    for entry in adapted.experience_order:
        assert entry.projects_in_order == [] and entry.direct_responsibility_ids_in_order == []


def test_a_past_job_the_model_left_out_is_put_back_in_order():
    raw = json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    adapted, notes = _applied(experience_order=raw["experience_order"][1:])
    assert [e.company_index for e in adapted.experience_order] == [0, 1]
    assert any("Pixelpond Studios" in n for n in notes)


@_SLOW_INPUTS
@given(
    selected=st.lists(st.integers(0, 7), unique=True, max_size=8),
    lists=st.dictionaries(st.integers(-1, 9), st.lists(st.integers(-1, 4), max_size=4), max_size=8),
    single=st.dictionaries(st.integers(0, 7), st.integers(0, 3), max_size=8),
)
def test_property_the_project_section_is_always_valid(selected, lists, single):
    adapted, _ = _applied(
        selected_ai_projects_in_order=selected,
        ai_project_bullet_lists={str(k): v for k, v in lists.items()},
        ai_project_bullets={str(k): v for k, v in single.items()},
    )
    shown = adapted.selected_ai_projects_in_order
    assert shown[:len(selected[:6])] == selected[:6]  # the model's picks keep their order
    assert len(shown) >= 4 and len(shown) <= 6  # the floor tops up a short pick
    assert sorted(shown + adapted.more_projects) == list(range(len(SUPP.ai_projects)))
    for p in shown:
        n, picks = len(SUPP.ai_projects[p].bullets), adapted.ai_project_bullet_lists[p]
        assert len(picks) == min(n, 2) and len(set(picks)) == len(picks)
        assert all(0 <= b < n for b in picks)
    assert check_ai_project_bullet_lists(adapted, SUPP) == []


# ---------------------------------------------------------------------------
# adapt_cv end to end (model stubbed)
# ---------------------------------------------------------------------------

from src import cv_adapter  # noqa: E402
from src.validator import validate_all  # noqa: E402


def _auto_reply() -> dict:
    raw = json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    raw.update({
        "chosen_summary_source": "ai_automation",
        "summary_text": "{{LOCKED}} I build agents and pipelines in Python with Claude Code.",
        "technical_skills_order": ["domain", "testing_and_quality", "ai_and_agents", "automation_and_integration"],
        "technical_skills_items_order": {
            "domain": ["Unity", "Wwise"], "testing_and_quality": ["pytest"],
            "ai_and_agents": ["RAG (Hybrid FTS + Vector, RRF)", "Prompt Engineering"],
            "automation_and_integration": ["n8n", "Python"],
        },
        "selected_ai_projects_in_order": [],
        "ai_project_bullet_lists": {},
        "project_picks": _picks([7, 6, 5, 4, 3, 2, 1, 0], {7: [], 6: [1, 0], 5: [1], 4: [0, 1], 3: [0], 2: [2, 0]}),
    })
    return raw


def _picks(indices, bullets=None) -> list[dict]:
    """The model's picks as the automation prompt asks: exact titles + bullets."""
    return [{"title": f"Project {i}", "bullets": (bullets or {}).get(i, [0])} for i in indices]


def _run(monkeypatch, *, master=None, parsed=None, reply=None, policy=None):
    seen: dict = {}

    def fake(**kw):
        seen.update(kw)
        return reply if reply is not None else _auto_reply()

    monkeypatch.setattr(cv_adapter, "call_claude_json", fake)
    adapted = cv_adapter.adapt_cv(
        master or _master(), parsed or _parsed(), policy=policy or POLICY, supplemental=SUPP, jd_text=JD_TEXT,
    )
    return seen, adapted


def _prompt_section(prompt: str, head: str, nxt: str) -> dict:
    return json.loads(prompt.split(head + "\n", 1)[1].split("\n\n" + nxt, 1)[0])


def _plain_reply() -> dict:
    return json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))


def test_missing_variant_falls_back_to_ai_ml_with_a_warning(monkeypatch):
    # Dexter 6 / Miguel I1: other callers and the CLI keep working before the data lands.
    seen, adapted = _run(monkeypatch, master=_master(automation=False), reply=_plain_reply())
    assert adapted.role_archetype == RoleArchetype.ai_ml
    assert seen["system"] == cv_adapter._load_system_prompt(RoleArchetype.ai_ml)  # no addendum
    warning = next(n for n in adapted.diff_log if n.startswith("Warning:"))
    assert "'ai_automation' summary variant" in warning
    assert "scripts/apply_automation_data.py" in warning and "ai_ml" in warning
    assert adapted.skill_groups == {} and adapted.transferable_companies == []


def test_missing_spanish_lock_falls_back_only_for_spanish_jobs(monkeypatch):
    raw = _raw_master()
    del raw["professional_summary"]["mode_locked_sentences"]["ai_automation"]["es"]
    master = MasterCV.model_validate(raw)
    _, adapted = _run(monkeypatch, master=master, parsed=_parsed(language=Language.es),
                      reply={**_plain_reply(), "language": "es"})
    assert adapted.role_archetype == RoleArchetype.ai_ml
    warning = next(n for n in adapted.diff_log if n.startswith("Warning:"))
    assert "mode_locked_sentences['ai_automation']['es']" in warning
    _, english = _run(monkeypatch, master=master)  # the English lock is there: automation proceeds
    assert english.role_archetype == RoleArchetype.ai_automation
    assert not any(n.startswith("Warning:") for n in english.diff_log)


def test_adapt_command_titles_and_warns_for_the_fallback(monkeypatch, tmp_path):
    from tests.test_ai_mode import _run_adapt_dry

    out = _run_adapt_dry(monkeypatch, tmp_path, archetype=RoleArchetype.ai_automation, job_title="AI Engineer")
    assert "_Audio Engineer_" in out  # the ai_ml title: the CV is an ai_ml CV this run
    assert "AI Automation Specialist" not in out
    assert "scripts/apply_automation_data.py" in out


def test_complete_data_means_no_fallback_warning(monkeypatch):
    _, adapted = _run(monkeypatch)
    assert adapted.role_archetype == RoleArchetype.ai_automation
    assert not any(n.startswith("Warning:") for n in adapted.diff_log)


def test_automation_model_sees_its_groups_lock_and_variant(monkeypatch):
    seen, _ = _run(monkeypatch)
    assert seen["system"] == cv_adapter._load_system_prompt(RoleArchetype.ai_automation)
    master = _prompt_section(seen["prompt"], "## MASTER_CV", "## CONTENT_POLICY")
    keys = ["ai_and_agents", "automation_and_integration", "data_and_infrastructure", "testing_and_quality", "domain"]
    assert list(master["technical_skills"]) == keys
    assert master["selectable_skill_categories"] == keys
    assert "Claude API (Anthropic SDK)" not in master["technical_skills"]["ai_and_agents"]  # JD-gated
    assert master["technical_skills"]["data_and_infrastructure"] == ["FastAPI"]  # from a hidden category
    assert master["professional_summary"]["variants"] == {"ai_automation": AUTO_VARIANT}
    assert master["professional_summary"]["locked_sentence"] == {"en": AUTO_EN, "es": AUTO_ES}


def test_claude_api_always_shows_when_the_policy_exempts_it(monkeypatch):
    # Q3 (2026-11-07): exempt from jd_gated_skills on automation jobs only.
    exempt = ContentPolicy.model_validate({
        **POLICY.model_dump(mode="json"),
        "ai_automation_jobs": {**RULES_RAW, "always_show_skills": ["Claude API (Anthropic SDK)"]},
    })
    seen, adapted = _run(monkeypatch, policy=exempt)
    master = _prompt_section(seen["prompt"], "## MASTER_CV", "## CONTENT_POLICY")
    assert "Claude API (Anthropic SDK)" in master["technical_skills"]["ai_and_agents"]
    assert "Claude API (Anthropic SDK)" not in adapted.hidden_skills
    assert "Claude API (Anthropic SDK)" in adapted.skill_groups["ai_and_agents"]
    # an audio job under the same policy still hides it
    seen, adapted = _run(monkeypatch, policy=exempt, parsed=_parsed(RoleArchetype.implementation),
                         reply=json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8")))
    assert "Claude API (Anthropic SDK)" in adapted.hidden_skills


def test_automation_cv_comes_out_valid_with_every_mode_rule_applied(monkeypatch):
    _, adapted = _run(monkeypatch)
    assert adapted.summary_text == AUTO_VARIANT
    assert adapted.technical_skills_order == ["ai_and_agents", "automation_and_integration", "testing_and_quality", "domain"]
    assert adapted.selected_ai_projects_in_order == [7, 6, 5, 4, 3, 2]
    assert adapted.ai_project_bullet_lists[5] == [1, 0]
    assert adapted.more_projects == [0, 1]
    assert adapted.transferable_companies == [0, 1]
    assert validate_all(adapted, _master(), POLICY, supplemental=SUPP).errors == []


def test_other_jobs_cannot_set_the_automation_fields(monkeypatch):
    reply = json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    reply.update({"skill_groups": {"x": ["Wwise"]}, "ai_project_bullet_lists": {"0": [0]},
                  "more_projects": [1], "transferable_companies": [0], "skill_labels": {"x": "X"},
                  "more_projects_links": {"A": "https://a"}})
    _, adapted = _run(monkeypatch, parsed=_parsed(RoleArchetype.implementation), reply=reply)
    for name in automation_mode.MODE_FIELDS:
        assert getattr(adapted, name) in ({}, []), name


# ---------------------------------------------------------------------------
# Validator
# ---------------------------------------------------------------------------

from src.validator import (  # noqa: E402
    check_mode_fields, check_no_fabricated_skills, check_transferable_companies,
)

GROUPS = {"ai_and_agents": ["Prompt Engineering", "RAG (Hybrid FTS + Vector, RRF)"], "domain": ["Wwise", "Unity"]}


def test_group_view_accepts_a_subset_of_any_group():
    a = _adapted(skill_groups=GROUPS, technical_skills_order=["ai_and_agents"],
                 technical_skills_items_order={"ai_and_agents": ["RAG (Hybrid FTS + Vector, RRF)"]})
    assert check_no_fabricated_skills(a, _master()) == []


@pytest.mark.parametrize("updates,needle", [
    ({"technical_skills_items_order": {"ai_and_agents": ["Wwise"]}}, "Fabricated skill in 'ai_and_agents'"),
    ({"technical_skills_order": ["ai_and_agents", "made_up"]}, "'made_up' not present"),
    ({"technical_skills_order": ["ai_and_agents", "domain"]}, "'domain' is listed but has no items"),
    ({"skill_groups": {**GROUPS, "ai_and_agents": ["Kubernetes"]},
      "technical_skills_items_order": {"ai_and_agents": ["Kubernetes"]}}, "isn't a master skill"),
])
def test_group_view_rejects_fabrication(updates, needle):
    base = {"skill_groups": GROUPS, "technical_skills_order": ["ai_and_agents"],
            "technical_skills_items_order": {"ai_and_agents": ["Prompt Engineering"]}}
    errors = check_no_fabricated_skills(_adapted(**{**base, **updates}), _master())
    assert any(needle in e for e in errors), errors


@pytest.mark.parametrize("lists,more,needle", [
    ({"0": [0, 5]}, [], "names bullet(s) [5]"),
    ({"0": [1, 1]}, [], "repeats a bullet"),
    ({"2": [0, 1, 2]}, [], "the most is 2"),
    ({"4": [0]}, [], "isn't selected"),
    ({}, [0], "selected or doesn't exist"),
    ({}, [99], "selected or doesn't exist"),
])
def test_bullet_lists_and_more_projects_are_checked(lists, more, needle):
    a = _adapted(selected_ai_projects_in_order=[0, 2], ai_project_bullet_lists=lists, more_projects=more)
    assert any(needle in e for e in check_ai_project_bullet_lists(a, SUPP))


def test_transferable_companies_must_be_real_and_bare():
    a = _adapted(transferable_companies=[0, 5])
    errors = check_transferable_companies(a, _master())
    assert any("company 5" in e for e in errors)
    assert any("Company 0 shows its transferable_bullets" in e for e in errors)  # the fixture's projects


def test_automation_job_must_show_every_transferable_job():
    a = _adapted(transferable_companies=[0])
    assert check_mode_fields(a, _master()) == [
        "Company 1 has transferable_bullets but doesn't show them on this ai_automation job."]


def test_other_jobs_must_leave_the_automation_fields_empty():
    a = _adapted(more_projects=[1])
    a.role_archetype = RoleArchetype.ai_ml
    assert check_mode_fields(a, _master()) == ["'more_projects' is set, but only ai_automation jobs use it."]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_adapt_warns_when_an_automation_job_gets_no_ai_projects(monkeypatch, tmp_path):
    from tests.test_ai_mode import AI_PROJECTS, _run_adapt_dry

    sup = tmp_path / "sup.json"
    sup.write_text(json.dumps(AI_PROJECTS), encoding="utf-8")
    out = _run_adapt_dry(monkeypatch, tmp_path, archetype=RoleArchetype.ai_automation, supplemental_path=sup)
    assert "no AI projects" in out


def test_automation_bullet_choices_are_read_from_the_lists():
    a = _adapted(selected_ai_projects_in_order=[0, 1], ai_project_bullet_lists={"0": [1, 0]}, ai_project_bullets={"1": 0})
    assert cv_adapter.projects_without_bullet_choice(a) == [1]
    a.role_archetype = RoleArchetype.ai_ml
    assert cv_adapter.projects_without_bullet_choice(a) == [0]


# ---------------------------------------------------------------------------
# Gate fixes: Claude API always shows (Dexter 2), project floor (Dexter 3)
# ---------------------------------------------------------------------------

CLAUDE = "Claude API (Anthropic SDK)"


def _apply_with(rules_extra=None, **updates):
    rules = AutomationJobRules.model_validate({**RULES_RAW, **(rules_extra or {})})
    master, adapted = _master(), _adapted(**updates)
    notes = automation_mode.apply_rules(adapted, master, SUPP, rules, automation_mode.skill_view(master, rules))
    return adapted, notes


ALWAYS = {"always_show_skills": [CLAUDE]}


def test_claude_api_is_put_back_when_the_model_drops_it_from_its_group():
    adapted, notes = _apply_with(
        ALWAYS, technical_skills_order=["ai_and_agents"],
        technical_skills_items_order={"ai_and_agents": ["Prompt Engineering"]},
    )
    assert adapted.technical_skills_items_order["ai_and_agents"] == [CLAUDE, "Prompt Engineering"]
    assert any(CLAUDE in n for n in notes)


def test_claude_api_is_put_back_when_the_model_drops_the_whole_group():
    adapted, _ = _apply_with(
        ALWAYS, technical_skills_order=["domain"], technical_skills_items_order={"domain": ["Wwise"]},
    )
    assert adapted.technical_skills_order == ["ai_and_agents", "domain"]
    assert adapted.technical_skills_items_order["ai_and_agents"] == [CLAUDE]
    assert CLAUDE in adapted.skill_groups["ai_and_agents"]


def test_claude_api_is_not_forced_in_without_the_policy_or_the_data():
    adapted, _ = _apply_with(
        None, technical_skills_order=["ai_and_agents"],
        technical_skills_items_order={"ai_and_agents": ["Prompt Engineering"]},
    )
    assert CLAUDE not in adapted.technical_skills_items_order["ai_and_agents"]
    raw = _raw_master()
    raw["technical_skills"]["llm_engineering"].remove(CLAUDE)  # not in the data: nothing to reinstate
    master = MasterCV.model_validate(raw)
    rules = AutomationJobRules.model_validate({**RULES_RAW, **ALWAYS})
    a = _adapted(technical_skills_order=["ai_and_agents"], technical_skills_items_order={"ai_and_agents": ["Prompt Engineering"]})
    automation_mode.apply_rules(a, master, SUPP, rules, automation_mode.skill_view(master, rules))
    assert a.technical_skills_items_order["ai_and_agents"] == ["Prompt Engineering"]


def test_a_two_project_reply_is_topped_up_to_four_with_a_warning():
    adapted, notes = _apply_with(selected_ai_projects_in_order=[3, 7])
    assert adapted.selected_ai_projects_in_order[:2] == [3, 7]
    assert len(adapted.selected_ai_projects_in_order) == 4
    assert sorted(adapted.selected_ai_projects_in_order + adapted.more_projects) == list(range(8))
    assert set(adapted.ai_project_bullet_lists) == set(adapted.selected_ai_projects_in_order)
    warning = next(n for n in notes if n.startswith("Warning:"))
    assert "only 2 AI project(s)" in warning


def test_top_up_prefers_projects_sharing_tags_with_the_picks():
    supp = SupplementalExperience.model_validate({"ai_projects": [
        {"title": f"P{i}", "bullets": ["x", "y"], "tags": tags}
        for i, tags in enumerate([["audio"], ["rag"], ["agents"], ["rag", "llm"], ["audio", "llm"], ["misc"]])
    ]})
    master, adapted = _master(), _adapted(selected_ai_projects_in_order=[1])
    rules = AutomationJobRules.model_validate(RULES_RAW)
    automation_mode.apply_rules(adapted, master, supp, rules, automation_mode.skill_view(master, rules))
    # P3 shares "rag" with the pick; then P4 shares "llm" with P3's tags; ties break by index
    assert adapted.selected_ai_projects_in_order == [1, 3, 4, 0]


def test_floor_is_what_exists_when_fewer_than_four_projects():
    supp = SupplementalExperience.model_validate({"ai_projects": [{"title": "Only", "bullets": ["x"], "tags": []}]})
    master, adapted = _master(), _adapted(selected_ai_projects_in_order=[])
    rules = AutomationJobRules.model_validate(RULES_RAW)
    notes = automation_mode.apply_rules(adapted, master, supp, rules, automation_mode.skill_view(master, rules))
    assert adapted.selected_ai_projects_in_order == [0]
    assert any(n.startswith("Warning:") for n in notes)


def test_adapt_command_surfaces_the_warnings_from_the_adapter(monkeypatch, tmp_path):
    from tests.test_ai_mode import _run_adapt_dry

    adapted = _adapted(diff_log=["Warning: the model picked only 2 AI project(s); added 'X'. Review the project choice."])
    adapted.role_archetype = RoleArchetype.sound_design
    out = _run_adapt_dry(monkeypatch, tmp_path, archetype=RoleArchetype.sound_design, adapted=adapted)
    assert out.count("the model picked only 2 AI project(s)") >= 2  # the notice, and the diff log


def test_no_warning_when_the_model_picked_enough():
    _, notes = _apply_with(selected_ai_projects_in_order=[0, 1, 2, 3])
    assert not any(n.startswith("Warning:") for n in notes)


# ---------------------------------------------------------------------------
# Gate fix: project picks by exact title (Dexter 1)
# ---------------------------------------------------------------------------


def _run_counting(monkeypatch, replies):
    """Run adapt_cv with a model that returns ``replies`` in turn; returns (calls, adapted)."""
    calls: list[dict] = []

    def fake(**kw):
        calls.append(kw)
        return replies[min(len(calls) - 1, len(replies) - 1)]

    monkeypatch.setattr(cv_adapter, "call_claude_json", fake)
    adapted = cv_adapter.adapt_cv(_master(), _parsed(), policy=POLICY, supplemental=SUPP, jd_text=JD_TEXT)
    return calls, adapted


def test_titles_pick_the_projects_not_the_indices(monkeypatch):
    reply = _auto_reply()
    reply["project_picks"] = _picks([6, 3, 5, 0], {6: [1, 0]})
    _, adapted = _run(monkeypatch, reply=reply)
    assert adapted.selected_ai_projects_in_order[:4] == [6, 3, 5, 0]
    assert adapted.ai_project_bullet_lists[6] == [1, 0]


def test_indices_shifted_by_one_never_render_the_wrong_projects(monkeypatch):
    # The live iMerit bug: titles meant [9, 6, 11, ...] but the indices came back [10, 6, 12, ...].
    reply = _auto_reply()
    reply["project_picks"] = _picks([6, 5, 4, 3])
    reply["selected_ai_projects_in_order"] = [7, 6, 5, 4]  # +1 on every index
    with pytest.raises(ValueError, match="disagrees with the titles"):
        _run_counting(monkeypatch, [reply, reply])


def test_a_disagreeing_first_reply_is_repaired_by_one_retry(monkeypatch):
    bad = _auto_reply()
    bad["project_picks"] = _picks([6, 5, 4, 3])
    bad["selected_ai_projects_in_order"] = [7, 6, 5, 4]
    good = _auto_reply()
    good["project_picks"] = _picks([6, 5, 4, 3])
    calls, adapted = _run_counting(monkeypatch, [bad, good])
    assert len(calls) == 2
    assert "FIX_REQUIRED" in calls[1]["prompt"] and "disagrees with the titles" in calls[1]["prompt"]
    assert "FIX_REQUIRED" not in calls[0]["prompt"]
    assert adapted.selected_ai_projects_in_order[:4] == [6, 5, 4, 3]


@pytest.mark.parametrize("title,needle", [("Project 99", "matches no project"), ("project 3", "matches no project")])
def test_an_unknown_title_is_an_error_then_one_retry_then_a_loud_failure(monkeypatch, title, needle):
    reply = _auto_reply()
    reply["project_picks"] = [{"title": title, "bullets": [0]}]
    calls = []
    monkeypatch.setattr(cv_adapter, "call_claude_json", lambda **kw: calls.append(kw) or reply)
    with pytest.raises(ValueError, match=needle):
        cv_adapter.adapt_cv(_master(), _parsed(), policy=POLICY, supplemental=SUPP, jd_text=JD_TEXT)
    assert len(calls) == 2  # one retry, never a third call


def test_an_ambiguous_title_is_an_error():
    supp = SupplementalExperience.model_validate({"ai_projects": [
        {"title": "Twin", "bullets": ["a"]}, {"title": "Twin", "bullets": ["b"]}]})
    adapted = _adapted(project_picks=[{"title": "Twin", "bullets": [0]}])
    errors = automation_mode.resolve_picks(adapted, supp.ai_projects)
    assert errors and "ambiguous" in errors[0]


def test_a_repeated_pick_is_an_error_but_zero_picks_is_not():
    adapted = _adapted(project_picks=_picks([1, 1]))
    assert "twice" in automation_mode.resolve_picks(adapted, SUPP.ai_projects)[0]
    assert automation_mode.resolve_picks(_adapted(project_picks=[]), SUPP.ai_projects) == []
    assert automation_mode.resolve_picks(_adapted(), []) == []  # no projects, nothing to pick


def test_zero_picks_with_fifteen_projects_shows_four_with_a_warning_and_one_call(monkeypatch):
    # The owner, 2026-11-07: no failure and no second paid call; top up by the floor's ranking.
    fifteen = SupplementalExperience.model_validate({"ai_projects": [
        {"title": f"P{i}", "bullets": ["x", "y"], "tags": ["automation"]} for i in range(15)]})
    reply = _auto_reply()
    reply["project_picks"] = []
    calls = []
    monkeypatch.setattr(cv_adapter, "call_claude_json", lambda **kw: calls.append(kw) or reply)
    adapted = cv_adapter.adapt_cv(_master(), _parsed(), policy=POLICY, supplemental=fifteen, jd_text=JD_TEXT)
    assert len(calls) == 1
    assert len(adapted.selected_ai_projects_in_order) == 4
    assert len(adapted.more_projects) == 11
    assert all(len(adapted.ai_project_bullet_lists[p]) == 2 for p in adapted.selected_ai_projects_in_order)
    assert any(n.startswith("Warning:") and "picked only 0 AI project(s)" in n for n in adapted.diff_log)


def test_other_modes_do_not_use_project_picks(monkeypatch):
    reply = _plain_reply()
    reply["project_picks"] = _picks([1])
    _, adapted = _run(monkeypatch, parsed=_parsed(RoleArchetype.implementation), reply=reply)
    assert adapted.project_picks == []


def test_skill_view_trusts_the_hidden_set_it_is_given():
    # The always-show exemption is applied once, in adapt_cv (Miguel S5).
    rules = AutomationJobRules.model_validate({**RULES_RAW, "always_show_skills": [CLAUDE]})
    view = automation_mode.skill_view(_master(), rules, hidden={CLAUDE})
    assert CLAUDE not in view["ai_and_agents"]


def test_titles_match_exactly_not_by_prefix_contains_or_case():
    # Dexter R2-1: a looser match could pick the wrong project from a near title.
    supp = SupplementalExperience.model_validate({"ai_projects": [
        {"title": "Cash-Flow App with AI Receipt Reading", "bullets": ["a"]},
        {"title": "Agent Creator", "bullets": ["b"]},
        {"title": "Agent Creator v2", "bullets": ["c"]},
    ]})

    def resolve(*titles):
        adapted = _adapted(project_picks=[{"title": t, "bullets": [0]} for t in titles])
        return automation_mode.resolve_picks(adapted, supp.ai_projects), adapted.selected_ai_projects_in_order

    errors, _ = resolve("Cash-Flow App")  # a prefix of a real title
    assert errors and "matches no project" in errors[0]
    errors, _ = resolve("Receipt Reading")  # contained in a real title
    assert errors and "matches no project" in errors[0]
    errors, _ = resolve("cash-flow app with ai receipt reading")  # right words, wrong case
    assert errors and "matches no project" in errors[0]
    errors, _ = resolve("Agent Creator ")  # trailing space
    assert errors and "matches no project" in errors[0]
    errors, picked = resolve("Agent Creator")  # a prefix of another title still maps to its own entry
    assert errors == [] and picked == [1]
    errors, picked = resolve("Agent Creator v2", "Agent Creator")
    assert errors == [] and picked == [2, 1]

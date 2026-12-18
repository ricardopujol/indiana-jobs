"""Per-job rules: JD-gated skills, AI-job skill order and hidden skills, the
AI-project cap and one-bullet rule, the AI portfolio link, and fitting the
CV on two pages."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from src import cv_adapter
from src.job_rules import demote_categories, hidden_gated_skills, jd_mentions
from src.schema import (
    AdaptedCV,
    ContentPolicy,
    Language,
    MasterCV,
    ParsedJD,
    RoleArchetype,
    SupplementalExperience,
)
from src.validator import check_no_fabricated_skills, validate_all

FIXTURES = Path(__file__).parent / "fixtures"


def _parsed(archetype: RoleArchetype) -> ParsedJD:
    return ParsedJD(
        job_title="Audio Expert", role_archetype=archetype, language=Language.en,
        raw_jd_hash="0" * 64,
    )


def _master() -> MasterCV:
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    raw["technical_skills"]["ai_audio"] = ["librosa", "Essentia", "Beat This!"]
    raw["technical_skills"]["ml_stack"] = ["Python 3", "TensorFlow", "CUDA (Local GPU Inference)"]
    raw["technical_skills"]["workflow"] = ["Jira", "AI Audio Scalability (ElevenLabs, Suno)"]
    raw["technical_skills"]["specialties"] = ["Adaptive Music", "VR Spatialization"]
    raw["selectable_skill_categories"] = ["ai_audio", "ml_stack"]
    return MasterCV.model_validate(raw)


def _adapted_raw() -> dict:
    raw = json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    raw["technical_skills_order"] = [
        "ai_audio", "ml_stack", "scripting", "audio_middleware", "engines", "spatial_audio", "workflow",
        "specialties",
    ]
    raw["technical_skills_items_order"].update({
        "ai_audio": ["Beat This!", "librosa", "Essentia"],
        "ml_stack": ["TensorFlow", "Python 3", "CUDA (Local GPU Inference)"],
        "workflow": ["AI Audio Scalability (ElevenLabs, Suno)", "Jira"],
        "specialties": ["VR Spatialization", "Adaptive Music"],
    })
    return raw


POLICY = ContentPolicy.model_validate({
    "jd_gated_skills": {
        "Beat This!": ["Beat This"],
        "TensorFlow": ["TensorFlow"],
        "CUDA (Local GPU Inference)": ["CUDA"],
    },
    "ai_jobs": {
        "hidden_skills": ["AI Audio Scalability (ElevenLabs, Suno)"],
        "never_in_top_3": ["ai_audio", "ml_stack"],
        "max_projects": 3,
        "fold_skills": {"Adaptive Music": "audio_middleware", "VR Spatialization": "spatial_audio"},
    },
})

SUPPLEMENTAL = SupplementalExperience.model_validate({
    "ai_projects": [
        {"title": f"P{i}", "bullets": [f"P{i} first.", f"P{i} second."]} for i in range(5)
    ]
})


def _adapt(monkeypatch, *, archetype=RoleArchetype.ai_ml, jd_text="", raw=None, policy=POLICY):
    """adapt_cv with the LLM call stubbed; returns (adapted, prompt sent)."""
    seen = {}

    def fake_call(*, prompt, **_):
        seen["prompt"] = prompt
        return raw or _adapted_raw()

    monkeypatch.setattr(cv_adapter, "call_claude_json", fake_call)
    adapted = cv_adapter.adapt_cv(
        _master(), _parsed(archetype), policy=policy, supplemental=SUPPLEMENTAL,
        jd_text=jd_text,
    )
    return adapted, seen["prompt"]


def _all_items(adapted: AdaptedCV) -> list[str]:
    return [i for items in adapted.technical_skills_items_order.values() for i in items]


# ---------------------------------------------------------------------------
# JD matching
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("jd, terms", [
    ("Experience with tensorflow is a plus", ["TensorFlow"]),
    ("Know Celery.", ["Celery", "Redis"]),
    ("Redis queues", ["Celery", "Redis"]),
    ("defend against prompt-injection attacks", ["prompt injection"]),
    ("Beat This! or madmom", ["Beat This"]),
    ("scikit-learn and pandas", ["scikit-learn"]),
    # Plurals of the last word count (Dexter F2, 2026-10-02).
    ("defend against prompt injections", ["prompt injection"]),
    ("modelos multimodales", ["multimodal"]),
    ("Structured Outputs", ["structured output"]),
])
def test_jd_mentions_a_term_case_insensitively(jd, terms):
    assert jd_mentions(jd, terms)


@pytest.mark.parametrize("jd, skill", [
    ("multi-modal models", "Multimodal Vision Extraction"),
    ("Open AI models", "OpenAI API"),
])
def test_configured_spelling_variants_ungate_their_skill(jd, skill):
    import yaml

    cfg = yaml.safe_load((Path(__file__).parent.parent / "config.yaml").read_text(encoding="utf-8"))
    gates = cfg["content_policy"]["jd_gated_skills"]
    assert hidden_gated_skills(gates, jd) == set(gates) - {skill}


@pytest.mark.parametrize("jd, terms", [
    ("Redistribute the files", ["Redis"]),
    ("we use Claudette", ["Claude"]),
    ("TensorFlowLite", ["TensorFlow"]),
])
def test_jd_mentions_still_needs_a_whole_word(jd, terms):
    assert not jd_mentions(jd, terms)


@pytest.mark.parametrize("jd, terms", [
    ("Barracuda networks", ["CUDA"]),
    ("We use TensorFlowLite", ["TensorFlow"]),
    ("", ["CUDA"]),
    ("anything", []),
])
def test_jd_mentions_needs_a_whole_word_match(jd, terms):
    assert not jd_mentions(jd, terms)


def test_hidden_gated_skills_are_the_ones_the_jd_never_mentions():
    assert hidden_gated_skills(POLICY.jd_gated_skills, "We train models in CUDA.") == {
        "Beat This!", "TensorFlow",
    }


# ---------------------------------------------------------------------------
# adapt_cv applies the rules
# ---------------------------------------------------------------------------


def test_gated_skills_are_hidden_from_the_prompt_and_the_output(monkeypatch):
    adapted, prompt = _adapt(monkeypatch, jd_text="Python audio tooling")
    for item in ("Beat This!", "TensorFlow", "CUDA (Local GPU Inference)"):
        assert item not in prompt
        assert item not in _all_items(adapted)
    assert "librosa" in _all_items(adapted)


def test_a_gated_skill_shows_when_the_jd_names_it(monkeypatch):
    adapted, _ = _adapt(monkeypatch, jd_text="Must know TensorFlow.")
    assert "TensorFlow" in adapted.technical_skills_items_order["ml_stack"]
    assert "CUDA (Local GPU Inference)" not in _all_items(adapted)


def test_gated_skills_apply_to_non_ai_jobs_too(monkeypatch):
    adapted, _ = _adapt(monkeypatch, archetype=RoleArchetype.sound_design)
    assert "TensorFlow" not in _all_items(adapted)


def test_ai_job_hides_its_hidden_skills_even_in_reorder_only_categories(monkeypatch):
    adapted, _ = _adapt(monkeypatch)
    assert adapted.technical_skills_items_order["workflow"] == ["Jira"]
    assert "AI Audio Scalability (ElevenLabs, Suno)" in adapted.hidden_skills


def test_non_ai_job_keeps_the_ai_hidden_skills(monkeypatch):
    adapted, _ = _adapt(monkeypatch, archetype=RoleArchetype.sound_design)
    assert "AI Audio Scalability (ElevenLabs, Suno)" in adapted.technical_skills_items_order["workflow"]


def test_ai_job_keeps_the_demoted_categories_out_of_the_top_3(monkeypatch):
    adapted, _ = _adapt(monkeypatch)
    assert adapted.technical_skills_order[:3] == ["scripting", "audio_middleware", "engines"]
    assert adapted.technical_skills_order[3:5] == ["ai_audio", "ml_stack"]


def test_non_ai_job_keeps_the_model_category_order(monkeypatch):
    adapted, _ = _adapt(monkeypatch, archetype=RoleArchetype.sound_design)
    assert adapted.technical_skills_order[:2] == ["ai_audio", "ml_stack"]


def test_adapted_output_passes_the_validator(monkeypatch):
    adapted, _ = _adapt(monkeypatch, jd_text="CUDA")
    assert validate_all(adapted, _master(), supplemental=SUPPLEMENTAL).errors == []


def test_ai_projects_are_capped_and_bullet_choices_cleaned(monkeypatch):
    raw = _adapted_raw()
    raw["selected_ai_projects_in_order"] = [4, 2, 0, 1]
    raw["ai_project_bullets"] = {"4": 1, "2": 7, "9": 0}
    adapted, _ = _adapt(monkeypatch, raw=raw)
    assert adapted.selected_ai_projects_in_order == [4, 2, 0]
    assert adapted.ai_project_bullets == {4: 1}
    assert adapted.role_archetype == RoleArchetype.ai_ml


def test_adapt_cv_requires_the_posting_text(monkeypatch):
    # Miguel F1: a default of "" silently hid every gated skill for a caller
    # (like an agent harness) that forgot to pass the posting.
    monkeypatch.setattr(cv_adapter, "call_claude_json", lambda **_: _adapted_raw())
    with pytest.raises(TypeError, match="jd_text"):
        cv_adapter.adapt_cv(_master(), _parsed(RoleArchetype.ai_ml), policy=POLICY)


def test_a_selected_project_without_a_bullet_choice_is_logged(monkeypatch):
    raw = _adapted_raw()
    raw["selected_ai_projects_in_order"] = [0, 1, 2]
    raw["ai_project_bullets"] = {"0": 1, "2": 7}
    adapted, _ = _adapt(monkeypatch, raw=raw)
    assert cv_adapter.projects_without_bullet_choice(adapted) == [1, 2]
    missing = [e for e in adapted.diff_log if e.startswith("No bullet chosen")]
    assert missing == [
        "No bullet chosen for AI project 'P1'; it shows its first bullet",
        "No bullet chosen for AI project 'P2'; it shows its first bullet",
    ]


def test_no_missing_bullet_note_when_every_project_has_a_choice(monkeypatch):
    raw = _adapted_raw()
    raw["selected_ai_projects_in_order"] = [3, 0]
    raw["ai_project_bullets"] = {"3": 0, "0": 1}
    adapted, _ = _adapt(monkeypatch, raw=raw)
    assert cv_adapter.projects_without_bullet_choice(adapted) == []
    assert not any(e.startswith("No bullet chosen") for e in adapted.diff_log)


# ---------------------------------------------------------------------------
# Category demotion
# ---------------------------------------------------------------------------


def test_demote_keeps_the_rest_in_model_order():
    order = ["a", "x", "b", "y", "c", "d"]
    assert demote_categories(order, {"x", "y"}, top=3) == ["a", "b", "c", "x", "y", "d"]


def test_demote_with_too_few_others_puts_them_first():
    assert demote_categories(["x", "a", "y"], {"x", "y"}, top=3) == ["a", "x", "y"]


@given(
    order=st.lists(st.sampled_from("abcdefxyz"), unique=True),
    demoted=st.sets(st.sampled_from("xyz")),
)
def test_property_demotion_is_a_permutation_with_no_demoted_in_the_top(order, demoted):
    out = demote_categories(order, demoted, top=3)
    assert sorted(out) == sorted(order)
    others = [c for c in order if c not in demoted]
    head = out[: min(3, len(others))]
    assert all(c not in demoted for c in head)
    # Relative order inside each group is the model's.
    assert [c for c in out if c in demoted] == [c for c in order if c in demoted]
    assert [c for c in out if c not in demoted] == others


# ---------------------------------------------------------------------------
# Validator
# ---------------------------------------------------------------------------


def test_validator_accepts_a_reorder_only_category_minus_its_hidden_items(monkeypatch):
    adapted, _ = _adapt(monkeypatch)
    assert check_no_fabricated_skills(adapted, _master()) == []


def test_validator_rejects_a_hidden_skill_that_still_shows(monkeypatch):
    adapted, _ = _adapt(monkeypatch)
    adapted.technical_skills_items_order["workflow"].append("AI Audio Scalability (ElevenLabs, Suno)")
    errors = check_no_fabricated_skills(adapted, _master())
    assert any("AI Audio Scalability" in e for e in errors)


# ---------------------------------------------------------------------------
# Renderer
# ---------------------------------------------------------------------------


def _render_md(adapted: AdaptedCV) -> str:
    from src.renderer import render_markdown

    return render_markdown(_master(), adapted, supplemental=SUPPLEMENTAL)


def test_each_ai_project_renders_one_bullet_the_chosen_one(monkeypatch):
    raw = _adapted_raw()
    raw["selected_ai_projects_in_order"] = [0, 1]
    raw["ai_project_bullets"] = {"0": 1}
    adapted, _ = _adapt(monkeypatch, raw=raw)
    md = _render_md(adapted)
    assert "P0 second." in md and "P0 first." not in md
    assert "P1 first." in md and "P1 second." not in md


AI_PORTFOLIO = "https://jamie-rivera.example.com/ai-audio"


def _contact_links(adapted: AdaptedCV) -> list[tuple[str, str]]:
    from src.renderer import RenderConfig, _compose

    config = RenderConfig.from_dict({"ai_portfolio_url": AI_PORTFOLIO})
    return _compose(_master(), adapted, supplemental=SUPPLEMENTAL, config=config).contact_links


def test_ai_job_adds_the_ai_portfolio_link(monkeypatch):
    adapted, _ = _adapt(monkeypatch)
    assert ("AI Portfolio", AI_PORTFOLIO) in _contact_links(adapted)


def test_non_ai_job_has_no_ai_portfolio_link(monkeypatch):
    adapted, _ = _adapt(monkeypatch, archetype=RoleArchetype.sound_design)
    assert all(label != "AI Portfolio" for label, _ in _contact_links(adapted))


# ---------------------------------------------------------------------------
# CLI wiring
# ---------------------------------------------------------------------------


def test_cli_hands_the_raw_posting_to_adapt_cv(monkeypatch, tmp_path):
    from tests.test_ai_mode import _run_adapt_dry

    seen = {}
    real = json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))

    def fake_adapt(*a, **k):
        seen.update(k)
        return AdaptedCV.model_validate(real)

    _run_adapt_dry(monkeypatch, tmp_path, archetype=RoleArchetype.ai_ml, adapt=fake_adapt)
    assert seen["jd_text"] == "irrelevant"


def test_skill_rules_naming_nothing_in_the_master_are_reported():
    from src.job_rules import unknown_skill_rules

    policy = ContentPolicy.model_validate({
        "jd_gated_skills": {"TensorFlow": ["TensorFlow"], "Tensorflow 2": ["x"]},
        "ai_jobs": {"hidden_skills": ["Nope"], "never_in_top_3": ["ai_audio", "llm"]},
    })
    assert unknown_skill_rules(policy, _master()) == [
        "jd_gated_skills: 'Tensorflow 2'",
        "ai_jobs.hidden_skills: 'Nope'",
        "ai_jobs.never_in_top_3: 'llm'",
    ]



# ---------------------------------------------------------------------------
# Folding a category into others on AI jobs
# ---------------------------------------------------------------------------


def test_ai_job_folds_specialties_into_their_target_categories(monkeypatch):
    adapted, prompt = _adapt(monkeypatch)
    assert "specialties" not in adapted.technical_skills_order
    assert "specialties" not in adapted.technical_skills_items_order
    assert "Adaptive Music" in adapted.technical_skills_items_order["audio_middleware"]
    assert "VR Spatialization" in adapted.technical_skills_items_order["spatial_audio"]
    assert '"specialties"' not in prompt
    assert adapted.folded_skills == {"Adaptive Music": "audio_middleware", "VR Spatialization": "spatial_audio"}
    assert validate_all(adapted, _master(), supplemental=SUPPLEMENTAL).errors == []


def test_non_ai_job_keeps_specialties(monkeypatch):
    adapted, _ = _adapt(monkeypatch, archetype=RoleArchetype.sound_design)
    assert adapted.technical_skills_items_order["specialties"] == ["VR Spatialization", "Adaptive Music"]
    assert adapted.folded_skills == {}


def test_validator_rejects_a_folded_skill_left_in_its_old_category(monkeypatch):
    adapted, _ = _adapt(monkeypatch)
    adapted.technical_skills_order.append("specialties")
    adapted.technical_skills_items_order["specialties"] = ["Adaptive Music"]
    assert check_no_fabricated_skills(adapted, _master()) != []


def test_fold_rules_naming_nothing_in_the_master_are_reported():
    from src.job_rules import unknown_skill_rules

    policy = ContentPolicy.model_validate({
        "ai_jobs": {"fold_skills": {"Adaptive Music": "nowhere", "Ghost Skill": "engines"}},
    })
    assert unknown_skill_rules(policy, _master()) == [
        "ai_jobs.fold_skills: 'Adaptive Music' -> 'nowhere'",
        "ai_jobs.fold_skills: 'Ghost Skill' -> 'engines'",
    ]


# ---------------------------------------------------------------------------
# AI-job layout
# ---------------------------------------------------------------------------


def _docx(adapted: AdaptedCV, tmp_path, cfg):
    from docx import Document

    from src.renderer import render_docx

    out = tmp_path / f"cv-{adapted.role_archetype.value}.docx"
    render_docx(_master(), adapted, tmp_path / "missing.docx", out, config=cfg, supplemental=SUPPLEMENTAL)
    return Document(str(out))


def test_ai_job_layout_overrides_apply_only_to_ai_jobs(monkeypatch, tmp_path):
    from docx.shared import Inches

    from src.renderer import RenderConfig

    cfg = RenderConfig.from_dict({"ai_job_overrides": {"margin_top": 0.45, "header_divider": False}})
    ai, _ = _adapt(monkeypatch)
    other, _ = _adapt(monkeypatch, archetype=RoleArchetype.sound_design)
    ai_doc, other_doc = _docx(ai, tmp_path, cfg), _docx(other, tmp_path, cfg)
    assert ai_doc.sections[0].top_margin == Inches(0.45)
    assert other_doc.sections[0].top_margin == Inches(0.6)
    # No empty divider paragraph between the contact line and SUMMARY.
    texts = [p.text for p in ai_doc.paragraphs]
    assert texts[texts.index("SUMMARY") - 1] != ""
    other_texts = [p.text for p in other_doc.paragraphs]
    assert other_texts[other_texts.index("SUMMARY") - 1] == ""


def test_section_space_before_is_configurable(monkeypatch, tmp_path):
    from docx.shared import Pt

    from src.renderer import RenderConfig

    ai, _ = _adapt(monkeypatch)
    doc = _docx(ai, tmp_path, RenderConfig.from_dict({"ai_job_overrides": {"section_space_before": 6}}))
    heading = next(p for p in doc.paragraphs if p.text == "SUMMARY")
    assert heading.paragraph_format.space_before == Pt(6)


# ---------------------------------------------------------------------------
# Categories hidden on every CV
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("archetype", [RoleArchetype.ai_ml, RoleArchetype.sound_design])
def test_hidden_categories_never_show(monkeypatch, archetype):
    policy = POLICY.model_copy(update={"hidden_categories": ["ml_stack"]})
    adapted, prompt = _adapt(monkeypatch, archetype=archetype, jd_text="TensorFlow CUDA", policy=policy)
    assert "ml_stack" not in adapted.technical_skills_order
    assert "ml_stack" not in adapted.technical_skills_items_order
    assert '"ml_stack"' not in prompt
    assert validate_all(adapted, _master(), supplemental=SUPPLEMENTAL).errors == []


def test_hidden_category_naming_nothing_in_the_master_is_reported():
    from src.job_rules import unknown_skill_rules

    policy = ContentPolicy.model_validate({"hidden_categories": ["ml_stack", "nope"]})
    assert unknown_skill_rules(policy, _master()) == ["hidden_categories: 'nope'"]


# ---------------------------------------------------------------------------
# PR #1 review Lows (2026-10-03)
# ---------------------------------------------------------------------------


def test_a_folded_skill_survives_when_hiding_empties_its_target():
    # Dexter L4: the emptiness check ran before folding.
    master = _master().model_copy(update={"technical_skills": {
        "ml": ["TensorFlow"], "specialties": ["Mobile Optimization"],
    }})
    view = master.skills_for_job({"TensorFlow"}, {"Mobile Optimization": "ml"})
    assert view == {"ml": ["Mobile Optimization"]}


def test_a_hidden_category_hides_only_itself(monkeypatch):
    # Dexter L5: a skill also listed in a shown category stays there.
    raw_master = _master().model_dump()
    raw_master["technical_skills"]["software_engineering"] = ["Python 3", "FastAPI"]
    master = MasterCV.model_validate(raw_master)
    policy = POLICY.model_copy(update={"hidden_categories": ["software_engineering"]})
    monkeypatch.setattr(cv_adapter, "call_claude_json", lambda **_: _adapted_raw())
    adapted = cv_adapter.adapt_cv(
        master, _parsed(RoleArchetype.sound_design), policy=policy,
        supplemental=SUPPLEMENTAL, jd_text="TensorFlow CUDA",
    )
    assert "Python 3" in adapted.technical_skills_items_order["ml_stack"]
    assert "software_engineering" not in adapted.technical_skills_order
    assert adapted.hidden_categories == ["software_engineering"]
    assert check_no_fabricated_skills(adapted, master) == []


def _config_gates() -> dict:
    import yaml

    cfg = yaml.safe_load((Path(__file__).parent.parent / "config.yaml").read_text(encoding="utf-8"))
    return cfg["content_policy"]["jd_gated_skills"]


@pytest.mark.parametrize("jd, skill", [
    ("Can you beat this? Show us.", "Beat This!"),
    ("Arrange Claude Debussy for strings", "Claude API (Anthropic SDK)"),
    ("Gemini headset support", "Gemini API"),
])
def test_everyday_words_dont_ungate_a_skill(jd, skill):
    # Dexter L3.
    assert skill in hidden_gated_skills(_config_gates(), jd)


@pytest.mark.parametrize("jd, skill", [
    ("Beat This! or madmom for beat tracking", "Beat This!"),
    ("Build on the Claude API", "Claude API (Anthropic SDK)"),
    ("Anthropic models", "Claude API (Anthropic SDK)"),
    ("Gemini API experience", "Gemini API"),
])
def test_the_specific_names_still_ungate(jd, skill):
    assert skill not in hidden_gated_skills(_config_gates(), jd)


def test_a_term_inside_a_hyphenated_name_doesnt_count():
    # Miguel S7: "Essentia-TensorFlow" isn't TensorFlow; "TensorFlow-based" is.
    assert not jd_mentions("Essentia-TensorFlow models", ["TensorFlow"])
    assert jd_mentions("TensorFlow-based models", ["TensorFlow"])


def test_the_demotion_note_names_only_the_categories_that_moved(monkeypatch):
    # Dexter L7.
    raw = _adapted_raw()
    raw["technical_skills_order"] = [
        "scripting", "ml_stack", "audio_middleware", "ai_audio", "engines",
        "spatial_audio", "workflow", "specialties",
    ]
    adapted, _ = _adapt(monkeypatch, raw=raw)
    moved = [e for e in adapted.diff_log if "out of the top 3" in e]
    assert moved == ["Moved ml_stack out of the top 3 skill categories (AI job)"]


def test_demote_docstring_example_holds():
    assert demote_categories(["b", "c", "d", "e", "a"], {"a"}) == ["b", "c", "d", "e", "a"]
    assert demote_categories(["a", "b", "c", "d"], {"a"}) == ["b", "c", "d", "a"]

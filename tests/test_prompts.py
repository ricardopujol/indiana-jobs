"""Guards on prompt rules that code can't enforce. These only check the rule is
still written down; whether the model follows it is checked on real postings."""

from __future__ import annotations

from pathlib import Path

PROMPTS = Path(__file__).parent.parent / "src" / "prompts"


def test_jd_parser_keeps_ai_training_annotation_out_of_ai_ml():
    # 2026-10-02: three annotation/listening jobs for AI training (micro1 Music
    # Editor, Audio Engineer annotation, Music & Sound Annotation Expert) were
    # parsed as ai_ml, so their CVs led with LLM and agent skills.
    text = (PROMPTS / "jd_parser.md").read_text(encoding="utf-8")
    rule = text[text.index("- `ai_ml`"):text.index("5. **Seniority**")].lower()
    for phrase in ("annotat", "label", "not `ai_ml`", "no prior ai experience"):
        assert phrase in rule, phrase


def test_jd_parser_offers_ai_automation_for_non_audio_ai_work():
    # 2026-11-07 design: non-audio AI and automation roles get their own CV mode.
    text = (PROMPTS / "jd_parser.md").read_text(encoding="utf-8")
    assert "| ai_ml | ai_automation\"" in text  # the output contract's enum
    rule = text[text.index("- `ai_automation`"):text.index("5. **Seniority**")].lower()
    for phrase in ("n8n", "agents", "junior", "trainer", "evaluator", "prompt", "no audio"):
        assert phrase in rule, phrase
    ai_ml = text[text.index("- `ai_ml`"):text.index("- `ai_automation`")].lower()
    assert "audio, music or voice" in ai_ml and "`ai_automation`" in ai_ml


def test_jd_parser_classifies_by_the_work_not_the_company_product():
    # The owner, 2026-11-07: a voice-AI company's automation role is ai_automation;
    # audio ML work stays ai_ml; a non-audio ML engineer is ai_automation.
    text = (PROMPTS / "jd_parser.md").read_text(encoding="utf-8")
    ai_ml = text[text.index("- `ai_ml`"):text.index("- `ai_automation`")]
    automation = text[text.index("- `ai_automation`"):text.index("5. **Seniority**")]
    assert "not by the company's product" in ai_ml
    assert "voice-AI receptionist startup" in ai_ml and "is `ai_automation`" in ai_ml
    assert "train and evaluate TTS and ASR models\" is `ai_ml`" in ai_ml
    assert "even at a voice-AI or music company" in automation
    assert "ML Engineer, fintech fraud models" in automation


def test_automation_addendum_states_the_mode_rules():
    text = (PROMPTS / "cv_adapter_automation.md").read_text(encoding="utf-8")
    for phrase in ('"ai_automation"', "{{LOCKED}}", "**6**", "**2**", "`project_picks`", "exact `title`",
                   "`transferable_bullets`", "Python (AI-assisted)", "MCP", "*used*", "*built*"):
        assert phrase in text, phrase


def test_only_automation_jobs_get_the_addendum():
    from src import cv_adapter
    from src.schema import RoleArchetype

    addendum = (PROMPTS / "cv_adapter_automation.md").read_text(encoding="utf-8")
    base = (PROMPTS / "cv_adapter.md").read_text(encoding="utf-8")
    assert cv_adapter._load_system_prompt(RoleArchetype.ai_automation) == base + "\n\n" + addendum
    for archetype in (None, RoleArchetype.ai_ml, RoleArchetype.sound_design):
        assert cv_adapter._load_system_prompt(archetype) == base

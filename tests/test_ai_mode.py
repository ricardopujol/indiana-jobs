"""AI-job mode: role-title resolution, selectable skill categories, and the
Selected AI Projects section."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

# Each example builds and validates a whole MasterCV, which trips Hypothesis's
# slow-input health check when the machine is busy; the inputs are still fine.
_SLOW_INPUTS = settings(suppress_health_check=[HealthCheck.too_slow])
from pydantic import ValidationError

from src.job_rules import resolve_role_title as _resolve_role_title
from src.cv_adapter import _sanitize_skill_order
from src.schema import AdaptedCV, Language, MasterCV, ParsedJD, RoleArchetype
from src.summary_guard import (
    check_summary_length_drift,
    check_summary_numbers_grounded,
    check_summary_proper_nouns,
    check_summary_time_words,
)
from src.time_words import TIME_WORDS
from src.validator import check_no_fabricated_skills, validate_all

FIXTURES = Path(__file__).parent / "fixtures"


def _parsed(archetype: RoleArchetype, job_title: str = "Machine Learning Engineer") -> ParsedJD:
    return ParsedJD(
        job_title=job_title,
        role_archetype=archetype,
        language=Language.en,
        raw_jd_hash="0" * 64,
    )


# ---------------------------------------------------------------------------
# Role title
# ---------------------------------------------------------------------------


def test_ai_job_uses_the_configured_ai_title():
    parsed = _parsed(RoleArchetype.ai_ml)
    assert _resolve_role_title(parsed, override=None, ai_title="Audio Engineer") == "Audio Engineer"


def test_audio_job_copies_the_posting_title():
    parsed = _parsed(RoleArchetype.sound_design, job_title="Senior Sound Designer")
    assert (
        _resolve_role_title(parsed, override=None, ai_title="Audio Engineer")
        == "Senior Sound Designer"
    )


def test_override_wins_for_any_archetype():
    for archetype in RoleArchetype:
        parsed = _parsed(archetype)
        assert _resolve_role_title(parsed, override="Sound Engineer", ai_title="Audio Engineer") == "Sound Engineer"


BANNED = ["AAA", "AI Engineer", "ML Engineer", "Machine Learning Engineer"]


BANNED_FULL = [
    *BANNED, "Ingeniero de IA", "Ingeniera de IA", "Ingeniero/a de IA", "Ingeniero en IA",
    "Ingeniera en IA", "Ingeniero de ML", "Ingeniera de ML", "Ingeniero de Inteligencia Artificial",
    "Ingeniera de Inteligencia Artificial",
]


@pytest.mark.parametrize(
    "title",
    [
        "Senior Audio ML Engineer", "Senior AAA Sound Designer", "senior ai engineer",
        "AI Engineering Manager", "Senior ML Engineers Lead", "Machine-Learning Engineer",
        "ML Engineer", "ML  Engineer", "Ingeniera en IA", "Ingeniera de ML",
        "Ingeniero/a de IA", "Ingeniero de Inteligencia Artificial",
    ],
)
def test_banned_posting_title_variants_fall_back_to_master_title(title):
    parsed = _parsed(RoleArchetype.tools_pipeline, job_title=title)
    assert _resolve_role_title(parsed, override=None, ai_title="Audio Engineer", banned=BANNED_FULL) is None


def test_banned_posting_title_falls_back_to_master_title():
    # The parser can misclassify an AI job; the policy must still hold.
    for title in ("Senior Audio ML Engineer", "Senior AAA Sound Designer", "senior ai engineer"):
        parsed = _parsed(RoleArchetype.tools_pipeline, job_title=title)
        assert _resolve_role_title(parsed, override=None, ai_title="Audio Engineer", banned=BANNED) is None


def test_banned_phrases_match_at_a_leading_word_boundary():
    parsed = _parsed(RoleArchetype.tools_pipeline, job_title="Senior HTML Engineer")
    assert (
        _resolve_role_title(parsed, override=None, ai_title="Audio Engineer", banned=BANNED)
        == "Senior HTML Engineer"
    )


def test_explicit_override_is_not_policed():
    parsed = _parsed(RoleArchetype.ai_ml)
    assert (
        _resolve_role_title(parsed, override="ML Engineer", ai_title="Audio Engineer", banned=BANNED)
        == "ML Engineer"
    )


def test_whitespace_posting_title_falls_back_to_master_title():
    parsed = _parsed(RoleArchetype.sound_design, job_title="   ")
    assert _resolve_role_title(parsed, override=None, ai_title="Audio Engineer") is None


def test_blank_override_is_ignored():
    parsed = _parsed(RoleArchetype.ai_ml)
    assert _resolve_role_title(parsed, override="   ", ai_title="Audio Engineer") == "Audio Engineer"


def test_audio_job_without_parsed_title_falls_back_to_master_title():
    parsed = _parsed(RoleArchetype.implementation, job_title="")
    # None tells the renderer to fall back to personal_info.title.
    assert _resolve_role_title(parsed, override=None, ai_title="Audio Engineer") is None


# ---------------------------------------------------------------------------
# CLI wiring (adapt --dry-run with the LLM stages stubbed)
# ---------------------------------------------------------------------------


def _run_adapt_dry(
    monkeypatch, tmp_path, *, archetype: RoleArchetype, extra_args=(),
    supplemental_path=None, adapted=None, job_title="Senior ML Engineer",
    config_extra=None, dry_run=True, adapt=None,
):
    from typer.testing import CliRunner

    from src import cli

    if adapted is None:
        adapted = AdaptedCV.model_validate(
            json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
        )
    config = {
        "ai_role_title": "Audio Engineer",
        "paths": {
            "master_cv": str(FIXTURES / "sample_master_cv.json"),
            "supplemental_experience": str(supplemental_path or tmp_path / "none.json"),
            "template": str(tmp_path / "missing-template.docx"),
            "outputs_dir": str(tmp_path / "outputs"),
        },
    }
    config.update(config_extra or {})
    monkeypatch.setattr(cli, "_load_config", lambda: config)
    monkeypatch.setattr(cli, "LLMClient", lambda **_: object())
    monkeypatch.setattr(
        cli, "parse_jd", lambda *a, **k: _parsed(archetype, job_title=job_title)
    )
    monkeypatch.setattr(cli, "adapt_cv", adapt or (lambda *a, **k: adapted))
    jd = tmp_path / "jd.txt"
    jd.write_text("irrelevant", encoding="utf-8")
    result = CliRunner().invoke(
        cli.app,
        ["adapt", "--jd", str(jd), "--company", "Acme", "--role", "ML",
         *(["--dry-run"] if dry_run else []), *extra_args],
    )
    assert result.exit_code == 0, result.output
    return result.output


def test_adapt_renders_ai_title_for_ai_job(monkeypatch, tmp_path):
    out = _run_adapt_dry(monkeypatch, tmp_path, archetype=RoleArchetype.ai_ml)
    assert "_Audio Engineer_" in out
    assert "Senior ML Engineer" not in out


def test_adapt_empty_ai_title_config_uses_default(monkeypatch, tmp_path):
    out = _run_adapt_dry(
        monkeypatch, tmp_path, archetype=RoleArchetype.ai_ml, config_extra={"ai_role_title": None}
    )
    assert "_Audio Engineer_" in out
    assert "None" not in out


def test_adapt_banned_posting_title_uses_master_title_and_says_so(monkeypatch, tmp_path):
    out = _run_adapt_dry(
        monkeypatch, tmp_path, archetype=RoleArchetype.tools_pipeline,
        job_title="Senior Audio ML Engineer", config_extra={"content_policy": {"banned_phrases": BANNED}},
    )
    assert "_Senior Game Audio Programmer_" in out  # fixture's personal_info.title
    assert "_Senior Audio ML Engineer_" not in out
    flat = " ".join(out.split())  # Rich wraps long lines
    assert "content policy ('ML Engineer')" in flat


def test_adapt_title_flag_overrides(monkeypatch, tmp_path):
    out = _run_adapt_dry(
        monkeypatch, tmp_path, archetype=RoleArchetype.ai_ml, extra_args=("--title", "Sound Engineer")
    )
    assert "_Sound Engineer_" in out


# ---------------------------------------------------------------------------
# Selectable skill categories
# ---------------------------------------------------------------------------

AI_ITEMS = ["CLAP", "Whisper", "librosa", "Essentia"]


def _master_with_ai(selectable=("ai_audio",)) -> MasterCV:
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    raw["technical_skills"]["ai_audio"] = list(AI_ITEMS)
    raw["selectable_skill_categories"] = list(selectable)
    return MasterCV.model_validate(raw)


def _adapted() -> AdaptedCV:
    return AdaptedCV.model_validate(
        json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    )


def test_selectable_category_must_exist_in_technical_skills():
    with pytest.raises(ValidationError, match="not_a_category"):
        _master_with_ai(selectable=("ai_audio", "not_a_category"))


def test_sanitizer_keeps_a_selectable_subset_without_restoring():
    master, adapted = _master_with_ai(), _adapted()
    adapted.technical_skills_order = ["ai_audio", *adapted.technical_skills_order]
    adapted.technical_skills_items_order["ai_audio"] = ["Whisper", "CLAP"]
    _sanitize_skill_order(adapted, master)
    assert adapted.technical_skills_items_order["ai_audio"] == ["Whisper", "CLAP"]
    assert adapted.technical_skills_order[0] == "ai_audio"


def test_sanitizer_does_not_append_an_omitted_selectable_category():
    master, adapted = _master_with_ai(), _adapted()
    _sanitize_skill_order(adapted, master)  # the fixture never mentions ai_audio
    assert "ai_audio" not in adapted.technical_skills_order
    assert "ai_audio" not in adapted.technical_skills_items_order


def test_sanitizer_drops_a_selectable_category_left_empty():
    master, adapted = _master_with_ai(), _adapted()
    adapted.technical_skills_order = [*adapted.technical_skills_order, "ai_audio"]
    adapted.technical_skills_items_order["ai_audio"] = ["Suno"]  # fabricated only
    notes = _sanitize_skill_order(adapted, master)
    assert "ai_audio" not in adapted.technical_skills_order
    assert "ai_audio" not in adapted.technical_skills_items_order
    assert any("Suno" in n for n in notes)


def test_sanitizer_still_restores_non_selectable_categories():
    master, adapted = _master_with_ai(), _adapted()
    adapted.technical_skills_items_order["scripting"] = ["Python"]
    _sanitize_skill_order(adapted, master)
    assert sorted(adapted.technical_skills_items_order["scripting"]) == ["C#", "Lua", "Python"]


def test_validator_accepts_subset_or_absence_of_selectable_category():
    master, adapted = _master_with_ai(), _adapted()
    assert check_no_fabricated_skills(adapted, master) == []  # absent
    adapted.technical_skills_order.append("ai_audio")
    adapted.technical_skills_items_order["ai_audio"] = ["Essentia"]
    assert check_no_fabricated_skills(adapted, master) == []  # subset


def test_validator_rejects_fabricated_or_duplicated_selectable_items():
    master, adapted = _master_with_ai(), _adapted()
    adapted.technical_skills_order.append("ai_audio")
    adapted.technical_skills_items_order["ai_audio"] = ["CLAP", "CLAP", "Suno"]
    errors = check_no_fabricated_skills(adapted, master)
    assert any("Suno" in e for e in errors)
    assert any("duplicated" in e for e in errors)


def test_validator_rejects_selectable_category_listed_without_items():
    # The renderer falls back to the FULL master list when a category has no
    # items entry, which would silently dump every tool.
    master, adapted = _master_with_ai(), _adapted()
    adapted.technical_skills_order.append("ai_audio")
    assert any("ai_audio" in e for e in check_no_fabricated_skills(adapted, master))


def test_validator_still_requires_every_non_selectable_category():
    master, adapted = _master_with_ai(), _adapted()
    adapted.technical_skills_order.remove("engines")
    assert any("engines" in e for e in check_no_fabricated_skills(adapted, master))


_ALL_ITEMS = ["Wwise", "FMOD Studio", "Unreal Engine 5", "Unity", "Python", "C#", "Lua",
              "Wwise Spatial Audio", "Ambisonics", "Resonance Audio", *AI_ITEMS, "Suno", "Google Drive"]
_CATEGORIES = ["audio_middleware", "engines", "scripting", "spatial_audio", "ai_audio", "made_up"]


@_SLOW_INPUTS
@given(
    order=st.lists(st.sampled_from(_CATEGORIES), max_size=8),
    items=st.dictionaries(
        st.sampled_from(_CATEGORIES), st.lists(st.sampled_from(_ALL_ITEMS), max_size=8)
    ),
)
def test_property_sanitized_output_always_passes_the_validator(order, items):
    """Whatever the model emits, the sanitizer's output is valid, never
    invents a skill, and keeps the model's relative order of real items."""
    master, adapted = _master_with_ai(), _adapted()
    adapted.technical_skills_order = list(order)
    adapted.technical_skills_items_order = {k: list(v) for k, v in items.items()}

    _sanitize_skill_order(adapted, master)

    assert check_no_fabricated_skills(adapted, master) == []
    for cat, kept in adapted.technical_skills_items_order.items():
        assert kept, f"{cat} rendered empty"
        real = [i for i in dict.fromkeys(items.get(cat, [])) if i in master.technical_skills[cat]]
        assert kept[: len(real)] == real


def test_sanitizer_keeps_an_empty_non_selectable_category():
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    raw["technical_skills"]["placeholder"] = []
    master, adapted = MasterCV.model_validate(raw), _adapted()
    _sanitize_skill_order(adapted, master)
    assert "placeholder" in adapted.technical_skills_order
    assert check_no_fabricated_skills(adapted, master) == []


# ---------------------------------------------------------------------------
# Selected AI Projects
# ---------------------------------------------------------------------------

AI_PROJECTS = {
    "ai_projects": [
        {
            "title": "Tidepool Pipeline",
            "role": "Architect",
            "year": 2026,
            "context": "AI music production for paying clients",
            "summary": "not rendered",
            "bullets": ["Orchestrated 9 LLM subagents.", "Built linguistic quality gates."],
            "tags": ["llm", "generative_music"],
        },
        {
            "title": "Northwind Atlas",
            "role": "Designer",
            "year": "2026",
            "context": "Telegram personal-memory agent",
            "bullets": ["Hybrid multilingual retrieval with RRF."],
            "tags": ["rag"],
            "link": "https://example.com/gk",
            "link_label": "Repo",
        },
    ]
}


def _supplemental():
    from src.schema import SupplementalExperience

    return SupplementalExperience.model_validate(AI_PROJECTS)


def test_supplemental_parses_ai_projects():
    sup = _supplemental()
    assert [p.title for p in sup.ai_projects] == ["Tidepool Pipeline", "Northwind Atlas"]
    assert sup.ai_projects[0].bullets == ["Orchestrated 9 LLM subagents.", "Built linguistic quality gates."]


def test_validator_rejects_invalid_or_duplicate_ai_project_indices():
    master, adapted = _master_with_ai(), _adapted()
    adapted.selected_ai_projects_in_order = [1, 1, 5, -1]
    errors = validate_all(adapted, master, supplemental=_supplemental()).errors
    assert any("index 5" in e for e in errors)
    assert any("index -1" in e for e in errors)
    assert any("duplicate" in e.lower() and "1" in e for e in errors)


def test_validator_accepts_valid_ai_project_selection():
    master, adapted = _master_with_ai(), _adapted()
    adapted.selected_ai_projects_in_order = [1, 0]
    assert validate_all(adapted, master, supplemental=_supplemental()).errors == []


def test_markdown_renders_selected_ai_projects_in_order():
    from src.renderer import render_markdown

    master, adapted = _master_with_ai(), _adapted()
    adapted.selected_ai_projects_in_order = [1, 0]
    md = render_markdown(master, adapted, supplemental=_supplemental())
    section = md[md.index("## Selected AI Projects"):]
    assert section.index("Northwind Atlas") < section.index("Tidepool Pipeline")
    assert "— Orchestrated 9 LLM subagents." in section
    assert "[Repo](https://example.com/gk)" in section
    assert "not rendered" not in md
    # Placed after Experience.
    assert md.index("## Experience") < md.index("## Selected AI Projects")


def test_markdown_omits_the_section_when_nothing_is_selected():
    from src.renderer import render_markdown

    master, adapted = _master_with_ai(), _adapted()
    md = render_markdown(master, adapted, supplemental=_supplemental())
    assert "AI Projects" not in md


def test_spanish_cv_uses_spanish_section_label():
    from src.renderer import render_markdown

    master, adapted = _master_with_ai(), _adapted()
    adapted.language = Language.es
    adapted.selected_ai_projects_in_order = [0]
    md = render_markdown(master, adapted, supplemental=_supplemental())
    assert "## Proyectos de IA seleccionados" in md


def test_docx_renders_selected_ai_projects(tmp_path):
    from docx import Document

    from src.renderer import render_docx

    master, adapted = _master_with_ai(), _adapted()
    adapted.selected_ai_projects_in_order = [0]
    adapted.ai_project_bullets = {0: 1}
    out = tmp_path / "cv.docx"
    render_docx(master, adapted, tmp_path / "missing.docx", out, supplemental=_supplemental())
    text = "\n".join(p.text for p in Document(str(out)).paragraphs)
    assert "SELECTED AI PROJECTS" in text
    assert "Tidepool Pipeline" in text
    assert "Built linguistic quality gates." in text
    assert "Orchestrated 9 LLM subagents." not in text  # one bullet per project


def test_adapt_wires_ai_projects_into_the_render(monkeypatch, tmp_path):
    sup_path = tmp_path / "sup.json"
    sup_path.write_text(json.dumps(AI_PROJECTS), encoding="utf-8")
    adapted = _adapted()
    adapted.selected_ai_projects_in_order = [0]
    out = _run_adapt_dry(
        monkeypatch, tmp_path, archetype=RoleArchetype.ai_ml,
        supplemental_path=sup_path, adapted=adapted,
    )
    assert "Selected AI Projects" in out
    assert "Tidepool Pipeline" in out


# ---------------------------------------------------------------------------
# Summary guard (the adapter once invented "2 years of production AI/ML work")
# ---------------------------------------------------------------------------


# Time words: only the locked sentence may state time ---------------------------
# The fixture's locked_sentence["en"] is the first sentence of its summary.

LOCKED_EN = "Game audio implementer with 6 years shipping interactive titles across PC, console, and VR."
LOCKED_ES = (
    "Implementador de audio para videojuegos con 6 años lanzando títulos interactivos "
    "para PC, consola y VR."
)


def _summary(text: str, source: str = "summary_text", language: Language = Language.en):
    master, adapted = _master_with_ai(), _adapted()
    adapted.chosen_summary_source = source
    adapted.summary_text = text
    adapted.language = language
    return master, adapted


@pytest.mark.parametrize(
    "text",
    [
        LOCKED_EN + " I build Wwise tools and Python pipelines.",
        "I build Wwise tools. " + LOCKED_EN,
        "Wwise implementer and Python toolsmith.",  # leaving the time out is fine
        "Game audio implementer with 6 years   shipping interactive titles across PC, console, and VR. Wwise.",
    ],
)
def test_locked_sentence_or_no_time_at_all_is_fine(text):
    master, adapted = _summary(text)
    assert check_summary_time_words(adapted, master) == []


@pytest.mark.parametrize(
    "claim,phrase",
    [
        ("Plus 2 years of production AI/ML work.", "2 years"),
        ("A decade in audio ML.", "a decade"),
        ("Plus 18 months of ML.", "18 months"),
        ("Además, dos años de experiencia en IA.", "dos anos"),
        ("Ships three titles a year.", "a year"),  # the accepted cost: no time words at all
        ("Led a year-long project.", "a year"),
    ],
)
def test_any_other_time_word_is_an_error(claim, phrase):
    master, adapted = _summary(LOCKED_EN + " " + claim)
    errors = check_summary_time_words(adapted, master)
    assert len(errors) == 1 and repr(phrase) in errors[0]


@pytest.mark.parametrize(
    "text",
    [
        "Game audio implementer with 10 years shipping interactive titles across PC, console, and VR.",
        "Game audio implementer with 6 years shipping AI tools.",
        "Over a decade shipping interactive titles.",
    ],
)
def test_an_edited_locked_sentence_is_an_error(text):
    master, adapted = _summary(text)
    assert len(check_summary_time_words(adapted, master)) == 1


def test_spanish_summary_uses_the_spanish_locked_sentence():
    master, adapted = _summary(LOCKED_ES + " Herramientas de Wwise.", language=Language.es)
    assert check_summary_time_words(adapted, master) == []
    adapted.summary_text = LOCKED_EN + " Herramientas de Wwise."  # the English lock isn't the Spanish one
    assert len(check_summary_time_words(adapted, master)) == 1
    adapted.summary_text = "Más de 10 años en audio."
    assert len(check_summary_time_words(adapted, master)) == 1


def test_missing_locked_sentence_for_the_language_is_reported():
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    del raw["professional_summary"]["locked_sentence"]["es"]
    master, adapted = MasterCV.model_validate(raw), _adapted()
    adapted.language = Language.es
    adapted.summary_text = "Implementador con 6 años de experiencia."
    errors = check_summary_time_words(adapted, master)
    assert len(errors) == 1 and "locked_sentence['es']" in errors[0]


@pytest.mark.parametrize(
    "edit",
    [
        lambda ps: ps.update(summary_text=ps["summary_text"] + " Also 2 years of ML."),
        lambda ps: ps.pop("locked_sentence"),  # the summary's "6 years" loses its lock
        lambda ps: ps["variants"].update(vr_audio="A decade of spatial audio."),
    ],
)
def test_master_rejects_time_outside_the_locked_sentence(edit):
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    edit(raw["professional_summary"])
    with pytest.raises(ValidationError, match="locked_sentence"):
        MasterCV.model_validate(raw)


_PLAIN_WORDS = ["Wwise", "tools", "Python", "audio", "games", "shipped", "and", "VR", "Unity"]


@given(
    words=st.lists(st.sampled_from(_PLAIN_WORDS), max_size=8),
    unit=st.sampled_from(sorted(TIME_WORDS)),
    with_locked=st.booleans(),
)
def test_property_a_time_word_outside_the_lock_always_errors(words, unit, with_locked):
    text = (LOCKED_EN + " " if with_locked else "") + " ".join(words)
    master, adapted = _summary(text + ".")
    assert check_summary_time_words(adapted, master) == []
    adapted.summary_text = f"{text} for 3 {unit}."
    assert len(check_summary_time_words(adapted, master)) == 1


def test_rewrite_may_only_repeat_its_original_time_phrases():
    master, adapted, rid = _with_rewrite(None, "Over 2 years of production AI/ML work, owned Wwise integration.")
    errors = validate_all(adapted, master).errors
    assert any(rid in e and "over 2 years" in e for e in errors)


# Other numbers (warning) ----------------------------------------------------------


@pytest.mark.parametrize(
    "summary",
    [
        "Implementer with 6 billion downloads.",  # "6" exists, but only as "6 years"
        "Implementer who shipped 10,000,000+ assets.",
        "Rated 5/5 by players.",
        "Games that surpassed two billion downloads.",
    ],
)
def test_recombined_or_inflated_number_is_a_warning(summary):
    master, adapted = _summary(summary)
    assert len(check_summary_numbers_grounded(adapted, master)) == 1


@pytest.mark.parametrize(
    "summary",
    [
        "Implementer with 6 years shipping titles.",
        "Implementador con 6 años lanzando títulos.",  # años -> years alias
        "Implementer shipping Unreal Engine 5 titles.",  # skill string ends with "5"
        "Orchestrated 9 LLM subagents for clients.",  # grounded in an AI project bullet
        "Wwise spatial audio across two shipped Quest titles.",  # number word, grounded
    ],
)
def test_grounded_numbers_are_fine(summary):
    master, adapted = _summary(summary)
    assert check_summary_numbers_grounded(adapted, master, _supplemental()) == []


# Names (warning) -------------------------------------------------------------------


def test_unknown_tech_name_in_summary_is_a_warning():
    master, adapted = _summary("Game audio implementer. Built LangChain agents with Wwise and Python.")
    warnings = check_summary_proper_nouns(adapted, master)
    assert len(warnings) == 1 and "LangChain" in warnings[0]


def test_first_word_of_a_sentence_is_never_flagged():
    master, adapted = _summary("Passionate implementer. Visionary builder of Wwise tools.")
    assert check_summary_proper_nouns(adapted, master) == []


@pytest.mark.parametrize(
    "summary",
    [
        "Strong implementer. Shipped Tidepool Pipeline work with Wwise, Unity and Whisper.",
        "Implementer, and I love Wwise.",
        "Implementer building Wwise-driven Python tools.",
        "Implementer from the Buenos Aires’s scene.",
        "Implementador en Buenos Aires, Argentína.",
        "Implementador de herramientas de IA con Wwise.",
    ],
)
def test_names_known_in_any_form_are_not_flagged(summary):
    master, adapted = _summary(summary)
    assert check_summary_proper_nouns(adapted, master, _supplemental()) == []


def test_validate_all_runs_the_summary_guards():
    master, adapted = _master_with_ai(), _adapted()
    adapted.summary_text = (adapted.summary_text + " Two years of experience in LangChain with 42 agents.") * 2
    report = validate_all(adapted, master, supplemental=_supplemental())
    assert any("'two years'" in e for e in report.errors)
    assert any("'42'" in w for w in report.warnings)
    assert any("LangChain" in w for w in report.warnings)
    assert any("length drift" in w.lower() for w in report.warnings)


@pytest.mark.parametrize("source", ["summary_text", "vr_audio"])
def test_unedited_source_summary_is_clean(source):
    master, adapted = _master_with_ai(), _adapted()
    adapted.chosen_summary_source = source
    adapted.summary_text = (
        master.professional_summary.summary_text
        if source == "summary_text"
        else master.professional_summary.variants[source]
    )
    report = validate_all(adapted, master, supplemental=_supplemental())
    assert report.errors == []
    assert [w for w in report.warnings if w.startswith("Summary")] == []


def test_spanish_number_localisation_never_blocks_rendering():
    master, adapted = _summary("Implementador con juegos de 1.000 millones de descargas.", language=Language.es)
    assert validate_all(adapted, master).errors == []


def test_summary_length_drift_is_a_warning():
    master, adapted = _master_with_ai(), _adapted()
    assert check_summary_length_drift(adapted, master, length_drift_pct=25) == []
    adapted.summary_text = adapted.summary_text * 2
    warnings = check_summary_length_drift(adapted, master, length_drift_pct=25)
    assert len(warnings) == 1 and "summary" in warnings[0].lower()


def test_adapt_docx_uses_rendered_title_for_header_and_file_name(monkeypatch, tmp_path):
    """The production (non-dry-run) path: the DOCX you actually send."""
    from docx import Document

    _run_adapt_dry(monkeypatch, tmp_path, archetype=RoleArchetype.ai_ml, dry_run=False)
    docx_files = list((tmp_path / "outputs").rglob("*.docx"))
    assert [f.name for f in docx_files] == ["Jamie Rivera CV - Audio Engineer.docx"]
    paragraphs = [p.text for p in Document(str(docx_files[0])).paragraphs]
    assert paragraphs[1] == "Audio Engineer"


def test_adapt_docx_file_name_follows_master_title_when_posting_has_none(monkeypatch, tmp_path):
    _run_adapt_dry(monkeypatch, tmp_path, archetype=RoleArchetype.sound_design, job_title="", dry_run=False)
    names = [f.name for f in (tmp_path / "outputs").rglob("*.docx")]
    assert names == ["Jamie Rivera CV - Senior Game Audio Programmer.docx"]


def test_banned_phrase_check_uses_a_leading_word_boundary():
    from src.schema import ContentPolicy
    from src.validator import check_banned_phrases

    adapted = _adapted()
    policy = ContentPolicy(banned_phrases=["ML Engineer", "AAA"])
    adapted.summary_text = "Worked with an HTML engineer on grade-A tooling."
    assert check_banned_phrases(adapted, policy) == []
    adapted.summary_text = "Senior ml engineers on AAAs and AAA-quality titles."
    assert len(check_banned_phrases(adapted, policy)) == 2


_WORDISH = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=5)
# Digits only: a letter prefix can itself spell the phrase ("aaa" + "AAA").
_DIGITS = st.text(alphabet="0123456789", min_size=1, max_size=5)


@given(phrase=st.sampled_from(BANNED), suffix=_WORDISH, prefix=_DIGITS)
def test_property_banned_phrase_matches_on_its_leading_word_boundary(phrase, suffix, prefix):
    """A banned phrase followed by any word characters ("AAAs", "Engineering")
    is caught; glued after other word characters ("HT"+"ML Engineer") it isn't."""
    from src.validator import find_banned_phrase

    assert find_banned_phrase(f"Worked on {phrase}{suffix} titles", [phrase]) == phrase
    assert find_banned_phrase(f"Worked on {prefix}{phrase} titles", [phrase]) is None


# ---------------------------------------------------------------------------
# Sanitizer / validator edge cases from review
# ---------------------------------------------------------------------------


def test_master_rejects_duplicate_items_within_a_category():
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    raw["technical_skills"]["scripting"] = ["Python", "C#", "Python"]
    with pytest.raises(ValidationError, match="Python"):
        MasterCV.model_validate(raw)


@pytest.mark.parametrize("items", [["Whisper"], ["Suno"], []])
def test_selectable_items_without_their_category_in_order_stay_hidden(items):
    """Omitting a selectable category from the order hides it, as the prompt
    promises; a game-audio CV must not grow a half-hidden AI inventory."""
    master, adapted = _master_with_ai(), _adapted()
    adapted.technical_skills_items_order["ai_audio"] = items  # order never lists ai_audio
    notes = _sanitize_skill_order(adapted, master)
    assert "ai_audio" not in adapted.technical_skills_order
    assert "ai_audio" not in adapted.technical_skills_items_order
    assert [n for n in notes if "ai_audio" in n] == [
        "Ignored items for selectable skill category 'ai_audio' — it's not in technical_skills_order"
    ]


def test_unknown_category_only_in_items_is_noted():
    master, adapted = _master_with_ai(), _adapted()
    adapted.technical_skills_items_order["made_up"] = ["Google Drive"]
    notes = _sanitize_skill_order(adapted, master)
    assert "made_up" not in adapted.technical_skills_items_order
    assert any("made_up" in n and "unknown" in n for n in notes)


def test_hidden_selectable_category_is_noted():
    master, adapted = _master_with_ai(), _adapted()
    adapted.technical_skills_order.append("ai_audio")  # listed, but no items
    notes = _sanitize_skill_order(adapted, master)
    assert "ai_audio" not in adapted.technical_skills_order
    assert any("ai_audio" in n for n in notes)


def test_validator_rejects_duplicate_categories_in_order():
    master, adapted = _master_with_ai(), _adapted()
    adapted.technical_skills_order.append("engines")
    assert any("engines" in e and "more than once" in e for e in check_no_fabricated_skills(adapted, master))


def test_validator_rejects_duplicate_credit_indices():
    from src.schema import SupplementalExperience

    sup = SupplementalExperience.model_validate({"credits": [{"title": "A"}, {"title": "B"}]})
    master, adapted = _master_with_ai(), _adapted()
    adapted.selected_credits_in_order = [1, 1]
    assert any("duplicate" in e for e in validate_all(adapted, master, supplemental=sup).errors)


_POOL = [f"item{i}" for i in range(12)]


@st.composite
def _master_and_model_output(draw):
    cats = draw(st.lists(st.sampled_from(["a", "b", "c", "d", "e"]), unique=True, min_size=1))
    skills = {c: draw(st.lists(st.sampled_from(_POOL), unique=True, max_size=6)) for c in cats}
    selectable = draw(st.lists(st.sampled_from(cats), unique=True))
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    raw["technical_skills"] = skills
    raw["selectable_skill_categories"] = selectable
    master = MasterCV.model_validate(raw)
    order = draw(st.lists(st.sampled_from([*cats, "junk"]), max_size=8))
    items = draw(st.dictionaries(st.sampled_from([*cats, "junk"]),
                                 st.lists(st.sampled_from([*_POOL, "fake"]), max_size=8)))
    return master, order, items


@_SLOW_INPUTS
@given(_master_and_model_output())
def test_property_sanitizer_output_is_valid_for_any_master(case):
    """For any master and any model output: the sanitized skills pass the
    validator, invent nothing, keep every non-selectable category, and never
    render a selectable category empty."""
    master, order, items = case
    adapted = _adapted()
    adapted.technical_skills_order = list(order)
    adapted.technical_skills_items_order = {k: list(v) for k, v in items.items()}

    _sanitize_skill_order(adapted, master)

    assert check_no_fabricated_skills(adapted, master) == []
    selectable = set(master.selectable_skill_categories)
    assert set(master.technical_skills) - selectable <= set(adapted.technical_skills_order)
    for cat in adapted.technical_skills_order:
        kept = adapted.technical_skills_items_order[cat]
        assert set(kept) <= set(master.technical_skills[cat])
        if cat in selectable:
            assert kept


# ---------------------------------------------------------------------------
# Wiring and silent-failure warnings
# ---------------------------------------------------------------------------


def test_adapt_cv_sanitizes_model_output_and_logs_it(monkeypatch):
    """Call site of the sanitizer: a model-injected skill never survives adapt_cv."""
    from src import cv_adapter

    payload = json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    payload["technical_skills_items_order"]["audio_middleware"] = ["Google Drive", "FMOD Studio", "Wwise"]
    monkeypatch.setattr(cv_adapter, "call_claude_json", lambda *a, **k: payload)
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    master = MasterCV.model_validate(raw)

    adapted = cv_adapter.adapt_cv(master, _parsed(RoleArchetype.implementation), jd_text="")

    assert "Google Drive" not in adapted.technical_skills_items_order["audio_middleware"]
    assert any("Google Drive" in line for line in adapted.diff_log)


def test_adapt_warns_when_supplemental_file_is_missing(monkeypatch, tmp_path):
    out = _run_adapt_dry(monkeypatch, tmp_path, archetype=RoleArchetype.sound_design)
    assert "none.json" in out and "not found" in out


def test_adapt_warns_when_ai_job_gets_no_ai_projects(monkeypatch, tmp_path):
    sup_path = tmp_path / "sup.json"
    sup_path.write_text(json.dumps(AI_PROJECTS), encoding="utf-8")
    out = _run_adapt_dry(monkeypatch, tmp_path, archetype=RoleArchetype.ai_ml, supplemental_path=sup_path)
    assert "no AI projects" in out


def test_adapt_warns_when_a_selected_ai_project_has_no_bullet_choice(monkeypatch, tmp_path):
    sup_path = tmp_path / "sup.json"
    sup_path.write_text(json.dumps(AI_PROJECTS), encoding="utf-8")
    adapted = _adapted()
    adapted.selected_ai_projects_in_order = [0, 1]
    adapted.ai_project_bullets = {1: 0}
    _run_adapt_dry(
        monkeypatch, tmp_path, archetype=RoleArchetype.ai_ml, supplemental_path=sup_path,
        adapted=adapted, dry_run=False,
    )
    log = next((tmp_path / "outputs").rglob("*.warnings.log")).read_text(encoding="utf-8")
    assert "No bullet chosen for AI project 'Tidepool Pipeline'" in log
    assert "Northwind Atlas" not in log
    # Miguel F3: one wording, shared with the diff_log the harness sees.
    from src.cv_adapter import missing_bullet_notes
    from src.schema import SupplementalExperience
    for note in missing_bullet_notes(adapted, SupplementalExperience.model_validate(AI_PROJECTS)):
        assert note in log


def test_adapt_warns_about_skill_rules_that_match_nothing(monkeypatch, tmp_path):
    # Miguel F2: a typo'd gate key fails open, so `adapt` must say so too.
    _run_adapt_dry(
        monkeypatch, tmp_path, archetype=RoleArchetype.sound_design, dry_run=False,
        config_extra={"content_policy": {"jd_gated_skills": {"Tensorflow": ["TensorFlow"]}}},
    )
    log = next((tmp_path / "outputs").rglob("*.warnings.log")).read_text(encoding="utf-8")
    assert "jd_gated_skills: 'Tensorflow'" in log


def test_ai_project_null_or_zero_year_renders_without_year():
    from src.renderer import render_markdown
    from src.schema import SupplementalExperience

    sup = SupplementalExperience.model_validate(
        {"ai_projects": [{"title": "X", "year": None}, {"title": "Y", "year": 0}]}
    )
    master, adapted = _master_with_ai(), _adapted()
    adapted.selected_ai_projects_in_order = [0, 1]
    md = render_markdown(master, adapted, supplemental=sup)
    assert "**X**\n" in md and "**Y**\n" in md
    assert "(0)" not in md and "(None)" not in md


def test_docx_ai_projects_precede_credits_and_keep_headers_with_bullets(tmp_path):
    from docx import Document

    from src.renderer import render_docx
    from src.schema import SupplementalExperience

    sup = SupplementalExperience.model_validate({**AI_PROJECTS, "credits": [{"title": "Some Credit"}]})
    master, adapted = _master_with_ai(), _adapted()
    adapted.selected_ai_projects_in_order = [0]
    adapted.selected_credits_in_order = [0]
    out = tmp_path / "cv.docx"
    render_docx(master, adapted, tmp_path / "missing.docx", out, supplemental=sup)
    paras = Document(str(out)).paragraphs
    texts = [p.text for p in paras]
    assert texts.index("SELECTED AI PROJECTS") < texts.index("SELECTED CREDITS")
    header = next(p for p in paras if p.text.startswith("Tidepool Pipeline"))
    assert header.paragraph_format.keep_with_next is True


# ---------------------------------------------------------------------------
# Reporting: drift-block scope and notices in warnings.log
# ---------------------------------------------------------------------------


def test_report_separates_rewrite_drift_from_summary_warnings():
    master, adapted = _master_with_ai(), _adapted()
    adapted.summary_text = adapted.summary_text + " Built 42 agents."
    report = validate_all(adapted, master)
    assert any("'42'" in w for w in report.warnings)
    assert report.rewrite_drift == []


def test_rewrite_drift_block_ignores_summary_warnings(monkeypatch, tmp_path):
    adapted = _adapted()
    adapted.summary_text = "Implementador con juegos de 1.000 millones de descargas."
    out = _run_adapt_dry(  # asserts exit code 0
        monkeypatch, tmp_path, archetype=RoleArchetype.sound_design, adapted=adapted,
        config_extra={"validator": {"rewrite_drift_block": True}},
    )
    assert "warning" in out


def test_silent_failure_notices_land_in_the_warnings_log(monkeypatch, tmp_path):
    _run_adapt_dry(
        monkeypatch, tmp_path, archetype=RoleArchetype.tools_pipeline, dry_run=False,
        job_title="Senior Audio ML Engineer", config_extra={"content_policy": {"banned_phrases": BANNED}},
    )
    logs = list((tmp_path / "outputs").rglob("*.warnings.log"))
    assert len(logs) == 1
    log = logs[0].read_text(encoding="utf-8")
    assert "Supplemental experience not found" in log
    assert "content policy ('ML Engineer')" in log


# ---------------------------------------------------------------------------
# Third-pass review follow-ups
# ---------------------------------------------------------------------------


def _with_rewrite(master_text: str | None, rewrite: str):
    """Fixture master/adapted with the first project bullet's original text
    optionally replaced, and a rewrite of it."""
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    raw["technical_skills"]["ai_audio"] = list(AI_ITEMS)
    raw["selectable_skill_categories"] = ["ai_audio"]
    adapted = _adapted()
    proj = adapted.experience_order[0].projects_in_order[0]
    rid = proj.responsibility_ids_in_order[0]
    if master_text is not None:
        first = raw["work_experience"][adapted.experience_order[0].company_index]["projects"][
            proj.project_index]["responsibilities"]
        idx = next(i for i, r in enumerate(MasterCV.model_validate(raw).work_experience[
            adapted.experience_order[0].company_index].projects[proj.project_index].responsibilities)
            if r.id == rid)
        first[idx] = master_text
    proj.responsibility_rewrites[rid] = rewrite
    return MasterCV.model_validate(raw), adapted, rid


def test_rewrite_keeping_its_original_years_claim_is_fine():
    master, adapted, _ = _with_rewrite(
        "Maintained the audio pipeline for 5 years in live service.",
        "For 5 years in live service, maintained the Wwise audio pipeline.",
    )
    assert not any("states time" in e for e in validate_all(adapted, master).errors)


def test_rewrite_may_not_borrow_the_summary_time_claim():
    master, adapted, rid = _with_rewrite(None, "Drew on 6 years shipping titles to own Wwise integration.")
    assert any(rid in e and "'6 years'" in e for e in validate_all(adapted, master).errors)


def test_duplicate_project_entry_is_an_error_and_every_rewrite_is_checked():
    """Dexter F7: a second entry for the same project must not hide the
    first entry's rewrite from the years gate."""
    from src.schema import ProjectAdaptation

    master, adapted, rid = _with_rewrite(None, "Over 2 years of production AI/ML work, owned Wwise.")
    entry = adapted.experience_order[0]
    entry.projects_in_order.append(
        ProjectAdaptation(
            project_index=entry.projects_in_order[0].project_index,
            responsibility_ids_in_order=[rid],
            responsibility_rewrites={rid: "Owned Wwise."},
        )
    )
    errors = validate_all(adapted, master).errors
    assert any("over 2 years" in e for e in errors)
    assert any("more than once" in e for e in errors)


def test_rewrite_drift_block_still_blocks_real_rewrite_drift(monkeypatch, tmp_path):
    """Miguel I1: the positive direction of the drift gate."""
    from typer.testing import CliRunner

    from src import cli

    master, adapted, _ = _with_rewrite(None, "Owned Wwise and FabricatedEngine integration for a shooter.")
    report = validate_all(adapted, master)
    assert report.rewrite_drift

    monkeypatch.setattr(cli, "_load_config", lambda: {
        "validator": {"rewrite_drift_block": True},
        "paths": {"master_cv": str(FIXTURES / "sample_master_cv.json"),
                  "supplemental_experience": str(tmp_path / "none.json"),
                  "outputs_dir": str(tmp_path / "outputs")},
    })
    monkeypatch.setattr(cli, "LLMClient", lambda **_: object())
    monkeypatch.setattr(cli, "parse_jd", lambda *a, **k: _parsed(RoleArchetype.implementation))
    monkeypatch.setattr(cli, "adapt_cv", lambda *a, **k: adapted)
    jd = tmp_path / "jd.txt"
    jd.write_text("x", encoding="utf-8")
    result = CliRunner().invoke(cli.app, ["adapt", "--jd", str(jd), "--company", "A", "--role", "B", "--dry-run"])
    assert result.exit_code == 3


@pytest.mark.parametrize("content", ["{ not json", '{"ai_projects": [{"no_title": 1}]}'])
def test_broken_supplemental_file_lands_in_the_warnings_log(monkeypatch, tmp_path, content):
    """Dexter F6 / Miguel I4: invalid JSON or a schema failure silently
    stripped every credit and AI project from the reviewed log."""
    sup = tmp_path / "sup.json"
    sup.write_text(content, encoding="utf-8")
    _run_adapt_dry(monkeypatch, tmp_path, archetype=RoleArchetype.ai_ml, dry_run=False, supplemental_path=sup)
    log = next((tmp_path / "outputs").rglob("*.warnings.log")).read_text(encoding="utf-8")
    assert "Supplemental experience" in log and "without credits or AI projects" in log


@pytest.mark.parametrize(
    "title",
    ["Machine\u2013Learning Engineer", "Machine\u2014Learning Engineer", "AI\u2010Engineer", "AI\u200bEngineer"],
)
def test_banned_phrase_survives_dashes_and_zero_width_characters(title):
    parsed = _parsed(RoleArchetype.tools_pipeline, job_title=title)
    assert _resolve_role_title(parsed, override=None, ai_title="Audio Engineer", banned=BANNED) is None


@pytest.mark.parametrize("text", ["Presented at AAAI.", "Built an AI-engineered crowd-chant pipeline."])
def test_known_over_match_of_leading_boundary_is_accepted(text):
    """Dexter F8, accepted knowingly: prefix matching also catches these.
    Pinned so loosening it is a deliberate decision."""
    from src.validator import find_banned_phrase

    assert find_banned_phrase(text, BANNED) is not None


def test_english_once_is_not_a_number():
    master, adapted = _summary("Once a composer, now an implementer.")
    assert check_summary_numbers_grounded(adapted, master) == []


@pytest.mark.parametrize(
    "content,encoding",
    [('["not", "an", "object"]', "utf-8"), ("{\"credits\": []}", "utf-16")],
)
def test_supplemental_loader_never_crashes(tmp_path, content, encoding):
    """Dexter follow-up 9: a top-level array or a non-UTF-8 file gives a
    notice, not a traceback."""
    from src.cli import _load_supplemental_experience

    path = tmp_path / "sup.json"
    path.write_text(content, encoding=encoding)
    sup, notice = _load_supplemental_experience(path)
    assert sup.credits == [] and sup.ai_projects == []
    assert notice and "without credits or AI projects" in notice


# ---------------------------------------------------------------------------
# Lock review follow-ups (Dexter 1-9, Miguel B1/B2 and follow-ups)
# ---------------------------------------------------------------------------

# A literal oracle: never derived from TIME_WORDS, so deleting a word from the
# module can't delete its test too (Miguel B1).
_LEXICON = [
    "year", "years", "yr", "yrs", "año", "años", "decade", "decades", "década",
    "décadas", "lustro", "lustros", "month", "months", "mes", "meses",
    "decenio", "decenios", "bienio", "trienio", "cuatrienio", "quinquenio", "sexenio",
    "decennium", "decennia", "biennium", "biennia",
    "yearlong", "multiyear", "decadelong", "yearly", "week", "weeks", "semana", "semanas",
    "semestre", "semestres", "trimestre", "trimestres", "fortnight",
]


@pytest.mark.parametrize("unit", _LEXICON)
def test_every_time_word_outside_the_lock_errors(unit):
    master, adapted = _summary(f"{LOCKED_EN} Wwise tools for 3 {unit}.")
    assert len(check_summary_time_words(adapted, master)) == 1


@pytest.mark.parametrize(
    "claim",
    [
        "Shipping production AI/ML pipelines since 2024.",  # Dexter 2
        "Game audio professional since 2011.",
        "Desde 2011 en audio.",
        "Active since the 2010s.",
        "Más de un decenio construyendo herramientas de IA.",  # Dexter 1
        "Plus 2 ye­ars of ML.",  # soft hyphen (Dexter 4)
        "Plus 2 ye​ars of ML.",  # zero-width space
    ],
)
def test_dates_and_disguised_time_words_are_errors(claim):
    master, adapted = _summary(f"{LOCKED_EN} {claim}")
    assert len(check_summary_time_words(adapted, master)) == 1


@given(st.integers(min_value=1990, max_value=2039))
def test_property_any_year_outside_the_lock_errors(year):
    master, adapted = _summary(f"{LOCKED_EN} Since {year}.")
    assert len(check_summary_time_words(adapted, master)) == 1


@pytest.mark.parametrize(
    "text",
    [
        LOCKED_EN.lower(),  # verbatim means case too (Miguel M12)
        LOCKED_EN.replace("PC, console", "console, PC"),  # reordered inside the lock
    ],
)
def test_near_verbatim_lock_is_an_error(text):
    master, adapted = _summary(text)
    assert len(check_summary_time_words(adapted, master)) == 1


def test_placeholder_is_replaced_by_the_locked_sentence(monkeypatch):
    """Miguel's suggestion: the model writes {{LOCKED}} and code substitutes
    the sentence, so it can't be copied almost-verbatim."""
    from src import cv_adapter

    payload = json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    payload["summary_text"] = "{{LOCKED}} I build Wwise tools."
    monkeypatch.setattr(cv_adapter, "call_claude_json", lambda *a, **k: payload)
    adapted = cv_adapter.adapt_cv(_master_with_ai(), _parsed(RoleArchetype.implementation), jd_text="")
    assert adapted.summary_text == LOCKED_EN + " I build Wwise tools."


def test_placeholder_without_a_lock_for_the_language_is_an_error():
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    del raw["professional_summary"]["locked_sentence"]["es"]
    master, adapted = MasterCV.model_validate(raw), _adapted()
    adapted.language = Language.es
    adapted.summary_text = "{{LOCKED}} Herramientas de Wwise."
    errors = check_summary_time_words(adapted, master)
    assert len(errors) == 1 and "{{LOCKED}}" in errors[0]


def test_missing_lock_branch_says_so():
    """Miguel M15: distinguish the missing-lock message from the stray-time one."""
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    del raw["professional_summary"]["locked_sentence"]["es"]
    master, adapted = MasterCV.model_validate(raw), _adapted()
    adapted.language = Language.es
    adapted.summary_text = "Implementador con 6 años de experiencia."
    assert "has no" in check_summary_time_words(adapted, master)[0]


def test_blank_lock_does_not_disable_detection():
    """Miguel M11: a blank lock must not turn removal into replace('', ' ')."""
    from src.time_words import time_phrases, without_locked

    assert time_phrases(without_locked("Plus 2 years of ML.", " ")) == ["2 years"]


@pytest.mark.parametrize(
    "locks",
    [
        {"en": LOCKED_EN, "es": LOCKED_ES.replace("6 años", "15 años")},  # Dexter 8
        {"en": LOCKED_EN.replace("6 years", "7 years")},  # contradicts years_of_experience = 6
    ],
)
def test_locks_must_agree_on_their_numbers(locks):
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    ps = raw["professional_summary"]
    ps["summary_text"] = ps["summary_text"].replace(LOCKED_EN, locks["en"])
    ps["locked_sentence"] = locks
    with pytest.raises(ValidationError, match="locked_sentence"):
        MasterCV.model_validate(raw)


def test_decomposed_accents_still_match_the_lock():
    import unicodedata

    master, adapted = _summary(unicodedata.normalize("NFD", LOCKED_ES) + " Wwise.", language=Language.es)
    assert check_summary_time_words(adapted, master) == []


def test_posting_title_stating_time_falls_back_to_master_title():
    """Dexter 7: the title under the name can't state experience length."""
    parsed = _parsed(RoleArchetype.sound_design, job_title="Senior Sound Designer (5+ years)")
    assert _resolve_role_title(parsed, override=None, ai_title="Audio Engineer") is None


@pytest.mark.parametrize(
    "original,rewrite,errors",
    [
        ("Maintained the pipeline for 5 years in live service.",
         "For 10 years in live service, maintained the pipeline.", 1),  # Miguel B2: number changed
        ("Maintained the pipeline for nearly 10 years in live service.",
         "Maintained the pipeline for over 10 years in live service.", 1),  # Dexter 5: qualifier
        ("Led the voice team for a year.", "Led the voice team for a year and a half.", 1),
        ("Led 2 years of voice production.", "Led 2 years of voice and 2 years of music production.", 1),
        ("Led 2 years of voice production.", "Dirigí 2 años de producción de voz.", 0),  # Dexter 6
        ("Led 2 years of voice production.", "Dirigí 3 años de producción de voz.", 1),
    ],
)
def test_rewrite_time_phrases_must_match_the_original(original, rewrite, errors):
    master, adapted, rid = _with_rewrite(original, rewrite)
    found = [e for e in validate_all(adapted, master).errors if rid in e and "states time" in e]
    assert len(found) == errors


def test_direct_responsibility_rewrites_are_time_checked():
    """Miguel: company-level (direct) rewrites go through the same gate."""
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    raw["work_experience"][0]["responsibilities"] = ["Owned the studio's audio pipeline."]
    master = MasterCV.model_validate(raw)
    adapted = _adapted()
    entry = adapted.experience_order[0]
    rid = master.work_experience[entry.company_index].responsibilities[0].id
    entry.direct_responsibility_ids_in_order = [rid]
    entry.direct_responsibility_rewrites = {rid: "Owned the studio's audio pipeline for 4 years."}
    assert any(rid in e and "states time" in e for e in validate_all(adapted, master).errors)


# ---------------------------------------------------------------------------
# Years computed from start dates ({years:<key>} placeholders)
# ---------------------------------------------------------------------------


def _ps(**overrides) -> dict:
    ps = {
        "experience_since": {"audio": 2011, "game_audio": 2017},
        "summary_text": "Over {years:audio} years of experience in audio production. Wwise expert.",
        "locked_sentence": {
            "en": "Over {years:audio} years of experience in audio production.",
            "es": "Más de {years:audio} años de experiencia en producción de audio.",
        },
    }
    ps.update(overrides)
    return ps


def test_years_placeholders_resolve_from_start_dates():
    from datetime import date

    from src.schema import ProfessionalSummary

    n = date.today().year - 2011
    ps = ProfessionalSummary.model_validate(_ps())
    assert ps.summary_text.startswith(f"Over {n} years of experience")
    assert ps.locked_sentence["en"] == f"Over {n} years of experience in audio production."
    assert ps.locked_sentence["es"].startswith(f"Más de {n} años")
    assert ps.years_of_experience == n  # derived from the earliest start year


def test_unknown_years_key_is_rejected():
    from src.schema import ProfessionalSummary

    with pytest.raises(ValidationError, match="ai_ml"):
        ProfessionalSummary.model_validate(_ps(summary_text="Over {years:ai_ml} years of ML."))


def test_locks_resolving_to_different_numbers_are_rejected():
    from src.schema import ProfessionalSummary

    bad = _ps()
    bad["locked_sentence"]["es"] = "Más de {years:game_audio} años de experiencia en producción de audio."
    with pytest.raises(ValidationError, match="locked_sentence"):
        ProfessionalSummary.model_validate(bad)

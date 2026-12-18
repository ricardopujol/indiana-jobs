"""Prescribed kills, part 7: regions mutmut cannot see (cli.adapt wiring, module-scope rules)."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest
from docx import Document
from typer.testing import CliRunner

from src import cli
from src.schema import AIJobRules, AdaptedCV, Language, RoleArchetype
from src.summary_guard import check_summary_numbers_grounded
from src.time_words import rewrite_time_keys
from src.validator import _proper_nouns, find_banned_phrase
from src.job_rules import jd_mentions
from tests.test_mortimer_kills import _adapted, _grounded, _master, _names, _parsed, _sum

FIXTURES = Path(__file__).parent / "fixtures"


# ------------------------------------------------------------- adapt harness
def _invoke(monkeypatch, tmp_path, *, config=None, archetype=RoleArchetype.implementation, adapted=None,
            parsed=None, args=(), dry_run=False, master_json=None, supplemental_json=None,
            parse_jd=None, adapt_cv=None):
    adapted = adapted or _adapted()
    master_path = tmp_path / "master.json"
    master_path.write_text(json.dumps(master_json) if master_json else
                           (FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"), encoding="utf-8")
    sup_path = tmp_path / "sup.json"
    if supplemental_json is not None:
        sup_path.write_text(json.dumps(supplemental_json), encoding="utf-8")
    cfg = {
        "ai_role_title": "Audio Engineer",
        "paths": {"master_cv": str(master_path), "supplemental_experience": str(sup_path),
                  "template": str(tmp_path / "no-template.docx"), "outputs_dir": str(tmp_path / "outputs")},
    }
    cfg.update(config or {})
    seen = {"parse": [], "adapt": []}

    def fake_parse(text, **kw):
        seen["parse"].append(kw)
        if parse_jd:
            return parse_jd(text, **kw)
        return parsed or _parsed(archetype)

    def fake_adapt(master, parsed_, **kw):
        seen["adapt"].append((parsed_, kw))
        return adapt_cv(master, parsed_, **kw) if adapt_cv else adapted

    monkeypatch.setattr(cli, "_load_config", lambda: cfg)
    monkeypatch.setattr(cli, "LLMClient", lambda **_: object())
    monkeypatch.setattr(cli, "parse_jd", fake_parse)
    monkeypatch.setattr(cli, "adapt_cv", fake_adapt)
    jd = tmp_path / "jd.txt"
    jd.write_text("jd text", encoding="utf-8")
    result = CliRunner().invoke(cli.app, ["adapt", "--jd", str(jd), "--company", "Acme", "--role", "ML",
                                          *(["--dry-run"] if dry_run else []), *args])
    return result, seen


def _log(tmp_path) -> str:
    p = next((tmp_path / "outputs").rglob("*.warnings.log"), None)   # no warnings, no log file
    return p.read_text(encoding="utf-8") if p else ""


def _flat(result) -> str:
    return " ".join(result.output.split())


def _drift_adapted(ratio_k_over_l):
    m = _master()
    a = _adapted()
    pe = a.experience_order[0].projects_in_order[0]
    rid = pe.responsibility_ids_in_order[0]
    orig = m.find_responsibility(rid).text
    pe.responsibility_rewrites = {rid: orig + "x" * int(round(len(orig) * ratio_k_over_l))}
    return a


# ------------------------------------------------------------------- tests
def test_output_folder_is_numbered_with_three_digits_and_the_next_number(monkeypatch, tmp_path):
    (tmp_path / "outputs" / "007 - Old - Role").mkdir(parents=True)
    result, _ = _invoke(monkeypatch, tmp_path)
    assert result.exit_code == 0, result.output
    assert (tmp_path / "outputs" / "008 - Acme - ML").is_dir()
    assert any((tmp_path / "outputs" / "008 - Acme - ML").glob("*.docx"))


def test_validation_errors_block_rendering_with_exit_code_3(monkeypatch, tmp_path):
    a = _adapted()
    a.experience_order[0].company_index = 99
    result, _ = _invoke(monkeypatch, tmp_path, adapted=a)
    assert result.exit_code == 3 and "Validation errors block rendering" in _flat(result)
    assert not list((tmp_path / "outputs").rglob("*.docx"))


def test_jd_parse_and_adapt_failures_exit_with_code_4(monkeypatch, tmp_path):
    def boom(*a, **k):
        raise ValueError("nope")
    result, _ = _invoke(monkeypatch, tmp_path, parse_jd=boom)
    assert result.exit_code == 4 and "JD parsing failed" in _flat(result)
    result, _ = _invoke(monkeypatch, tmp_path, adapt_cv=boom)
    assert result.exit_code == 4 and "CV adaptation failed" in _flat(result)


def test_language_override_is_validated_and_applied(monkeypatch, tmp_path):
    result, _ = _invoke(monkeypatch, tmp_path, args=("--language", "fr"))
    assert result.exit_code == 2 and "--language must be 'en' or 'es'" in _flat(result)
    result, seen = _invoke(monkeypatch, tmp_path, args=("--language", "es"), dry_run=True)
    assert result.exit_code == 0 and seen["adapt"][0][0].language == Language.es


def test_llm_settings_come_from_config_and_default_when_absent(monkeypatch, tmp_path):
    _, seen = _invoke(monkeypatch, tmp_path, dry_run=True,
                      config={"llm": {"temperature": 0.7, "max_tokens_jd_parser": 111, "max_tokens_cv_adapter": 222}})
    assert (seen["parse"][0]["temperature"], seen["parse"][0]["max_tokens"]) == (0.7, 111)
    assert (seen["adapt"][0][1]["temperature"], seen["adapt"][0][1]["max_tokens"]) == (0.7, 222)
    _, seen = _invoke(monkeypatch, tmp_path, dry_run=True)
    assert (seen["parse"][0]["temperature"], seen["parse"][0]["max_tokens"]) == (0.2, 2048)
    assert (seen["adapt"][0][1]["temperature"], seen["adapt"][0][1]["max_tokens"]) == (0.2, 8192)


def test_the_raw_posting_reaches_the_adapter(monkeypatch, tmp_path):
    _, seen = _invoke(monkeypatch, tmp_path, dry_run=True)
    assert seen["adapt"][0][1]["jd_text"] == "jd text"


def test_drift_default_is_25_percent_and_does_not_block(monkeypatch, tmp_path):
    a = _drift_adapted(0.255)      # between 25 % and 26 %
    result, _ = _invoke(monkeypatch, tmp_path, adapted=a)
    assert result.exit_code == 0, result.output       # rewrite_drift_block defaults to False
    assert "length drift" in _log(tmp_path)


def test_drift_threshold_from_config_reaches_the_validator(monkeypatch, tmp_path):
    a = _drift_adapted(0.5)
    result, _ = _invoke(monkeypatch, tmp_path, adapted=a, config={"validator": {"rewrite_drift_length_pct": 60}})
    assert result.exit_code == 0 and "length drift" not in _log(tmp_path)


def test_rewrite_drift_block_true_blocks_with_exit_3(monkeypatch, tmp_path):
    a = _drift_adapted(0.5)
    result, _ = _invoke(monkeypatch, tmp_path, adapted=a, config={"validator": {"rewrite_drift_block": True}})
    assert result.exit_code == 3 and "rewrite_drift_block=true" in _flat(result)


def test_ai_job_without_ai_projects_selected_is_noted_only_when_that_is_true(monkeypatch, tmp_path):
    sup = {"ai_projects": [{"title": "P", "bullets": ["b"]}]}
    a = _adapted()
    a.selected_ai_projects_in_order = []
    _invoke(monkeypatch, tmp_path, archetype=RoleArchetype.ai_ml, adapted=a, supplemental_json=sup)
    assert "selected no AI projects" in _log(tmp_path)
    t2 = tmp_path / "two"
    t2.mkdir()
    a = _adapted()
    a.selected_ai_projects_in_order = [0]
    a.ai_project_bullets = {0: 0}
    _invoke(monkeypatch, t2, archetype=RoleArchetype.ai_ml, adapted=a, supplemental_json=sup)
    assert "selected no AI projects" not in _log(t2)
    t3 = tmp_path / "three"
    t3.mkdir()
    _invoke(monkeypatch, t3, archetype=RoleArchetype.ai_ml, adapted=_adapted())      # no supplemental at all
    assert "selected no AI projects" not in _log(t3)


def test_a_skill_rule_naming_nothing_in_the_master_is_noted(monkeypatch, tmp_path):
    _invoke(monkeypatch, tmp_path, config={"content_policy": {"jd_gated_skills": {"Nope": ["x"]}}})
    assert "config.yaml skill rules name nothing in the master CV: jd_gated_skills: 'Nope'" in _log(tmp_path)


def test_music_link_only_for_composition_jobs_in_markdown_and_docx(monkeypatch, tmp_path):
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw["personal_info"]["links"]["portfolio"] = "https://p.example"
    # The music links come from config.yaml's rendering block (config.local.yaml in real use).
    links = {"rendering": {"music_links": {"Music": "https://m.example/music", "Music Reel": "https://v.example/r"}}}
    for arch, expect in ((RoleArchetype.composition, True), (RoleArchetype.implementation, False)):
        t = tmp_path / arch.value
        t.mkdir()
        result, _ = _invoke(monkeypatch, t, archetype=arch, master_json=raw, dry_run=True, config=links)
        assert ("Music Reel" in result.output) is expect
        t2 = tmp_path / (arch.value + "-docx")
        t2.mkdir()
        _invoke(monkeypatch, t2, archetype=arch, master_json=raw, config=links)
        docx = next((t2 / "outputs").rglob("*.docx"))
        text = "\n".join(p.text for p in Document(str(docx)).paragraphs)
        assert ("Music Reel" in text) is expect


def test_the_rendering_block_of_config_reaches_the_docx(monkeypatch, tmp_path):
    _invoke(monkeypatch, tmp_path, config={"rendering": {"body_size_pt": 9.0}})
    docx = next((tmp_path / "outputs").rglob("*.docx"))
    assert Document(str(docx)).styles["Normal"].font.size.pt == 9.0


def test_pdf_fit_notes_are_appended_to_the_warnings_log_not_overwritten(monkeypatch, tmp_path):
    from tests.test_page_fit import SELECTABLE, _adapted as pf_adapted, _fake_pdf

    calls = []

    def fake_docx_to_pdf(docx, target, **_):
        calls.append(target)
        Path(target).write_bytes(_fake_pdf(3 if len(calls) == 1 else 2))
        return Path(target)

    monkeypatch.setattr(cli, "find_soffice", lambda: Path("soffice"))
    monkeypatch.setattr(cli, "docx_to_pdf", fake_docx_to_pdf)
    adapted = pf_adapted(projects=(), credits=())
    adapted.technical_skills_order = [c for c in adapted.technical_skills_order if c not in SELECTABLE]
    for cat in SELECTABLE:
        del adapted.technical_skills_items_order[cat]
    result, _ = _invoke(monkeypatch, tmp_path, adapted=adapted, archetype=RoleArchetype.ai_ml, args=("--pdf",))
    assert result.exit_code == 0, result.output
    log = _log(tmp_path)
    assert "Supplemental experience not found" in log           # written first, by the validator report
    assert "Dropped soft skills that aren't mandatory to fit 2 pages" in log    # appended afterwards


# ------------------------------------------------------- module-scope rules
def test_ai_job_rules_default_project_cap_is_three():
    assert AIJobRules().max_projects == 3


def test_spanish_half_and_month_keys():
    assert rewrite_time_keys("cinco años y media") == Counter({"cinco years+half": 1})
    assert rewrite_time_keys("seis meses") == Counter({"seis months": 1})


def test_spanish_number_word_dos_is_checked():
    assert len(_grounded([], "Lideré dos equipos")) == 1


def test_a_semicolon_ends_the_clause_for_number_grounding():
    assert len(_grounded(["Unreal 5"], "I like Unreal; 5 is great")) == 1


def test_the_pronoun_I_is_always_a_known_name():
    m, a = _sum("When I code")
    m.professional_summary.summary_text = m.professional_summary.summary_text.replace("I treat", "We treat")
    from src.summary_guard import check_summary_proper_nouns
    assert check_summary_proper_nouns(a, m) == []


def test_a_newline_ends_the_sentence_for_name_checking():
    assert _names([], "Used x\nFoo tools") == []


def test_banned_phrase_matching_details():
    assert find_banned_phrase("AI﻿Engineer", ["AI Engineer"]) == "AI Engineer"
    assert find_banned_phrase("AI Engineer", ["AI—Engineer"]) == "AI—Engineer"
    assert _proper_nouns("Built Wwise") == {"Wwise"}


def test_a_term_followed_by_a_digit_is_not_a_mention():
    assert jd_mentions("We use TensorFlow2 daily", ["TensorFlow"]) is False
    assert jd_mentions("We use TensorFlow, daily", ["TensorFlow"]) is True

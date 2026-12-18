"""Prescribed kills for the surviving mutants of the resume-adapter release gate
(2026-10-03, develop 1c0c153).  Each test passes on the original code and fails
against the survivors named in the report."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from src import cv_adapter
from src.cv_adapter import (
    _apply_ai_job_rules, _build_user_message, _folded_for_job,
    _sanitize_categories, _sanitize_project_bullets, missing_bullet_notes,
)
from src.job_rules import jd_mentions
from src.page_fit import _trim_bullet, _trim_skill_category, fit_to_pages
from src.schema import (
    AdaptedCV, ContentPolicy, Language, Location, MasterCV, ParsedJD,
    RoleArchetype, SupplementalExperience, _slug,
)
from src.summary_guard import (
    check_summary_length_drift, check_summary_numbers_grounded,
    check_summary_proper_nouns, check_summary_time_words,
)
from src.time_words import (
    fill_locked, fold, numbers_in, rewrite_time_keys, time_phrases, without_locked,
)
from src.validator import (
    check_ai_project_indices, check_company_order_preserved,
    check_no_fabricated_companies, check_no_fabricated_skills,
    check_project_indices, check_responsibility_ids_exist,
    check_rewrite_preserves_facts, check_rewrite_time_claims,
    check_soft_skills_in_range, check_supplemental_credit_indices, validate_all,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _master() -> MasterCV:
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    return MasterCV.model_validate(raw)


def _adapted() -> AdaptedCV:
    return AdaptedCV.model_validate(
        json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    )


def _supp(credits=0, projects=0) -> SupplementalExperience:
    return SupplementalExperience.model_validate({
        "credits": [{"title": f"c{i}"} for i in range(credits)],
        "ai_projects": [{"title": f"p{i}", "bullets": ["b0", "b1"]} for i in range(projects)],
    })


def _parsed(arch=RoleArchetype.ai_ml) -> ParsedJD:
    return ParsedJD(job_title="T", role_archetype=arch, language=Language.en, raw_jd_hash="0" * 64)


# ----------------------------------------------------------------- job_rules
def test_jd_mentions_none_text_matches_nothing():
    assert jd_mentions(None, ["XXXX"]) is False


# ------------------------------------------------------------------ page_fit
def test_trim_bullet_with_no_experience_returns_none():
    a = _adapted()
    a.experience_order = []
    assert _trim_bullet(a) is None


def test_one_page_cv_gets_no_uncountable_note():
    r = fit_to_pages(_adapted(), _master(), lambda a: 1, max_pages=2)
    assert r.pages == 1 and r.notes == []


def test_trim_skill_category_tolerates_a_category_with_no_items_entry():
    m, a = _master(), _adapted()
    m.technical_skills.update({f"t{i}": ["x"] for i in range(4)})
    m.selectable_skill_categories = [f"t{i}" for i in range(4)]
    a.technical_skills_order += [f"t{i}" for i in range(4)]
    a.technical_skills_items_order.update({f"t{i}": ["x"] for i in range(3)})  # t3 has no entry
    assert _trim_skill_category(a, m) == "Dropped skill category t3"


# -------------------------------------------------------------------- schema
def test_skills_for_job_never_shows_a_hidden_folded_skill():
    m = _master()
    out = m.skills_for_job(hidden={"Python"}, folded={"Python": "engines"})
    assert "Python" not in out["engines"] and "Python" not in out["scripting"]


def test_skills_for_job_fold_into_a_hidden_category_is_dropped_not_a_keyerror():
    m = _master()
    out = m.skills_for_job(folded={"Lua": "spatial_audio"}, hidden_categories=["spatial_audio"])
    assert "spatial_audio" not in out and "Lua" not in out["scripting"]


def test_slug_trims_underscores_falls_back_to_x_and_caps_length():
    assert _slug("  ??Hello, World!! ") == "hello_world"
    assert _slug("???") == "x"
    assert len(_slug("a" * 70)) == 64


def test_location_display_mentions_a_distinct_origin_only():
    assert Location(city="A", country="B").display() == "A, B"
    assert Location(city="A", country="B", origin="B").display() == "A, B"
    assert Location(city="A", country="B", origin="C").display() == "A, B (originally C)"


def test_find_responsibility_finds_a_company_direct_responsibility():
    from src.schema import Responsibility

    m = _master()
    m.work_experience[0].responsibilities = [
        Responsibility(id="d_1", text="x"), Responsibility(id="d_2", text="y")]
    assert m.find_responsibility("d_2").text == "y"
    assert m.find_responsibility("nope") is None


# ---------------------------------------------------------------- time_words
def test_fold_straightens_curly_apostrophes():
    assert fold("don’t ‘x’") == "don't 'x'"


def test_time_word_first_in_text_has_no_preceding_token():
    assert time_phrases("Years of work") == ["years"]
    assert rewrite_time_keys("Years of work") == Counter({"years": 1})


def test_rewrite_time_keys_exact_values():
    assert rewrite_time_keys("10 years") == Counter({"10 years": 1})
    assert rewrite_time_keys("5 years at most") == Counter({"5 years": 1})
    assert rewrite_time_keys("over 5 years and a half of work") == Counter({"over 5 years+half": 1})
    assert rewrite_time_keys("2 years and 2 years") == Counter({"2 years": 2})


def test_curly_apostrophe_in_the_locked_sentence_still_matches():
    assert time_phrases(without_locked("It’s 6 years.", "It's 6 years.")) == []


def test_without_locked_leaves_a_single_space_per_removal():
    assert without_locked("A LOCK B", "LOCK") == "A   B"
    assert without_locked("A {{LOCKED}} B", "Six years.") == "A   B"


def test_fill_locked_ignores_a_missing_or_blank_lock():
    assert fill_locked("a {{LOCKED}}", None) == "a {{LOCKED}}"
    assert fill_locked("a {{LOCKED}}", "   ") == "a {{LOCKED}}"


def test_numbers_in_keeps_decimals():
    assert numbers_in("2.5 years, 10 yrs") == ["10", "2.5"]


# -------------------------------------------------------------- summary_guard
def _sum(text, source="summary_text", lang=Language.en):
    m, a = _master(), _adapted()
    a.chosen_summary_source, a.summary_text, a.language = source, text, lang
    return m, a


def test_length_drift_is_measured_against_a_variant_source():
    m, a = _sum("x" * 400, source="vr_audio")
    assert len(check_summary_length_drift(a, m)) == 1


def test_length_drift_threshold_and_message():
    m, a = _sum("")
    m.professional_summary.summary_text = "a" * 100
    for n, expect in ((110, 0), (125, 0), (126, 1), (150, 1)):
        a.summary_text = "a" * n
        assert len(check_summary_length_drift(a, m)) == expect, n
    out = check_summary_length_drift(a, m)  # n == 150
    assert "drift 50%" in out[0] and ">25%" in out[0]


def test_placeholder_with_a_lock_is_fine_and_no_lock_no_time_is_fine():
    m, a = _sum("{{LOCKED}} Wwise tools.")
    assert check_summary_time_words(a, m) == []
    m.professional_summary.locked_sentence = {}
    a.summary_text = "Wwise tools."
    assert check_summary_time_words(a, m) == []


def _grounded(highlights, text):
    m, a = _sum(text)
    m.professional_summary.highlights.extend(highlights)
    return check_summary_numbers_grounded(a, m)


def test_spanish_unit_aliases_ground_a_faithful_translation():
    assert _grounded(["Over 4 million downloads"], "Más de 4 millones descargas") == []


def test_number_ending_the_clause_is_grounded_by_a_two_word_clause():
    assert _grounded(["Unreal 5"], "Built in Unreal 5") == []
    assert _grounded(["Unreal 5"], "Unreal 5") == []


def test_number_followed_by_exactly_one_word_is_grounded():
    assert _grounded(["9 subagents"], "Shipped 9 subagents") == []


def test_number_at_clause_start_is_not_grounded_by_the_clause_end():
    assert len(_grounded(["Unreal 5"], "5 Unreal")) == 1


def test_ungrounded_number_after_other_words_is_warned():
    assert len(_grounded([], "Shipped 42 widgets")) == 1


def _names(highlights, text):
    m, a = _sum(text)
    m.professional_summary.highlights.extend(highlights)
    return check_summary_proper_nouns(a, m)


def test_every_unknown_name_is_reported_not_just_the_first_run():
    assert len(_names([], "Used Foo and Bar")) == 2


def test_possessive_of_a_known_name_is_known():
    assert _names(["LangChain"], "We use LangChain's tooling") == []


def test_curly_apostrophe_name_is_reported_whole():
    assert _names([], "Hello O’Brien") == ["Summary names 'O'Brien', which isn't in the CV data."]


# ----------------------------------------------------------------- validator
def test_folded_skill_listed_in_the_wrong_category_is_an_error():
    m, a = _master(), _adapted()
    a.folded_skills = {"Lua": "engines"}
    assert any("Folded skill" in e for e in check_no_fabricated_skills(a, m))


def test_unknown_category_does_not_hide_a_later_fabricated_skill():
    m, a = _master(), _adapted()
    items = {"ghost": ["x"], **a.technical_skills_items_order}
    items["scripting"] = ["Python", "C#", "Lua", "Fake"]
    a.technical_skills_items_order = items
    assert any("Fabricated skill" in e for e in check_no_fabricated_skills(a, m))


def test_index_equal_to_length_is_invalid_everywhere():
    m, a = _master(), _adapted()
    n = len(m.work_experience)
    a.experience_order[0].company_index = n
    assert check_no_fabricated_companies(a, m)
    assert check_project_indices(a, m) == []           # no IndexError
    assert check_responsibility_ids_exist(a, m) == []  # no IndexError
    a2 = _adapted()
    a2.experience_order[0].projects_in_order[0].project_index = len(m.work_experience[0].projects)
    assert any("project_index" in e for e in check_project_indices(a2, m))
    assert check_responsibility_ids_exist(a2, m) == []
    a3 = _adapted()
    a3.soft_skills_selected = [len(m.soft_skills)]
    assert check_soft_skills_in_range(a3, m)


def test_an_invalid_entry_does_not_stop_the_scan_of_later_entries():
    m = _master()
    a = _adapted()
    bad = a.experience_order[0].model_copy(deep=True)
    bad.company_index = 99
    a.experience_order.insert(0, bad)
    a.experience_order[1].projects_in_order[0].project_index = 9
    assert any("project_index 9" in e for e in check_project_indices(a, m))
    a = _adapted()
    a.experience_order.insert(0, bad)
    a.experience_order[1].direct_responsibility_ids_in_order = ["ghost_1"]
    assert any("ghost_1" in e for e in check_responsibility_ids_exist(a, m))
    a = _adapted()
    pe = a.experience_order[0].projects_in_order[0]
    bad_pe = pe.model_copy(deep=True)
    bad_pe.project_index = 9
    a.experience_order[0].projects_in_order = [bad_pe, pe]
    pe.responsibility_ids_in_order.append("ghost_2")
    assert any("ghost_2" in e for e in check_responsibility_ids_exist(a, m))


def test_unknown_ids_in_rewrites_and_direct_lists_are_errors():
    m = _master()
    a = _adapted()
    a.experience_order[0].projects_in_order[0].responsibility_rewrites = {"ghost_r": "text"}
    assert any("unknown responsibility id 'ghost_r'" in e for e in check_responsibility_ids_exist(a, m))
    a = _adapted()
    a.experience_order[0].direct_responsibility_ids_in_order = ["ghost_d"]
    assert any("'ghost_d' not found" in e for e in check_responsibility_ids_exist(a, m))
    a = _adapted()
    a.experience_order[0].direct_responsibility_rewrites = {"ghost_dr": "text"}
    assert any("'ghost_dr'" in e for e in check_responsibility_ids_exist(a, m))


def test_invalid_company_indices_are_ignored_by_the_order_check():
    m, a = _master(), _adapted()
    a.experience_order[0].company_index = len(m.work_experience)
    a.experience_order[1].company_index = 0
    assert check_company_order_preserved(a, m) == []


def test_credit_and_ai_project_index_bounds():
    a = _adapted()
    s = _supp(credits=2, projects=2)
    for idx, n_err in (([0], 0), ([1], 0), ([-1], 1), ([2], 1), ([0, 0], 1)):
        a.selected_credits_in_order = idx
        assert len(check_supplemental_credit_indices(a, s)) == n_err, idx
        a.selected_ai_projects_in_order = idx
        assert len(check_ai_project_indices(a, s)) == n_err, idx


def _rewrite_of_first_bullet(extra):
    m, a = _master(), _adapted()
    pe = a.experience_order[0].projects_in_order[0]
    rid = pe.responsibility_ids_in_order[0]
    orig = m.find_responsibility(rid).text
    pe.responsibility_rewrites = {rid: extra(orig)}
    return m, a, rid, orig


def test_rewrite_introducing_a_year_warns_with_the_whole_year():
    m, a, rid, _ = _rewrite_of_first_bullet(lambda o: o + " in 2019")
    assert any("year '2019'" in w for w in check_rewrite_preserves_facts(a, m))


def test_rewrite_may_reuse_a_company_metric_value():
    m, a, rid, _ = _rewrite_of_first_bullet(lambda o: o + " (70% fewer)")
    assert not any("70%" in w for w in check_rewrite_preserves_facts(a, m))


def test_rewrite_length_drift_threshold_and_message():
    m, a, rid, orig = _rewrite_of_first_bullet(lambda o: o)
    pe = a.experience_order[0].projects_in_order[0]
    L = len(orig)
    for k, expect in ((L // 10, 0), (L // 4, 0), (L // 2, 1)):
        pe.responsibility_rewrites = {rid: orig + "x" * k}
        got = [w for w in check_rewrite_preserves_facts(a, m) if "length drift" in w]
        assert len(got) == expect, k
    assert f"drift {int((L // 2) / L * 100)}%" in got[0]


def test_rewrite_default_threshold_is_25_percent():
    m, a, rid, orig = _rewrite_of_first_bullet(lambda o: o)
    pe = a.experience_order[0].projects_in_order[0]
    L = len(orig)
    k = int(L * 0.26) + 1  # just over 26 %
    pe.responsibility_rewrites = {rid: orig + "x" * k}
    assert any("length drift" in w for w in check_rewrite_preserves_facts(a, m))


def test_validate_all_threads_length_drift_pct_to_both_drift_checks():
    m, a, rid, orig = _rewrite_of_first_bullet(lambda o: o + "x" * (len(o) // 2))
    base = m.professional_summary.summary_text
    a.summary_text = base + "x" * (len(base) // 2)
    loose = validate_all(a, m, length_drift_pct=60)
    assert not any("length drift" in w.lower() for w in loose.warnings)
    tight = validate_all(a, m, length_drift_pct=10)
    assert sum("length drift" in w.lower() for w in tight.warnings) == 2


def test_validate_all_passes_supplemental_to_the_summary_checks():
    m, a = _sum("Shipped 9 subagents with Suno")
    s = SupplementalExperience.model_validate({"ai_projects": [
        {"title": "Suno", "bullets": ["Orchestrated 9 subagents"]}]})
    w = validate_all(a, m, supplemental=s).warnings
    assert not any("'9'" in x or "Suno" in x for x in w)


def test_rewrite_time_claims_tolerates_company_index_equal_to_length():
    m, a = _master(), _adapted()
    a.experience_order[0].company_index = len(m.work_experience)
    a.experience_order[0].direct_responsibility_rewrites = {"x": "text"}
    assert check_rewrite_time_claims(a, m) == []


# ---------------------------------------------------------------- cv_adapter
def test_user_message_carries_all_four_sections_as_indented_utf8_json():
    m = _master()
    m.professional_summary.summary_text = "Diseñé audio"
    s = _supp(projects=1)
    p = ContentPolicy(banned_phrases=["AAA"])
    msg = _build_user_message(m, _parsed(), p, s)
    heads = ["## PARSED_JD", "## MASTER_CV", "## CONTENT_POLICY", "## SUPPLEMENTAL_EXPERIENCE"]
    pos = [msg.index(h) for h in heads]
    assert pos == sorted(pos)
    sections = {}
    for h, nxt in zip(heads, heads[1:] + [None]):
        body = msg.split(h + "\n", 1)[1]
        body = body.split("\n\n" + nxt, 1)[0] if nxt else body
        sections[h] = body
    assert json.loads(sections["## PARSED_JD"]) == _parsed().model_dump(mode="json")
    assert json.loads(sections["## MASTER_CV"]) == m.model_dump(mode="json")
    assert json.loads(sections["## CONTENT_POLICY"]) == {"banned_phrases": ["AAA"]}
    assert json.loads(sections["## SUPPLEMENTAL_EXPERIENCE"]) == s.model_dump(mode="json")
    assert '\n  "' in sections["## MASTER_CV"] and "Diseñé" in msg


def test_adapt_cv_passes_prompt_and_sampling_settings_to_the_model(monkeypatch):
    seen = {}

    def fake(**kw):
        seen.update(kw)
        return _adapted().model_dump(mode="json")

    monkeypatch.setattr(cv_adapter, "call_claude_json", fake)
    sentinel = object()
    cv_adapter.adapt_cv(_master(), _parsed(RoleArchetype.implementation), jd_text="x", client=sentinel)
    assert seen["system"] == cv_adapter._load_system_prompt() and seen["system"]
    assert (seen["max_tokens"], seen["temperature"]) == (8192, 0.2)
    assert seen["client"] is sentinel and seen["label"] == "cv_adapter"
    assert "## MASTER_CV" in seen["prompt"]


def test_ai_job_keeps_the_sanitizer_notes_alongside_the_ai_rule_notes(monkeypatch):
    raw = _adapted().model_dump(mode="json")
    raw["technical_skills_items_order"]["scripting"] = ["Python", "C#", "Lua", "Fabricated"]
    raw["diff_log"] = []
    monkeypatch.setattr(cv_adapter, "call_claude_json", lambda **kw: raw)
    p = ContentPolicy.model_validate({"ai_jobs": {"never_in_top_3": ["scripting"]}})
    out = cv_adapter.adapt_cv(_master(), _parsed(), policy=p, jd_text="x")
    assert any("Removed non-master skill" in n for n in out.diff_log)
    assert any("out of the top 3" in n for n in out.diff_log)


def test_ai_rules_notes_only_when_something_moved_or_was_capped():
    a = _adapted()
    a.technical_skills_order = ["scripting", "engines"]
    a.technical_skills_items_order = {c: a.technical_skills_items_order[c] for c in a.technical_skills_order}
    p = ContentPolicy.model_validate({"ai_jobs": {"never_in_top_3": ["engines"], "max_projects": 2}})
    a.selected_ai_projects_in_order = [0, 1]
    # engines can't leave the top 3 (fewer than 3 other categories); exactly max projects
    assert _apply_ai_job_rules(a, p) == []


def test_sanitizer_does_not_note_non_selectable_omitted_categories():
    m, a = _master(), _adapted()
    a.technical_skills_order = ["scripting"]
    notes = []
    _sanitize_categories(a, m, set(m.selectable_skill_categories), notes)
    assert notes == []


def test_fold_rules_need_both_a_master_item_and_a_master_category():
    m = _master()
    p = ContentPolicy.model_validate({"ai_jobs": {"fold_skills": {
        "Ghost": "engines", "Lua": "NoSuchCat", "Python": "engines"}}})
    assert _folded_for_job(m, _parsed(), p) == {"Python": "engines"}


def test_bullet_choice_bounds_and_ignored_note():
    s = _supp(projects=2)
    a = _adapted()
    a.selected_ai_projects_in_order = [0, 2]       # 2 == len(projects)
    a.ai_project_bullets = {0: 2, 2: 0}            # bullet 2 == len(bullets)
    notes = _sanitize_project_bullets(a, s)
    assert a.ai_project_bullets == {}
    assert any("Ignored AI project bullet choices for project(s) 0, 2" in n for n in notes)
    a.selected_ai_projects_in_order = [0, 2]
    assert missing_bullet_notes(a, s) == ["No bullet chosen for AI project 'p0'; it shows its first bullet"]

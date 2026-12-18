"""Prescribed kills, part 2 (found by executing part 1 against the survivors)."""

from __future__ import annotations

from src.cv_adapter import _build_user_message
from src.schema import ContentPolicy, SupplementalExperience
from src.summary_guard import check_summary_length_drift
from src.validator import check_banned_phrases, check_rewrite_preserves_facts, validate_all
from tests.test_mortimer_kills import (
    _adapted, _grounded, _master, _names, _parsed, _rewrite_of_first_bullet, _sum,
)


def test_banned_phrase_in_a_company_direct_rewrite_is_flagged():
    a = _adapted()
    a.experience_order[0].direct_responsibility_rewrites = {"d_1": "Worked on an AAA title."}
    errors = check_banned_phrases(a, ContentPolicy(banned_phrases=["AAA"]))
    assert errors == ["Banned phrase 'AAA' found in rewrite of 'd_1'."]


def test_one_grounded_number_does_not_hide_a_later_ungrounded_one():
    assert len(_grounded(["9 subagents"], "Shipped 9 subagents and 42 widgets")) == 1


def test_one_known_name_does_not_hide_a_later_unknown_one():
    assert len(_names(["LangChain"], "Use LangChain with Foo")) == 1


def test_a_null_field_in_the_cv_data_is_not_a_known_name():
    assert len(_names([], "Built it with None")) == 1


def test_length_drift_percentage_is_not_rescaled():
    m, a = _sum("")
    m.professional_summary.summary_text = "a" * 100
    a.summary_text = "a" * 300
    assert "drift 200%" in check_summary_length_drift(a, m)[0]


def test_rewrite_length_drift_percentage_is_not_rescaled_and_default_is_25():
    m, a, rid, orig = _rewrite_of_first_bullet(lambda o: o)
    m.find_responsibility(rid).text = "word " * 20             # 100 characters
    pe = a.experience_order[0].projects_in_order[0]
    pe.responsibility_rewrites = {rid: "word " * 20 + "x" * 26}  # 26 % longer
    assert any("drift 26%" in w for w in check_rewrite_preserves_facts(a, m))
    assert any("drift 26%" in w for w in validate_all(a, m).warnings)  # validate_all's default too
    pe.responsibility_rewrites = {rid: "word " * 20 + "x" * 200}       # 200 % longer
    assert any("drift 200%" in w for w in check_rewrite_preserves_facts(a, m))


def test_rewrite_may_reuse_company_and_project_metric_values():
    m, a, rid, orig = _rewrite_of_first_bullet(lambda o: o + " (77% and 88%)")
    m.work_experience[0].metrics = {"a": "77%"}
    m.work_experience[0].projects[0].metrics = {"b": "88%"}
    assert not any("77%" in w or "88%" in w for w in check_rewrite_preserves_facts(a, m))


def test_every_prompt_section_is_two_space_indented_unescaped_json():
    m = _master()
    p = _parsed()
    p.job_title = "Diseñador"
    s = SupplementalExperience.model_validate({"ai_projects": [{"title": "Diseño", "bullets": ["b"]}]})
    pol = ContentPolicy(banned_phrases=["señor"])
    msg = _build_user_message(m, p, pol, s)
    for head in ("## PARSED_JD", "## MASTER_CV", "## CONTENT_POLICY", "## SUPPLEMENTAL_EXPERIENCE"):
        assert msg.split(head + "\n", 1)[1].startswith('{\n  "'), head
    assert "\\u00" not in msg
    assert "Diseñador" in msg and "Diseño" in msg and "señor" in msg

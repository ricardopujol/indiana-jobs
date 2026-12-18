"""The ai_automation rules as config.yaml states them (design round 7, and
the owner's answers of 2026-11-07)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from src.schema import ContentPolicy

CONFIG = yaml.safe_load((Path(__file__).parent.parent / "config.yaml").read_text(encoding="utf-8"))
RULES = ContentPolicy.model_validate(CONFIG["content_policy"]).ai_automation_jobs
ITEMS = [i for g in RULES.skill_groups for i in g.items]


def test_title_and_project_count():
    assert CONFIG["ai_automation_role_title"] == "AI Automation Specialist"
    assert RULES.max_projects == 6


def test_groups_follow_the_design_order():
    assert [g.label["en"] for g in RULES.skill_groups] == [
        "AI & Agents", "Automation & Integration", "Data & Infrastructure", "Testing & Quality", "Domain"]


def test_no_mcp_claims_and_one_python_label():
    assert not any(re.search(r"\bMCP\b", i) for i in ITEMS)
    assert [i for i in ITEMS if i.lower().startswith("python")] == ["Python (AI-assisted)"]


def test_more_projects_links_live_in_the_private_local_config():
    # Q2 (2026-11-07): one link, labelled "Tools & projects"; no GitHub for now. The URL is the owner's own
    # page, so it is set in config.local.yaml (the example shows the shape).
    assert RULES.more_projects_links == {}
    local = yaml.safe_load((Path(__file__).parent.parent / "config.local.example.yaml").read_text(encoding="utf-8"))
    assert list(local["content_policy"]["ai_automation_jobs"]["more_projects_links"]) == ["Tools & projects"]


def test_only_webhooks_of_the_four_unconfirmed_skills_is_expected():
    # Q1 (2026-11-07): REST APIs, FMOD and Unreal are dropped; Webhooks goes in
    # Automation & integration. It was pending until the data task added it to
    # master_cv.json (2026-11-07), so nothing is pending now.
    lowered = [i.lower() for i in ITEMS]
    assert not any("rest api" in i or "fmod" in i or "unreal" in i for i in lowered)
    auto = next(g for g in RULES.skill_groups if g.key == "automation_and_integration")
    assert "Webhooks" in auto.items
    assert RULES.pending_skills == []
    domain = next(g for g in RULES.skill_groups if g.key == "domain")
    assert domain.items == ["Sound Design", "Music Composition", "Wwise", "Unity", "REAPER ReaScript (Lua, Python)"]


def test_claude_api_always_shows_on_automation_cvs_but_stays_gated_elsewhere():
    # Q3 (2026-11-07)
    assert RULES.always_show_skills == ["Claude API (Anthropic SDK)"]
    assert "Claude API (Anthropic SDK)" in ITEMS

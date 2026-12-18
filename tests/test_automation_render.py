"""Rendering an ai_automation CV: group labels, 2 bullets per project, the
"More projects" line and past jobs cut to their transferable bullets."""

from __future__ import annotations

import pytest
from docx import Document

from src.renderer import RenderConfig, render_docx, render_markdown
from src.schema import ExperienceAdaptation, Language, RoleArchetype
from tests.test_automation_mode import AUTO_VARIANT, SUPP, TRANSFERABLE, _adapted, _master
from tests.test_mortimer_kills5 import _check_golden, _parts


def _auto():
    adapted = _adapted(
        chosen_summary_source="ai_automation", summary_text=AUTO_VARIANT,
        experience_order=[ExperienceAdaptation(company_index=0).model_dump(),
                          ExperienceAdaptation(company_index=1).model_dump()],
        transferable_companies=[0, 1],
        skill_groups={"ai_and_agents": ["Prompt Engineering", "RAG (Hybrid FTS + Vector, RRF)"], "domain": ["Wwise", "Unity"]},
        skill_labels={"ai_and_agents": "AI & Agents", "domain": "Domain"},
        technical_skills_order=["ai_and_agents", "domain"],
        technical_skills_items_order={"ai_and_agents": ["RAG (Hybrid FTS + Vector, RRF)", "Prompt Engineering"], "domain": ["Wwise"]},
        selected_ai_projects_in_order=[2, 0, 3],
        ai_project_bullet_lists={"2": [2, 0], "0": [1, 0], "3": [0]},
        more_projects=[1, 4, 5, 6, 7],
        more_projects_links={"Portfolio": "https://p.example/", "GitHub": "https://github.com/x"},
    )
    return _master(), adapted


def test_markdown_shows_the_automation_sections():
    master, adapted = _auto()
    md = render_markdown(master, adapted, role_title="AI Automation Specialist", supplemental=SUPP)
    assert "- **AI & AGENTS:** RAG (Hybrid FTS + Vector, RRF) · Prompt Engineering" in md
    assert "- **DOMAIN:** Wwise" in md
    section = md[md.index("## Selected AI Projects"):]
    assert section.index("Built part 2 of project 2.") < section.index("Built part 0 of project 2.")
    assert "— Built part 1 of project 0.\n— Built part 0 of project 0." in section
    assert ("**More projects:** Project 1 · Project 4 · Project 5 · Project 6 · Project 7 · "
            "[Portfolio](https://p.example/) · [GitHub](https://github.com/x)") in section
    for bullet in TRANSFERABLE[0] + TRANSFERABLE[1]:
        assert f"— {bullet}" in md
    assert "Stormcaller" not in md and "Tideglass" not in md


def test_spanish_labels():
    master, adapted = _auto()
    adapted.language = Language.es
    adapted.skill_labels = {"ai_and_agents": "IA y agentes", "domain": "Dominio"}
    md = render_markdown(master, adapted, supplemental=SUPP)
    assert "**Más proyectos:**" in md and "- **IA Y AGENTES:**" in md


def test_more_projects_line_without_selected_projects_still_gets_the_heading():
    master, adapted = _auto()
    adapted.selected_ai_projects_in_order, adapted.ai_project_bullet_lists = [], {}
    md = render_markdown(master, adapted, supplemental=SUPP)
    assert md.index("## Selected AI Projects") < md.index("**More projects:**")


def test_docx_more_projects_links_are_hyperlinks(tmp_path):
    master, adapted = _auto()
    out = tmp_path / "cv.docx"
    render_docx(master, adapted, tmp_path / "missing.docx", out, supplemental=SUPP)
    text = "\n".join(p.text for p in Document(str(out)).paragraphs)
    assert "More projects: Project 1 · Project 4" in text
    _, rels = _parts(out)  # the link labels live in w:hyperlink runs; their targets in the rels part
    assert "https://p.example/" in rels and "https://github.com/x" in rels


def test_automation_jobs_use_the_tighter_ai_rhythm():
    cfg = RenderConfig.from_dict({"ai_job_overrides": {"body_size_pt": 9.0}})
    assert cfg.for_job(RoleArchetype.ai_automation).body_size_pt == 9.0


def test_markdown_golden():
    master, adapted = _auto()
    _check_golden("automation_en.md", render_markdown(master, adapted, role_title="AI Automation Specialist", supplemental=SUPP))


def test_docx_golden(tmp_path):
    master, adapted = _auto()
    out = tmp_path / "cv.docx"
    render_docx(master, adapted, tmp_path / "missing.docx", out, role_title="AI Automation Specialist", supplemental=SUPP)
    doc_xml, rels = _parts(out)
    _check_golden("automation_en.document.xml", doc_xml)
    _check_golden("automation_en.rels.xml", rels)


# ---- the real config's link, end to end (Miguel I3) --------------------------


def _with_real_config_link(tmp_path):
    from pathlib import Path

    import yaml

    from src.schema import ContentPolicy
    from src import automation_mode

    from src.sources import merge_config

    root = Path(__file__).parent.parent
    # config.yaml with the made-up config.local.example.yaml laid over it (the real local file is private).
    config = merge_config(yaml.safe_load((root / "config.yaml").read_text(encoding="utf-8")),
                          yaml.safe_load((root / "config.local.example.yaml").read_text(encoding="utf-8")))
    rules = ContentPolicy.model_validate(config["content_policy"]).ai_automation_jobs
    master, adapted = _auto()
    adapted.more_projects_links = {}
    adapted.project_picks = []
    automation_mode.apply_rules(adapted, master, SUPP, rules, automation_mode.skill_view(master, rules))
    return master, adapted


def test_the_real_configs_link_renders_in_markdown(tmp_path):
    master, adapted = _with_real_config_link(tmp_path)
    md = render_markdown(master, adapted, supplemental=SUPP)
    last = next(line for line in md.splitlines() if line.startswith("**More projects:**"))
    assert last.endswith(" · [Tools & projects](https://jamie-rivera.example.com/tools)")
    assert "p.example" not in md and "github.com" not in md


def test_the_real_configs_link_is_the_only_extra_hyperlink_in_the_docx(tmp_path):
    master, adapted = _with_real_config_link(tmp_path)
    out = tmp_path / "cv.docx"
    render_docx(master, adapted, tmp_path / "missing.docx", out, supplemental=SUPP)
    _, rels = _parts(out)
    assert rels.count("https://jamie-rivera.example.com/tools") == 1
    assert "p.example" not in rels and "github.com" not in rels

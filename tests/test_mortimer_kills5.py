"""Prescribed kills, part 5: the renderer.

Logic helpers get direct unit tests; the composed CV and the DOCX XML (document
part + relationships part) get golden snapshots built from one deliberately rich
scenario in which every optional branch of ``_compose`` is exercised.  Goldens
are written when ``MORTIMER_GEN_GOLDEN=1`` and MUST be reviewed by a human before
being checked in: a snapshot pins what the code does today, bugs included.
"""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.shared import Inches

from src.renderer import (
    RenderConfig, _classify_certification, _format_dates_short, _format_year_range,
    _labels_for, _pretty_link_label, _split_paren, ensure_default_template,
    render_docx, render_markdown,
)
from src.schema import AdaptedCV, Language, MasterCV, RoleArchetype, SupplementalExperience

FIXTURES = Path(__file__).parent / "fixtures"
GOLDEN = Path(__file__).parent / "golden"


# ------------------------------------------------------------ unit: helpers
@pytest.mark.parametrize("start,end,current,expected", [
    ("2020-11", "2026-02", False, "Nov 2020 — Feb 2026"),
    ("2020-01", None, True, "Jan 2020 — Present"),
    ("2019", "2021", False, "2019 — 2021"),
    ("2019-12", None, False, "Dec 2019"),
    (None, "2021-06", False, "Jun 2021"),
    (None, None, False, ""),
    ("Spring 2020", "2020-13", False, "Spring 2020 — 13 2020"),
    ("2020-02", "2020-03", True, "Feb 2020 — Present"),
])
def test_format_dates_short(start, end, current, expected):
    assert _format_dates_short(start, end, current) == expected


def test_every_month_name():
    names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    for i, n in enumerate(names, start=1):
        assert _format_dates_short(f"2020-{i:02d}", None, False) == f"{n} 2020"


@pytest.mark.parametrize("start,end,expected", [
    (2014, 2018, "2014–18"), (1999, 2003, "1999–2003"), (2014, None, "2014"),
    (None, 2018, "2018"), (None, None, ""), (2014, 2014, "2014"),
])
def test_format_year_range(start, end, expected):
    assert _format_year_range(start, end) == expected


@pytest.mark.parametrize("name,expected", [
    ("Diploma in Game Audio", ("Game Audio", "Diploma", None)),
    ("DIPLOMA IN Game Audio", ("Game Audio", "Diploma", None)),
    ("Diploma de Audio Digital", ("Audio Digital", "Diploma", None)),
    ("DIPLOMA DE Audio", ("Audio", "Diploma", None)),
    ("Pro Tools Certified Professional", ("Pro Tools", "Certification", "Certified Professional")),
    ("Wwise - certified  professional (2020)", ("Wwise", "Certification", "certified  professional (2020)")),
    ("Certified Professional", ("Certified Professional", "Certification", "Certified Professional")),
    ("  Plain Cert  ", ("Plain Cert", "Certification", None)),
])
def test_classify_certification(name, expected):
    assert _classify_certification(name) == expected


def test_split_paren():
    assert _split_paren("Pro Tools (Certified Professional)") == [
        ("Pro Tools", False), (" (Certified Professional)", True)]
    assert _split_paren("Plain") == [("Plain", False)]
    assert _split_paren("A (b) c") == [("A (b) c", False)]


def test_pretty_link_label_and_labels():
    assert _pretty_link_label("LinkedIn") == "LinkedIn"
    assert _pretty_link_label("github") == "GitHub"
    assert _pretty_link_label("URL") == "Website"
    assert _pretty_link_label("portfolio") == "Portfolio"
    assert _pretty_link_label("x") == "X"
    assert _labels_for("zz") == _labels_for("en") and _labels_for("es") != _labels_for("en")


def test_render_config_for_job_applies_overrides_on_ai_jobs_only():
    cfg = RenderConfig.from_dict({"body_size_pt": 10.0, "ai_job_overrides": {"body_size_pt": 9.0}})
    assert cfg.for_job(RoleArchetype.ai_ml).body_size_pt == 9.0
    assert cfg.for_job(RoleArchetype.implementation).body_size_pt == 10.0
    assert cfg.for_job(None) is cfg
    assert RenderConfig.from_dict({}).for_job(RoleArchetype.ai_ml).body_size_pt == RenderConfig().body_size_pt
    assert RenderConfig.from_dict(None) == RenderConfig()
    with pytest.raises(ValueError, match="can't nest"):
        RenderConfig.from_dict({"ai_job_overrides": {"ai_job_overrides": {}}})
    c = RenderConfig(page_width=8.5, margin_left=0.7, margin_right=0.6)
    assert c.content_width_inches == pytest.approx(7.2)


def test_ensure_default_template(tmp_path):
    p = tmp_path / "a" / "b" / "default.docx"          # two missing levels
    ensure_default_template(p)
    doc = Document(str(p))
    s = doc.sections[0]
    assert (s.top_margin, s.bottom_margin) == (Inches(0.6), Inches(0.6))
    assert (s.left_margin, s.right_margin) == (Inches(0.7), Inches(0.7))
    assert doc.styles["Normal"].font.name == "IBM Plex Sans"
    assert doc.styles["Normal"].font.size.pt == 10.0
    p.write_bytes(b"keep me")
    ensure_default_template(p)
    assert p.read_bytes() == b"keep me"
    existing = tmp_path / "exists"                      # parent already there
    existing.mkdir()
    ensure_default_template(existing / "t.docx")
    assert (existing / "t.docx").exists()


# --------------------------------------------------------- rich scenario
def _rich():
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    raw["personal_info"]["links"] = {
        "email": "jamie@example.com", "portfolio": "https://p.example/x",
        "github": "https://github.com/x", "linkedin": "https://linkedin.com/in/x", "empty": "",
        "contact": "mailto:z@example.com", "blog": "https://u@blog.example",
    }
    raw["personal_info"]["location"]["origin"] = "Lima"
    raw["technical_skills"]["scripting"].append("Pro Tools (Certified Professional)")
    raw["work_experience"][0]["projects"][0]["roles"] = ["Audio Programmer", "Tech Lead"]
    raw["work_experience"][0]["projects"][0]["highlights"] = ["Alpha.", "..Beta", "Needs MAX."]
    raw["work_experience"].append({
        "company": "Acme Audio", "role": "Lead", "start_date": "2017", "end_date": "2019-03",
        "location": "Lima, PE", "responsibilities": ["Did A.", "Did B."],
    })
    raw["education"] += [
        {"institution": "Berklee", "dates": "2010 - 2011", "honors": ["Cum laude", "Dean's list"]},
        {"institution": "MIT", "degree": "MS", "start_year": 2000, "end_year": 2002, "notes": "Thesis on reverb."},
        {"institution": "X Univ", "location": "Quito", "start_year": 2012, "end_year": 2012},
        {"institution": "Long Univ", "degree": "PhD", "start_year": 2001, "end_year": 2013},
    ]
    raw["certifications"] += [
        {"name": "Pro Tools Certified Professional", "institution": "Avid MAX.", "year": "2020"},
        {"name": "Diploma in Game Audio", "year": 2018},
        {"name": "Diploma de Audio Digital", "institution": "Y", "year": "n/a"},
        {"name": "Plain Cert"},
        {"name": "Marker Cert", "institution": "Foo MAX."},
    ]
    raw["languages"].append({"language": "French"})
    raw["references"] = ["Ref A", "Ref B"]
    master = MasterCV.model_validate(raw)

    a = json.loads((FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8"))
    p0 = a["experience_order"][0]["projects_in_order"][0]
    p0["responsibility_rewrites"] = {"pixelpond_studios_stormcaller_002": "REWRITTEN project bullet."}
    p0["responsibility_ids_in_order"].append("ghost_p")
    a["experience_order"][0]["projects_in_order"] = [
        {"project_index": 9, "responsibility_ids_in_order": []}, p0,
        {"project_index": 1, "responsibility_ids_in_order": []},
    ]
    a["experience_order"] = [
        a["experience_order"][0],
        {"company_index": 99, "projects_in_order": [], "direct_responsibility_ids_in_order": []},
        a["experience_order"][1],
        {"company_index": 2, "projects_in_order": [],
         "direct_responsibility_ids_in_order": ["acme_audio_002", "acme_audio_001", "ghost_d"],
         "direct_responsibility_rewrites": {"acme_audio_001": "REWRITTEN direct bullet."}},
        {"company_index": 3, "projects_in_order": [], "direct_responsibility_ids_in_order": []},
    ]
    a["soft_skills_selected"] = [2, 0, 3, 99, -1]
    a["technical_skills_order"] = ["scripting", "ghost_cat", "audio_middleware", "engines", "spatial_audio"]
    a["technical_skills_items_order"]["scripting"] = ["Pro Tools (Certified Professional)", "Lua", "Python", "C#"]
    a["technical_skills_items_order"]["ghost_cat"] = []
    a["technical_skills_items_order"]["engines"] = []
    a["hidden_skills"] = ["Unity"]
    a["selected_credits_in_order"] = [1, 99, 3, 0, -1]
    a["selected_ai_projects_in_order"] = [2, 3, 99, 0, 1]
    a["ai_project_bullets"] = {"0": 1, "2": 7}
    adapted = AdaptedCV.model_validate(a)

    supp = SupplementalExperience.model_validate({
        "credits": [
            {"title": "Game One", "role": "Sound", "year": 2020, "context": "Studio A", "link": "https://g1", "link_label": "Trailer"},
            {"title": "Game Two", "role": "Music", "year": "2021", "context": "Studio B"},
            {"title": "Game Three", "year": 2022, "link": "https://g3"},
        ],
        "ai_projects": [
            {"title": "AI One", "role": "Architect", "year": 2026, "context": "ctx1", "bullets": ["a1", "a2"], "link": "https://a1", "link_label": "Repo"},
            {"title": "AI Two", "bullets": ["b1"]},
            {"title": "AI Three", "role": "Dev", "year": "2025", "bullets": ["c1", "c2"], "link": "https://a3"},
        ],
    })
    return master, adapted, supp


# The contact bar's job-dependent links come from the rendering config (config.local.yaml in real use).
CONTACT_LINKS = {"music_links": {"Music": "https://jamie-rivera.example.com/music",
                                 "Music Reel": "https://video.example.com/jamie-rivera"},
                 "ai_portfolio_url": "https://jamie-rivera.example.com/ai-audio"}


def _check_golden(name: str, actual: str) -> None:
    path = GOLDEN / name
    if os.environ.get("MORTIMER_GEN_GOLDEN") == "1":
        path.parent.mkdir(exist_ok=True)
        path.write_text(actual, encoding="utf-8", newline="\n")
        # Keep going so every golden the test compares gets written; conftest.py's
        # autouse fixture fails the test once, after the last one.
        import conftest

        conftest.REGENERATED_GOLDENS.append(name)
        return
    assert actual == path.read_text(encoding="utf-8"), f"{name} differs from the reviewed golden"


def test_markdown_golden_english_with_music_links():
    m, a, s = _rich()
    _check_golden("rich_en.md", render_markdown(m, a, role_title="Custom Title", include_music_link=True, supplemental=s,
                                                config=RenderConfig.from_dict(CONTACT_LINKS)))


def test_markdown_golden_spanish_without_music_links():
    m, a, s = _rich()
    a.language = Language.es
    _check_golden("rich_es.md", render_markdown(m, a, supplemental=s))


def test_markdown_writes_utf8_into_missing_folders(tmp_path):
    m, a, s = _rich()
    out = tmp_path / "a" / "b" / "cv.md"
    text = render_markdown(m, a, out, supplemental=s)
    assert out.read_bytes().decode("utf-8").replace("\r\n", "\n") == text  # Windows write_text emits CRLF
    out2 = tmp_path / "exists" / "cv.md"
    out2.parent.mkdir()
    render_markdown(m, a, out2, supplemental=s)
    assert out2.exists()


@pytest.mark.parametrize("refs,expected_tail", [
    ("Available upon request", "_✦ Available upon request_"),
    ([], "_✦ References available upon request._"),
    (None, "_✦ References available upon request._"),
])
def test_markdown_references_forms(refs, expected_tail):
    m, a, s = _rich()
    m.references = refs
    text = render_markdown(m, a, supplemental=s)
    assert text.endswith(expected_tail + "\n") and not text.endswith("\n\n")


def test_markdown_never_starts_with_whitespace_and_ends_with_one_newline():
    m, a, s = _rich()
    text = render_markdown(m, a, supplemental=s)
    assert text.startswith("# Jamie Rivera") and text.endswith("\n") and not text.endswith("\n\n")


def _parts(out: Path) -> tuple[str, str]:
    with zipfile.ZipFile(out) as z:
        return (z.read("word/document.xml").decode("utf-8"),
                z.read("word/_rels/document.xml.rels").decode("utf-8"))


def _render(tmp_path, mutate=None, name="cv.docx", **kw) -> Path:
    m, a, s = _rich()
    if mutate:
        mutate(m, a)
    out = tmp_path / name
    render_docx(m, a, tmp_path / "missing-template.docx", out, supplemental=s, **kw)
    return out


def test_docx_golden_english(tmp_path):
    doc_xml, rels = _parts(_render(tmp_path, role_title="Custom Title", include_music_link=True,
                                   config=RenderConfig.from_dict(CONTACT_LINKS)))
    _check_golden("rich_en.document.xml", doc_xml)
    _check_golden("rich_en.rels.xml", rels)


def test_docx_golden_spanish_ai_job_with_overrides(tmp_path):
    def ai(m, a):
        a.language = Language.es
        a.role_archetype = RoleArchetype.ai_ml
    cfg = RenderConfig.from_dict({**CONTACT_LINKS, "ai_job_overrides": {"body_size_pt": 9.0, "section_space_before": 4.0,
                                                                        "header_divider": False}})
    doc_xml, rels = _parts(_render(tmp_path, mutate=ai, config=cfg))
    _check_golden("rich_es_ai.document.xml", doc_xml)
    _check_golden("rich_es_ai.rels.xml", rels)


@pytest.mark.parametrize("lang,label", [(Language.en, "References available upon request."),
                                        (Language.es, "Referencias disponibles bajo petición.")])
def test_docx_without_references_uses_the_language_label(tmp_path, lang, label):
    def no_refs(m, a):
        m.references = []
        a.language = lang
    text = "\n".join(p.text for p in Document(str(_render(tmp_path, mutate=no_refs))).paragraphs)
    assert label in text


def test_docx_normal_style_and_nested_output_folder(tmp_path):
    cfg = RenderConfig()
    out = _render(tmp_path, name="x/y/cv.docx")
    doc = Document(str(out))
    assert doc.styles["Normal"].font.name == cfg.body_font
    assert doc.styles["Normal"].font.size.pt == cfg.body_size_pt


def test_docx_existing_template_is_emptied_but_keeps_page_geometry(tmp_path):
    tpl = tmp_path / "tpl.docx"
    d = Document()
    d.add_paragraph("TEMPLATE JUNK")
    d.add_table(rows=2, cols=2)
    d.save(str(tpl))
    m, a, s = _rich()
    with_tpl, plain = tmp_path / "with.docx", tmp_path / "plain.docx"
    render_docx(m, a, tpl, with_tpl, supplemental=s)
    render_docx(m, a, tmp_path / "missing.docx", plain, supplemental=s)
    got, ref = Document(str(with_tpl)), Document(str(plain))
    assert "TEMPLATE JUNK" not in "\n".join(p.text for p in got.paragraphs)
    assert len(got.paragraphs) == len(ref.paragraphs) and len(got.tables) == len(ref.tables)
    assert got.sections[0].top_margin == Inches(RenderConfig().margin_top)

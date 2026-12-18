"""Render an adapted CV to DOCX and Markdown.

Visual design is based on the owner's hand-built reference CV (a PDF, not in
the repo). Key choices:

* Single column.
* Forest-green accent (#1F5A47) on section headings and the name.
* Sans-serif body (IBM Plex Sans → falls back to Calibri); serif name & company
  lines (IBM Plex Serif → falls back to Cambria).
* Section headings: small (~9pt), uppercase, tracked out, accent color.
* Skills, Education+Certifications, and Languages use **borderless tables** for
  the column-aligned look. Modern ATS (Workday, Greenhouse, Lever) parse these
  cleanly. We avoid merged cells, nested tables, text boxes, and headers/footers.
* Bullets are em-dash prefixed (``— …``) with a hanging indent.
* Right-aligned dates on role headers via a right-aligned tab stop.

The Markdown sibling output is a plain semantic version (no design fidelity),
intended for fast diffing and previewing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL
from docx.enum.text import WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

from src.schema import (
    AdaptedCV,
    AIProject,
    MasterCV,
    RoleArchetype,
    SupplementalCredit,
    SupplementalExperience,
)

# ---------------------------------------------------------------------------
# Render config
# ---------------------------------------------------------------------------


_TRUE, _FALSE = {"true", "yes", "on", "1"}, {"false", "no", "off", "0"}


def _coerce(key: str, value, default):
    """``value`` as the type of the setting's default. A quoted "false" is False
    (plain bool("false") would be True)."""
    if isinstance(default, bool):
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in _TRUE | _FALSE:
            return text in _TRUE
        raise ValueError(f"rendering: '{key}' must be true or false, got {value!r}")
    if value is None:
        # A blanked text or mapping setting (`ai_portfolio_url:` with no value) is empty: no link, never "None".
        if isinstance(default, (str, dict)):
            return type(default)()
        raise ValueError(f"rendering: '{key}' has no value")
    return type(default)(value)


@dataclass
class RenderConfig:
    # Colors (hex, no '#')
    accent_color: str = "1F5A47"   # forest green — section headings, name accent
    muted_color: str = "767676"    # gray — secondary metadata
    body_color: str = "1F1F1F"     # near-black body text

    # Fonts. Word will substitute if the named font is not installed.
    name_font: str = "IBM Plex Serif"
    serif_font: str = "IBM Plex Serif"
    body_font: str = "IBM Plex Sans"
    heading_font: str = "IBM Plex Sans"

    # Sizes (pt)
    body_size_pt: float = 10.0
    name_size_pt: float = 30.0
    title_size_pt: float = 13.0
    section_size_pt: float = 8.5     # section headings: small, tracked-out
    role_size_pt: float = 13.0       # job role title (e.g. "Sound Designer")
    project_size_pt: float = 11.0    # project title within a job

    # Section heading character spacing (twentieths of a point: 30 = 1.5pt)
    section_letter_spacing: int = 30

    # Page geometry (inches)
    margin_top: float = 0.6
    margin_bottom: float = 0.6
    margin_left: float = 0.7
    margin_right: float = 0.7
    page_width: float = 8.5

    # Vertical rhythm (pt): space above each section heading, and the empty
    # divider line between the contact line and the first section.
    section_space_before: float = 10.0
    header_divider: bool = True

    # Contact-bar links that depend on the job (the owner's own pages: set them in config.local.yaml).
    # music_links (label -> URL) go just before the "Portfolio" link on music jobs; ai_portfolio_url
    # is an "AI Portfolio" link at the end on ai_ml jobs. Empty: no such link.
    music_links: dict = field(default_factory=dict)
    ai_portfolio_url: str = ""

    # Applied on top of everything above when the job is an AI job.
    ai_job_overrides: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict | None) -> "RenderConfig":
        """Build from config.yaml's ``rendering`` block. A key that isn't a
        setting is an error, so a typo can't silently do nothing."""
        out = cls()
        for k, v in (d or {}).items():
            if k == "ai_job_overrides":
                overrides = dict(v or {})
                if "ai_job_overrides" in overrides:
                    raise ValueError("rendering.ai_job_overrides can't nest ai_job_overrides")
                cls.from_dict(overrides)  # same key and value checks
                out.ai_job_overrides = overrides
            elif k in vars(out):
                setattr(out, k, _coerce(k, v, getattr(out, k)))
            else:
                raise ValueError(f"rendering: unknown key '{k}'")
        return out

    def for_job(self, archetype: RoleArchetype | None) -> "RenderConfig":
        """This config, with ``ai_job_overrides`` applied on AI jobs (ai_ml and ai_automation)."""
        if archetype not in (RoleArchetype.ai_ml, RoleArchetype.ai_automation) or not self.ai_job_overrides:
            return self
        base = {k: v for k, v in vars(self).items() if k != "ai_job_overrides"}
        return RenderConfig.from_dict({**base, **self.ai_job_overrides})

    @property
    def content_width_inches(self) -> float:
        return self.page_width - self.margin_left - self.margin_right


# ---------------------------------------------------------------------------
# Section labels per language
# ---------------------------------------------------------------------------


_LABELS = {
    "en": {
        "summary": "Summary",
        "skills": "Technical Skills",
        "soft_skills": "Soft Skills & Collaboration",
        "experience": "Experience",
        "experience_cont": "Experience (continued)",
        "selected_credits": "Selected Credits",
        "selected_ai_projects": "Selected AI Projects",
        "more_projects": "More projects",
        "education": "Education & Certifications",
        "languages": "Languages",
        "references": "References available upon request.",
    },
    "es": {
        "summary": "Resumen",
        "skills": "Habilidades técnicas",
        "soft_skills": "Habilidades blandas y colaboración",
        "experience": "Experiencia",
        "experience_cont": "Experiencia (continuación)",
        "selected_credits": "Créditos seleccionados",
        "selected_ai_projects": "Proyectos de IA seleccionados",
        "more_projects": "Más proyectos",
        "education": "Educación y certificaciones",
        "languages": "Idiomas",
        "references": "Referencias disponibles bajo petición.",
    },
}


def _labels_for(lang: str) -> dict[str, str]:
    return _LABELS.get(lang, _LABELS["en"])


def _humanize_category(key: str) -> str:
    return key.replace("_", " ").upper()


# ---------------------------------------------------------------------------
# Composition: turn (master, adapted) into ordered content blocks
# ---------------------------------------------------------------------------


@dataclass
class _ProjectBlock:
    title: str
    roles: list[str]
    tagline: Optional[str]  # joined highlights, italic gray line
    bullet_texts: list[str]


@dataclass
class _ExperienceBlock:
    company: str
    role: str
    dates: str
    location: Optional[str]
    project_blocks: list[_ProjectBlock] = field(default_factory=list)
    direct_bullet_texts: list[str] = field(default_factory=list)


@dataclass
class _EduCertRow:
    year_range: str
    title: str
    subtitle: str  # institution + location + honors
    type_label: str  # "Degree" | "Diploma" | "Certification"


@dataclass
class _CreditRow:
    title: str
    year: str
    role: str
    context: str
    link: str
    link_label: str


@dataclass
class _AIProjectRow:
    credit: _CreditRow  # same one-line header as a credit
    bullets: list[str]


@dataclass
class _ComposedCV:
    name: str
    title: Optional[str]
    contact_links: list[tuple[str, str]]  # (label, url|email)
    summary: str
    skills_rows: list[tuple[str, list[tuple[str, bool]]]]
    # ^ category label, list of (item, is_parenthetical)
    soft_skills_lines: list[tuple[str, str]]  # (category, description)
    experience_blocks: list[_ExperienceBlock]
    selected_credits: list[_CreditRow]
    selected_ai_projects: list[_AIProjectRow]
    edu_cert_rows: list[_EduCertRow]
    languages: list[tuple[str, Optional[str]]]
    references: Optional[str]
    language: str
    # ai_automation: AI projects named on one line, then (label, url) links.
    more_projects: list[str] = field(default_factory=list)
    more_projects_links: list[tuple[str, str]] = field(default_factory=list)


# Skills items can carry parenthetical annotations like "Pro Tools (Certified
# Professional)". The reference design renders the parenthetical part in
# italic gray. This regex peels them off so we can style them separately.
_PAREN_RE = re.compile(r"^(.*?)\s*\((.+?)\)\s*$")


def _split_paren(item: str) -> list[tuple[str, bool]]:
    """Split 'Pro Tools (Certified Professional)' into [('Pro Tools', False),
    (' (Certified Professional)', True)]. Returns list so callers can style
    each segment differently."""

    m = _PAREN_RE.match(item)
    if not m:
        return [(item, False)]
    head, paren = m.group(1).strip(), m.group(2).strip()
    return [(head, False), (f" ({paren})", True)]


def _format_dates_short(start: Optional[str], end: Optional[str], current: bool) -> str:
    """Convert '2020-11' / '2026-02' to 'Nov 2020 — Feb 2026'."""

    months = {
        "01": "Jan", "02": "Feb", "03": "Mar", "04": "Apr", "05": "May", "06": "Jun",
        "07": "Jul", "08": "Aug", "09": "Sep", "10": "Oct", "11": "Nov", "12": "Dec",
    }

    def fmt(s: Optional[str]) -> str:
        if not s:
            return ""
        # Accept "YYYY-MM", "YYYY", or any free-form string (passthrough).
        m = re.match(r"^(\d{4})-(\d{2})$", s)
        if m:
            year, month = m.group(1), m.group(2)
            return f"{months.get(month, month)} {year}"
        m = re.match(r"^(\d{4})$", s)
        if m:
            return s
        return s

    end_disp = "Present" if current else fmt(end)
    start_disp = fmt(start)
    if start_disp and end_disp:
        return f"{start_disp} — {end_disp}"
    return start_disp or end_disp or ""


def _format_year_range(start: Optional[int], end: Optional[int]) -> str:
    if start and end:
        if start == end:
            return str(start)
        if str(start)[:2] == str(end)[:2]:
            return f"{start}–{str(end)[2:]}"
        return f"{start}–{end}"
    return str(end or start or "")



def _classify_certification(name: str) -> tuple[str, str, Optional[str]]:
    """Return (display_title, type_label, subtitle_extra).

    Heuristics:
    * 'Diploma in <X>' -> title 'X', type 'Diploma'
    * 'Certified Professional' suffix -> stripped into subtitle, type 'Certification'
    * else -> title as-is, type 'Certification'
    """

    stripped = name.strip()
    lower = stripped.lower()

    # 'Diploma in ...'
    if lower.startswith("diploma in "):
        return stripped[len("Diploma in "):], "Diploma", None
    if lower.startswith("diploma de "):  # spanish
        return stripped[len("Diploma de "):], "Diploma", None

    # 'Something Certified Professional'
    m = re.search(r"\b[Cc]ertified\s+[Pp]rofessional\b", stripped)
    if m:
        title = stripped[: m.start()].strip(" -—,")
        sub = stripped[m.start() :].strip()
        return title or stripped, "Certification", sub

    return stripped, "Certification", None


_UNFINISHED_RE = re.compile(
    r"\b(?:presente?|actualidad|actual|ongoing|current|en curso)\b", re.IGNORECASE
)
_YEAR_SPAN_RE = re.compile(r"(?<!\d)(\d{4})(?:\s*[-–]\s*(\d{2})(?!\d))?(?!\d)")


def _last_year_in(dates: str) -> Optional[int]:
    """Sort year from a free-text date string; None if unfinished or yearless.

    ``2018–21`` expands the two-digit tail using the 4-digit year's century.
    """

    if _UNFINISHED_RE.search(dates):
        return None
    matches = _YEAR_SPAN_RE.findall(dates)
    if not matches:
        return None
    head, tail = matches[-1]
    year = int(head)
    if tail:
        expanded = int(head[:2] + tail)
        if expanded >= year:
            year = expanded
    return year


def _compose_edu_cert_rows(master: MasterCV) -> list[_EduCertRow]:
    """Merge education + certifications into a single date-sorted list."""

    rows: list[tuple[Optional[int], _EduCertRow]] = []

    for ed in master.education:
        dates = (ed.dates or "").strip()
        year_range = dates or _format_year_range(ed.start_year, ed.end_year)
        sub_bits: list[str] = []
        if ed.institution:
            sub_bits.append(ed.institution)
        if ed.location:
            sub_bits.append(ed.location)
        sub = ", ".join(sub_bits)
        if ed.honors:
            sub += f". Honors: {'; '.join(ed.honors)}"
        elif ed.notes:
            sub += f". {ed.notes}"
        sort_key = ed.end_year or ed.start_year
        if sort_key is None and dates:
            sort_key = _last_year_in(dates)
        rows.append(
            (
                sort_key,
                _EduCertRow(
                    year_range=year_range,
                    title=ed.degree or ed.institution,
                    subtitle=sub.lstrip(", ").strip(". ").strip(),
                    type_label="Degree",
                ),
            )
        )

    for cert in master.certifications:
        title, type_label, extra_sub = _classify_certification(cert.name)
        sub_bits: list[str] = []
        if cert.issuer:
            sub_bits.append(cert.issuer)
        if extra_sub:
            sub_bits.append(extra_sub)
        sub = ". ".join(sub_bits).strip(". ").strip()
        cert_year = str(cert.year).strip() if cert.year else ""
        try:
            sort_key = int(cert_year) if cert_year else None
        except ValueError:
            sort_key = None
        rows.append(
            (
                sort_key,
                _EduCertRow(
                    year_range=cert_year,
                    title=title,
                    subtitle=sub,
                    type_label=type_label,
                ),
            )
        )

    # Sort by year ascending (oldest first), Nones last
    rows.sort(key=lambda t: (t[0] is None, t[0] or 0))
    return [r for _, r in rows]


_LINK_LABEL_OVERRIDES = {
    "linkedin": "LinkedIn",
    "github": "GitHub",
    "soundcloud": "SoundCloud",
    "youtube": "YouTube",
    "url": "Website",
}


def _pretty_link_label(key: str) -> str:
    return _LINK_LABEL_OVERRIDES.get(key.lower(), key[:1].upper() + key[1:])


def _credit_row(src: SupplementalCredit | AIProject) -> _CreditRow:
    return _CreditRow(
        title=src.title,
        year=str(src.year),
        role=src.role,
        context=src.context,
        link=src.link,
        link_label=src.link_label,
    )


def _compose(
    master: MasterCV,
    adapted: AdaptedCV,
    *,
    role_title: str | None = None,
    include_music_link: bool = False,
    supplemental: SupplementalExperience | None = None,
    config: RenderConfig | None = None,
) -> _ComposedCV:
    pi = master.personal_info
    links_cfg = config or RenderConfig()

    # Render every link as a labeled chip. URL may be empty — in that case the
    # label still appears (matching the reference PDF where contact items show
    # as labels with optional clickable hyperlinks behind them). The renderer
    # promotes the label to a real hyperlink when a URL is provided.
    contact_links: list[tuple[str, str]] = []
    for key, value in pi.links.items():
        label = _pretty_link_label(key)
        # For music-heavy roles, surface the configured music links (in their
        # config order) just before the general portfolio entry.
        if include_music_link and label.lower() == "portfolio":
            contact_links.extend((str(k), str(v)) for k, v in links_cfg.music_links.items())
        contact_links.append((label, value or ""))
    if adapted.role_archetype == RoleArchetype.ai_ml and links_cfg.ai_portfolio_url:
        contact_links.append(("AI Portfolio", links_cfg.ai_portfolio_url))

    # --- Skills (technical) ------------------------------------------------
    skills_rows: list[tuple[str, list[tuple[str, bool]]]] = []
    for category in adapted.technical_skills_order:
        items = adapted.technical_skills_items_order.get(category) or [
            i for i in master.technical_skills.get(category, [])
            if i not in adapted.hidden_skills
        ]
        if not items:
            continue
        # Build interleaved segments: ITEM (· ITEM)* with parenthetical splits.
        flat: list[tuple[str, bool]] = []
        for i, item in enumerate(items):
            if i > 0:
                flat.append((" · ", False))
            flat.extend(_split_paren(item))
        label = adapted.skill_labels.get(category)
        skills_rows.append((label.upper() if label else _humanize_category(category), flat))

    # --- Soft skills -------------------------------------------------------
    soft_skills_lines: list[tuple[str, str]] = []
    for idx in adapted.soft_skills_selected:
        if 0 <= idx < len(master.soft_skills):
            ss = master.soft_skills[idx]
            soft_skills_lines.append((ss.category, ss.description))

    # --- Experience --------------------------------------------------------
    experience_blocks: list[_ExperienceBlock] = []
    for entry in adapted.experience_order:
        if not (0 <= entry.company_index < len(master.work_experience)):
            continue
        exp = master.work_experience[entry.company_index]

        block = _ExperienceBlock(
            company=exp.company,
            role=exp.role,
            dates=_format_dates_short(exp.start_date, exp.end_date, exp.is_current),
            location=exp.location,
        )

        if entry.company_index in adapted.transferable_companies:
            # Automation CVs: a past career shows only what transfers, with its dates.
            block.direct_bullet_texts = list(exp.transferable_bullets)
            experience_blocks.append(block)
            continue

        for proj_entry in entry.projects_in_order:
            if not (0 <= proj_entry.project_index < len(exp.projects)):
                continue
            proj = exp.projects[proj_entry.project_index]

            r_by_id = {r.id: r for r in proj.responsibilities}
            bullets: list[str] = []
            for rid in proj_entry.responsibility_ids_in_order:
                r = r_by_id.get(rid)
                if r is None:
                    bullets.append(f"[missing responsibility {rid}]")
                else:
                    bullets.append(
                        proj_entry.responsibility_rewrites.get(r.id, r.text)
                    )

            tagline = ". ".join(h.rstrip(".") for h in proj.highlights) or None
            if tagline:
                tagline = tagline + "."

            block.project_blocks.append(
                _ProjectBlock(
                    title=proj.title,
                    roles=list(proj.roles),
                    tagline=tagline,
                    bullet_texts=bullets,
                )
            )

        if entry.direct_responsibility_ids_in_order:
            r_by_id = {r.id: r for r in exp.responsibilities}
            for rid in entry.direct_responsibility_ids_in_order:
                r = r_by_id.get(rid)
                if r is None:
                    block.direct_bullet_texts.append(f"[missing responsibility {rid}]")
                else:
                    block.direct_bullet_texts.append(
                        entry.direct_responsibility_rewrites.get(r.id, r.text)
                    )

        experience_blocks.append(block)

    # --- Edu + certs combined ----------------------------------------------
    edu_cert_rows = _compose_edu_cert_rows(master)

    # --- Languages ---------------------------------------------------------
    languages = [(lang.language, lang.proficiency) for lang in master.languages]

    # --- Selected Credits (supplemental experience) -----------------------
    selected_credits: list[_CreditRow] = []
    if supplemental is not None:
        for idx in adapted.selected_credits_in_order:
            if not (0 <= idx < len(supplemental.credits)):
                continue
            selected_credits.append(_credit_row(supplemental.credits[idx]))

    # --- Selected AI Projects (supplemental experience) --------------------
    selected_ai_projects: list[_AIProjectRow] = []
    if supplemental is not None:
        for idx in adapted.selected_ai_projects_in_order:
            if not (0 <= idx < len(supplemental.ai_projects)):
                continue
            proj = supplemental.ai_projects[idx]
            picks = adapted.ai_project_bullet_lists.get(idx)
            if picks is not None:  # ai_automation: up to 2, in the chosen order
                bullets = [proj.bullets[b] for b in picks if 0 <= b < len(proj.bullets)]
            else:
                # One bullet per project keeps the section short: the adapter's
                # pick, else the first.
                pick = adapted.ai_project_bullets.get(idx, 0)
                bullets = proj.bullets[pick:pick + 1] or proj.bullets[:1]
            selected_ai_projects.append(
                _AIProjectRow(credit=_credit_row(proj), bullets=bullets)
            )

    more_projects: list[str] = []
    if supplemental is not None:
        more_projects = [
            supplemental.ai_projects[i].title
            for i in adapted.more_projects if 0 <= i < len(supplemental.ai_projects)
        ]

    # --- References --------------------------------------------------------
    if isinstance(master.references, str):
        references = master.references
    elif isinstance(master.references, list) and master.references:
        references = "; ".join(master.references)
    else:
        references = None

    return _ComposedCV(
        name=pi.name,
        title=role_title or pi.title,
        contact_links=contact_links,
        summary=adapted.summary_text,
        skills_rows=skills_rows,
        soft_skills_lines=soft_skills_lines,
        experience_blocks=experience_blocks,
        selected_credits=selected_credits,
        selected_ai_projects=selected_ai_projects,
        edu_cert_rows=edu_cert_rows,
        languages=languages,
        references=references,
        language=adapted.language.value,
        more_projects=more_projects,
        more_projects_links=list(adapted.more_projects_links.items()),
    )


# ---------------------------------------------------------------------------
# DOCX low-level helpers
# ---------------------------------------------------------------------------



def _set_run_font(
    run,
    name: str,
    size_pt: float,
    *,
    bold: bool = False,
    italic: bool = False,
    color_hex: Optional[str] = None,
) -> None:
    run.font.name = name
    # Ensure non-Latin scripts also pick up the requested font.
    rPr = run._element.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.append(rFonts)
    rFonts.set(qn("w:ascii"), name)
    rFonts.set(qn("w:hAnsi"), name)
    rFonts.set(qn("w:cs"), name)

    run.font.size = Pt(size_pt)
    run.bold = bold
    run.italic = italic
    if color_hex:
        run.font.color.rgb = RGBColor.from_string(color_hex)


def _set_run_letter_spacing(run, twentieths_of_point: int) -> None:
    """Add character spacing via <w:spacing w:val="N"/>."""

    rPr = run._element.get_or_add_rPr()
    existing = rPr.find(qn("w:spacing"))
    if existing is not None:
        rPr.remove(existing)
    spacing = OxmlElement("w:spacing")
    spacing.set(qn("w:val"), str(twentieths_of_point))
    rPr.append(spacing)


def _add_hyperlink(
    paragraph,
    url: str,
    text: str,
    cfg: RenderConfig,
    *,
    color_hex: str | None = None,
) -> None:
    """Append a clickable hyperlink run to ``paragraph``.

    python-docx doesn't ship a hyperlink helper, so we add the relationship
    on the document part and assemble the ``<w:hyperlink>`` element manually.
    For non-http URLs (e.g. ``mailto:``) we still embed them as external rels.

    ``color_hex`` defaults to the muted grey for contact-bar links; pass
    ``cfg.accent_color`` for distinctive callouts (e.g. Selected Credits).
    """

    part = paragraph.part
    r_id = part.relate_to(
        url,
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
        is_external=True,
    )

    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), r_id)

    new_run = OxmlElement("w:r")
    rPr = OxmlElement("w:rPr")

    rFonts = OxmlElement("w:rFonts")
    rFonts.set(qn("w:ascii"), cfg.body_font)
    rFonts.set(qn("w:hAnsi"), cfg.body_font)
    rPr.append(rFonts)

    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), str(round((cfg.body_size_pt - 1) * 2)))
    rPr.append(sz)

    color = OxmlElement("w:color")
    color.set(qn("w:val"), color_hex or cfg.muted_color)
    rPr.append(color)

    new_run.append(rPr)
    t = OxmlElement("w:t")
    t.text = text
    t.set(qn("xml:space"), "preserve")
    new_run.append(t)
    hyperlink.append(new_run)
    paragraph._p.append(hyperlink)


def _strip_table_borders(table) -> None:
    """Remove all borders from every cell of a table for an invisible grid."""

    tbl = table._tbl
    tblPr = tbl.find(qn("w:tblPr"))
    if tblPr is None:
        tblPr = OxmlElement("w:tblPr")
        tbl.insert(0, tblPr)
    tblBorders = tblPr.find(qn("w:tblBorders"))
    if tblBorders is None:
        tblBorders = OxmlElement("w:tblBorders")
        tblPr.append(tblBorders)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        elem = tblBorders.find(qn(f"w:{edge}"))
        if elem is None:
            elem = OxmlElement(f"w:{edge}")
            tblBorders.append(elem)
        elem.set(qn("w:val"), "nil")


def _set_table_col_widths(table, col_widths) -> None:
    """Force fixed column widths via tblLayout=fixed + tblGrid.

    python-docx's cell.width sets w:tcW but Word ignores it when the table
    uses auto-layout. Setting tblLayout to 'fixed' and declaring w:tblGrid
    column widths makes Word honour the requested widths.

    col_widths: list of Length objects (EMU, as returned by Inches()).
    """
    tbl = table._tbl
    tblPr = tbl.find(qn("w:tblPr"))
    if tblPr is None:
        tblPr = OxmlElement("w:tblPr")
        tbl.insert(0, tblPr)

    # Fixed layout prevents Word from redistributing widths.
    tblLayout = tblPr.find(qn("w:tblLayout"))
    if tblLayout is None:
        tblLayout = OxmlElement("w:tblLayout")
        tblPr.append(tblLayout)
    tblLayout.set(qn("w:type"), "fixed")

    # Total table width in twips (1 inch = 1440 twips; 1 EMU = 1/914400 in).
    total_twips = sum(round(w / 635) for w in col_widths)
    tblW = tblPr.find(qn("w:tblW"))
    if tblW is None:
        tblW = OxmlElement("w:tblW")
        tblPr.append(tblW)
    tblW.set(qn("w:w"), str(total_twips))
    tblW.set(qn("w:type"), "dxa")

    # Replace tblGrid with one gridCol per column.
    old_grid = tbl.find(qn("w:tblGrid"))
    if old_grid is not None:
        tbl.remove(old_grid)
    tblGrid = OxmlElement("w:tblGrid")
    tbl.insert(list(tbl).index(tblPr) + 1, tblGrid)
    for w in col_widths:
        gridCol = OxmlElement("w:gridCol")
        gridCol.set(qn("w:w"), str(round(w / 635)))
        tblGrid.append(gridCol)


def _para(doc, *, space_before: float = 0.0, space_after: float = 2.0):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(space_before)
    p.paragraph_format.space_after = Pt(space_after)
    return p


def _section_heading(doc, label: str, cfg: RenderConfig) -> None:
    p = _para(doc, space_before=cfg.section_space_before, space_after=3)
    p.paragraph_format.keep_with_next = True
    pPr = p._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "4")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), "BFBFBF")
    pBdr.append(bottom)
    pPr.append(pBdr)
    run = p.add_run(label.upper())
    _set_run_font(
        run,
        cfg.heading_font,
        cfg.section_size_pt,
        bold=True,
        color_hex=cfg.accent_color,
    )
    _set_run_letter_spacing(run, cfg.section_letter_spacing)


def _em_dash_bullet(
    doc, text: str, cfg: RenderConfig, *, keep_with_next: bool = False
) -> None:
    """A bullet rendered as '— text', hanging-indent under the em-dash."""

    p = _para(doc, space_before=0, space_after=2)
    p.paragraph_format.left_indent = Inches(0.18)
    p.paragraph_format.first_line_indent = Inches(-0.18)
    if keep_with_next:
        p.paragraph_format.keep_with_next = True
    dash = p.add_run("— ")
    _set_run_font(dash, cfg.body_font, cfg.body_size_pt, color_hex=cfg.accent_color)
    body = p.add_run(text)
    _set_run_font(body, cfg.body_font, cfg.body_size_pt, color_hex=cfg.body_color)


# ---------------------------------------------------------------------------
# DOCX rendering
# ---------------------------------------------------------------------------


def render_docx(
    master: MasterCV,
    adapted: AdaptedCV,
    template_path: Path,
    output_path: Path,
    *,
    config: RenderConfig | None = None,
    role_title: str | None = None,
    include_music_link: bool = False,
    supplemental: SupplementalExperience | None = None,
) -> None:
    cfg = (config or RenderConfig()).for_job(adapted.role_archetype)

    if template_path.exists():
        doc = Document(str(template_path))
        # Strip everything in the body except the section properties (sectPr),
        # which carry page geometry. Top-level tables, images, etc. would
        # otherwise survive and stack ahead of our generated content.
        body = doc.element.body
        sectPr_tag = qn("w:sectPr")
        for child in list(body):
            if child.tag != sectPr_tag:
                body.remove(child)
    else:
        doc = Document()

    for section in doc.sections:
        section.top_margin = Inches(cfg.margin_top)
        section.bottom_margin = Inches(cfg.margin_bottom)
        section.left_margin = Inches(cfg.margin_left)
        section.right_margin = Inches(cfg.margin_right)

    # Set the Normal style so unstyled paragraphs are sane.
    normal = doc.styles["Normal"]
    normal.font.name = cfg.body_font
    normal.font.size = Pt(cfg.body_size_pt)

    composed = _compose(
        master,
        adapted,
        role_title=role_title,
        include_music_link=include_music_link,
        supplemental=supplemental,
        config=cfg,
    )
    labels = _labels_for(composed.language)

    _render_header(doc, composed, cfg)
    _render_summary(doc, composed, cfg, labels)
    _render_skills(doc, composed, cfg, labels)
    _render_soft_skills(doc, composed, cfg, labels)
    _render_experience(doc, composed, cfg, labels)
    _render_selected_ai_projects(doc, composed, cfg, labels)
    _render_more_projects(doc, composed, cfg, labels)
    _render_selected_credits(doc, composed, cfg, labels)
    _render_education(doc, composed, cfg, labels)
    _render_languages(doc, composed, cfg, labels)
    _render_references(doc, composed, cfg, labels)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))


def _render_header(doc, c: _ComposedCV, cfg: RenderConfig) -> None:
    # Name
    p = _para(doc, space_before=0, space_after=0)
    run = p.add_run(c.name)
    _set_run_font(
        run, cfg.name_font, cfg.name_size_pt, bold=True, color_hex=cfg.body_color
    )

    # Title (italic serif)
    if c.title:
        p = _para(doc, space_before=0, space_after=2)
        run = p.add_run(c.title)
        _set_run_font(
            run, cfg.serif_font, cfg.title_size_pt, italic=True, color_hex=cfg.body_color
        )

    # Contact links (accent-colored, dot-separated). Labels render even when
    # URL is empty; non-empty URLs become real hyperlinks. Email values without
    # a scheme get a ``mailto:`` prefix automatically.
    if c.contact_links:
        p = _para(doc, space_before=0, space_after=4)
        for i, (label, value) in enumerate(c.contact_links):
            if i > 0:
                sep = p.add_run(" · ")
                _set_run_font(
                    sep, cfg.body_font, cfg.body_size_pt - 1, color_hex=cfg.muted_color
                )
            url = value.strip()
            if url and "@" in url and "://" not in url and not url.startswith("mailto:"):
                url = f"mailto:{url}"
            if url:
                _add_hyperlink(p, url, label, cfg, color_hex=cfg.accent_color)
            else:
                r = p.add_run(label)
                _set_run_font(
                    r, cfg.body_font, cfg.body_size_pt - 1, color_hex=cfg.accent_color
                )

    # Thin divider rule (a paragraph with bottom border). It's an empty line
    # of body text, so dropping it buys back that line.
    if not cfg.header_divider:
        return
    p = _para(doc, space_before=4, space_after=0)
    pPr = p._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "4")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), "BFBFBF")
    pBdr.append(bottom)
    pPr.append(pBdr)


def _render_summary(doc, c: _ComposedCV, cfg: RenderConfig, labels: dict) -> None:
    if not c.summary:
        return
    _section_heading(doc, labels["summary"], cfg)
    p = _para(doc, space_before=0, space_after=4)
    run = p.add_run(c.summary)
    _set_run_font(run, cfg.body_font, cfg.body_size_pt, color_hex=cfg.body_color)


def _render_skills(doc, c: _ComposedCV, cfg: RenderConfig, labels: dict) -> None:
    if not c.skills_rows:
        return
    _section_heading(doc, labels["skills"], cfg)

    table = doc.add_table(rows=len(c.skills_rows), cols=2)
    _strip_table_borders(table)

    label_width = Inches(1.6)
    items_width = Inches(cfg.content_width_inches - 1.6)
    _set_table_col_widths(table, [label_width, items_width])

    for r_idx, (label, segments) in enumerate(c.skills_rows):
        row = table.rows[r_idx]
        # Label cell
        lc = row.cells[0]
        lc.width = label_width
        lc.vertical_alignment = WD_ALIGN_VERTICAL.TOP
        lc_p = lc.paragraphs[0]
        lc_p.paragraph_format.space_after = Pt(2)
        lr = lc_p.add_run(label)
        _set_run_font(
            lr,
            cfg.heading_font,
            cfg.section_size_pt,
            color_hex=cfg.muted_color,
        )
        _set_run_letter_spacing(lr, cfg.section_letter_spacing)

        # Items cell
        ic = row.cells[1]
        ic.width = items_width
        ic.vertical_alignment = WD_ALIGN_VERTICAL.TOP
        ic_p = ic.paragraphs[0]
        ic_p.paragraph_format.space_after = Pt(2)
        for seg, parenthetical in segments:
            r = ic_p.add_run(seg)
            if parenthetical:
                _set_run_font(
                    r,
                    cfg.body_font,
                    cfg.body_size_pt,
                    italic=True,
                    color_hex=cfg.muted_color,
                )
            else:
                _set_run_font(
                    r,
                    cfg.body_font,
                    cfg.body_size_pt,
                    color_hex=cfg.body_color,
                )


def _render_soft_skills(
    doc, c: _ComposedCV, cfg: RenderConfig, labels: dict
) -> None:
    if not c.soft_skills_lines:
        return
    _section_heading(doc, labels["soft_skills"], cfg)
    for cat, desc in c.soft_skills_lines:
        p = _para(doc, space_before=0, space_after=3)
        cat_run = p.add_run(f"{cat}. ")
        _set_run_font(
            cat_run, cfg.body_font, cfg.body_size_pt, bold=True, color_hex=cfg.body_color
        )
        body_run = p.add_run(desc)
        _set_run_font(
            body_run, cfg.body_font, cfg.body_size_pt, color_hex=cfg.body_color
        )


def _render_role_line(
    doc, role: str, dates: str, cfg: RenderConfig
) -> None:
    """Bold role title, right-aligned date via tab stop."""

    p = _para(doc, space_before=8, space_after=0)
    p.paragraph_format.keep_with_next = True
    if dates:
        right_tab = Inches(cfg.content_width_inches)
        p.paragraph_format.tab_stops.add_tab_stop(right_tab, WD_TAB_ALIGNMENT.RIGHT)
    role_run = p.add_run(role)
    _set_run_font(
        role_run, cfg.heading_font, cfg.role_size_pt, bold=True, color_hex=cfg.body_color
    )
    if dates:
        role_run.add_tab()
        date_run = p.add_run(dates)
        _set_run_font(
            date_run, cfg.body_font, cfg.body_size_pt - 1, color_hex=cfg.muted_color
        )


def _render_company_line(doc, company: str, cfg: RenderConfig) -> None:
    p = _para(doc, space_before=0, space_after=2)
    p.paragraph_format.keep_with_next = True
    run = p.add_run(company)
    _set_run_font(
        run, cfg.serif_font, cfg.body_size_pt + 1, italic=True, color_hex=cfg.body_color
    )


def _render_project_block(doc, proj: _ProjectBlock, cfg: RenderConfig) -> None:
    # Title
    p = _para(doc, space_before=4, space_after=0)
    p.paragraph_format.keep_with_next = True
    run = p.add_run(proj.title)
    _set_run_font(
        run, cfg.heading_font, cfg.project_size_pt, bold=True, color_hex=cfg.body_color
    )

    # Roles line (gray, smaller)
    if proj.roles:
        p = _para(doc, space_before=0, space_after=0)
        p.paragraph_format.keep_with_next = True
        run = p.add_run(" · ".join(proj.roles))
        _set_run_font(
            run, cfg.body_font, cfg.body_size_pt - 1, color_hex=cfg.muted_color
        )

    # Tagline (italic gray)
    if proj.tagline:
        p = _para(doc, space_before=1, space_after=2)
        p.paragraph_format.keep_with_next = True
        run = p.add_run(proj.tagline)
        _set_run_font(
            run,
            cfg.body_font,
            cfg.body_size_pt - 0.5,
            italic=True,
            color_hex=cfg.muted_color,
        )

    for i, bt in enumerate(proj.bullet_texts):
        _em_dash_bullet(doc, bt, cfg, keep_with_next=(i < len(proj.bullet_texts) - 1))


def _render_experience(
    doc, c: _ComposedCV, cfg: RenderConfig, labels: dict
) -> None:
    if not c.experience_blocks:
        return
    _section_heading(doc, labels["experience"], cfg)
    for block in c.experience_blocks:
        _render_role_line(doc, block.role, block.dates, cfg)
        _render_company_line(doc, block.company, cfg)
        if block.location:
            p = _para(doc, space_before=0, space_after=2)
            run = p.add_run(block.location)
            _set_run_font(
                run, cfg.body_font, cfg.body_size_pt - 1, color_hex=cfg.muted_color
            )

        for i, bt in enumerate(block.direct_bullet_texts):
            _em_dash_bullet(
                doc, bt, cfg,
                keep_with_next=(i < len(block.direct_bullet_texts) - 1),
            )

        for proj in block.project_blocks:
            _render_project_block(doc, proj, cfg)


def _render_selected_credits(
    doc, c: _ComposedCV, cfg: RenderConfig, labels: dict
) -> None:
    """Render the Selected Credits section.

    Each credit is one line:
        <bold title> (<year>) — <role> · <italic context> · [link_label]
    """

    if not c.selected_credits:
        return
    _section_heading(doc, labels["selected_credits"], cfg)
    for credit in c.selected_credits:
        _render_credit_line(doc, credit, cfg)


def _render_more_projects(doc, c: _ComposedCV, cfg: RenderConfig, labels: dict) -> None:
    """ai_automation: <bold "More projects:"> title · title · … · [link label] ...; the links come from config."""

    if not (c.more_projects or c.more_projects_links):
        return
    if not c.selected_ai_projects:
        _section_heading(doc, labels["selected_ai_projects"], cfg)
    p = _para(doc, space_before=2, space_after=2)
    run = p.add_run(labels["more_projects"] + ": ")
    _set_run_font(run, cfg.heading_font, cfg.body_size_pt, bold=True, color_hex=cfg.body_color)
    if c.more_projects:
        run = p.add_run(" · ".join(c.more_projects))
        _set_run_font(run, cfg.body_font, cfg.body_size_pt, color_hex=cfg.body_color)
    for i, (label, url) in enumerate(c.more_projects_links):
        if c.more_projects or i:
            sep = p.add_run(" · ")
            _set_run_font(sep, cfg.body_font, cfg.body_size_pt - 1, color_hex=cfg.muted_color)
        _add_hyperlink(p, url, label, cfg, color_hex=cfg.accent_color)


def _render_selected_ai_projects(
    doc, c: _ComposedCV, cfg: RenderConfig, labels: dict
) -> None:
    """Each AI project: the credit-style header line, then em-dash bullets."""

    if not c.selected_ai_projects:
        return
    _section_heading(doc, labels["selected_ai_projects"], cfg)
    for row in c.selected_ai_projects:
        _render_credit_line(doc, row.credit, cfg, keep_with_next=bool(row.bullets))
        for i, bt in enumerate(row.bullets):
            _em_dash_bullet(doc, bt, cfg, keep_with_next=(i < len(row.bullets) - 1))


def _render_credit_line(
    doc, credit: _CreditRow, cfg: RenderConfig, *, keep_with_next: bool = False
) -> None:
    """<bold title> (<year>) — <role> · <italic context> · [link_label]"""

    p = _para(doc, space_before=2, space_after=2)
    if keep_with_next:
        p.paragraph_format.keep_with_next = True
    # Bold title
    run = p.add_run(credit.title)
    _set_run_font(
        run, cfg.heading_font, cfg.body_size_pt, bold=True, color_hex=cfg.body_color
    )
    # Year in parens
    if credit.year:
        run = p.add_run(f" ({credit.year})")
        _set_run_font(
            run, cfg.body_font, cfg.body_size_pt - 1, color_hex=cfg.muted_color
        )
    # Role
    if credit.role:
        run = p.add_run(f" — {credit.role}")
        _set_run_font(
            run, cfg.body_font, cfg.body_size_pt, color_hex=cfg.body_color
        )
    # Context (italic gray)
    if credit.context:
        run = p.add_run(f" · {credit.context}")
        _set_run_font(
            run,
            cfg.body_font,
            cfg.body_size_pt - 0.5,
            italic=True,
            color_hex=cfg.muted_color,
        )
    # Link label (clickable, accent color)
    if credit.link and credit.link_label:
        run = p.add_run(" · ")
        _set_run_font(
            run,
            cfg.body_font,
            cfg.body_size_pt - 1,
            color_hex=cfg.muted_color,
        )
        _add_hyperlink(p, credit.link, credit.link_label, cfg, color_hex=cfg.accent_color)


def _render_education(
    doc, c: _ComposedCV, cfg: RenderConfig, labels: dict
) -> None:
    if not c.edu_cert_rows:
        return
    _section_heading(doc, labels["education"], cfg)

    for row_data in c.edu_cert_rows:
        # Bold title
        p = _para(doc, space_before=0, space_after=1)
        tr = p.add_run(row_data.title)
        _set_run_font(
            tr, cfg.heading_font, cfg.body_size_pt + 0.5, bold=True, color_hex=cfg.body_color
        )

        # Muted meta line: year · subtitle · type_label
        meta_parts = [x for x in [row_data.year_range, row_data.subtitle, row_data.type_label] if x]
        if meta_parts:
            mp = _para(doc, space_before=0, space_after=5)
            mr = mp.add_run("  ·  ".join(meta_parts))
            _set_run_font(
                mr, cfg.body_font, cfg.body_size_pt - 0.5, italic=True, color_hex=cfg.muted_color
            )


def _render_languages(
    doc, c: _ComposedCV, cfg: RenderConfig, labels: dict
) -> None:
    if not c.languages:
        return
    _section_heading(doc, labels["languages"], cfg)

    n = len(c.languages)
    table = doc.add_table(rows=1, cols=n)
    _strip_table_borders(table)
    col_w = Inches(cfg.content_width_inches / n)
    row = table.rows[0]
    for i, (lang, prof) in enumerate(c.languages):
        cell = row.cells[i]
        cell.width = col_w
        cell.vertical_alignment = WD_ALIGN_VERTICAL.TOP

        p1 = cell.paragraphs[0]
        p1.paragraph_format.space_after = Pt(0)
        r1 = p1.add_run(lang)
        _set_run_font(
            r1, cfg.heading_font, cfg.body_size_pt + 0.5, bold=True, color_hex=cfg.body_color
        )
        if prof:
            p2 = cell.add_paragraph()
            p2.paragraph_format.space_before = Pt(0)
            p2.paragraph_format.space_after = Pt(2)
            r2 = p2.add_run(prof)
            _set_run_font(
                r2, cfg.body_font, cfg.body_size_pt - 1, color_hex=cfg.muted_color
            )


def _render_references(
    doc, c: _ComposedCV, cfg: RenderConfig, labels: dict
) -> None:
    text = c.references or labels["references"]
    p = _para(doc, space_before=12, space_after=0)
    star = p.add_run("✦  ")
    _set_run_font(star, cfg.body_font, cfg.body_size_pt - 1, color_hex=cfg.accent_color)
    body = p.add_run(text)
    _set_run_font(
        body, cfg.body_font, cfg.body_size_pt - 1, italic=True, color_hex=cfg.muted_color
    )


# ---------------------------------------------------------------------------
# Markdown rendering
# ---------------------------------------------------------------------------


def _md_lines(c: _ComposedCV) -> Iterable[str]:
    labels = _labels_for(c.language)

    yield f"# {c.name}"
    if c.title:
        yield ""
        yield f"_{c.title}_"
    if c.contact_links:
        yield ""
        yield " · ".join(label for label, _ in c.contact_links)

    if c.summary:
        yield ""
        yield f"## {labels['summary']}"
        yield ""
        yield c.summary

    if c.skills_rows:
        yield ""
        yield f"## {labels['skills']}"
        yield ""
        for label, segments in c.skills_rows:
            text = "".join(seg for seg, _ in segments)
            yield f"- **{label}:** {text}"

    if c.soft_skills_lines:
        yield ""
        yield f"## {labels['soft_skills']}"
        yield ""
        for cat, desc in c.soft_skills_lines:
            yield f"**{cat}.** {desc}"
            yield ""

    if c.experience_blocks:
        yield ""
        yield f"## {labels['experience']}"
        for block in c.experience_blocks:
            yield ""
            yield f"### {block.role} — _{block.company}_"
            meta_bits = [m for m in [block.dates, block.location] if m]
            if meta_bits:
                yield " · ".join(meta_bits)
            for bt in block.direct_bullet_texts:
                yield ""
                yield f"— {bt}"
            for proj in block.project_blocks:
                yield ""
                yield f"**{proj.title}**"
                if proj.roles:
                    yield " · ".join(proj.roles)
                if proj.tagline:
                    yield f"_{proj.tagline}_"
                for bt in proj.bullet_texts:
                    yield f"— {bt}"

    if c.selected_ai_projects:
        yield ""
        yield f"## {labels['selected_ai_projects']}"
        for row in c.selected_ai_projects:
            yield ""
            yield _md_credit_line(row.credit)
            for bt in row.bullets:
                yield f"— {bt}"

    if c.more_projects or c.more_projects_links:
        if not c.selected_ai_projects:
            yield ""
            yield f"## {labels['selected_ai_projects']}"
        parts = [*c.more_projects, *(f"[{label}]({url})" for label, url in c.more_projects_links)]
        yield ""
        yield f"**{labels['more_projects']}:** " + " · ".join(parts)

    if c.selected_credits:
        yield ""
        yield f"## {labels['selected_credits']}"
        yield ""
        for credit in c.selected_credits:
            yield _md_credit_line(credit)

    if c.edu_cert_rows:
        yield ""
        yield f"## {labels['education']}"
        yield ""
        for row in c.edu_cert_rows:
            prefix = f"**{row.year_range}** — " if row.year_range else ""
            line = f"- {prefix}**{row.title}** _({row.type_label})_"
            if row.subtitle:
                line += f". {row.subtitle}"
            yield line

    if c.languages:
        yield ""
        yield f"## {labels['languages']}"
        yield ""
        yield " · ".join(
            f"**{lang}** {f'({prof})' if prof else ''}".strip()
            for lang, prof in c.languages
        )

    text = c.references or labels["references"]
    yield ""
    yield f"_✦ {text}_"


def _md_credit_line(credit: _CreditRow) -> str:
    parts = [f"**{credit.title}**"]
    if credit.year:
        parts.append(f"({credit.year})")
    line = " ".join(parts)
    if credit.role:
        line += f" — {credit.role}"
    if credit.context:
        line += f" · _{credit.context}_"
    if credit.link and credit.link_label:
        line += f" · [{credit.link_label}]({credit.link})"
    return line


def render_markdown(
    master: MasterCV,
    adapted: AdaptedCV,
    output_path: Optional[Path] = None,
    *,
    role_title: str | None = None,
    include_music_link: bool = False,
    supplemental: SupplementalExperience | None = None,
    config: RenderConfig | None = None,
) -> str:
    """``config``: only its contact-bar links are used here (music_links, ai_portfolio_url)."""
    composed = _compose(
        master,
        adapted,
        role_title=role_title,
        include_music_link=include_music_link,
        supplemental=supplemental,
        config=config,
    )
    text = "\n".join(_md_lines(composed)).rstrip() + "\n"
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(text, encoding="utf-8")
    return text


# ---------------------------------------------------------------------------
# Default template generator
# ---------------------------------------------------------------------------


def ensure_default_template(path: Path) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()
    for section in doc.sections:
        section.top_margin = Inches(0.6)
        section.bottom_margin = Inches(0.6)
        section.left_margin = Inches(0.7)
        section.right_margin = Inches(0.7)
    style = doc.styles["Normal"]
    style.font.name = "IBM Plex Sans"
    style.font.size = Pt(10.0)
    doc.save(str(path))

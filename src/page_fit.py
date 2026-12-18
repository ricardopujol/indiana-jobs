"""Keep the rendered CV within a page budget.

The page count only exists after LibreOffice lays the document out, so the
caller passes a ``render`` callback that writes the DOCX/PDF and returns the
page count. ``fit_to_pages`` re-renders after each trim, cutting the least
valuable content first, and warns if the CV still runs long.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from src.schema import AUTOMATION_MIN_PROJECTS, AdaptedCV, MasterCV, RoleArchetype

MAX_PAGES = 2
# Trimming never goes below this many AI projects.
MIN_AI_PROJECTS = 2
# ...nor below this many optional (selectable) skill categories.
MIN_SELECTABLE_CATEGORIES = 3

_PAGE_OBJECT = re.compile(rb"/Type\s*/Page(?![A-Za-z])")


def count_pdf_pages(path: Path) -> int:
    """Pages in a LibreOffice PDF: its page objects, not the /Pages tree."""
    return len(_PAGE_OBJECT.findall(Path(path).read_bytes()))


@dataclass
class FitResult:
    pages: int
    notes: list[str] = field(default_factory=list)


def _trim_bullet(adapted: AdaptedCV) -> Optional[str]:
    # The longest bullet list loses its lowest-ranked bullet; on a tie the
    # older job (later in the CV) loses first. Every list keeps one bullet.
    lists = []
    for exp in adapted.experience_order:
        lists.extend(p.responsibility_ids_in_order for p in exp.projects_in_order)
        lists.append(exp.direct_responsibility_ids_in_order)
    longest = max(reversed(lists), key=len, default=[])
    if len(longest) <= 1:
        return None
    return f"Dropped bullet {longest.pop()}"


def _trim_ai_project(adapted: AdaptedCV, master: MasterCV) -> Optional[str]:
    if len(adapted.selected_ai_projects_in_order) > MIN_AI_PROJECTS:
        dropped = adapted.selected_ai_projects_in_order.pop()
        adapted.ai_project_bullets.pop(dropped, None)
        return f"Dropped AI project {dropped}"
    return None


def _trim_soft_skills(adapted: AdaptedCV, master: MasterCV) -> Optional[str]:
    mandatory = {i for i, s in enumerate(master.soft_skills) if s.mandatory}
    kept = [i for i in adapted.soft_skills_selected if i in mandatory]
    if kept != adapted.soft_skills_selected:
        adapted.soft_skills_selected = kept
        return "Dropped soft skills that aren't mandatory"
    return None


def _trim_credit(adapted: AdaptedCV, master: MasterCV) -> Optional[str]:
    if adapted.selected_credits_in_order:
        return f"Dropped credit {adapted.selected_credits_in_order.pop()}"
    return None


def _trim_skill_category(adapted: AdaptedCV, master: MasterCV) -> Optional[str]:
    # Optional tool inventories, lowest-ranked first.
    selectable = [c for c in adapted.technical_skills_order if c in master.selectable_skill_categories]
    if len(selectable) > MIN_SELECTABLE_CATEGORIES:
        cat = selectable[-1]
        adapted.technical_skills_order.remove(cat)
        adapted.technical_skills_items_order.pop(cat, None)
        return f"Dropped skill category {cat}"
    return None


def _trim_last_bullet(adapted: AdaptedCV, master: MasterCV) -> Optional[str]:
    return _trim_bullet(adapted)


# Automation CVs never show fewer than this many AI projects with bullets.
MIN_AUTOMATION_PROJECTS = AUTOMATION_MIN_PROJECTS


def _trim_project_to_more(adapted: AdaptedCV, master: MasterCV) -> Optional[str]:
    # The lowest-ranked project keeps its name, on the "More projects" line.
    if len(adapted.selected_ai_projects_in_order) > MIN_AUTOMATION_PROJECTS:
        moved = adapted.selected_ai_projects_in_order.pop()
        adapted.ai_project_bullet_lists.pop(moved, None)
        adapted.more_projects = sorted({*adapted.more_projects, moved})
        return f"Dropped AI project {moved} to the More projects line"
    return None


def _trim_project_bullet(adapted: AdaptedCV, master: MasterCV) -> Optional[str]:
    # Second bullets go from the lowest-ranked project first; every project keeps one.
    for p in reversed(adapted.selected_ai_projects_in_order):
        picks = adapted.ai_project_bullet_lists.get(p, [])
        if len(picks) > 1:
            return f"Dropped bullet {picks.pop()} of AI project {p}"
    return None


# Automation order (design round 7, Q4 answered 2026-11-07): soft skills, credits,
# the lowest-ranked project to the "More projects" line, second bullets, then
# employment bullets as today. Transferable bullets are never trimmed.
_AUTOMATION_ORDER = (
    _trim_soft_skills, _trim_credit, _trim_project_to_more, _trim_project_bullet, _trim_last_bullet,
)
# AI projects are the core evidence on an AI job, so there they go only after
# the optional skill categories; elsewhere they go first.
_ORDER = (_trim_ai_project, _trim_soft_skills, _trim_credit, _trim_skill_category, _trim_last_bullet)
_AI_ORDER = (_trim_soft_skills, _trim_credit, _trim_skill_category, _trim_ai_project, _trim_last_bullet)


def trim_once(adapted: AdaptedCV, master: MasterCV) -> Optional[str]:
    """Remove the next least valuable piece; ``None`` when nothing is left."""

    if adapted.role_archetype == RoleArchetype.ai_automation:
        order = _AUTOMATION_ORDER
    elif adapted.role_archetype == RoleArchetype.ai_ml:
        order = _AI_ORDER
    else:
        order = _ORDER
    for step in order:
        note = step(adapted, master)
        if note is not None:
            return note
    return None


def fit_to_pages(
    adapted: AdaptedCV,
    master: MasterCV,
    render: Callable[[AdaptedCV], int],
    *,
    max_pages: int = MAX_PAGES,
) -> FitResult:
    """Render, then trim and re-render until the CV fits ``max_pages``.

    ``adapted`` is trimmed in place, so the last render matches it. Each trim
    also goes into its ``diff_log`` before the next render, so the record of
    what was cut survives a render that raises.
    """

    result = FitResult(pages=render(adapted))
    if result.pages < 1:
        # Page objects packed in object streams aren't counted; a 0 must not
        # pass as "fits".
        result.notes.append(f"Couldn't count the PDF's pages; check by hand that it fits {max_pages} pages.")
    while result.pages > max_pages:
        note = trim_once(adapted, master)
        if note is None:
            result.notes.append(
                f"CV is still {result.pages} pages after trimming; cut content by hand."
            )
            break
        result.notes.append(note + f" to fit {max_pages} pages")
        adapted.diff_log.append(result.notes[-1])
        result.pages = render(adapted)
    return result

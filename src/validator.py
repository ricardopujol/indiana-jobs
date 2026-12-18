"""Post-LLM safety net.

The adapter prompt forbids fabrication; this module enforces it. Errors block
rendering, warnings get printed.

The structure: each WorkExperience entry can have project-nested responsibilities
and/or company-direct responsibilities. The adapted CV may reorder, drop, or
rewrite responsibilities (within the limits set by the prompt). This module
enforces:

* No new technical-skill items / categories.
* Every company_index, project_index, and responsibility id must exist.
* Every soft_skills_selected index must exist.
* chosen_summary_source must be valid.
* The summary states time only in the locked sentence, and a rewrite only as
  its original bullet does (see src/time_words.py); the other summary checks
  warn (see src/summary_guard.py).
* (warning) bullet rewrites preserve proper nouns / numbers / years.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

from src import automation_mode, summary_guard
from src.time_words import rewrite_time_keys
from src.schema import (
    AUTOMATION_BULLETS_PER_PROJECT,
    AdaptedCV,
    ContentPolicy,
    MasterCV,
    Responsibility,
    RoleArchetype,
    SupplementalExperience,
)


# ---------------------------------------------------------------------------
# Report container
# ---------------------------------------------------------------------------


@dataclass
class ValidationReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # The rewrite-drift subset of ``warnings``: what rewrite_drift_block gates.
    rewrite_drift: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def extend(
        self,
        *,
        errors: list[str] | None = None,
        warnings: list[str] | None = None,
    ) -> None:
        if errors:
            self.errors.extend(errors)
        if warnings:
            self.warnings.extend(warnings)


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------


def _job_skill_view(adapted: AdaptedCV, master: MasterCV):
    """(category -> items this job can show, selectable categories, items allowed per category)."""

    if adapted.skill_groups:  # ai_automation: config's groups, all selectable
        skills = adapted.skill_groups
        return skills, set(skills), {c: set(items) for c, items in skills.items()}
    skills = master.skills_for_job(adapted.hidden_skills, adapted.folded_skills, adapted.hidden_categories)
    allowed = {
        c: set(master.technical_skills.get(c, [])) | {i for i, t in adapted.folded_skills.items() if t == c}
        for c in skills
    }
    return skills, set(master.selectable_skill_categories), allowed


def check_no_fabricated_skills(adapted: AdaptedCV, master: MasterCV) -> list[str]:
    """Every category and every item in technical_skills must exist in master."""

    errors: list[str] = []
    flat = master.all_technical_skills_flat()
    for group, group_items in adapted.skill_groups.items():
        for item in group_items:
            if item not in flat:
                errors.append(f"Skill group '{group}' lists '{item}', which isn't a master skill.")
    # The categories this job shows: hidden skills removed, folded ones moved
    # (or, on an automation job, its skill groups).
    skills, selectable, allowed = _job_skill_view(adapted, master)
    master_categories = set(skills)

    extra_categories = set(adapted.technical_skills_order) - master_categories
    for c in sorted(extra_categories):
        errors.append(f"Skill category '{c}' not present in master CV.")

    for c in sorted({c for c in adapted.technical_skills_order
                     if adapted.technical_skills_order.count(c) > 1}):
        errors.append(f"Skill category '{c}' appears more than once in technical_skills_order.")

    missing_categories = (
        master_categories - selectable - set(adapted.technical_skills_order)
    )
    for c in sorted(missing_categories):
        errors.append(f"Skill category '{c}' missing from technical_skills_order.")

    # A listed selectable category without items would make the renderer fall
    # back to the full master list.
    for c in adapted.technical_skills_order:
        if c in selectable and not adapted.technical_skills_items_order.get(c):
            errors.append(
                f"Selectable skill category '{c}' is listed but has no items selected."
            )

    hidden = set(adapted.hidden_skills)
    for category, items in adapted.technical_skills_items_order.items():
        if category not in master_categories:
            errors.append(
                f"technical_skills_items_order references unknown category '{category}'."
            )
            continue
        master_items = allowed[category]
        for item in items:
            if item not in master_items:
                errors.append(
                    f"Fabricated skill in '{category}': '{item}' "
                    f"is not in master.technical_skills['{category}']."
                )
            elif item in hidden:
                errors.append(f"Hidden skill in '{category}': '{item}' isn't shown on this job.")
            elif adapted.folded_skills.get(item, category) != category:
                errors.append(f"Folded skill in '{category}': '{item}' moved to '{adapted.folded_skills[item]}'.")
        # A reorder-only category must match this job's view of it.
        shown = skills.get(category, [])
        if category in selectable:
            if len(items) != len(set(items)):
                errors.append(
                    f"technical_skills_items_order['{category}'] has duplicated items."
                )
        elif sorted(i for i in items if i not in hidden) != sorted(shown):
            errors.append(
                f"technical_skills_items_order['{category}'] is not a permutation "
                f"of master.technical_skills['{category}']. Items dropped or duplicated."
            )

    return errors


def check_no_fabricated_companies(adapted: AdaptedCV, master: MasterCV) -> list[str]:
    """Every company_index must be a valid master index."""

    errors: list[str] = []
    n = len(master.work_experience)
    for entry in adapted.experience_order:
        if entry.company_index < 0 or entry.company_index >= n:
            errors.append(
                f"experience_order references invalid company_index "
                f"{entry.company_index} (master has {n} entries)."
            )
    return errors


def check_project_indices(adapted: AdaptedCV, master: MasterCV) -> list[str]:
    """Every project_index must be valid for its parent company."""

    errors: list[str] = []
    n = len(master.work_experience)
    for entry in adapted.experience_order:
        if not (0 <= entry.company_index < n):
            continue
        master_projects = master.work_experience[entry.company_index].projects
        seen: set[int] = set()
        for proj_entry in entry.projects_in_order:
            if not (0 <= proj_entry.project_index < len(master_projects)):
                errors.append(
                    f"experience_order[{entry.company_index}] references invalid "
                    f"project_index {proj_entry.project_index} "
                    f"(company has {len(master_projects)} projects)."
                )
            elif proj_entry.project_index in seen:
                errors.append(
                    f"experience_order[{entry.company_index}] lists project_index "
                    f"{proj_entry.project_index} more than once."
                )
            seen.add(proj_entry.project_index)
    return errors


def check_responsibility_ids_exist(
    adapted: AdaptedCV, master: MasterCV
) -> list[str]:
    """Every responsibility id referenced must exist in master at the right scope."""

    errors: list[str] = []
    n = len(master.work_experience)
    for entry in adapted.experience_order:
        if not (0 <= entry.company_index < n):
            continue
        exp = master.work_experience[entry.company_index]

        # Project-nested responsibilities
        for proj_entry in entry.projects_in_order:
            if not (0 <= proj_entry.project_index < len(exp.projects)):
                continue
            proj = exp.projects[proj_entry.project_index]
            valid = {r.id for r in proj.responsibilities}
            for rid in proj_entry.responsibility_ids_in_order:
                if rid not in valid:
                    errors.append(
                        f"Responsibility id '{rid}' not found in "
                        f"master.work_experience[{entry.company_index}]"
                        f".projects[{proj_entry.project_index}].responsibilities."
                    )
            for rid in proj_entry.responsibility_rewrites:
                if rid not in valid:
                    errors.append(
                        f"Rewrite references unknown responsibility id '{rid}' "
                        f"(company {entry.company_index}, project "
                        f"{proj_entry.project_index})."
                    )

        # Company-direct responsibilities
        valid_direct = {r.id for r in exp.responsibilities}
        for rid in entry.direct_responsibility_ids_in_order:
            if rid not in valid_direct:
                errors.append(
                    f"Responsibility id '{rid}' not found in "
                    f"master.work_experience[{entry.company_index}].responsibilities."
                )
        for rid in entry.direct_responsibility_rewrites:
            if rid not in valid_direct:
                errors.append(
                    f"Rewrite references unknown responsibility id '{rid}' "
                    f"(company {entry.company_index} direct responsibilities)."
                )
    return errors


def check_summary_source_valid(adapted: AdaptedCV, master: MasterCV) -> list[str]:
    src = adapted.chosen_summary_source
    ps = master.professional_summary
    mode = getattr(adapted.role_archetype, "value", adapted.role_archetype)
    # A mode with its own locked sentence and variant uses that variant, and
    # no other job may borrow it: its time words only pass under that mode's lock.
    if mode in ps.mode_locked_sentences and mode in ps.variants and src != mode:
        return [f"chosen_summary_source '{src}' on an {mode} job; it must be the '{mode}' variant."]
    if src in ps.mode_locked_sentences and src != mode:
        return [f"chosen_summary_source '{src}' is the {src} mode's variant; this job is {mode or 'unclassified'}."]
    if src == "summary_text":
        return []
    if src in ps.variants:
        return []
    return [
        f"chosen_summary_source '{src}' is neither 'summary_text' nor a key in "
        f"professional_summary.variants ({list(ps.variants)})."
    ]


def check_ai_project_bullet_lists(
    adapted: AdaptedCV, supplemental: SupplementalExperience
) -> list[str]:
    """Automation CVs: bullet choices name real bullets of selected projects,
    at most 2, once each; "More projects" names real, unselected ones."""

    errors: list[str] = []
    projects = supplemental.ai_projects
    selected = set(adapted.selected_ai_projects_in_order)
    for p, picks in adapted.ai_project_bullet_lists.items():
        if p not in selected or not 0 <= p < len(projects):
            errors.append(f"ai_project_bullet_lists names AI project {p}, which isn't selected.")
            continue
        n = len(projects[p].bullets)
        bad = [b for b in picks if not 0 <= b < n]
        if bad:
            errors.append(f"ai_project_bullet_lists[{p}] names bullet(s) {bad}; '{projects[p].title}' has {n}.")
        if len(picks) != len(set(picks)):
            errors.append(f"ai_project_bullet_lists[{p}] repeats a bullet.")
        if len(picks) > AUTOMATION_BULLETS_PER_PROJECT:
            errors.append(
                f"ai_project_bullet_lists[{p}] shows {len(picks)} bullets; the most is {AUTOMATION_BULLETS_PER_PROJECT}."
            )
    for p in adapted.more_projects:
        if p in selected or not 0 <= p < len(projects):
            errors.append(f"more_projects names AI project {p}, which is selected or doesn't exist.")
    return errors


def check_transferable_companies(adapted: AdaptedCV, master: MasterCV) -> list[str]:
    """A company shown with its transferable bullets has some, and shows nothing else."""

    errors: list[str] = []
    n = len(master.work_experience)
    for i in adapted.transferable_companies:
        if not 0 <= i < n or not master.work_experience[i].transferable_bullets:
            errors.append(f"transferable_companies names company {i}, which has no transferable_bullets.")
    for entry in adapted.experience_order:
        if entry.company_index in adapted.transferable_companies and (
            entry.projects_in_order or entry.direct_responsibility_ids_in_order
            or entry.direct_responsibility_rewrites
        ):
            errors.append(
                f"Company {entry.company_index} shows its transferable_bullets, so it can't list projects or bullets too."
            )
    return errors


def check_mode_fields(adapted: AdaptedCV, master: MasterCV) -> list[str]:
    """Automation jobs show every past job's transferable bullets; other jobs
    leave the automation fields empty."""

    if adapted.role_archetype == RoleArchetype.ai_automation:
        need = [i for i, e in enumerate(master.work_experience) if e.transferable_bullets]
        return [
            f"Company {i} has transferable_bullets but doesn't show them on this ai_automation job."
            for i in need if i not in adapted.transferable_companies
        ]
    return [
        f"'{name}' is set, but only ai_automation jobs use it."
        for name in automation_mode.MODE_FIELDS if getattr(adapted, name)
    ]


def find_banned_phrase(text: str, phrases: Sequence[str]) -> str | None:
    """First banned phrase found in ``text``, else None.

    Case-insensitive, anchored on the phrase's leading word boundary only, so
    "ML Engineer" doesn't hit "HTML engineer" but "AAA" still catches "AAAs"
    and "AI Engineer" catches "AI Engineering". Words may be separated by any
    run of whitespace, hyphens or dashes ("Machine-Learning", non-breaking
    spaces), and zero-width characters are ignored.
    """

    text = _ZERO_WIDTH_RE.sub("", text)
    for phrase in phrases:
        parts = [re.escape(p) for p in _PHRASE_SEP_RE.split(phrase.strip()) if p]
        if parts and re.search(
            r"(?<!\w)" + _PHRASE_JOIN.join(parts), text, re.IGNORECASE
        ):
            return phrase
    return None


# Whitespace (incl. NBSP), hyphen, U+2010 hyphen, en and em dashes.
_PHRASE_SEP_RE = re.compile(r"[\s\-\u2010\u2013\u2014]+")
# Between a phrase's words, zero or more separators: once zero-width
# characters are stripped, "AI\u200bEngineer" reads "AIEngineer".
_PHRASE_JOIN = r"[\s\-\u2010\u2013\u2014]*"
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")


def check_banned_phrases(
    adapted: AdaptedCV, policy: ContentPolicy
) -> list[str]:
    """Hard-fail if any banned phrase appears in summary or rewrites.

    Matching follows find_banned_phrase. Each violation reports the phrase
    and where it was found so the user can edit / re-render.
    """

    if not policy.banned_phrases:
        return []
    errors: list[str] = []

    def _scan(text: str, where: str) -> None:
        if not text:
            return
        for phrase in policy.banned_phrases:
            if find_banned_phrase(text, [phrase]):
                errors.append(f"Banned phrase '{phrase}' found in {where}.")

    _scan(adapted.summary_text, "summary_text")
    for entry in adapted.experience_order:
        for proj_entry in entry.projects_in_order:
            for rid, new_text in proj_entry.responsibility_rewrites.items():
                _scan(new_text, f"rewrite of '{rid}'")
        for rid, new_text in entry.direct_responsibility_rewrites.items():
            _scan(new_text, f"rewrite of '{rid}'")
    return errors


def check_company_order_preserved(
    adapted: AdaptedCV, master: MasterCV
) -> list[str]:
    """Company indices in experience_order must be monotonically increasing.

    This enforces the rule that the adapter cannot reorder companies —
    it must keep master.work_experience order. Relevance is expressed via
    bullet selection, not company position.
    """

    indices = [e.company_index for e in adapted.experience_order]
    # Filter out invalid indices (already caught by fabricated-companies check).
    valid = [i for i in indices if 0 <= i < len(master.work_experience)]
    # Must be strictly ascending: no reordering AND no duplicates.
    if valid != sorted(set(valid)):
        return [
            "Company order in experience_order does not match master.work_experience "
            f"order. Got indices {indices}; must be strictly ascending with no duplicates."
        ]
    return []


def check_soft_skills_in_range(adapted: AdaptedCV, master: MasterCV) -> list[str]:
    errors: list[str] = []
    n = len(master.soft_skills)
    for idx in adapted.soft_skills_selected:
        if idx < 0 or idx >= n:
            errors.append(
                f"soft_skills_selected references invalid index {idx} "
                f"(master has {n} soft skills)."
            )
    return errors


def check_supplemental_credit_indices(
    adapted: AdaptedCV, supplemental: SupplementalExperience
) -> list[str]:
    """Every selected_credits_in_order index must exist, and appear once."""

    errors: list[str] = []
    n = len(supplemental.credits)
    seen: set[int] = set()
    for idx in adapted.selected_credits_in_order:
        if idx < 0 or idx >= n:
            errors.append(
                f"selected_credits_in_order references invalid index {idx} "
                f"(supplemental has {n} credits)."
            )
        elif idx in seen:
            errors.append(f"selected_credits_in_order has duplicate index {idx}.")
        seen.add(idx)
    return errors


def check_ai_project_indices(
    adapted: AdaptedCV, supplemental: SupplementalExperience
) -> list[str]:
    """Every selected_ai_projects_in_order index must exist, and appear once."""

    errors: list[str] = []
    n = len(supplemental.ai_projects)
    seen: set[int] = set()
    for idx in adapted.selected_ai_projects_in_order:
        if idx < 0 or idx >= n:
            errors.append(
                f"selected_ai_projects_in_order references invalid index {idx} "
                f"(supplemental has {n} AI projects)."
            )
        elif idx in seen:
            errors.append(f"selected_ai_projects_in_order has duplicate index {idx}.")
        seen.add(idx)
    return errors


def check_mandatory_soft_skills_present(
    adapted: AdaptedCV, master: MasterCV
) -> list[str]:
    """Every soft skill marked mandatory in the master must appear in the
    adapter's selection. The adapter may still drop or reorder non-mandatory
    ones based on JD relevance."""

    selected = set(adapted.soft_skills_selected)
    errors: list[str] = []
    for idx, ss in enumerate(master.soft_skills):
        if ss.mandatory and idx not in selected:
            errors.append(
                f"Mandatory soft skill '{ss.category}' (index {idx}) is missing "
                f"from soft_skills_selected."
            )
    return errors


# Heuristic helpers ----------------------------------------------------------

# Capitalized multi-word proper nouns. Conservative: 2+ chars starting upper.
_PROPER_NOUN_RE = re.compile(r"\b[A-Z][A-Za-z0-9]+(?:[ -][A-Z][A-Za-z0-9]+)*\b")
_YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")
# Numbers with optional decimal and optional %; trailing \b dropped so "42%"
# doesn't decay to "42".
_NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?%?")

_LEADING_VERB_STOPLIST = {
    "Built", "Created", "Designed", "Developed", "Implemented", "Led", "Managed",
    "Optimized", "Owned", "Reduced", "Shipped", "Wrote", "Authored", "Migrated",
    "Refactored", "Released", "Maintained", "Drove", "Architected", "Integrated",
    "Composed", "Mixed", "Mastered", "Recorded", "Scored", "Modernized",
    "Improved", "Standalone", "Formulated", "Mentored", "Utilized", "Used",
    "Diseñé", "Implementé", "Lideré", "Construí", "Optimicé", "Compuse",
    "Mezclé", "Grabé", "Escribí",
}


def _proper_nouns(text: str) -> set[str]:
    """Extract proper nouns. Strips leading action-verb tokens so "Owned Wwise"
    yields "Wwise" rather than the whole span — otherwise every verb-led
    rewrite that names a tool would warn."""

    out: set[str] = set()
    for m in _PROPER_NOUN_RE.finditer(text):
        parts = m.group(0).split()
        while parts and parts[0] in _LEADING_VERB_STOPLIST:
            parts.pop(0)
        if parts:
            out.add(" ".join(parts))
    return out


def _years(text: str) -> set[str]:
    return {m.group(0) for m in _YEAR_RE.finditer(text)}


def _numbers(text: str) -> set[str]:
    return {m.group(0) for m in _NUMBER_RE.finditer(text)}


def _company_context(master: MasterCV, company_index: int) -> str:
    """Aggregate every text-bearing field for a company into one big string.

    Used as the haystack when checking whether a rewrite introduced a new
    proper noun / number — if the term shows up anywhere in the company's
    data, the rewrite is considered grounded.
    """

    if not (0 <= company_index < len(master.work_experience)):
        return ""
    exp = master.work_experience[company_index]
    parts: list[str] = [exp.company, exp.role]
    parts.extend(exp.notable_clients)
    parts.extend(str(v) for v in exp.metrics.values())
    for r in exp.responsibilities:
        parts.append(r.text)
    for proj in exp.projects:
        parts.append(proj.title)
        parts.extend(proj.roles)
        if proj.platform:
            parts.append(proj.platform)
        if proj.type:
            parts.append(proj.type)
        parts.extend(proj.highlights)
        parts.extend(proj.technologies)
        parts.extend(str(v) for v in proj.metrics.values())
        for r in proj.responsibilities:
            parts.append(r.text)
    return " ".join(parts)


def _find_responsibility(
    master: MasterCV, company_index: int, rid: str
) -> Responsibility | None:
    if not (0 <= company_index < len(master.work_experience)):
        return None
    exp = master.work_experience[company_index]
    for r in exp.responsibilities:
        if r.id == rid:
            return r
    for proj in exp.projects:
        for r in proj.responsibilities:
            if r.id == rid:
                return r
    return None


def check_rewrite_time_claims(adapted: AdaptedCV, master: MasterCV) -> list[str]:
    """A rewrite may state time ("5 years", "since 2020") only as its original
    bullet already does: same qualifier, count and unit, as many times, EN/ES
    aliased (error, like the summary's time words)."""

    errors: list[str] = []
    for entry in adapted.experience_order:
        # Every rewrite map separately: a duplicate project entry must not
        # overwrite (and hide) another entry's rewrite.
        rewrites = [
            *entry.direct_responsibility_rewrites.items(),
            *(item for pe in entry.projects_in_order for item in pe.responsibility_rewrites.items()),
        ]
        for rid, new_text in rewrites:
            original = _find_responsibility(master, entry.company_index, rid)
            allowed = rewrite_time_keys(original.text) if original else Counter()
            added = sorted((rewrite_time_keys(new_text) - allowed).elements())
            if added:
                errors.append(
                    f"Rewrite of '{rid}' states time its original bullet doesn't "
                    f"({', '.join(repr(p) for p in added)})."
                )
    return errors


def check_rewrite_preserves_facts(
    adapted: AdaptedCV,
    master: MasterCV,
    *,
    length_drift_pct: int = 25,
) -> list[str]:
    """Heuristic drift detector for rewrites. Warnings only."""

    warnings: list[str] = []
    threshold = length_drift_pct / 100.0

    def _check_one(rid: str, new_text: str, company_index: int) -> None:
        original = _find_responsibility(master, company_index, rid)
        if original is None:
            return  # already flagged
        ctx = _company_context(master, company_index)
        ctx_proper = _proper_nouns(ctx)
        ctx_years = _years(ctx)
        ctx_numbers = _numbers(ctx)

        orig_proper = _proper_nouns(original.text)
        orig_years = _years(original.text)
        orig_numbers = _numbers(original.text)

        new_proper = _proper_nouns(new_text)
        new_years = _years(new_text)
        new_numbers = _numbers(new_text)

        for pn in new_proper - orig_proper - ctx_proper:
            warnings.append(
                f"Rewrite of '{rid}' introduces proper noun '{pn}' "
                f"not in original or company context."
            )
        for yr in new_years - orig_years - ctx_years:
            warnings.append(
                f"Rewrite of '{rid}' introduces year '{yr}' "
                f"not in original or company context."
            )
        for num in new_numbers - orig_numbers - ctx_numbers:
            warnings.append(
                f"Rewrite of '{rid}' introduces number '{num}' "
                f"not in original or company context."
            )

        o_len = max(len(original.text), 1)
        ratio = abs(len(new_text) - len(original.text)) / o_len
        if ratio > threshold:
            warnings.append(
                f"Rewrite of '{rid}' length drift {int(ratio * 100)}% "
                f"(>{length_drift_pct}% off original)."
            )

    for entry in adapted.experience_order:
        for proj_entry in entry.projects_in_order:
            for rid, new_text in proj_entry.responsibility_rewrites.items():
                _check_one(rid, new_text, entry.company_index)
        for rid, new_text in entry.direct_responsibility_rewrites.items():
            _check_one(rid, new_text, entry.company_index)

    return warnings


# ---------------------------------------------------------------------------
# Top-level entry point
# ---------------------------------------------------------------------------


def validate_all(
    adapted: AdaptedCV,
    master: MasterCV,
    policy: ContentPolicy | None = None,
    *,
    supplemental: SupplementalExperience | None = None,
    length_drift_pct: int = 25,
) -> ValidationReport:
    """Run every check; classify by severity."""

    report = ValidationReport()

    report.errors.extend(check_no_fabricated_skills(adapted, master))
    report.errors.extend(check_no_fabricated_companies(adapted, master))
    report.errors.extend(check_company_order_preserved(adapted, master))
    report.errors.extend(check_project_indices(adapted, master))
    report.errors.extend(check_responsibility_ids_exist(adapted, master))
    report.errors.extend(check_summary_source_valid(adapted, master))
    report.errors.extend(summary_guard.check_summary_time_words(adapted, master))
    report.errors.extend(check_rewrite_time_claims(adapted, master))
    report.errors.extend(check_transferable_companies(adapted, master))
    report.errors.extend(check_mode_fields(adapted, master))
    report.errors.extend(check_soft_skills_in_range(adapted, master))
    report.errors.extend(check_mandatory_soft_skills_present(adapted, master))
    if supplemental is not None:
        report.errors.extend(
            check_supplemental_credit_indices(adapted, supplemental)
        )
        report.errors.extend(check_ai_project_indices(adapted, supplemental))
        report.errors.extend(check_ai_project_bullet_lists(adapted, supplemental))
    if policy is not None:
        report.errors.extend(check_banned_phrases(adapted, policy))

    report.rewrite_drift = check_rewrite_preserves_facts(
        adapted, master, length_drift_pct=length_drift_pct
    )
    report.warnings.extend(report.rewrite_drift)
    report.warnings.extend(
        summary_guard.check_summary_length_drift(
            adapted, master, length_drift_pct=length_drift_pct
        )
    )
    report.warnings.extend(
        summary_guard.check_summary_numbers_grounded(adapted, master, supplemental)
    )
    report.warnings.extend(
        summary_guard.check_summary_proper_nouns(adapted, master, supplemental)
    )

    return report

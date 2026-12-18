"""Adapt a master CV against a parsed JD."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from src import automation_mode
from src.job_rules import demote_categories, hidden_gated_skills
from src.llm_client import LLMClient, call_claude_json
from src.time_words import fill_locked
from src.schema import (
    AdaptedCV,
    ContentPolicy,
    MasterCV,
    ParsedJD,
    RoleArchetype,
    SupplementalExperience,
)

_PROMPT_PATH = Path(__file__).parent / "prompts" / "cv_adapter.md"


_AUTOMATION_PROMPT_PATH = Path(__file__).parent / "prompts" / "cv_adapter_automation.md"


def _load_system_prompt(archetype: RoleArchetype | None = None) -> str:
    """The adapter's system prompt; automation jobs get the mode's addendum
    after it, so every other job's prompt stays byte for byte the same."""
    base = _PROMPT_PATH.read_text(encoding="utf-8")
    if automation_mode.is_automation(archetype):
        return base + "\n\n" + _AUTOMATION_PROMPT_PATH.read_text(encoding="utf-8")
    return base


def _without_edit_fields(raw: Any) -> Any:
    """The model's reply without hidden_companies / hidden_projects: those are cv_edit's, never the adapter's."""
    if not isinstance(raw, dict):
        return raw
    out = {k: v for k, v in raw.items() if k != "hidden_companies"}
    if isinstance(out.get("experience_order"), list):
        out["experience_order"] = [
            {k: v for k, v in e.items() if k != "hidden_projects"} if isinstance(e, dict) else e
            for e in out["experience_order"]
        ]
    return out


def _sanitize_skill_order(adapted: AdaptedCV, master: MasterCV) -> list[str]:
    """Force technical_skills_order / technical_skills_items_order to be a strict
    REORDERING of the master skills — never adding or dropping any.

    The adapter prompt instructs the model to reorder skills only, but models
    occasionally inject a JD-relevant skill that isn't in the master (e.g.
    'Google Drive'), which the anti-fabrication validator then rejects, failing
    the whole run. We treat the model's ordering as a *hint* and rebuild the
    fields deterministically: keep the model's order for known items, drop any
    fabricated ones, and append any master items the model omitted (in master
    order). The result is always a valid permutation, so the validator passes —
    while still never inventing a skill (we only ever drop or restore).

    Categories in ``master.selectable_skill_categories`` are the exception:
    the model picks a JD-relevant subset, so omitted items and categories are
    not restored, and a selectable category left with no valid items is
    dropped rather than rendered empty.

    Returns human-readable notes about corrections (folded into diff_log so the
    change is transparent in the analysis note). Empty when nothing was wrong.
    """
    notes: list[str] = []
    selectable = set(master.selectable_skill_categories)

    new_items: dict[str, list[str]] = {}
    for cat in _sanitize_categories(adapted, master, selectable, notes):
        kept = _sanitize_items(
            cat,
            adapted.technical_skills_items_order.get(cat, []),
            master.technical_skills[cat],
            restore=cat not in selectable,
            notes=notes,
        )
        if kept or cat not in selectable:
            new_items[cat] = kept
        else:
            notes.append(f"Hid selectable skill category '{cat}' — no valid items selected")
    adapted.technical_skills_order = list(new_items)
    adapted.technical_skills_items_order = new_items
    return notes


def _sanitize_categories(
    adapted: AdaptedCV, master: MasterCV, selectable: set[str], notes: list[str]
) -> list[str]:
    """Category order: the model's order of known categories (deduplicated),
    then every omitted non-selectable category in master order. A selectable
    category left out of the order stays hidden, even if it has items."""

    master_skills = master.technical_skills
    order = adapted.technical_skills_order or []
    ordered = list(dict.fromkeys(c for c in order if c in master_skills))
    unknown = list(dict.fromkeys(
        c for c in [*order, *adapted.technical_skills_items_order] if c not in master_skills
    ))
    if unknown:
        notes.append(
            "Removed unknown skill categor"
            + ("ies" if len(unknown) > 1 else "y")
            + ": " + ", ".join(unknown)
        )
    for c in adapted.technical_skills_items_order:
        if c in selectable and c not in ordered:
            notes.append(
                f"Ignored items for selectable skill category '{c}' — "
                f"it's not in technical_skills_order"
            )
    ordered.extend(c for c in master_skills if c not in selectable and c not in ordered)
    return ordered


def _sanitize_items(
    cat: str,
    proposed: list[str],
    master_items: list[str],
    *,
    restore: bool,
    notes: list[str],
) -> list[str]:
    """The model's order of known items (deduplicated, fabricated ones
    dropped), plus, when ``restore``, every omitted master item in order."""

    kept: list[str] = []
    fabricated: list[str] = []
    for it in proposed:
        if it not in master_items:
            fabricated.append(it)
        elif it not in kept:
            kept.append(it)
    if restore:
        kept.extend(it for it in master_items if it not in kept)
    if fabricated:
        notes.append(f"Removed non-master skill(s) from '{cat}': " + ", ".join(fabricated))
    return kept


def _hidden_for_job(
    master: MasterCV, parsed_jd: ParsedJD, policy: ContentPolicy, jd_text: str
) -> set[str]:
    """Master skill items this job doesn't show: gated skills the posting
    never names, plus the AI-job hidden list on AI jobs. (Hidden categories
    are left out whole by ``skills_for_job``, not by item name, so a skill
    they share with a shown category stays there.)"""

    hidden = hidden_gated_skills(policy.jd_gated_skills, jd_text)
    if parsed_jd.role_archetype == RoleArchetype.ai_ml:
        hidden |= set(policy.ai_jobs.hidden_skills)
    return hidden & master.all_technical_skills_flat()


def _folded_for_job(master: MasterCV, parsed_jd: ParsedJD, policy: ContentPolicy) -> dict[str, str]:
    """AI jobs: master skill items that move into another category."""

    if parsed_jd.role_archetype != RoleArchetype.ai_ml:
        return {}
    items = master.all_technical_skills_flat()
    return {
        item: target for item, target in policy.ai_jobs.fold_skills.items()
        if item in items and target in master.technical_skills
    }


def _apply_ai_job_rules(adapted: AdaptedCV, policy: ContentPolicy) -> list[str]:
    """AI jobs: demoted categories leave the top 3, projects are capped."""

    rules = policy.ai_jobs
    notes: list[str] = []
    order = demote_categories(adapted.technical_skills_order, set(rules.never_in_top_3))
    moved = [c for c in adapted.technical_skills_order[:3] if c in rules.never_in_top_3 and c not in order[:3]]
    if moved:
        notes.append("Moved " + ", ".join(moved) + " out of the top 3 skill categories (AI job)")
    adapted.technical_skills_order = order
    adapted.technical_skills_items_order = {
        c: adapted.technical_skills_items_order[c] for c in order
    }
    if len(adapted.selected_ai_projects_in_order) > rules.max_projects:
        notes.append(f"Kept the first {rules.max_projects} selected AI projects (AI job)")
        adapted.selected_ai_projects_in_order = adapted.selected_ai_projects_in_order[: rules.max_projects]
    return notes


def _sanitize_project_bullets(
    adapted: AdaptedCV, supplemental: SupplementalExperience
) -> list[str]:
    """Keep bullet choices only for selected projects and real bullets."""

    projects = supplemental.ai_projects
    selected = set(adapted.selected_ai_projects_in_order)
    kept = {
        p: b for p, b in adapted.ai_project_bullets.items()
        if p in selected and 0 <= p < len(projects) and 0 <= b < len(projects[p].bullets)
    }
    dropped = sorted(set(adapted.ai_project_bullets) - set(kept))
    adapted.ai_project_bullets = kept
    notes = []
    if dropped:
        notes.append("Ignored AI project bullet choices for project(s) " + ", ".join(map(str, dropped)))
    # The renderer falls back to the first bullet, which may not be the one
    # the model argued for: say so where the run is reviewed.
    return notes + missing_bullet_notes(adapted, supplemental)


def missing_bullet_notes(adapted: AdaptedCV, supplemental: SupplementalExperience) -> list[str]:
    """One line per selected AI project with no bullet choice (the diff_log
    and the CLI warning share this wording)."""

    projects = supplemental.ai_projects
    return [
        f"No bullet chosen for AI project '{projects[p].title}'; it shows its first bullet"
        for p in projects_without_bullet_choice(adapted) if 0 <= p < len(projects)
    ]


def projects_without_bullet_choice(adapted: AdaptedCV) -> list[int]:
    """Selected AI projects with no bullet choice, in order (automation jobs
    choose in ``ai_project_bullet_lists``, others in ``ai_project_bullets``)."""

    chosen = (adapted.ai_project_bullet_lists if automation_mode.is_automation(adapted.role_archetype)
              else adapted.ai_project_bullets)
    return [p for p in adapted.selected_ai_projects_in_order if p not in chosen]


def _build_user_message(
    master: MasterCV,
    parsed_jd: ParsedJD,
    policy: ContentPolicy,
    supplemental: SupplementalExperience,
    exclude: dict | None = None,
) -> str:
    parts = [
        "## PARSED_JD",
        json.dumps(parsed_jd.model_dump(mode="json"), indent=2, ensure_ascii=False),
        "",
        "## MASTER_CV",
        json.dumps(master.model_dump(mode="json", exclude=exclude), indent=2, ensure_ascii=False),
        "",
        "## CONTENT_POLICY",
        # Only what the model must follow; the per-job skill rules are applied
        # in code, and listing gated skills here would leak them to the model.
        json.dumps({"banned_phrases": policy.banned_phrases}, indent=2, ensure_ascii=False),
        "",
        "## SUPPLEMENTAL_EXPERIENCE",
        json.dumps(supplemental.model_dump(mode="json"), indent=2, ensure_ascii=False),
    ]
    return "\n".join(parts)


def adapt_cv(
    master_cv: MasterCV,
    parsed_jd: ParsedJD,
    *,
    policy: ContentPolicy | None = None,
    supplemental: SupplementalExperience | None = None,
    client: LLMClient | None = None,
    max_tokens: int = 8192,
    temperature: float = 0.2,
    jd_text: str,
) -> AdaptedCV:
    """Run the adaptation prompt and return a validated AdaptedCV.

    The downstream validator catches semantic violations (fabricated skills,
    missing bullet ids). This function only enforces the JSON schema shape,
    plus the per-job rules: ``jd_text`` is the raw posting, which gated
    skills must appear in to show (empty hides every gated skill, so it has
    no default: a caller that forgot it would hide them silently).
    """

    policy = policy or ContentPolicy()
    supplemental = supplemental or SupplementalExperience()
    # No variant or lock yet means no automation CV: this run falls back to ai_ml
    # with a warning instead of failing (the CLI and other callers keep working).
    parsed_jd, fallback_warning = automation_mode.effective_parsed(master_cv, parsed_jd)
    automation = automation_mode.is_automation(parsed_jd.role_archetype)
    hidden = _hidden_for_job(master_cv, parsed_jd, policy, jd_text)
    if automation:
        # Skills the mode always shows are exempt from the posting gate here only.
        hidden -= set(policy.ai_automation_jobs.always_show_skills)
    folded = _folded_for_job(master_cv, parsed_jd, policy)
    # The model sees the job's own skill view: hidden skills gone (so it
    # can't pick or mention them), folded ones already in their new category.
    hidden_categories = [c for c in policy.hidden_categories if c in master_cv.technical_skills]
    if automation:
        skills = automation_mode.skill_view(master_cv, policy.ai_automation_jobs, hidden)
        selectable = list(skills)
    else:
        skills = master_cv.skills_for_job(hidden, folded, hidden_categories)
        selectable = [c for c in master_cv.selectable_skill_categories if c in skills]
    visible = master_cv.model_copy(update={
        "technical_skills": skills,
        "selectable_skill_categories": selectable,
    })
    # Each mode's model sees only its own summary data (src/automation_mode.py).
    visible, exclude = automation_mode.prompt_view(visible, parsed_jd.role_archetype)
    system = _load_system_prompt(parsed_jd.role_archetype)
    user = _build_user_message(visible, parsed_jd, policy, supplemental, exclude=exclude)

    # An automation job's project picks are checked by title; a bad pick gets one
    # repair retry, then the run fails loudly (never a CV with the wrong projects).
    attempts = 2 if automation else 1
    repair = ""
    for attempt in range(attempts):
        raw = call_claude_json(
            prompt=user + repair,
            system=system,
            max_tokens=max_tokens,
            temperature=temperature,
            client=client,
            label="cv_adapter",
        )

        try:
            adapted = AdaptedCV.model_validate(_without_edit_fields(raw))
        except ValidationError as e:
            raise ValueError(
                f"cv_adapter output failed schema validation: {e}\n--- raw ---\n{raw}"
            ) from e
        pick_errors = automation_mode.resolve_picks(adapted, supplemental.ai_projects) if automation else []
        if not pick_errors:
            break
        if attempt == attempts - 1:
            raise ValueError(
                "cv_adapter's AI project picks don't check out after a retry: " + " ".join(pick_errors)
            )
        repair = (
            "\n\n## FIX_REQUIRED\nYour previous reply's AI project picks were rejected: "
            + " ".join(pick_errors)
            + " Return the whole JSON again with project_picks fixed."
        )

    # Enforce the reorder-only invariant on skills so a model that injects a
    # JD-relevant non-master skill (or drops one) can't fail the whole run.
    # Corrections are logged into diff_log for transparency in the analysis note.
    notes = [fallback_warning] if fallback_warning else []
    notes += _sanitize_skill_order(adapted, visible)
    if parsed_jd.role_archetype == RoleArchetype.ai_ml:
        notes += _apply_ai_job_rules(adapted, policy)
    if automation:
        notes += automation_mode.apply_rules(adapted, master_cv, supplemental, policy.ai_automation_jobs, skills)
    else:
        automation_mode.clear(adapted)  # the model can't set this mode's fields on another job
        notes += _sanitize_project_bullets(adapted, supplemental)
    if notes:
        adapted.diff_log = list(adapted.diff_log) + notes
    adapted.role_archetype = parsed_jd.role_archetype
    adapted.hidden_skills = sorted(hidden)
    adapted.hidden_categories = hidden_categories
    adapted.folded_skills = folded

    # The model may write {{LOCKED}} instead of copying the locked years
    # sentence; substituting it here means it can't be copied almost-verbatim.
    adapted.summary_text = fill_locked(
        adapted.summary_text,
        master_cv.professional_summary.lock_for(parsed_jd.role_archetype, adapted.language.value),
    )

    return adapted

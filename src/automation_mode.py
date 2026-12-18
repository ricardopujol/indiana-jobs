"""The ai_automation CV mode: AI and automation jobs with no audio in them.

Design: documentation/RESUMEADAPTER_JOB_HUNT_DESIGN.md, "The AI / automation
track". On these jobs AI work leads and audio is the background:

* the summary is the ``ai_automation`` variant, opening with the mode's own
  locked sentence (``professional_summary.mode_locked_sentences``);
* skills come in config's fixed groups (``content_policy.ai_automation_jobs``);
* up to 6 AI projects show 2 bullets each, and every other one is named on a
  "More projects" line with the portfolio links;
* past jobs with ``transferable_bullets`` show only those, with their dates.

Every other mode is untouched: its prompt never sees this mode's data, and its
adapted CV never carries this mode's fields.
"""

from __future__ import annotations

from typing import Any, Iterable, Optional

from src.schema import (
    AUTOMATION_BULLETS_PER_PROJECT,
    AUTOMATION_MIN_PROJECTS,
    AdaptedCV,
    AutomationJobRules,
    ExperienceAdaptation,
    MasterCV,
    RoleArchetype,
    SupplementalExperience,
)

MODE = RoleArchetype.ai_automation

# Master fields only this mode's prompt may see (a model_dump ``exclude``).
AUTOMATION_ONLY_FIELDS: dict[str, Any] = {
    "professional_summary": {"mode_locked_sentences"},
    "work_experience": {"__all__": {"transferable_bullets"}},
}


def is_automation(archetype: Any) -> bool:
    return archetype == MODE


def prompt_view(master: MasterCV, archetype: Any) -> tuple[MasterCV, dict[str, Any]]:
    """The master as the adapter's model sees it on this job, and the
    ``exclude`` argument for dumping it into the prompt."""

    ps = master.professional_summary
    if not is_automation(archetype):
        # Mode variants only pass the validator under their own mode's lock.
        variants = {k: v for k, v in ps.variants.items() if k not in ps.mode_locked_sentences}
        summary = ps.model_copy(update={"variants": variants})
        return master.model_copy(update={"professional_summary": summary}), AUTOMATION_ONLY_FIELDS
    summary = ps.model_copy(update={
        "variants": {k: v for k, v in ps.variants.items() if k == MODE.value},
        "locked_sentence": dict(ps.mode_locked_sentences.get(MODE.value, {})),
    })
    jobs = [
        exp.model_copy(update={"projects": [], "responsibilities": []}) if exp.transferable_bullets else exp
        for exp in master.work_experience
    ]
    view = master.model_copy(update={"professional_summary": summary, "work_experience": jobs})
    return view, {"professional_summary": {"mode_locked_sentences"}}


# AdaptedCV fields only this mode sets.
MODE_FIELDS = (
    "project_picks", "ai_project_bullet_lists", "skill_groups", "skill_labels",
    "more_projects", "more_projects_links", "transferable_companies",
)


def skill_view(master: MasterCV, rules: AutomationJobRules, hidden: Iterable[str] = ()) -> dict[str, list[str]]:
    """Group -> the master items it can show on this job, in config order.

    The groups are an allowlist of master items, so they may draw from a
    category hidden on every other CV. Items the master doesn't have (a typo,
    which validate-cv reports, or a pending skill) or this job hides (JD-gated)
    are left out, and a group left empty goes. (``adapt_cv`` has already taken
    ``rules.always_show_skills`` out of ``hidden``; that exemption lives there.)"""

    have = master.all_technical_skills_flat()
    gone = set(hidden)
    view = {g.key: [i for i in g.items if i in have and i not in gone] for g in rules.skill_groups}
    return {k: items for k, items in view.items() if items}


def skill_labels(rules: AutomationJobRules, lang: str) -> dict[str, str]:
    return {g.key: g.label.get(lang) or g.label["en"] for g in rules.skill_groups}


def missing_data(master: MasterCV, lang: str) -> Optional[str]:
    """Why this master can't make an automation CV in ``lang`` yet, or None."""

    ps = master.professional_summary
    if MODE.value not in ps.variants:
        return "master_cv.json has no 'ai_automation' summary variant"
    if not (ps.lock_for(MODE, lang) or "").strip():
        return f"master_cv.json has no professional_summary.mode_locked_sentences['ai_automation']['{lang}']"
    return None


def effective_parsed(master: MasterCV, parsed: Any) -> tuple[Any, Optional[str]]:
    """The parsed JD this run should use, and a warning when it changed.

    An ``ai_automation`` job whose master lacks the mode's data falls back to
    ``ai_ml`` for the run instead of failing, so the CLI and other callers keep working
    before the data lands. Anything else is returned as is."""

    if not is_automation(parsed.role_archetype):
        return parsed, None
    missing = missing_data(master, parsed.language.value)
    if not missing:
        return parsed, None
    warning = (
        f"Warning: ai_automation job, but {missing}. Built an ai_ml CV for this run instead. "
        "Fix: run scripts/apply_automation_data.py on master_cv.json (see the README)."
    )
    return parsed.model_copy(update={"role_archetype": RoleArchetype.ai_ml}), warning


def clear(adapted: AdaptedCV) -> None:
    """Other jobs: whatever the model wrote into this mode's fields goes."""

    for name in MODE_FIELDS:
        setattr(adapted, name, type(getattr(adapted, name))())


def _bullet_picks(adapted: AdaptedCV, p: int, n: int) -> tuple[list[int], bool]:
    """Up to 2 distinct real bullets for project ``p`` (which has ``n``): the
    model's list, else its single ai_ml-style pick, topped up with the first
    unused bullets. The flag says whether it had to top up."""

    seed = adapted.ai_project_bullet_lists.get(p)
    if seed is None:
        seed = [adapted.ai_project_bullets[p]] if p in adapted.ai_project_bullets else []
    picks = [b for b in dict.fromkeys(seed) if 0 <= b < n][:AUTOMATION_BULLETS_PER_PROJECT]
    want = min(n, AUTOMATION_BULLETS_PER_PROJECT)
    topped_up = len(picks) < want
    for b in range(n):
        if len(picks) >= want:
            break
        if b not in picks:
            picks.append(b)
    return picks, topped_up


def resolve_picks(adapted: AdaptedCV, projects: list) -> list[str]:
    """Turn the model's ``project_picks`` (exact titles) into project indices.

    Titles decide, never indices: a model that counts a long list can be off by
    one and still return valid-looking numbers. An unknown or ambiguous title,
    a repeated pick, or ``selected_ai_projects_in_order`` disagreeing with the
    titles is an error (the caller retries once, then fails). Returns the
    errors; on success sets the selection and the bullet lists."""

    if not projects:
        return []
    picks = adapted.project_picks
    if not picks:
        # Zero picks isn't invalid (the owner, 2026-11-07): no retry and no failure.
        # apply_rules tops the selection up to the floor with a warning.
        return []
    titles = [p.title for p in projects]
    errors: list[str] = []
    indices: list[int] = []
    for pick in picks:
        count = titles.count(pick.title)
        if count == 0:
            errors.append(f"project_picks title {pick.title!r} matches no project; copy a title exactly.")
        elif count > 1:
            errors.append(f"project_picks title {pick.title!r} matches {count} projects, so it's ambiguous.")
        else:
            index = titles.index(pick.title)
            if index in indices:
                errors.append(f"project_picks lists {pick.title!r} twice.")
            indices.append(index)
    if errors:
        return errors
    given = adapted.selected_ai_projects_in_order
    if given and given != indices:
        return [
            f"selected_ai_projects_in_order {given} disagrees with the titles in project_picks "
            f"(which are projects {indices}). Titles win: return matching indices or leave them empty."
        ]
    adapted.selected_ai_projects_in_order = indices
    adapted.ai_project_bullet_lists = {i: list(p.bullets) for i, p in zip(indices, picks)}
    return []


def _next_best(picked: list[int], projects: list, count: int) -> list[int]:
    """``count`` unpicked projects, best first: most tags shared with what's
    already picked (growing as projects are added), then lowest index."""

    chosen = list(picked)
    tags = {t for i in chosen for t in projects[i].tags}
    added: list[int] = []
    for _ in range(count):
        rest = [i for i in range(len(projects)) if i not in chosen]
        if not rest:
            break
        best = max(rest, key=lambda i: (len(tags & set(projects[i].tags)), -i))
        chosen.append(best)
        added.append(best)
        tags |= set(projects[best].tags)
    return added


def apply_rules(
    adapted: AdaptedCV,
    master: MasterCV,
    supplemental: SupplementalExperience,
    rules: AutomationJobRules,
    skills: dict[str, list[str]],
) -> list[str]:
    """The mode's rules, applied after the skill sanitizer. Returns diff_log notes."""

    notes: list[str] = []
    lang = adapted.language.value

    # Skills: the groups' fixed order; the model only chose the items.
    items = {k: list(v) for k, v in adapted.technical_skills_items_order.items()}
    chosen = set(adapted.technical_skills_order)
    # "Always shows" means the code keeps it, not just that the posting gate is
    # lifted: a model that drops it (or its whole group) gets it put back.
    for skill in rules.always_show_skills:
        group = next((k for k, v in skills.items() if skill in v), None)
        if group and skill not in items.get(group, []):
            items[group] = [skill, *items.get(group, [])]
            chosen.add(group)
            notes.append(f"Put '{skill}' back in {group}: it always shows on automation CVs")
    order = [k for k in skills if k in chosen and items.get(k)]
    adapted.technical_skills_order = order
    adapted.technical_skills_items_order = {k: items[k] for k in order}
    adapted.skill_groups = skills
    adapted.skill_labels = {k: v for k, v in skill_labels(rules, lang).items() if k in order}

    # Projects: the best max_projects with 2 bullets each, the rest on one line.
    projects = supplemental.ai_projects
    if len(adapted.selected_ai_projects_in_order) > rules.max_projects:
        notes.append(f"Kept the first {rules.max_projects} selected AI projects (automation job)")
        adapted.selected_ai_projects_in_order = adapted.selected_ai_projects_in_order[: rules.max_projects]
    floor = min(AUTOMATION_MIN_PROJECTS, len(projects), rules.max_projects)
    picked = [p for p in dict.fromkeys(adapted.selected_ai_projects_in_order) if 0 <= p < len(projects)]
    if len(picked) < floor:
        added = _next_best(picked, projects, floor - len(picked))
        adapted.selected_ai_projects_in_order = [*adapted.selected_ai_projects_in_order, *added]
        notes.append(
            f"Warning: the model picked only {len(picked)} AI project(s); added "
            + ", ".join(f"'{projects[i].title}'" for i in added)
            + f" to reach {floor}. Review the project choice."
        )
    lists: dict[int, list[int]] = {}
    for p in adapted.selected_ai_projects_in_order:
        if not 0 <= p < len(projects) or p in lists:
            continue  # check_ai_project_indices reports it
        lists[p], topped_up = _bullet_picks(adapted, p, len(projects[p].bullets))
        if topped_up:
            notes.append(f"Topped up AI project '{projects[p].title}' to bullets {lists[p]}")
    ignored = sorted(set(adapted.ai_project_bullet_lists) - set(lists))
    if ignored:
        notes.append("Ignored AI project bullet choices for project(s) " + ", ".join(map(str, ignored)))
    adapted.ai_project_bullet_lists = lists
    adapted.ai_project_bullets = {}
    shown = set(adapted.selected_ai_projects_in_order)
    adapted.more_projects = [i for i in range(len(projects)) if i not in shown]
    adapted.more_projects_links = dict(rules.more_projects_links)

    # Past jobs with transferable bullets show only those, with their dates.
    was_sorted = [e.company_index for e in adapted.experience_order] == sorted(
        e.company_index for e in adapted.experience_order)
    present = {e.company_index for e in adapted.experience_order}
    for i, exp in enumerate(master.work_experience):
        if exp.transferable_bullets and i not in present:
            adapted.experience_order.append(ExperienceAdaptation(company_index=i))
            notes.append(f"Added {exp.company}, which the model left out: past jobs stay on the CV")
    if was_sorted:
        adapted.experience_order.sort(key=lambda e: e.company_index)
    adapted.transferable_companies = []
    for entry in adapted.experience_order:
        i = entry.company_index
        if 0 <= i < len(master.work_experience) and master.work_experience[i].transferable_bullets:
            entry.projects_in_order = []
            entry.direct_responsibility_ids_in_order = []
            entry.direct_responsibility_rewrites = {}
            adapted.transferable_companies.append(i)
    if adapted.transferable_companies:
        names = ", ".join(master.work_experience[i].company for i in adapted.transferable_companies)
        notes.append(f"Showed the transferable bullets for {names} (automation job)")
    return notes

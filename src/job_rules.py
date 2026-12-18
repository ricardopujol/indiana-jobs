"""Rules that depend on the job, shared by every entry point.

The CLI and any other caller (an agent harness) call these, so a CV comes out the same
whichever one made it: the title under the name, which skills the posting has
to mention before they show, and the AI-job skill order.
"""

from __future__ import annotations

import re
from typing import Iterable, Mapping, Optional, Sequence

from src.schema import ContentPolicy, MasterCV, ParsedJD, RoleArchetype
from src.time_words import time_phrases
from src.validator import find_banned_phrase


# Title under the name on ai_automation jobs; config's ai_automation_role_title
# overrides it. A default here keeps callers that don't pass it (an agent
# harness) on the fixed title instead of the posting's.
DEFAULT_AUTOMATION_TITLE = "AI Automation Specialist"


def resolve_role_title(
    parsed: ParsedJD,
    *,
    override: Optional[str],
    ai_title: str,
    banned: Sequence[str] = (),
    automation_title: str = DEFAULT_AUTOMATION_TITLE,
) -> Optional[str]:
    """Title under the candidate's name.

    An explicit override always wins (it's the user's own choice). AI jobs get
    a fixed title instead of copying the posting: ``ai_title`` (config
    ``ai_role_title``) on ``ai_ml`` jobs, ``automation_title`` (config
    ``ai_automation_role_title``) on ``ai_automation`` jobs. Every other job
    copies the posting's title unless it contains a banned phrase, since the
    parser can misclassify an AI job. ``None`` falls back to
    ``personal_info.title``.
    """
    if override and override.strip():
        return override.strip()
    if parsed.role_archetype == RoleArchetype.ai_ml:
        return ai_title
    if parsed.role_archetype == RoleArchetype.ai_automation:
        return automation_title
    posting_title = (parsed.job_title or "").strip()
    # A title stating time ("Senior Sound Designer (5+ years)") would put an
    # experience length under the name, outside the locked sentence.
    if not posting_title or find_banned_phrase(posting_title, banned) or time_phrases(posting_title):
        return None
    return posting_title


def _term_pattern(term: str) -> re.Pattern[str]:
    # Whole-word match; a space or hyphen between words matches either, and
    # the last word may be plural ("prompt injections", "multimodales"). A term
    # right after a hyphen is part of another name ("Essentia-TensorFlow"),
    # while a hyphen after it is fine ("TensorFlow-based").
    words = [re.escape(w) for w in re.split(r"[\s\-]+", term.strip()) if w]
    return re.compile(
        r"(?<![A-Za-z0-9\-])" + r"[\s\-]+".join(words) + r"(?:e?s)?(?![A-Za-z0-9])", re.IGNORECASE
    )


def jd_mentions(jd_text: str, terms: Iterable[str]) -> bool:
    """True when the posting names any of ``terms`` as a whole word."""
    return any(t.strip() and _term_pattern(t).search(jd_text or "") for t in terms)


def hidden_gated_skills(gates: Mapping[str, Sequence[str]], jd_text: str) -> set[str]:
    """Gated skills the posting never mentions, so they stay off the CV."""
    return {skill for skill, terms in gates.items() if not jd_mentions(jd_text, terms)}


def unknown_skill_rules(policy: ContentPolicy, master: MasterCV) -> list[str]:
    """Rules naming a skill or category the master doesn't have. A typo there
    would silently show a skill that's meant to be hidden."""

    items = master.all_technical_skills_flat()
    rules = policy.ai_jobs
    return [
        *(f"jd_gated_skills: '{s}'" for s in policy.jd_gated_skills if s not in items),
        *(f"hidden_categories: '{c}'" for c in policy.hidden_categories
          if c not in master.technical_skills),
        *(f"ai_jobs.hidden_skills: '{s}'" for s in rules.hidden_skills if s not in items),
        *(f"ai_jobs.never_in_top_3: '{c}'" for c in rules.never_in_top_3
          if c not in master.technical_skills),
        *(f"ai_jobs.fold_skills: '{s}' -> '{t}'" for s, t in rules.fold_skills.items()
          if s not in items or t not in master.technical_skills),
        *(f"ai_automation_jobs.skill_groups['{g.key}']: '{s}'"
          for g in policy.ai_automation_jobs.skill_groups for s in g.items
          if s not in items and s not in policy.ai_automation_jobs.pending_skills),
        *(f"ai_automation_jobs.always_show_skills: '{s}'"
          for s in policy.ai_automation_jobs.always_show_skills if s not in items),
    ]


def demote_categories(order: Sequence[str], demoted: set[str], *, top: int = 3) -> list[str]:
    """Keep ``demoted`` categories out of the first ``top`` places.

    The first ``top`` non-demoted categories (in the model's order) take the
    top places; everything else follows in the model's order, so a demoted
    category that was already lower stays where it was:
    ``["a", "b", "c", "d"]`` with ``{"a"}`` gives ``["b", "c", "d", "a"]``, and
    ``["b", "c", "d", "e", "a"]`` is unchanged. When there aren't ``top``
    other categories, the demoted ones come straight after them.
    """
    others = [c for c in order if c not in demoted]
    head = others[:top]
    return head + [c for c in order if c not in head]

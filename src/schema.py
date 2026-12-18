"""Pydantic models for the cv-pipeline.

Three top-level shapes:

* MasterCV   — the structured source of truth (you edit this).
* ParsedJD   — what jd_parser emits.
* AdaptedCV  — what cv_adapter emits; renderer consumes it.

The MasterCV mirrors a hand-written CV layout:
``personal_info`` / ``professional_summary`` / ``soft_skills`` /
``technical_skills`` / ``work_experience`` (with nested ``projects`` and
``responsibilities``) / ``education`` / ``certifications`` / ``languages``.

Responsibilities can be authored as plain strings; on load they are coerced
into ``Responsibility(id=..., text=...)`` and assigned deterministic, stable
ids of the form ``<companyslug>_<projectslug>_<3digit>`` (or
``<companyslug>_<3digit>`` for company-level responsibilities). These ids are
the references used by the AdaptedCV.
"""

from __future__ import annotations

import re
from datetime import date
from enum import Enum
from typing import Any, Iterable, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer, model_validator

from src.time_words import numbers_in, resolve_years, time_phrases, without_locked


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _slug(text: str, max_len: int = 64) -> str:
    """Lowercase, ASCII-ish slug. Ids aren't user-facing, so prefer a long
    cap that avoids accidental collisions between projects whose titles
    share a prefix (the duplicate-id check in validate-cv catches the rest)."""

    text = text.strip().lower()
    text = re.sub(r"[^a-z0-9]+", "_", text)
    text = text.strip("_") or "x"
    return text[:max_len]


# ---------------------------------------------------------------------------
# Master CV — leaf models
# ---------------------------------------------------------------------------


class Location(BaseModel):
    model_config = ConfigDict(extra="ignore")

    city: str
    country: str
    origin: Optional[str] = None

    def display(self) -> str:
        if self.origin and self.origin not in (self.city, self.country):
            return f"{self.city}, {self.country} (originally {self.origin})"
        return f"{self.city}, {self.country}"


class PersonalInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    title: Optional[str] = None
    location: Location
    links: dict[str, str] = Field(default_factory=dict)


class ProfessionalSummary(BaseModel):
    """The candidate's pitch.

    ``summary_text`` is the canonical, hand-written summary. ``variants`` is an
    optional dict of alternate framings (e.g. ``"vr_audio"``, ``"composition"``)
    the adapter can pick from when a JD has a strong archetype.

    ``mode_locked_sentences`` holds a CV mode's own locked sentences
    (``{"ai_automation": {"en": ..., "es": ...}}``). A job of that mode states
    time only with them, and the variant named after the mode may state time
    only inside its English one.
    """

    model_config = ConfigDict(extra="ignore")

    years_of_experience: Optional[int] = None
    specializations: list[str] = Field(default_factory=list)
    highlights: list[str] = Field(default_factory=list)
    summary_text: str
    variants: dict[str, str] = Field(default_factory=dict)
    # The one sentence allowed to state years of experience, per language
    # ("en", "es"), copied verbatim into adapted summaries. See
    # src/time_words.py.
    locked_sentence: dict[str, str] = Field(default_factory=dict)
    # Start year per field ({"audio": 2011, "game_audio": 2017}). Text may say
    # "{years:audio}" and gets today's count, so nothing goes stale.
    experience_since: dict[str, int] = Field(default_factory=dict)
    mode_locked_sentences: dict[str, dict[str, str]] = Field(default_factory=dict)

    def lock_for(self, mode: Any, lang: str) -> Optional[str]:
        """The locked sentence a CV of ``mode`` (an archetype, its value, a
        variant key or None) may state time with in ``lang``. A mode with its
        own locks never falls back to the default one."""
        key = getattr(mode, "value", mode)
        if key in self.mode_locked_sentences:
            return self.mode_locked_sentences[key].get(lang)
        return self.locked_sentence.get(lang)

    def lock_name(self, mode: Any, lang: str) -> str:
        """Where ``lock_for`` looked, for error messages."""
        key = getattr(mode, "value", mode)
        if key in self.mode_locked_sentences:
            return f"mode_locked_sentences['{key}']['{lang}']"
        return f"locked_sentence['{lang}']"

    @model_validator(mode="before")
    @classmethod
    def _resolve_years_placeholders(cls, data: Any) -> Any:
        if not isinstance(data, dict) or not data.get("experience_since"):
            return data
        since = data["experience_since"]
        year = date.today().year
        data = dict(data)
        data["summary_text"] = resolve_years(data.get("summary_text", ""), since, year)
        for key in ("variants", "locked_sentence"):
            if data.get(key):
                data[key] = {k: resolve_years(v, since, year) for k, v in data[key].items()}
        if isinstance(data.get("mode_locked_sentences"), dict):
            data["mode_locked_sentences"] = {
                mode: {k: resolve_years(v, since, year) for k, v in locks.items()}
                if isinstance(locks, dict) else locks
                for mode, locks in data["mode_locked_sentences"].items()
            }
        if data.get("years_of_experience") is None:
            data["years_of_experience"] = year - min(since.values())
        return data

    @model_validator(mode="after")
    def _time_only_in_locked_sentence(self) -> "ProfessionalSummary":
        # Source summaries are English: each may state time only inside the
        # English lock of its mode (the default one, or a mode's own for the
        # variant named after that mode), or adapted summaries couldn't be valid.
        sources = [("summary_text", self.summary_text, None), *((k, v, k) for k, v in self.variants.items())]
        for name, text, mode in sources:
            stray = time_phrases(without_locked(text, self.lock_for(mode, "en")))
            if stray:
                raise ValueError(
                    f"professional_summary {name!r} states time outside "
                    f"{self.lock_name(mode, 'en')}: {', '.join(stray)}"
                )
        locked = self.locked_sentence.get("en")
        # Every language's lock states the same numbers, and they include
        # years_of_experience: editing one without the others must fail here.
        if locked:
            expected = numbers_in(locked)
            for lang, sentence in self.locked_sentence.items():
                if numbers_in(sentence) != expected:
                    raise ValueError(
                        f"locked_sentence['{lang}'] states {numbers_in(sentence)}, "
                        f"locked_sentence['en'] states {expected}"
                    )
            if self.years_of_experience and str(self.years_of_experience) not in expected:
                raise ValueError(
                    f"locked_sentence['en'] doesn't state years_of_experience "
                    f"({self.years_of_experience})"
                )
        for mode, locks in self.mode_locked_sentences.items():
            if not (locks.get("en") or "").strip():
                raise ValueError(f"mode_locked_sentences['{mode}'] needs an 'en' sentence")
            expected = numbers_in(locks["en"])
            for lang, sentence in locks.items():
                if numbers_in(sentence) != expected:
                    raise ValueError(
                        f"mode_locked_sentences['{mode}']['{lang}'] states {numbers_in(sentence)}, "
                        f"mode_locked_sentences['{mode}']['en'] states {expected}"
                    )
        return self


class SoftSkill(BaseModel):
    model_config = ConfigDict(extra="ignore")

    category: str
    description: str
    mandatory: bool = False


class Responsibility(BaseModel):
    """A single bullet. Authored as a string; auto-assigned an id on load."""

    model_config = ConfigDict(extra="ignore")

    id: str
    text: str


def _coerce_responsibility_list(v: Any) -> Any:
    """Field validator helper: accept ``list[str]`` or ``list[dict]``.

    Strings become ``{"id": "", "text": ...}`` placeholders; the MasterCV
    model_validator fills in the id afterward.
    """

    if not isinstance(v, list):
        return v
    out: list[Any] = []
    for item in v:
        if isinstance(item, str):
            out.append({"id": "", "text": item})
        else:
            out.append(item)
    return out


class Project(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str
    roles: list[str] = Field(default_factory=list)
    platform: Optional[str] = None
    type: Optional[str] = None
    highlights: list[str] = Field(default_factory=list)
    responsibilities: list[Responsibility] = Field(default_factory=list)
    technologies: list[str] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)

    @field_validator("responsibilities", mode="before")
    @classmethod
    def _coerce_resp(cls, v: Any) -> Any:
        return _coerce_responsibility_list(v)


class WorkExperience(BaseModel):
    """A job. May contain projects (each with their own responsibilities), a
    flat list of company-level responsibilities, or both."""

    model_config = ConfigDict(extra="ignore")

    company: str
    role: str
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    is_current: bool = False
    projects: list[Project] = Field(default_factory=list)
    responsibilities: list[Responsibility] = Field(default_factory=list)
    notable_clients: list[str] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    location: Optional[str] = None
    notes: Optional[str] = None
    # Automation CVs show these instead of the job's projects and bullets
    # (src/automation_mode.py), so a past career keeps its dates on the CV,
    # cut to what transfers. No other CV shows them.
    transferable_bullets: list[str] = Field(default_factory=list)

    @field_validator("responsibilities", mode="before")
    @classmethod
    def _coerce_resp(cls, v: Any) -> Any:
        return _coerce_responsibility_list(v)


class Education(BaseModel):
    model_config = ConfigDict(extra="ignore")

    institution: str
    degree: Optional[str] = None
    location: Optional[str] = None
    start_year: Optional[int] = None
    end_year: Optional[int] = None
    dates: Optional[str] = None
    honors: list[str] = Field(default_factory=list)
    notes: Optional[str] = None


class Certification(BaseModel):
    """Year accepts both int and string. Issuer alias 'institution' is accepted."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    name: str
    issuer: Optional[str] = Field(default=None, validation_alias="institution")
    year: Optional[Union[int, str]] = None

    @field_validator("year", mode="before")
    @classmethod
    def _stringify_year(cls, v: Any) -> Any:
        if v is None:
            return v
        return str(v)


class LanguageEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")

    language: str
    proficiency: Optional[str] = None


# ---------------------------------------------------------------------------
# Supplemental experience — separate file, optional
# ---------------------------------------------------------------------------


def _blank_year(v: Any) -> Any:
    """Null / missing / 0 become "" for downstream consistency; real years
    stay as-is."""
    if v is None or v == 0:
        return ""
    return v


class SupplementalCredit(BaseModel):
    """A tagged project credit not part of full-time employment.

    The adapter receives the full list, picks 0-N credits whose tags overlap
    with the JD and add value beyond the master CV, and the renderer surfaces
    them in a 'Selected Credits' section. Most JDs surface zero entries.
    """

    model_config = ConfigDict(extra="ignore")

    title: str
    role: str = ""
    year: Union[int, str] = ""
    context: str = ""
    summary: str = ""
    tags: list[str] = Field(default_factory=list)
    link: str = ""
    link_label: str = ""

    @field_validator("year", mode="before")
    @classmethod
    def _normalize_year(cls, v: Any) -> Any:
        return _blank_year(v)


class AIProject(BaseModel):
    """A personal/independent AI project for the 'Selected AI Projects'
    section. Like a credit, but with bullets. The adapter picks 0-N by JD
    relevance; ``summary`` and ``tags`` inform that choice and aren't rendered.
    """

    model_config = ConfigDict(extra="ignore")

    title: str
    role: str = ""
    year: Union[int, str] = ""
    context: str = ""
    summary: str = ""
    bullets: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    link: str = ""
    link_label: str = ""

    @field_validator("year", mode="before")
    @classmethod
    def _normalize_year(cls, v: Any) -> Any:
        return _blank_year(v)


class SupplementalExperience(BaseModel):
    model_config = ConfigDict(extra="ignore")

    credits: list[SupplementalCredit] = Field(default_factory=list)
    ai_projects: list[AIProject] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Master CV — top level
# ---------------------------------------------------------------------------


class MasterCV(BaseModel):
    """The canonical, structured source of truth."""

    model_config = ConfigDict(extra="ignore")

    personal_info: PersonalInfo
    professional_summary: ProfessionalSummary
    soft_skills: list[SoftSkill] = Field(default_factory=list)
    technical_skills: dict[str, list[str]] = Field(default_factory=dict)
    # Categories the adapter may show as a JD-relevant subset (or hide
    # entirely) instead of the full reorder-only permutation. Used for long
    # tool inventories that only matter for some jobs.
    selectable_skill_categories: list[str] = Field(default_factory=list)
    work_experience: list[WorkExperience] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    certifications: list[Certification] = Field(default_factory=list)
    languages: list[LanguageEntry] = Field(default_factory=list)
    references: Optional[Union[str, list[str]]] = None

    @model_validator(mode="after")
    def _skill_items_unique(self) -> "MasterCV":
        # The sanitizer and validator treat a category's items as a set; a
        # duplicate would make every run fail the permutation check.
        for cat, items in self.technical_skills.items():
            dupes = sorted({i for i in items if items.count(i) > 1})
            if dupes:
                raise ValueError(
                    f"technical_skills['{cat}'] lists duplicates: {', '.join(dupes)}"
                )
        return self

    @model_validator(mode="after")
    def _selectable_categories_exist(self) -> "MasterCV":
        unknown = [c for c in self.selectable_skill_categories if c not in self.technical_skills]
        if unknown:
            raise ValueError(
                f"selectable_skill_categories not in technical_skills: {', '.join(unknown)}"
            )
        return self

    # ----- post-parse: assign deterministic ids to responsibilities ----------

    @model_validator(mode="after")
    def _assign_responsibility_ids(self) -> "MasterCV":
        for exp in self.work_experience:
            cslug = _slug(exp.company)
            # Company-direct responsibilities
            for i, r in enumerate(exp.responsibilities, start=1):
                if not r.id:
                    r.id = f"{cslug}_{i:03d}"
            # Project-nested responsibilities
            for proj in exp.projects:
                pslug = _slug(proj.title)
                for i, r in enumerate(proj.responsibilities, start=1):
                    if not r.id:
                        r.id = f"{cslug}_{pslug}_{i:03d}"
        return self

    # ----- helpers ---------------------------------------------------------

    def all_responsibility_ids(self) -> set[str]:
        ids: set[str] = set()
        for exp in self.work_experience:
            ids.update(r.id for r in exp.responsibilities)
            for proj in exp.projects:
                ids.update(r.id for r in proj.responsibilities)
        return ids

    def find_responsibility(self, rid: str) -> Optional[Responsibility]:
        for exp in self.work_experience:
            for r in exp.responsibilities:
                if r.id == rid:
                    return r
            for proj in exp.projects:
                for r in proj.responsibilities:
                    if r.id == rid:
                        return r
        return None

    def all_companies(self) -> set[str]:
        return {exp.company for exp in self.work_experience}

    def all_technical_skills_flat(self) -> set[str]:
        return {s for items in self.technical_skills.values() for s in items}

    def skills_for_job(
        self,
        hidden: Iterable[str] = (),
        folded: Optional[dict[str, str]] = None,
        hidden_categories: Iterable[str] = (),
    ) -> dict[str, list[str]]:
        """The skill categories one job shows: ``hidden_categories`` left out
        whole, ``hidden`` items removed, ``folded`` items (item -> category)
        moved to the end of their new category. A category emptied this way
        is dropped; one that was already empty in the master stays."""

        hidden, folded, gone = set(hidden), folded or {}, set(hidden_categories)
        out: dict[str, list[str]] = {
            cat: [i for i in items if i not in hidden and i not in folded]
            for cat, items in self.technical_skills.items() if cat not in gone
        }
        for item, target in folded.items():
            if item not in hidden and target in out:
                out[target].append(item)
        # Emptiness is judged after folding: a fold can refill a category.
        return {cat: items for cat, items in out.items() if items or not self.technical_skills[cat]}


# ---------------------------------------------------------------------------
# Parsed JD
# ---------------------------------------------------------------------------


class RoleArchetype(str, Enum):
    implementation = "implementation"
    composition = "composition"
    tools_pipeline = "tools_pipeline"
    sound_design = "sound_design"
    hybrid = "hybrid"
    lead_managerial = "lead_managerial"
    ai_ml = "ai_ml"
    ai_automation = "ai_automation"


class Seniority(str, Enum):
    junior = "junior"
    mid = "mid"
    senior = "senior"
    lead = "lead"
    unspecified = "unspecified"


class Language(str, Enum):
    en = "en"
    es = "es"


class ParsedJD(BaseModel):
    model_config = ConfigDict(extra="ignore")

    job_title: str = ""
    must_have_skills: list[str] = Field(default_factory=list)
    nice_to_have_skills: list[str] = Field(default_factory=list)
    keywords_verbatim: list[str] = Field(default_factory=list)
    role_archetype: RoleArchetype
    seniority: Seniority = Seniority.unspecified
    tone_signals: list[str] = Field(default_factory=list)
    language: Language
    red_flags: list[str] = Field(default_factory=list)
    raw_jd_hash: str


# ---------------------------------------------------------------------------
# Adapted CV
# ---------------------------------------------------------------------------


class AIJobRules(BaseModel):
    """Extra rules for jobs the parser classifies as ``ai_ml``."""

    model_config = ConfigDict(extra="ignore")

    # Skill items (exact master text) never shown on an AI job.
    hidden_skills: list[str] = Field(default_factory=list)
    # Skill categories kept out of the first three places.
    never_in_top_3: list[str] = Field(default_factory=list)
    max_projects: int = 3
    # Skill item (exact master text) -> category it moves into on an AI job.
    # A category left empty this way isn't shown.
    fold_skills: dict[str, str] = Field(default_factory=dict)


class SkillGroup(BaseModel):
    """One group of the automation CV's skill section."""

    model_config = ConfigDict(extra="forbid")

    key: str
    # Shown uppercased before the group's items, per CV language; "en" is the fallback.
    label: dict[str, str]
    # Master skill items (exact text) in this group, in display order.
    items: list[str] = Field(default_factory=list)

    @field_validator("label")
    @classmethod
    def _needs_english(cls, v: dict[str, str]) -> dict[str, str]:
        if not (v.get("en") or "").strip():
            raise ValueError("a skill group needs an 'en' label")
        return v


class AutomationJobRules(BaseModel):
    """Rules for jobs the parser classifies as ``ai_automation``."""

    model_config = ConfigDict(extra="ignore")

    # AI projects shown with bullets; every other one goes on the "More projects" line.
    max_projects: int = 6
    # The skill section, in this fixed group order.
    skill_groups: list[SkillGroup] = Field(default_factory=list)
    # Skill items (exact master text) exempt from ``jd_gated_skills`` on these
    # jobs only (the owner, 2026-11-07: "Claude API" always shows here).
    always_show_skills: list[str] = Field(default_factory=list)
    # Group items that are the owner's but not in master_cv.json yet (Webhooks,
    # 2026-11-07): validate-cv doesn't flag them, and a CV leaves them out
    # until the data has them. Clear once the data task has run.
    pending_skills: list[str] = Field(default_factory=list)
    # Links at the end of the "More projects" line (label -> URL), in order.
    more_projects_links: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _groups_are_distinct(self) -> "AutomationJobRules":
        keys = [g.key for g in self.skill_groups]
        dupes = sorted({k for k in keys if keys.count(k) > 1})
        if dupes:
            raise ValueError(f"ai_automation_jobs.skill_groups repeats key(s): {', '.join(dupes)}")
        items = [i for g in self.skill_groups for i in g.items]
        shared = sorted({i for i in items if items.count(i) > 1})
        if shared:
            raise ValueError(f"ai_automation_jobs.skill_groups lists {', '.join(shared)} in more than one group")
        return self


class ContentPolicy(BaseModel):
    """User-defined editorial constraints applied to the adapter and validator.

    ``banned_phrases`` is a case-insensitive blocklist. The adapter is told to
    avoid them; the validator hard-fails if any appear in the summary or in
    any responsibility rewrite.
    """

    model_config = ConfigDict(extra="ignore")

    banned_phrases: list[str] = Field(default_factory=list)
    # Skill item (exact master text) -> words the posting must contain for it
    # to show. Applies to every job.
    jd_gated_skills: dict[str, list[str]] = Field(default_factory=dict)
    # Skill categories never shown on any CV (kept in the master data).
    hidden_categories: list[str] = Field(default_factory=list)
    ai_jobs: AIJobRules = Field(default_factory=AIJobRules)
    ai_automation_jobs: AutomationJobRules = Field(default_factory=AutomationJobRules)


class ProjectAdaptation(BaseModel):
    """How a single Project's responsibilities should be ordered/rewritten."""

    model_config = ConfigDict(extra="ignore")

    project_index: int = Field(
        ..., description="Index into WorkExperience.projects for this entry."
    )
    responsibility_ids_in_order: list[str] = Field(default_factory=list)
    responsibility_rewrites: dict[str, str] = Field(default_factory=dict)


class ExperienceAdaptation(BaseModel):
    """How a single WorkExperience entry should be adapted.

    A work entry can have:
      * project-nested responsibilities (use ``projects_in_order``)
      * company-direct responsibilities (use ``direct_responsibility_ids_in_order``)
      * both (rare but supported)
    """

    model_config = ConfigDict(extra="ignore")

    company_index: int = Field(
        ..., description="Index into MasterCV.work_experience."
    )
    projects_in_order: list[ProjectAdaptation] = Field(default_factory=list)
    direct_responsibility_ids_in_order: list[str] = Field(default_factory=list)
    direct_responsibility_rewrites: dict[str, str] = Field(default_factory=dict)
    # Set by src/cv_edit.py, never by the adapter and never rendered: the picks of projects
    # a person hid, so showing one again restores its bullets, order and rewrites.
    hidden_projects: list[ProjectAdaptation] = Field(default_factory=list)

    @model_serializer(mode="wrap")
    def _omit_empty_edit_fields(self, handler: Any) -> dict[str, Any]:
        out = handler(self)
        if not out.get("hidden_projects"):
            out.pop("hidden_projects", None)   # keeps an adapter's output as it was before cv_edit
        return out


class ProjectPick(BaseModel):
    """One AI project the model picked on an ai_automation job: its exact title
    (the code maps it to the entry, so a shifted index can't pick the wrong
    project) and the bullets to show, best first."""

    model_config = ConfigDict(extra="ignore")

    title: str
    bullets: list[int] = Field(default_factory=list)


# Bullets per AI project on an ai_automation CV (design round 7: 6 projects, 2 bullets each).
AUTOMATION_BULLETS_PER_PROJECT = 2
# Automation CVs show at least this many AI projects in full (fewer only when fewer exist).
AUTOMATION_MIN_PROJECTS = 4


class AdaptedCV(BaseModel):
    """The adapter's output. The renderer consumes this verbatim."""

    model_config = ConfigDict(extra="ignore")

    chosen_summary_source: str = Field(
        ...,
        description=(
            "Either the literal 'summary_text' (canonical summary) or a key in "
            "professional_summary.variants."
        ),
    )
    summary_text: str
    experience_order: list[ExperienceAdaptation]
    # Set by src/cv_edit.py, never by the adapter and never rendered: the picks of companies a
    # person hid (see ExperienceAdaptation.hidden_projects).
    hidden_companies: list[ExperienceAdaptation] = Field(default_factory=list)
    technical_skills_order: list[str] = Field(
        ..., description="Category keys in display order."
    )
    technical_skills_items_order: dict[str, list[str]] = Field(
        default_factory=dict,
        description=(
            "For each category key, the ordered items. Must be a permutation "
            "of master.technical_skills[category]."
        ),
    )
    soft_skills_selected: list[int] = Field(
        default_factory=list,
        description=(
            "Indices into MasterCV.soft_skills, in display order. Empty list "
            "means omit the soft-skills section."
        ),
    )
    selected_credits_in_order: list[int] = Field(
        default_factory=list,
        description=(
            "Indices into SupplementalExperience.credits, in display order. "
            "Empty list means omit the Selected Credits section."
        ),
    )
    selected_ai_projects_in_order: list[int] = Field(
        default_factory=list,
        description=(
            "Indices into SupplementalExperience.ai_projects, in display order. "
            "Empty list means omit the Selected AI Projects section."
        ),
    )
    ai_project_bullets: dict[int, int] = Field(
        default_factory=dict,
        description=(
            "AI project index -> index of the one bullet to show. A project "
            "without an entry shows its first bullet."
        ),
    )
    project_picks: list[ProjectPick] = Field(
        default_factory=list,
        description=(
            "ai_automation jobs: the picked AI projects, best first, each as the "
            "exact title from SUPPLEMENTAL_EXPERIENCE.ai_projects and the indices "
            "of its (up to 2) bullets to show. The code turns titles into indices."
        ),
    )
    ai_project_bullet_lists: dict[int, list[int]] = Field(
        default_factory=dict,
        description=(
            "ai_automation jobs: AI project index -> indices of the bullets to "
            "show, best first (up to 2). Other jobs use ai_project_bullets."
        ),
    )
    # Set by adapt_cv, never by the model: the job's archetype and the master
    # skill items this job doesn't show (JD-gated or hidden on AI jobs).
    role_archetype: Optional[RoleArchetype] = None
    hidden_skills: list[str] = Field(default_factory=list)
    hidden_categories: list[str] = Field(default_factory=list)
    folded_skills: dict[str, str] = Field(default_factory=dict)
    # Set by adapt_cv on ai_automation jobs, never by the model (empty elsewhere):
    # the job's skill groups (group -> items) and their labels in the CV's
    # language, the AI projects named on the "More projects" line and the
    # links after them, and the companies shown with their transferable_bullets.
    skill_groups: dict[str, list[str]] = Field(default_factory=dict)
    skill_labels: dict[str, str] = Field(default_factory=dict)
    more_projects: list[int] = Field(default_factory=list)
    more_projects_links: dict[str, str] = Field(default_factory=dict)
    transferable_companies: list[int] = Field(default_factory=list)
    diff_log: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    language: Language

    @model_serializer(mode="wrap")
    def _omit_empty_edit_fields(self, handler: Any) -> dict[str, Any]:
        out = handler(self)
        if not out.get("hidden_companies"):
            out.pop("hidden_companies", None)   # keeps an adapter's output as it was before cv_edit
        return out

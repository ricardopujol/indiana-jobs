"""Job-hunt settings: config/job_hunt/hunt.yaml plus the board list in studios.yaml."""

from __future__ import annotations

import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import Literal, Optional, Union
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.sources import require_private

_ADAPT_OPTIONS = {"title", "language"}  # run_adapt arguments a track may set


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


MatchField = Literal["title", "company", "description"]


class TrackFilter(_Strict):
    positive_keywords: list[str]
    negative_keywords: list[str] = Field(default_factory=list)
    match_fields: list[MatchField] = Field(default_factory=lambda: ["title", "company", "description"])
    # Fields where a negative keyword vetoes the posting. None means "same as match_fields"
    # (every negative is a veto). When set, a negative found in any other match field is
    # masked out of the text the positives read instead of vetoing. [] is not allowed.
    veto_fields: Optional[list[MatchField]] = Field(default=None, min_length=1)
    whole_words: bool = False


class TrackCfg(_Strict):
    label: str
    filter: TrackFilter
    jsearch_queries: list[str] = Field(default_factory=list)


class Studio(_Strict):
    name: str
    ats: Literal["greenhouse", "lever", "ashby", "workable"]
    slug: str
    track: str = "audio"

    @field_validator("slug")
    @classmethod
    def _plain_identifier(cls, v: str) -> str:
        # The slug is interpolated into a request URL: letters, digits, dot, underscore and hyphen only.
        if not re.fullmatch(r"[A-Za-z0-9._-]+", v) or not v.strip("."):
            raise ValueError(f"studio slug {v!r} must match [A-Za-z0-9._-]+")
        return v


class Feed(_Strict):
    name: str
    kind: Literal["remoteok", "wwr_rss"]
    url: str
    track: str = ""  # "" leaves the track to the filters


class Pricing(_Strict):
    input: float = Field(ge=0)    # USD per million input tokens
    output: float = Field(ge=0)   # USD per million output tokens
    # Some models charge more for a long prompt: above long_prompt_tokens the WHOLE request is billed at the
    # long rates. All three are set together or not at all.
    long_prompt_tokens: Optional[int] = Field(None, gt=0)
    long_input: Optional[float] = Field(None, ge=0)
    long_output: Optional[float] = Field(None, ge=0)

    @model_validator(mode="after")
    def _long_tier_is_whole(self) -> "Pricing":
        tier = (self.long_prompt_tokens, self.long_input, self.long_output)
        if any(v is not None for v in tier) and any(v is None for v in tier):
            raise ValueError("long_prompt_tokens, long_input and long_output are set together or not at all")
        return self


class Budget(_Strict):
    monthly_limit_usd: float = Field(60.0, gt=0)
    soft_cap_usd: float = Field(55.0, gt=0)
    draft_reserve_usd: float = Field(0.30, gt=0)

    @model_validator(mode="after")
    def _soft_cap_within_limit(self) -> "Budget":
        if self.soft_cap_usd > self.monthly_limit_usd:
            raise ValueError("budget.soft_cap_usd must not exceed budget.monthly_limit_usd")
        return self


class Scoring(_Strict):
    method: Literal["haiku"] = "haiku"
    model: str = "claude-haiku-5-5"
    max_tokens: int = Field(4096, gt=0)
    show_threshold: int = Field(6, ge=0, le=10)
    draft_threshold: int = Field(6, ge=0, le=10)
    none_cap: int = Field(2, ge=0, le=10)
    max_description_chars: int = Field(20000, gt=0)
    # A description shorter than this is "thin" (a Serper snippet, a skills list): scored on the title and
    # flagged, never marked down for the missing detail. 0 turns the rule off.
    thin_text_chars: int = Field(300, ge=0)
    max_score_attempts: int = Field(3, ge=1)  # a posting whose scoring fails this often is marked unscorable
    brief_file: str = "config/job_hunt/brief.md"
    prompt_file: str = "src/prompts/job_scorer.md"
    always_show: list[str] = Field(default_factory=lambda: ["Wwise", "Unity", "composition"])


class Learning(_Strict):
    days: int = Field(30, ge=0)
    show_threshold: int = Field(4, ge=0, le=10)


class FewShot(_Strict):
    max_examples: int = Field(6, ge=0)


class Drafting(_Strict):
    max_draft_attempts: int = Field(3, ge=1)  # a failing draft is retried until it has been tried this often
    automation_cv_mode_ready: bool = False  # until True, the ai_automation track isn't drafted
    track_adapt_options: dict[str, dict[str, str]] = Field(default_factory=dict)

    @field_validator("track_adapt_options")
    @classmethod
    def _known_options(cls, v: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
        for track, options in v.items():
            unknown = set(options) - _ADAPT_OPTIONS
            if unknown:
                raise ValueError(f"drafting.track_adapt_options.{track}: unknown option(s) {sorted(unknown)}")
        return v


class JSearchCfg(_Strict):
    enabled: bool = True
    host: str = "jsearch.p.rapidapi.com"
    monthly_request_cap: int = Field(180, ge=0)
    daily_request_cap: int = Field(6, ge=0)


class SerperCfg(_Strict):
    """Google through Serper: one `site:` query per job board, past month by default (costs one credit each)."""

    enabled: bool = False
    url: str = "https://google.serper.dev/search"
    sites: list[str] = Field(default_factory=list)
    query_suffix: str = '"audio" OR "sound" OR "music" OR "composer"'
    tbs: str = "qdr:m"
    num: int = Field(10, ge=1)
    track: str = "audio"
    max_queries_per_run: int = Field(50, ge=0)
    # Searches (credits) a calendar day may spend, however many runs: a same-day re-run or a second machine
    # can't spend another batch. None means as many as there are sites.
    daily_query_cap: Optional[int] = Field(None, ge=0)


class TimsCfg(_Strict):
    enabled: bool = True
    track: str = "audio"
    url: str


class Micro1Cfg(_Strict):
    enabled: bool = True
    url: str = "https://prod-api.micro1.ai/api/v1/job/portal"
    body: dict = Field(default_factory=lambda: {"action": "get_all_jobs", "filters": {"type": ["EXPERT"]}})
    page_size: int = Field(50, ge=1)
    max_pages: int = Field(5, ge=1)
    company: str = "micro1"
    # "http": the run POSTs to micro1 itself. "file": it reads source_file (vault-relative), which the PC's
    # `hunt fetch-micro1` writes, because micro1 answers 403 to the VPS's datacenter IP.
    mode: Literal["http", "file"] = "http"
    source_file: str = "Job Hunt/_sources/micro1.json"
    max_file_age_hours: int = Field(48, ge=1)
    track: str = ""  # "" leaves the track to the filters (annotation → audio, AI trainer → ai_automation)
    # Listing field → Posting field, recorded from a real response on 2026-11-07.
    # The listing has no description; "skills" (a list) stands in for it.
    # A value may be a dotted path ("job.name"); a missing field reads as empty.
    fields: dict[str, str] = Field(default_factory=lambda: {
        "id": "job_id", "title": "job_name", "description": "skills", "url": "apply_url",
        "location": "location_type", "posted_at": "date_posted",
    })
    url_template: str = "https://jobs.micro1.ai/post/{id}"  # used when the listing has no URL field


class UpworkCfg(_Strict):
    """Upwork gigs (found through JSearch, never fetched from upwork.com): the pay floors and the proposal drafter."""

    # Per-track hourly floor in USD. An hourly gig whose quoted maximum is below its track's floor loses
    # below_floor_penalty points (never hidden). A track with no entry has no floor. Fixed budgets are ignored.
    rate_floor_usd: dict[str, float] = Field(default_factory=dict)
    below_floor_penalty: int = Field(2, ge=0, le=10)
    proposal_model: str = "claude-sonnet-5-5"   # also needs a pricing row
    proposal_max_tokens: int = Field(4096, gt=0)  # Sonnet 5.5 thinks by default; thinking counts against this
    prompt_file: str = "src/prompts/upwork_proposal.md"
    style_profile: str = "voice/Style Profile.md"   # vault-relative: the voice reference

    @field_validator("rate_floor_usd")
    @classmethod
    def _floors_are_not_negative(cls, v: dict[str, float]) -> dict[str, float]:
        for track, floor in v.items():
            if floor < 0:
                raise ValueError(f"upwork.rate_floor_usd.{track} must not be negative")
        return v


class LinkCfg(_Strict):
    """A page a proposal or a cover letter may link to (hunt.yaml `allowed_links`)."""

    label: str = Field(min_length=1)
    url: str = Field(pattern=r"^https?://\S+$")


class TelegramCfg(_Strict):
    """The digest's cards: a match at the bar gets its own message with buttons (the rest are on the dashboard)."""

    button_min_score: int = Field(6, ge=0, le=10)   # judged on the score before the Upwork rate-floor penalty
    max_match_messages: int = Field(10, ge=0)       # cards a day, best first
    # A press a dead worker left running for longer than this is failed, and he's told to tap again.
    stale_action_minutes: int = Field(15, ge=1)


class CoverLetterCfg(_Strict):
    """The cover-letter button: Sonnet writes it from the CV facts, the gaps and the Style Profile."""

    model: str = "claude-sonnet-5-5"   # also needs a pricing row
    max_tokens: int = Field(4096, gt=0)
    prompt_file: str = "src/prompts/cover_letter.md"
    style_profile: str = "voice/Style Profile.md"   # vault-relative: the voice reference
    references_file: str = "voice/Cover Letter references.md"   # vault-relative examples


HOME_AREA_FIELDS = ("home", "city", "country", "outside_of", "ok_places")   # the prompt's {placeholders}


class HomeArea(_Strict):
    """Where the candidate lives and won't move from: the location judge's rules and its safety net.

    The prompt file is a template: {home}, {city}, {country}, {outside_of} and {ok_places} are filled from here.
    `local_places` are regular expressions (case-insensitive): a `wrong` on a posting that names one becomes
    `unclear` (a human decides). `label` names the area in notices ("3 outside <label>")."""

    home: str          # "Vancouver, British Columbia, Canada"
    city: str          # "Vancouver"
    country: str       # "Canada": remote open to this country is ok
    outside_of: str    # the board-location rule's "outside ...": "Canada", or "Canada (and not <a nearby city>)"
    ok_places: str     # where on-site or hybrid is ok, as the prompt says it
    label: str         # "British Columbia"
    local_places: list[str]

    @field_validator("local_places")
    @classmethod
    def _patterns(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("local_places needs at least one place pattern")
        for p in v:
            try:
                re.compile(p)
            except re.error as e:
                raise ValueError(f"local_places: bad pattern {p!r} ({e})") from e
        return v

    @property
    def local_pattern(self) -> "re.Pattern[str]":
        return re.compile("|".join(f"(?:{p})" for p in self.local_places), re.IGNORECASE)

    def render(self, prompt: str) -> str:
        """The prompt with its placeholders filled. Other braces (the JSON shape) are left alone."""
        for name in HOME_AREA_FIELDS:
            prompt = prompt.replace("{" + name + "}", getattr(self, name))
        return prompt


class PageCheckCfg(_Strict):
    """The page check's location judge (Haiku) and its browser fallback (Playwright Chromium)."""

    judge_model: str = "claude-haiku-5-5"   # also needs a pricing row
    judge_max_tokens: int = Field(2048, gt=0)
    judge_max_chars: int = Field(12000, gt=0)        # page text the judge reads, both pages together
    prompt_file: str = "src/prompts/location_judge.md"
    home_area: Optional[HomeArea] = None             # required: HuntConfig refuses a config without it
    browser: bool = True                             # False: never start Chromium
    browser_max_pages: int = Field(40, ge=0)         # pages the browser opens per run (a recheck can lift it once)
    browser_timeout_seconds: float = Field(20.0, gt=0)
    judge_max_tries: int = Field(3, ge=1)            # runs a pending check is retried before it's unclear


class Paths(_Strict):
    db: str


class Vault(_Strict):
    root: str
    master_cv: str
    supplemental_experience: str
    notes_dir: str = "Job Hunt"
    drafts_dir: str = "Job Hunt/CV drafts"


class HuntConfig(_Strict):
    paths: Paths
    vault: Vault
    studios_file: str
    recency_days: int = Field(7, ge=1)
    expire_after_days: int = Field(30, ge=1)
    dedup_expiry_days: int = Field(45, ge=1)  # a dedup key last seen longer ago than this counts as new
    # A job he applied to or marked not interested hides its copies from other boards (same company and title) for
    # this many days after he labelled it. Its own URL stays hidden for good.
    labelled_hide_days: int = Field(90, ge=1)
    max_response_bytes: int = Field(5_000_000, gt=0)  # a source answering with more counts as a source failure
    timezone: str = "America/Toronto"  # the run date and the note date are this zone's calendar day
    rerender_days: int = Field(7, ge=0)
    profile_note: str
    note_tags: list[str]
    tracks: dict[str, TrackCfg]
    blocked_domains: list[str] = Field(default_factory=list)
    feeds: list[Feed] = Field(default_factory=list)
    scoring: Scoring = Field(default_factory=Scoring)
    learning: Learning = Field(default_factory=Learning)
    few_shot: FewShot = Field(default_factory=FewShot)
    drafting: Drafting = Field(default_factory=Drafting)
    budget: Budget = Field(default_factory=Budget)
    pricing: dict[str, Pricing]
    jsearch: JSearchCfg = Field(default_factory=JSearchCfg)
    serper: SerperCfg = Field(default_factory=SerperCfg)
    tims_spreadsheet: TimsCfg
    micro1: Micro1Cfg = Field(default_factory=Micro1Cfg)
    upwork: UpworkCfg = Field(default_factory=UpworkCfg)
    # Pages after the master CV's own links that proposals and cover letters may carry (the owner's site pages).
    allowed_links: list[LinkCfg] = Field(default_factory=list)
    telegram: TelegramCfg = Field(default_factory=TelegramCfg)
    cover_letter: CoverLetterCfg = Field(default_factory=CoverLetterCfg)
    page_check: PageCheckCfg = Field(default_factory=PageCheckCfg)
    studios: list[Studio] = Field(default_factory=list)

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise ValueError(f"unknown timezone {v!r}") from e
        return v

    @field_validator("note_tags")
    @classmethod
    def _three_tags(cls, v: list[str]) -> list[str]:
        if len(set(v)) < 3:
            raise ValueError("note_tags needs at least 3 distinct tags (vault rule)")
        return v

    @model_validator(mode="after")
    def _consistent(self) -> "HuntConfig":
        if not self.tracks:
            raise ValueError("at least one track is required")
        if self.scoring.model not in self.pricing:
            raise ValueError(f"pricing has no entry for the scoring model {self.scoring.model!r}")
        if self.page_check.judge_model not in self.pricing:
            raise ValueError(f"pricing has no entry for the location judge model {self.page_check.judge_model!r}")
        if self.page_check.home_area is None:
            raise ValueError("page_check.home_area is missing: the location judge needs your home area "
                             "(see config/job_hunt/hunt.example.yaml)")
        for feed in self.feeds:
            if feed.track and feed.track not in self.tracks:
                raise ValueError(f"feed {feed.name}: unknown track {feed.track!r}")
        if self.tims_spreadsheet.track not in self.tracks:
            raise ValueError(f"tims_spreadsheet: unknown track {self.tims_spreadsheet.track!r}")
        if self.serper.track not in self.tracks:
            raise ValueError(f"serper: unknown track {self.serper.track!r}")
        if self.micro1.track and self.micro1.track not in self.tracks:
            raise ValueError(f"micro1: unknown track {self.micro1.track!r}")
        for track in self.upwork.rate_floor_usd:
            if track not in self.tracks:
                raise ValueError(f"upwork.rate_floor_usd: unknown track {track!r}")
        for track in self.drafting.track_adapt_options:
            if track not in self.tracks:
                raise ValueError(f"drafting.track_adapt_options: unknown track {track!r}")
        return self


def area_label(cfg: HuntConfig) -> str:
    """The home area's name in notices ("3 outside <label>")."""
    return cfg.page_check.home_area.label if cfg.page_check.home_area is not None else "the home area"


def resolve(root: Path, value: Union[str, Path]) -> Path:
    path = Path(value)
    return path if path.is_absolute() else Path(root) / path


def local_day(cfg: HuntConfig, moment: datetime) -> date:
    """The calendar day of `moment` in the configured zone (America/Toronto), not UTC."""
    return moment.astimezone(ZoneInfo(cfg.timezone)).date()


def vault_root(cfg: HuntConfig, root: Path) -> Path:
    """The vault folder: JOB_HUNT_VAULT_ROOT when set (the VPS), else hunt.yaml's vault.root."""
    override = os.environ.get("JOB_HUNT_VAULT_ROOT", "").strip()
    if override:
        return Path(override)
    return resolve(root, cfg.vault.root)


def load_config(path: Path, *, root: Path) -> HuntConfig:
    """hunt.yaml and its studios file. Both are private (gitignored): a missing one names its example."""
    raw = yaml.safe_load(require_private(Path(path)).read_text(encoding="utf-8")) or {}
    raw.pop("studios", None)  # studios come only from studios_file
    cfg = HuntConfig.model_validate(raw)
    listed = yaml.safe_load(require_private(resolve(root, cfg.studios_file)).read_text(encoding="utf-8")) or {}
    studios = [Studio.model_validate(s) for s in listed.get("studios") or []]
    seen: set[tuple[str, str]] = set()
    for s in studios:
        if s.track not in cfg.tracks:
            raise ValueError(f"studio {s.name}: unknown track {s.track!r}")
        key = (s.ats, s.slug.lower())
        if key in seen:
            raise ValueError(f"studio listed twice: {s.ats}:{s.slug}")
        seen.add(key)
    return cfg.model_copy(update={"studios": studios})

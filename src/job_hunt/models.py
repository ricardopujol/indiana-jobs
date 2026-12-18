"""The records the engine passes around: a Posting and its ScoreResult."""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Optional
from urllib.parse import urlsplit

SENIORITIES = ("intern", "entry", "mid", "senior", "unknown")
LOCATIONS = ("pass", "fail", "flag")
ARCHETYPES = (
    "game_audio", "sound_design", "composition",        # audio craft: the junior rule applies
    "ai_audio", "ai_tooling", "annotation",               # audio-adjacent AI
    "ai_automation", "ai_engineering", "ai_operations",   # non-audio AI and automation
    "other",                                              # outside the targets, skills transfer: not capped
    "none",                                               # no overlap with his skills: capped
)
UNREAL_EXPERIENCE = ("none", "some", "major", "unknown")
PAY_TYPES = ("hourly", "fixed", "unknown")


class ScoreError(ValueError):
    """A scorer returned something that isn't a valid score."""


def is_upwork_url(url: object) -> bool:
    """True when the URL's host is upwork.com or one of its subdomains (http or https only)."""
    try:
        parts = urlsplit(str(url or "").strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and (host == "upwork.com" or host.endswith(".upwork.com"))


@dataclass
class Posting:
    title: str
    company: str
    url: str
    source: str                       # "greenhouse:riotgames", "jsearch", "remoteok", ...
    description: str = ""
    location: str = "Not Specified"
    work_type: str = "Not Specified"  # Remote | Hybrid | On-site | Not Specified
    posted_at: Optional[datetime] = None  # aware UTC
    raw_html: str = ""                # the source's markup, for the hardening pass; never stored
    track_hint: str = ""              # the track the source was searched for
    track: str = ""                   # the track whose filter accepted it
    application_code: str = ""        # a code word the source asks applicants to mention (see clean_application_code)

    @property
    def is_upwork(self) -> bool:
        """An Upwork posting is decided by the URL's host, in code, never by the model."""
        return is_upwork_url(self.url)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("raw_html")
        d["posted_at"] = self.posted_at.isoformat() if self.posted_at else None
        return d


_APPLICATION_CODE = re.compile(r"[A-Za-z0-9]{2,24}")


def clean_application_code(value: object) -> str:
    """A code word is 2-24 letters or digits, or nothing. Strict on purpose: it comes from third-party text and
    is shown in the vault note and the Telegram digest, so it can carry no markup, spaces or punctuation."""
    text = str(value or "").strip()
    return text if _APPLICATION_CODE.fullmatch(text) else ""


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_amount(value: object) -> bool:
    """A finite, non-negative number (not a bool)."""
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= 0)


@dataclass(frozen=True)
class ScoreResult:
    """What a scorer read in the posting (facts first), then its fit score.

    Facts come before the judgment so a requirement isn't rated important just
    because the owner has it (career-ops' two-pass rule). It validates itself, so
    the pipeline can trust it whichever scorer produced it. The gates are
    applied later, in code (gate.py), never by the model.
    """

    age_days: Optional[int]
    seniority: str
    seniority_quote: str
    location: str
    location_quote: str
    archetype: str
    unreal_focus: bool
    unreal_experience_required: str
    unreal_quote: str
    tools_hit: tuple[str, ...]
    score: int
    why: str
    # What the posting says it pays, quoted. Only an hourly Upwork gig is gated on it (gate.py).
    pay_type: str = "unknown"
    pay_min: Optional[float] = None
    pay_max: Optional[float] = None
    pay_quote: str = ""
    # An employer posting a role? False for an article, a vacancies list, a help or game page, or a person offering
    # themselves ("[FOR HIRE]"). Missing in an older answer means True (gate.py drops a False one).
    is_job_posting: bool = True

    def __post_init__(self) -> None:
        if self.age_days is not None and (not _is_int(self.age_days) or self.age_days < 0):
            raise ScoreError(f"age_days must be a non-negative integer or null, got {self.age_days!r}")
        for name, allowed in (("seniority", SENIORITIES), ("location", LOCATIONS),
                              ("archetype", ARCHETYPES), ("unreal_experience_required", UNREAL_EXPERIENCE)):
            if getattr(self, name) not in allowed:
                raise ScoreError(f"{name} must be one of {allowed}, got {getattr(self, name)!r}")
        if not isinstance(self.is_job_posting, bool):
            raise ScoreError(f"is_job_posting must be true or false, got {self.is_job_posting!r}")
        if not isinstance(self.unreal_focus, bool):
            raise ScoreError(f"unreal_focus must be true or false, got {self.unreal_focus!r}")
        for name in ("seniority_quote", "location_quote", "unreal_quote", "why"):
            if not isinstance(getattr(self, name), str):
                raise ScoreError(f"{name} must be text")
        if not isinstance(self.tools_hit, tuple) or not all(isinstance(t, str) for t in self.tools_hit):
            raise ScoreError("tools_hit must be a tuple of strings")
        if not _is_int(self.score) or not 0 <= self.score <= 10:
            raise ScoreError(f"score must be an integer from 0 to 10, got {self.score!r}")
        if not self.why.strip():
            raise ScoreError("why is empty")
        if self.pay_type not in PAY_TYPES:
            raise ScoreError(f"pay_type must be one of {PAY_TYPES}, got {self.pay_type!r}")
        for name in ("pay_min", "pay_max"):
            value = getattr(self, name)
            if value is not None and not _is_amount(value):
                raise ScoreError(f"{name} must be a non-negative number or null, got {value!r}")
        if self.pay_min is not None and self.pay_max is not None and self.pay_min > self.pay_max:
            raise ScoreError(f"pay_min {self.pay_min!r} is above pay_max {self.pay_max!r}")
        if not isinstance(self.pay_quote, str):
            raise ScoreError("pay_quote must be text")

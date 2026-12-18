"""The keyword pre-filter, per track, plus blocked domains and recency.

The audio track started from the n8n "Strict Audio Filter" (ported from
automation/src/pipeline/filter.py): substring match over title + company +
description, any positive accepts. By default any negative in those fields
rejects. A track may set `veto_fields` (the audio track uses the title): a
negative found in a veto field still rejects, but a negative found only in
another match field doesn't. Every occurrence of the negatives is masked
(blanked) out of the text the positives read, so a phrase like "live sound"
or "SoundCloud" can't count for or against the posting. Other tracks may
match whole words over chosen fields. Location and seniority are the
scorer's and the gates' job, not this filter's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Iterable, Mapping, Optional

from src.job_hunt.config import HuntConfig, TrackCfg, TrackFilter
from src.job_hunt.models import Posting
from src.job_hunt.normalize import host_of


@dataclass
class FilterResult:
    kept: list[Posting] = field(default_factory=list)
    dropped: dict[str, int] = field(default_factory=dict)
    undated: int = 0


def is_blocked(url: str, blocked: Iterable[str]) -> bool:
    host = host_of(url)
    if not host:
        return False
    for domain in blocked:
        d = domain.lower().lstrip(".")
        if host == d or host.endswith("." + d):
            return True
    return False


def _hits(haystack: str, keywords: Iterable[str], whole_words: bool) -> bool:
    for keyword in keywords:
        k = keyword.lower()
        if whole_words:
            if re.search(rf"(?<!\w){re.escape(k)}(?!\w)", haystack):
                return True
        elif k in haystack:
            return True
    return False


def _mask(haystack: str, keywords: Iterable[str], whole_words: bool) -> str:
    """Blank every occurrence of each keyword (longest first) so it can't count as a hit."""
    for keyword in sorted({k.lower() for k in keywords if k}, key=len, reverse=True):
        pattern = re.escape(keyword)
        if whole_words:
            pattern = rf"(?<!\w){pattern}(?!\w)"
        haystack = re.sub(pattern, " ", haystack)
    return haystack


def track_accepts(p: Posting, f: TrackFilter) -> bool:
    # A Serper result's "company" is the board's host (audio.dev, soundlister.com...), not an employer: it
    # can't count as a match, or every result from those boards would pass.
    skip = {"company"} if p.source.startswith("serper:") else set()

    def _text(fields: Iterable[str]) -> str:
        return " ".join(filter(None, (getattr(p, name) for name in fields if name not in skip))).lower()

    haystack = _text(f.match_fields)
    if not haystack.strip():
        return False
    veto_fields = f.match_fields if f.veto_fields is None else f.veto_fields
    if _hits(_text(veto_fields), f.negative_keywords, f.whole_words):
        return False
    if f.veto_fields is not None:
        haystack = _mask(haystack, f.negative_keywords, f.whole_words)
    return _hits(haystack, f.positive_keywords, f.whole_words)


def assign_track(p: Posting, tracks: Mapping[str, TrackCfg]) -> Optional[str]:
    if p.track_hint in tracks and track_accepts(p, tracks[p.track_hint].filter):
        return p.track_hint
    for name, track in tracks.items():
        if track_accepts(p, track.filter):
            return name
    return None


def filter_postings(postings: Iterable[Posting], cfg: HuntConfig, *, now: datetime) -> FilterResult:
    cutoff = now - timedelta(days=cfg.recency_days)
    result = FilterResult()

    def drop(reason: str) -> None:
        result.dropped[reason] = result.dropped.get(reason, 0) + 1

    for p in postings:
        if is_blocked(p.url, cfg.blocked_domains):
            drop("blocked_domain")
            continue
        track = assign_track(p, cfg.tracks)
        if track is None:
            drop("keywords")
        elif p.posted_at is not None and p.posted_at < cutoff:
            drop("older_than_recency")
        else:
            if p.posted_at is None:
                result.undated += 1
            result.kept.append(replace(p, track=track))
    return result

"""URL, date and text normalization shared by every job source.

normalize_url and infer_work_type_from_text are ported from the automation
repo (src/pipeline/normalize.py): same tracking-parameter list, same
fragment, hostname and trailing-slash rules.
"""

from __future__ import annotations

import html
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from src.job_hunt.hardening import visible_text

_TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "gclid", "fbclid", "ref", "source", "mc_cid", "mc_eid",
}

# Tim's spreadsheet writes "Added" day-first with dots: 25.10.2026.
_DAY_FIRST_FORMATS = ("%d.%m.%Y",)



def normalize_url(raw: Optional[str]) -> str:
    if not raw:
        return raw or ""
    try:
        parts = urlsplit(raw)
        if not parts.scheme or not parts.netloc:
            return raw
        kept = [
            (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if k.lower() not in _TRACKING_PARAMS
        ]
        s = urlunsplit(parts._replace(netloc=parts.netloc.lower(), query=urlencode(kept), fragment=""))
    except ValueError:
        return raw
    return s[:-1] if s.endswith("/") else s


def infer_work_type_from_text(*fragments: Optional[str]) -> str:
    """Mirrors the old JS workType inference: scan the fragments for keywords."""
    haystack = " ".join(f or "" for f in fragments).lower()
    if "remote" in haystack:
        return "Remote"
    if "hybrid" in haystack:
        return "Hybrid"
    return "Not Specified"


def parse_datetime(value: object) -> Optional[datetime]:
    """ISO 8601 text, a day-first 'DD.MM.YYYY' date, or epoch milliseconds → aware UTC.

    Naive values are taken as UTC. Anything unreadable is None, never "now".
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    dt: Optional[datetime] = None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        for fmt in _DAY_FIRST_FORMATS:
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def html_to_text(raw: Optional[str]) -> str:
    """Posting HTML → plain text for the keyword filter, one line per block.

    Unescapes twice: Greenhouse sends HTML-escaped HTML (&lt;p&gt;), and the
    markup itself carries entities. The tags are stripped by hardening.py's
    linear walker (no regex over markup, so hostile feed text can't stall the
    run), which also drops hidden elements, comments and scripts. The hardening
    pass still works from raw_html and replaces this text before scoring.
    """
    if not raw:
        return ""
    lines = visible_text(html.unescape(raw)).splitlines()
    return "\n".join(line for line in lines if line)  # one line per block, no blank lines


def host_of(url: Optional[str]) -> str:
    try:
        return (urlsplit(url or "").hostname or "").lower()
    except ValueError:
        return ""

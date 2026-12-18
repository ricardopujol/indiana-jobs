"""WeWorkRemotely RSS feed (public). The parser was copied from the owner's own earlier project (no third-party
license) and re-tested here.
Security read 2026-11-07: parsing only; its network call lives in steps.fetch, which isn't copied.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import Optional

from src.job_hunt.config import Feed
from src.job_hunt.http import Fetch
from src.job_hunt.models import Posting
from src.job_hunt.normalize import html_to_text, normalize_url
from src.job_hunt.sources.base import SourceError, get_text

_DTD = re.compile(r"<!\s*(DOCTYPE|ENTITY)", re.I)


def _text(item: ET.Element, tag: str) -> str:
    el = item.find(tag)
    return (el.text or "").strip() if el is not None else ""


def _rfc822(value: str):
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def fetch_wwr(feed: Feed, fetch: Fetch) -> list[Posting]:
    text = get_text(fetch, feed.url)
    if _DTD.search(text):
        raise SourceError("the feed declares a DOCTYPE or ENTITY; refused")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise SourceError(f"invalid RSS ({e})") from e
    out: list[Posting] = []
    for item in root.iter("item"):
        raw_title, link = _text(item, "title"), _text(item, "link")
        if not raw_title or not link:
            continue
        company, sep, title = raw_title.partition(": ")
        if not sep:
            company, title = "", raw_title
        region = _text(item, "region")
        markup = _text(item, "description")
        out.append(Posting(
            title=title.strip(),
            company=company.strip(),
            url=normalize_url(link),
            source="weworkremotely",
            description=html_to_text(markup),
            location=f"Remote ({region})" if region else "Remote",
            work_type="Remote",
            posted_at=_rfc822(_text(item, "pubDate")),
            raw_html=markup,
            track_hint=feed.track,
        ))
    return out

"""Greenhouse job board API (public, no key): full posting text with content=true."""

from __future__ import annotations

import html

from src.job_hunt.config import Studio
from src.job_hunt.http import Fetch
from src.job_hunt.models import Posting
from src.job_hunt.normalize import html_to_text, infer_work_type_from_text, normalize_url, parse_datetime
from src.job_hunt.sources.base import SourceError, get_json

URL = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"


def fetch_greenhouse(studio: Studio, fetch: Fetch) -> list[Posting]:
    data = get_json(fetch, URL.format(slug=studio.slug), params={"content": "true"})
    if not isinstance(data, dict):
        raise SourceError("unexpected payload (expected an object with a jobs list)")
    out: list[Posting] = []
    for job in data.get("jobs") or []:
        title = (job.get("title") or "").strip()
        location = ((job.get("location") or {}).get("name") or "").strip() or "Not Specified"
        content = job.get("content") or ""
        out.append(Posting(
            title=title,
            company=studio.name,
            url=normalize_url(job.get("absolute_url")),
            source=f"greenhouse:{studio.slug}",
            description=html_to_text(content),
            location=location,
            work_type=infer_work_type_from_text(title, location),
            posted_at=parse_datetime(job.get("first_published") or job.get("updated_at")),
            raw_html=html.unescape(content),  # Greenhouse escapes its HTML once
            track_hint=studio.track,
        ))
    return out

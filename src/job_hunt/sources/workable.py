"""Workable public widget API (no key). details=true adds the posting text."""

from __future__ import annotations

from src.job_hunt.config import Studio
from src.job_hunt.http import Fetch
from src.job_hunt.models import Posting
from src.job_hunt.normalize import html_to_text, infer_work_type_from_text, normalize_url, parse_datetime
from src.job_hunt.sources.base import get_json

URL = "https://apply.workable.com/api/v1/widget/accounts/{slug}"


def fetch_workable(studio: Studio, fetch: Fetch) -> list[Posting]:
    data = get_json(fetch, URL.format(slug=studio.slug), params={"details": "true"})
    out: list[Posting] = []
    for job in data.get("jobs") or []:
        title = (job.get("title") or "").strip()
        location = ", ".join(p for p in (job.get("city"), job.get("state"), job.get("country")) if p) or "Not Specified"
        work_type = "Remote" if job.get("telecommuting") is True else infer_work_type_from_text(title, location)
        markup = job.get("description") or ""
        out.append(Posting(
            title=title,
            company=studio.name,
            url=normalize_url(job.get("url") or job.get("shortlink")),
            source=f"workable:{studio.slug}",
            description=html_to_text(markup),
            location=location,
            work_type=work_type,
            posted_at=parse_datetime(job.get("published_on") or job.get("created_at")),
            raw_html=markup,
            track_hint=studio.track,
        ))
    return out

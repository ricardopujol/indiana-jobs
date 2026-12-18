"""Ashby public job board API (no key)."""

from __future__ import annotations

from src.job_hunt.config import Studio
from src.job_hunt.http import Fetch
from src.job_hunt.models import Posting
from src.job_hunt.normalize import html_to_text, infer_work_type_from_text, normalize_url, parse_datetime
from src.job_hunt.sources.base import get_json

URL = "https://api.ashbyhq.com/posting-api/job-board/{slug}"

_WORKPLACE = {"Remote": "Remote", "Hybrid": "Hybrid", "OnSite": "On-site"}


def fetch_ashby(studio: Studio, fetch: Fetch) -> list[Posting]:
    data = get_json(fetch, URL.format(slug=studio.slug))
    out: list[Posting] = []
    for job in data.get("jobs") or []:
        if job.get("isListed") is False:
            continue
        title = (job.get("title") or "").strip()
        location = (job.get("location") or "").strip() or "Not Specified"
        work_type = _WORKPLACE.get(job.get("workplaceType") or "") or (
            "Remote" if job.get("isRemote") else infer_work_type_from_text(title, location)
        )
        markup = job.get("descriptionHtml") or ""
        out.append(Posting(
            title=title,
            company=studio.name,
            url=normalize_url(job.get("jobUrl")),
            source=f"ashby:{studio.slug}",
            description=(job.get("descriptionPlain") or "").strip() or html_to_text(markup),
            location=location,
            work_type=work_type,
            posted_at=parse_datetime(job.get("publishedAt")),
            raw_html=markup,
            track_hint=studio.track,
        ))
    return out

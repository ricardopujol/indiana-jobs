"""Lever postings API (public, no key)."""

from __future__ import annotations

from src.job_hunt.config import Studio
from src.job_hunt.http import Fetch
from src.job_hunt.models import Posting
from src.job_hunt.normalize import html_to_text, infer_work_type_from_text, normalize_url, parse_datetime
from src.job_hunt.sources.base import SourceError, get_json

URL = "https://api.lever.co/v0/postings/{slug}"

_WORKPLACE = {"remote": "Remote", "hybrid": "Hybrid", "on-site": "On-site", "onsite": "On-site"}


def _description(job: dict) -> str:
    main = job.get("descriptionPlain") or "\n\n".join(
        p for p in (job.get("openingPlain"), job.get("descriptionBodyPlain")) if p
    )
    parts = [main]
    for lst in job.get("lists") or []:
        body = html_to_text(lst.get("content"))
        if body:
            parts.append(f"{lst.get('text') or ''}\n{body}".strip())
    parts.append(job.get("additionalPlain"))
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


def _raw_html(job: dict) -> str:
    parts = [job.get("description") or ""]
    parts += [f"<h3>{lst.get('text') or ''}</h3><ul>{lst.get('content') or ''}</ul>"
              for lst in job.get("lists") or [] if lst.get("content")]
    parts.append(job.get("additional") or "")
    return "\n".join(p for p in parts if p)


def fetch_lever(studio: Studio, fetch: Fetch) -> list[Posting]:
    data = get_json(fetch, URL.format(slug=studio.slug), params={"mode": "json"})
    if not isinstance(data, list):
        raise SourceError("unexpected payload (expected a list of postings)")
    out: list[Posting] = []
    for job in data:
        title = (job.get("text") or "").strip()
        location = ((job.get("categories") or {}).get("location") or "").strip() or "Not Specified"
        work_type = _WORKPLACE.get((job.get("workplaceType") or "").lower()) or infer_work_type_from_text(title, location)
        out.append(Posting(
            title=title,
            company=studio.name,
            url=normalize_url(job.get("hostedUrl")),
            source=f"lever:{studio.slug}",
            description=_description(job),
            location=location,
            work_type=work_type,
            posted_at=parse_datetime(job.get("createdAt")),
            raw_html=_raw_html(job),
            track_hint=studio.track,
        ))
    return out

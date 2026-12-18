"""JSearch (RapidAPI): LinkedIn, Indeed and friends.

Ported from automation/src/sources/jsearch.py. Free tier only: at most
daily_request_cap requests a day, split evenly across the tracks and rotating
through each track's queries so each one runs every few days; never past the
monthly cap; and it stops on HTTP 429/403 or when RapidAPI reports no requests
left. It never retries into a paid overage.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from itertools import zip_longest
from typing import Optional, Sequence

from src.job_hunt.config import JSearchCfg
from src.job_hunt.http import Fetch, FetchError
from src.job_hunt.models import Posting
from src.job_hunt.normalize import normalize_url, parse_datetime

log = logging.getLogger(__name__)

URL = "https://{host}/search"
Query = tuple[str, str]  # (track, query)


@dataclass
class JSearchResult:
    postings: list[Posting] = field(default_factory=list)
    requests_made: int = 0
    stopped_reason: Optional[str] = None


def query_params(query: str) -> dict[str, str]:
    return {"query": query, "page": "1", "num_pages": "1", "date_posted": "week"}


def _split_cap(sizes: dict[str, int], cap: int, first: int) -> dict[str, int]:
    """Hand `cap` requests out one at a time, round-robin from track number `first`.

    A track never gets more than it has queries; what it can't take flows to the
    others. Shares differ by at most one unless a track runs out of queries.
    """
    tracks = list(sizes)
    order = tracks[first:] + tracks[:first]
    share = dict.fromkeys(tracks, 0)
    left = min(cap, sum(sizes.values()))
    while left:
        for t in order:
            if left and share[t] < sizes[t]:
                share[t] += 1
                left -= 1
    return share


def plan_queries(queries: Sequence[Query], *, day: date, daily_cap: int) -> list[Query]:
    """Today's queries: group by track, split the cap, rotate each track, interleave.

    The cap is split evenly over the tracks that have queries (an empty track
    isn't counted; one track gets the whole cap). The extra request of an uneven
    split goes to a different track each day (start = day.toordinal() % tracks),
    so every track runs even at a cap below the track count. Each track then
    rotates through its own list by the requests it has had so far, a pure
    function of the date, so a missed day shifts nothing. The result interleaves
    the tracks so a mid-run stop (429, quota) hits both.

    Coverage holds for the plan itself; a run cut short by 429/403/quota drops
    the rest of that day's queries, as it always has.
    """
    if not queries or daily_cap <= 0:
        return []
    by_track: dict[str, list[Query]] = {}
    for q in queries:
        by_track.setdefault(q[0], []).append(q)
    tracks = list(by_track)
    sizes = {t: len(by_track[t]) for t in tracks}
    cycle, today = divmod(day.toordinal(), len(tracks))
    shares = [_split_cap(sizes, daily_cap, first) for first in range(len(tracks))]  # one full rotation of the extra
    slices: list[list[Query]] = []
    for t in tracks:
        qs = by_track[t]
        done = cycle * sum(s[t] for s in shares) + sum(s[t] for s in shares[:today])
        start = done % len(qs)
        slices.append((qs[start:] + qs[:start])[: shares[today][t]])
    return [q for group in zip_longest(*slices) for q in group if q is not None]


def _infer_work_type(job: dict) -> str:
    if job.get("job_is_remote") is True:
        return "Remote"
    title = (job.get("job_title") or "").lower()
    city = (job.get("job_city") or "").lower()
    if "remote" in title or "remote" in city:
        return "Remote"
    if "hybrid" in title or "hybrid" in city:
        return "Hybrid"
    if job.get("job_city") and job["job_city"].strip():
        return "On-site"
    return "Not Specified"


def _location(job: dict) -> str:
    parts = [p for p in (job.get("job_city"), job.get("job_state"), job.get("job_country")) if p]
    return ", ".join(parts) if parts else "Not Specified"


def _to_posting(job: dict, track: str) -> Posting:
    link = job.get("job_apply_link") or job.get("job_google_link") or ""
    return Posting(
        title=job.get("job_title") or "Job Listing",
        company=job.get("employer_name") or "",
        url=normalize_url(link),
        source="jsearch",
        description=job.get("job_description") or "",
        work_type=_infer_work_type(job),
        location=_location(job),
        posted_at=parse_datetime(job.get("job_posted_at_datetime_utc")),
        track_hint=track,
    )


def fetch_jsearch(
    cfg: JSearchCfg,
    queries: Sequence[Query],
    fetch: Fetch,
    *,
    api_key: Optional[str],
    requests_left: int,
    day: date,
    result: Optional[JSearchResult] = None,
) -> JSearchResult:
    """`result` lets the caller keep the request count even if this function raises."""
    res = result if result is not None else JSearchResult()
    if not cfg.enabled:
        res.stopped_reason = "disabled in hunt.yaml"
        return res
    if not api_key:
        res.stopped_reason = "JSEARCH_API_KEY isn't set; skipped"
        return res
    headers = {"X-RapidAPI-Key": api_key, "X-RapidAPI-Host": cfg.host}
    for track, query in plan_queries(queries, day=day, daily_cap=cfg.daily_request_cap):
        if res.requests_made >= requests_left:
            res.stopped_reason = f"monthly request cap reached ({cfg.monthly_request_cap}); skipped the rest"
            return res
        res.requests_made += 1  # counted even if it fails: the cap must stay conservative
        try:
            r = fetch("GET", URL.format(host=cfg.host), params=query_params(query), headers=headers)
        except FetchError as e:
            log.warning("JSearch query %r failed: %s", query, e)
            continue
        if r.status in (403, 429):
            res.stopped_reason = f"RapidAPI refused (HTTP {r.status}): free quota or plan limit; skipped the rest"
            return res
        if r.status != 200:
            log.warning("JSearch query %r: HTTP %s", query, r.status)
            continue
        try:
            data = r.json()
        except ValueError:
            continue
        if isinstance(data, dict):
            for job in data.get("data") or []:
                if not isinstance(job, dict):
                    continue
                try:
                    res.postings.append(_to_posting(job, track))
                except (AttributeError, TypeError, ValueError, KeyError) as e:
                    log.warning("JSearch listing skipped (%s: %s)", type(e).__name__, e)  # one bad listing, not the run
        remaining = (r.headers.get("x-ratelimit-requests-remaining") or "").strip()
        if remaining.isdigit() and int(remaining) <= 0:
            res.stopped_reason = "free quota used up (RapidAPI reports 0 requests left)"
            return res
    return res

"""Job sources: four applicant-tracking feeds, RemoteOK, WeWorkRemotely, JSearch, Serper, Tim's spreadsheet and micro1.

collect_all() runs them all; a failing source becomes an error line in the
run report, never a failed run.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from src.job_hunt.config import Feed, HuntConfig, Studio, resolve
from src.job_hunt.http import Fetch
from src.job_hunt.models import Posting
from src.job_hunt.normalize import host_of
from src.job_hunt.sources.ashby import fetch_ashby
from src.job_hunt.sources.base import SourceError
from src.job_hunt.sources.greenhouse import fetch_greenhouse
from src.job_hunt.sources.jsearch import JSearchResult, fetch_jsearch
from src.job_hunt.sources.lever import fetch_lever
from src.job_hunt.sources.micro1 import fetch_micro1, read_micro1_file
from src.job_hunt.sources.remoteok import fetch_remoteok, unrecognised_footers
from src.job_hunt.sources.serper import SerperResult, fetch_serper
from src.job_hunt.sources.tims import fetch_tims
from src.job_hunt.sources.workable import fetch_workable
from src.job_hunt.sources.wwr import fetch_wwr

log = logging.getLogger(__name__)

ATS_FETCHERS: dict[str, Callable[[Studio, Fetch], list[Posting]]] = {
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "ashby": fetch_ashby,
    "workable": fetch_workable,
}
FEED_FETCHERS: dict[str, Callable[[Feed, Fetch], list[Posting]]] = {
    "remoteok": fetch_remoteok,
    "wwr_rss": fetch_wwr,
}

# A malformed payload (a field of the wrong type) must cost one source, not the run.
_SOURCE_FAILURES = (SourceError, KeyError, TypeError, AttributeError, ValueError)


@dataclass
class Collected:
    postings: list[Posting] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    jsearch_requests: int = 0
    serper_requests: int = 0
    serper_covered: int = 0
    serper_listing_pages: int = 0


def jsearch_queries(cfg: HuntConfig) -> list[tuple[str, str]]:
    return [(name, q) for name, track in cfg.tracks.items() for q in track.jsearch_queries]


def collect_all(
    cfg: HuntConfig,
    fetch: Fetch,
    *,
    jsearch_key: Optional[str],
    jsearch_requests_left: int,
    day: date,
    vault: Optional[Path] = None,
    now: Optional[datetime] = None,
    serper_key: Optional[str] = None,
    serper_requests_left: Optional[int] = None,
    serper_on_request: Optional[Callable[[], None]] = None,
) -> Collected:
    out = Collected()
    for studio in cfg.studios:
        try:
            out.postings.extend(ATS_FETCHERS[studio.ats](studio, fetch))
        except _SOURCE_FAILURES as e:
            out.errors.append(f"{studio.ats}:{studio.slug} ({studio.name}): {e}")
    for feed in cfg.feeds:
        try:
            fetched = FEED_FETCHERS[feed.kind](feed, fetch)
            out.postings.extend(fetched)
            if feed.kind == "remoteok" and unrecognised_footers(fetched):
                n = unrecognised_footers(fetched)
                log.warning("RemoteOK footer not recognised in %d posting(s)", n)
                out.notes.append(f"RemoteOK footer not recognised in {n} posting(s): its wording may have changed, "
                                 "and those postings keep the footer text (the guard will flag it).")
        except _SOURCE_FAILURES as e:
            out.errors.append(f"{feed.kind} ({feed.name}): {e}")
    if cfg.jsearch.enabled:
        js = JSearchResult()  # shared, so the requests made still count if the source crashes half way
        try:
            fetch_jsearch(cfg.jsearch, jsearch_queries(cfg), fetch, api_key=jsearch_key,
                          requests_left=jsearch_requests_left, day=day, result=js)
        except _SOURCE_FAILURES as e:
            out.errors.append(f"jsearch: {e}")
        out.postings.extend(js.postings)
        out.jsearch_requests = js.requests_made
        if js.stopped_reason:
            out.notes.append(f"JSearch: {js.stopped_reason}")
    if cfg.serper.enabled:
        sp = SerperResult()  # shared, so the searches already made still count if the source crashes half way
        try:
            fetch_serper(cfg.serper, fetch, api_key=serper_key, now=now or datetime.now(timezone.utc), result=sp,
                         studios=cfg.studios, feed_hosts=[host_of(f.url) for f in cfg.feeds],
                         requests_left=serper_requests_left, on_request=serper_on_request)
        except _SOURCE_FAILURES as e:
            out.errors.append(f"serper: {e}")
        out.postings.extend(sp.postings)
        out.serper_requests, out.serper_covered, out.serper_listing_pages = sp.requests_made, sp.covered, sp.listing_pages
        if sp.failures:  # one line for all of them, so the other sources' errors still show
            out.errors.append(f"serper: {sp.failure_summary()}")
        out.notes.extend(f"Serper: {n}" for n in sp.notices)
    if cfg.tims_spreadsheet.enabled:
        try:
            out.postings.extend(fetch_tims(cfg.tims_spreadsheet, fetch))
        except _SOURCE_FAILURES as e:
            out.errors.append(f"tims: {e}")
    if cfg.micro1.enabled:
        try:
            if cfg.micro1.mode == "file":
                if vault is None:
                    raise SourceError("file mode needs the vault folder")
                postings, notices = read_micro1_file(cfg.micro1, resolve(vault, cfg.micro1.source_file),
                                                     now or datetime.now(timezone.utc))
                out.postings.extend(postings)
                out.notes.extend(notices)
            else:
                out.postings.extend(fetch_micro1(cfg.micro1, fetch))
        except _SOURCE_FAILURES as e:
            out.errors.append(f"micro1: {e}")
    return out

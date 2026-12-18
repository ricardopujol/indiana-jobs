"""Serper (Google search API): one `site:` query per game or audio job board.

Ported from the n8n hunt in the old automation repo (build_n8n.py, build_serper_branch). Each query costs one
Serper credit, so a run makes at most max_queries_per_run of them (and no more than the day's credit allowance
the caller passes in), and stops the rest on a refusal (401/403/429) or a "no credits" answer. Only Google's
titles, links and snippets are used; no board's page is ever fetched (hitmarker.net's terms forbid automated
collection from their site).

A result carries little text: the snippet stands in for the description, so every Serper posting is "thin" and
the scorer judges it on the title (see gate.posting_is_thin). Results the engine reads better elsewhere are
dropped here: ATS boards of studios in studios.yaml, hosts that have a direct feed, and Google's listing or
category pages.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional, Sequence
from urllib.parse import parse_qsl, urlsplit

from src.job_hunt.config import SerperCfg, Studio
from src.job_hunt.http import Fetch, FetchError
from src.job_hunt.models import Posting
from src.job_hunt.normalize import normalize_url, parse_datetime

log = logging.getLogger(__name__)

_REFUSED = (401, 403, 429)
_RELATIVE = re.compile(r"(\d{1,4})\s*(minute|hour|day|week|month|year)s?\s+ago")
_UNIT = {"minute": timedelta(minutes=1), "hour": timedelta(hours=1), "day": timedelta(days=1),
         "week": timedelta(weeks=1), "month": timedelta(days=30), "year": timedelta(days=365)}
_ABSOLUTE_FORMATS = ("%b %d, %Y", "%B %d, %Y")

# ATS boards the engine reads directly: host -> the studios.yaml `ats` value. The first path segment is the slug.
# jobs.workable.com isn't here: its paths carry a job id and a title, not the company slug, so it stays a
# plain result.
_ATS_HOSTS = {
    "boards.greenhouse.io": "greenhouse", "job-boards.greenhouse.io": "greenhouse",
    "boards.eu.greenhouse.io": "greenhouse", "job-boards.eu.greenhouse.io": "greenhouse",
    "jobs.lever.co": "lever", "jobs.eu.lever.co": "lever",
    "jobs.ashbyhq.com": "ashby",
    "apply.workable.com": "workable",
}

# Google listing and category pages, not one opening. Conservative: each rule names a shape a real posting
# page doesn't have.
_LISTING_TITLES = (
    re.compile(r"^\s*\d[\d,.+]*\s+.*\bjobs?\b", re.IGNORECASE),      # "12 Sound Designer jobs in Toronto"
    re.compile(r"\bjobs\s+(in|near)\s+\S", re.IGNORECASE),             # "Sound Designer Jobs in Toronto, ON"
    re.compile(r"\bcareers\s*(&|and)\s*jobs\b", re.IGNORECASE),        # "Highdive Careers & Jobs: 9 open roles"
    # "9 open roles", "Acme: 12 open positions": the count starts the title or follows a colon. After a role
    # ("Junior Sound Designer (2 open positions)", "Audio Designer - 3 open roles") it's one posting.
    re.compile(r"(?:^\s*|:\s*)\d[\d,]*\s+open\s+(?:roles?|positions?|jobs?|openings?)\b", re.IGNORECASE),
    re.compile(r"^\s*jobs\s+at\s+\S", re.IGNORECASE),                  # "Jobs at Highdive"
)
# Pages that are no opening at all: a list of vacancies, a news or help page, a person offering themselves.
_NON_JOB_TITLES = (
    re.compile(r"\[\s*for\s+hire\s*\]", re.IGNORECASE),                  # reddit "[FOR HIRE] Composer ..."
    re.compile(r"^\s*for\s+hire\b", re.IGNORECASE),
    re.compile(r"^\s*jobs\s*[—–-]\s", re.IGNORECASE),                      # "Jobs — Producer (69 vacancies) November 2026"
    re.compile(r"^\s*\d[\d,.]*\s+(?:vacancies|openings)\b", re.IGNORECASE),
    re.compile(r"[—–-]\s*\d[\d,.]*\s+openings\s*$", re.IGNORECASE),        # "Acme Careers - 57 Openings"
    re.compile(r"\breport\s+on\s+\d[\d,.]*\s+(?:remote\s+)?(?:roles|jobs|positions)\b", re.IGNORECASE),
    re.compile(r"\bjobs\s*\(\s*[A-Za-z]+\s+20\d\d\s*\)", re.IGNORECASE),    # "Vevo Jobs (November 2026)"
    re.compile(r"^\s*videos\s*&\s*audio\b", re.IGNORECASE),              # indiedb.com game pages
)
# Hosts that are no job board: only a path with "job" or "career" in it is kept (their articles, maps, talks, game
# pages and studio profiles aren't openings).
_NON_JOB_HOSTS = frozenset({"asoundeffect.com", "indiedb.com", "gamedevmap.com", "audio.dev", "isakaba.com"})
_LISTING_SEGMENTS = frozenset({"search", "category", "categories", "tag", "tags", "browse"})
_JOB_ID = re.compile(r"\d{4,}")
_SEARCH_PARAMS = frozenset({"q", "query", "search", "keyword", "keywords", "s"})


@dataclass
class SerperResult:
    postings: list[Posting] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)   # one reason per failed search ("HTTP 500", ...)
    notices: list[str] = field(default_factory=list)
    requests_made: int = 0
    covered: int = 0         # results dropped because a direct source already reads them
    listing_pages: int = 0   # results dropped as Google listing or category pages, or as no job posting at all

    def failure_summary(self) -> str:
        """'3 of 50 searches failed (HTTP 500 x2, network error x1)', or '' when none failed."""
        if not self.failures:
            return ""
        counts = Counter(self.failures)
        detail = ", ".join(f"{reason} ×{n}" for reason, n in counts.items())
        return f"{len(self.failures)} of {self.requests_made} searches failed ({detail})"


def site_host(site: str) -> str:
    """'site:reddit.com/r/gamedevclassifieds' -> 'reddit.com'."""
    text = site.strip()
    if text.lower().startswith("site:"):
        text = text[5:]
    host = text.split("/", 1)[0].strip().lower()
    return host[4:] if host.startswith("www.") else host


def parse_serper_date(value: object, now: datetime) -> Optional[datetime]:
    """'3 days ago', '2 weeks ago', 'Nov 3, 2026' or an ISO date -> aware UTC; anything else is None.

    A month or a year is read as "more than that": Google's "1 month ago" covers 30 to 59 days, so N months is
    N x 30 + 1 days (past a 30-day window), N years N x 365 + 1. A date in the future (a deadline or an event
    shown as the result date) is unknown, and so is anything that overflows.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    now = now.astimezone(timezone.utc)
    text = " ".join(value.lower().split())
    try:
        m = _RELATIVE.fullmatch(text)
        if m:
            n, unit = int(m.group(1)), m.group(2)
            when = now - n * _UNIT[unit] - (timedelta(days=1) if unit in ("month", "year") else timedelta())
        else:
            when = None
            for fmt in _ABSOLUTE_FORMATS:
                try:
                    when = datetime.strptime(text.title(), fmt).replace(tzinfo=timezone.utc)
                    break
                except ValueError:
                    continue
            when = when or parse_datetime(text)
    except (OverflowError, ValueError):
        return None
    return when if when is not None and when <= now else None


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def is_listing_page(title: str, link: str) -> bool:
    """A Google result that lists many jobs (a search or category page) rather than naming one."""
    if any(p.search(title) for p in _LISTING_TITLES):
        return True
    try:
        parts = urlsplit(link)
        query_keys = {k.lower() for k, _ in parse_qsl(parts.query)}
    except ValueError:
        return False
    segments = [s.lower() for s in parts.path.split("/") if s]
    if query_keys & _SEARCH_PARAMS:
        return True
    for i, seg in enumerate(segments):
        if seg in _LISTING_SEGMENTS:
            # "/careers/search/744000095957024-sound-designer" is one offer under a "search" section: a later
            # segment holding a job id means a posting, not a listing.
            if not any(_JOB_ID.search(later) for later in segments[i + 1:]):
                return True
    # "/sound-designer-jobs" and "/jobs-in-toronto" end a path; "/remote-jobs/<posting>" is a section of one.
    return bool(segments) and (segments[-1].endswith("-jobs") or segments[-1].startswith(("jobs-in-", "jobs-near-")))


def is_non_job_page(title: str, link: str) -> bool:
    """A Google result that isn't a job posting: a vacancies list, an article, a help page, a '[FOR HIRE]' post.
    Cheap, conservative rules; the scorer's is_job_posting answer catches the rest. "Audio Designer - 3 open
    roles" is a posting and stays."""
    if any(p.search(title) for p in _NON_JOB_TITLES):
        return True
    host, segments = _bare_host(link)
    path = "/".join(segments).lower()
    if any(host == h or host.endswith("." + h) for h in _NON_JOB_HOSTS):
        return not ("job" in path or "career" in path)
    if host.endswith("ubisoft.com") and (host.startswith(("support.", "help.")) or {"help", "support"} & {s.lower() for s in segments}):
        return True
    return False


def _bare_host(link: str) -> tuple[str, list[str]]:
    try:
        parts = urlsplit(link)
        host = (parts.hostname or "").lower()
    except ValueError:
        return "", []
    host = host[4:] if host.startswith("www.") else host
    return host, [s for s in parts.path.split("/") if s]


def _slug_company(slug: str) -> str:
    return slug.replace("-", " ").replace("_", " ").title()


def _classify(link: str, studios: set[tuple[str, str]], feed_hosts: Iterable[str]) -> tuple[bool, str]:
    """(covered, company override). Covered: a studio ATS board in studios.yaml, or a host with its own feed."""
    host, segments = _bare_host(link)
    for feed in feed_hosts:
        if host == feed or host.endswith("." + feed):
            return True, ""
    ats = _ATS_HOSTS.get(host)
    if ats and segments:
        slug = segments[0]
        if (ats, slug.lower()) in studios:
            return True, ""
        return False, _slug_company(slug)
    return False, ""


# How a board writes the employer into a result title, by host (a shape is only trusted on the board that uses it).
_HIRING = re.compile(r"(?P<company>.+?)\s+is\s+hiring\s+(?:an?\s+|the\s+)?(?P<title>.+)", re.IGNORECASE)
_AT = re.compile(r"(?P<title>.+)\s+at\s+(?P<company>.+)", re.IGNORECASE)
_DASH = re.compile(r"(?P<title>.+)\s-\s(?P<company>[^-]+)")        # the LAST " - ": a title may hold an en dash
_TITLE_SHAPES = {
    "workwithindies.com": _HIRING,   # "Up One Games is hiring a Technical Sound Designer (Unity)"
    "gamejobs.co": _AT,              # "Sound Designer at Aristocrat"
    "skillshot.pl": _DASH,           # "Sound Designer - PARASIGHT"
    "hitmarker.net": _DASH,          # "Audio Artist – EA SPORTS FC - Electronic Arts"
}
_MAX_COMPANY_WORDS = 6
_NOT_A_COMPANY = frozenset({
    # work modes and terms
    "remote", "hybrid", "onsite", "on-site", "freelance", "contract", "full-time", "part-time", "worldwide", "anywhere",
    # countries and places a board puts after the dash
    "canada", "usa", "us", "uk", "united states", "united kingdom", "poland", "germany", "france", "spain", "sweden",
    "finland", "netherlands", "ireland", "australia", "new zealand", "india", "brazil", "japan", "europe", "emea",
    "toronto", "montreal", "montréal", "vancouver", "ottawa", "calgary", "quebec", "québec", "london", "warsaw",
    "krakow", "kraków", "wroclaw", "berlin", "paris", "seattle", "austin", "los angeles", "san francisco", "new york",
    "las vegas", "stockholm", "dublin", "barcelona", "madrid", "amsterdam", "sydney", "tokyo",
})
_IN_PLACE = re.compile(r"(?P<company>.+?)\s+in\s+(?P<place>[^,]+(?:,\s*[A-Za-z .]{2,})?)", re.IGNORECASE)


def _plain(text: str) -> str:
    return " ".join(text.lower().replace("‑", "-").split())


def _sane_company(company: str) -> str:
    """The company with an "in <Place>" tail removed, or '' when it isn't one (cut off by Google, a work mode or a
    place, too many words)."""
    company = company.strip()
    m = _IN_PLACE.fullmatch(company)
    if m and (_plain(m.group("place")) in _NOT_A_COMPANY or "," in m.group("place")):
        company = m.group("company").strip()
    if not company or company.endswith(("...", "…")):
        return ""
    if _plain(company) in _NOT_A_COMPANY or len(company.split()) > _MAX_COMPANY_WORDS:
        return ""
    return company


_FORUM_HOSTS = frozenset({"reddit.com"})   # free text, not a board's own title shape: the host stays the company
_SITE_TAIL = re.compile(r"\s+[|·•]\s+[^|·•]*$")        # " | startup.jobs"
_DOMAIN_LIKE = re.compile(r"\S+\.[A-Za-z]{2,}")
_DASH_SPLIT = re.compile(r"\s[-–—]\s")
_NOT_AN_EMPLOYER_START = frozenset({"our", "the", "a", "an", "this", "your", "my", "we", "us", "home", "least"})
_ROLE_WORD = re.compile(
    r"\b(sound|audio|designer|engineer|composer|producer|developer|programmer|artist|director|manager|lead|"
    r"specialist|analyst|technician|writer|animator|generalist|scientist|coordinator|tester|qa|music|implementer|"
    r"intern|freelance|contractor|senior|junior|associate|technical|remote|hybrid)\b", re.IGNORECASE)


def _employer(text: str) -> str:
    company = _sane_company(text)
    if not company or _DOMAIN_LIKE.fullmatch(company) or company.split()[0].casefold() in _NOT_AN_EMPLOYER_START:
        return ""
    return company


def _generic_title_and_company(title: str) -> tuple[str, str]:
    """For a board with no known shape: "Company is hiring X", "X at Company", "X - Company" or "Company - X"
    (the side holding a role word is the title; both or neither: no company). A trailing " | Site" is dropped."""
    text = _SITE_TAIL.sub("", title).strip()
    for shape in (_HIRING, _AT):
        m = shape.fullmatch(text)
        if m and m.group("title").strip() and _employer(m.group("company")):
            return m.group("title").strip(), _employer(m.group("company"))
    parts = _DASH_SPLIT.split(text)
    if len(parts) >= 2:
        head, tail = " - ".join(parts[:-1]).strip(), parts[-1].strip()
        head_role, tail_role = bool(_ROLE_WORD.search(head)), bool(_ROLE_WORD.search(tail))
        if head_role != tail_role:
            role, name = (head, tail) if head_role else (tail, head)
            if _employer(name):
                return role, _employer(name)
    return title, ""


def _title_and_company(title: str, host: str) -> tuple[str, str]:
    """(title, company) with the employer read out of the title when the board's known shape fits (or, for any
    other board, one of the generic shapes) and the employer looks like one; else (title, '')."""
    shape = _TITLE_SHAPES.get(host)
    if shape is None:
        return (title, "") if host in _FORUM_HOSTS else _generic_title_and_company(title)
    m = shape.fullmatch(title)
    if m is None:
        return title, ""
    clean, company = m.group("title").strip(), _sane_company(m.group("company"))
    if not clean or not company:
        return title, ""
    return clean, company


title_and_company = _title_and_company   # public: the recheck re-reads stored titles with it


def _to_posting(item: Any, cfg: SerperCfg, host: str, now: datetime, company: str) -> Optional[Posting]:
    title, link = _text(item.get("title")), _text(item.get("link"))
    if not title or not link:
        return None
    title, from_title = _title_and_company(title, host)
    return Posting(
        title=title,
        company=company or from_title or host,  # the ATS slug, else the employer read from the title, else the board
        url=normalize_url(link),
        source=f"serper:{host}",
        description=_text(item.get("snippet")),
        location=_text(item.get("location")) or "Not Specified",
        posted_at=parse_serper_date(item.get("date"), now),
        track_hint=cfg.track,
    )


def _query(cfg: SerperCfg, site: str) -> dict:
    return {"q": f"{site} {cfg.query_suffix}".strip(), "num": cfg.num, "tbs": cfg.tbs}


def fetch_serper(
    cfg: SerperCfg,
    fetch: Fetch,
    *,
    api_key: Optional[str],
    now: datetime,
    result: Optional[SerperResult] = None,
    studios: Sequence[Studio] = (),
    feed_hosts: Iterable[str] = (),
    requests_left: Optional[int] = None,
    on_request: Optional[Callable[[], None]] = None,
) -> SerperResult:
    """`result` lets the caller keep the request count even if this function raises.

    `requests_left` is what today's credit allowance still permits (None: no daily limit). `on_request` is called
    once per search, just before it is sent, so the caller can save the credit count as it goes.
    """
    res = result if result is not None else SerperResult()
    if not cfg.enabled:
        res.notices.append("disabled in hunt.yaml")
        return res
    if not api_key:
        res.notices.append("SERPER_API_KEY isn't set; skipped")
        return res
    if requests_left is not None and requests_left <= 0:
        res.notices.append("today's search allowance (daily_query_cap) is already used; skipped")
        return res
    limit = cfg.max_queries_per_run
    if requests_left is not None and requests_left < limit:
        limit, why = requests_left, "daily_query_cap"
    else:
        why = "max_queries_per_run"
    sites = cfg.sites[:limit]
    if len(sites) < len(cfg.sites):
        res.notices.append(f"only {len(sites)} of {len(cfg.sites)} sites searched ({why})")
    known = {(s.ats, s.slug.lower()) for s in studios}
    feeds = [h[4:] if h.startswith("www.") else h for h in (x.lower() for x in feed_hosts) if h]
    headers = {"X-API-KEY": api_key, "Content-Type": "application/json"}
    for i, site in enumerate(sites):
        host = site_host(site)
        res.requests_made += 1  # counted even if it fails: every attempt may cost a credit
        if on_request:
            on_request()  # saved before the request goes out, so a killed run can't lose the count
        try:
            r = fetch("POST", cfg.url, headers=headers, json_body=_query(cfg, site))
        except FetchError as e:
            log.warning("Serper query %r failed: %s", site, e)
            res.failures.append("network error")
            continue
        refused = r.status in _REFUSED
        out_of_credits = r.status != 200 and not refused and "credit" in r.text.lower()
        if refused or out_of_credits:
            what = f"refused (HTTP {r.status})" if refused else f"out of credits (HTTP {r.status})"
            res.notices.append(f"{what} after {i + 1} of {len(sites)} searches: check the key, the credits "
                               f"and the rate limit; the other {len(sites) - i - 1} were not queried")
            return res
        if r.status != 200:
            log.warning("Serper query %r: HTTP %s", site, r.status)
            res.failures.append(f"HTTP {r.status}")
            continue
        try:
            data = r.json()
        except ValueError:
            res.failures.append("invalid JSON")
            continue
        organic = data.get("organic") if isinstance(data, dict) else None
        for item in organic if isinstance(organic, list) else []:
            if not isinstance(item, dict):
                continue
            title, link = _text(item.get("title")), _text(item.get("link"))
            if not title or not link:
                continue
            if is_listing_page(title, link) or is_non_job_page(title, link):
                res.listing_pages += 1
                continue
            covered, company = _classify(link, known, feeds)
            if covered:
                res.covered += 1
                continue
            try:
                posting = _to_posting(item, cfg, host, now, company)
            except (AttributeError, TypeError, ValueError, KeyError, OverflowError) as e:
                log.warning("Serper result skipped (%s: %s)", type(e).__name__, e)  # one bad result, not the run
                continue
            if posting:
                res.postings.append(posting)
    return res

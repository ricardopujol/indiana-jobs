"""`hunt recheck`: clean up matches already in the database with the same rules new matches now meet.

Three passes over unlabelled postings, a dry run unless `apply`:
1. dedup backfill: Serper rows stored with no company+title key get one (re-reading the company out of the stored
   title), and later copies of one opening on other boards are marked dup_of, keeping the labelled copy, else the
   earliest;
2. non-job pages (the cheap Serper title/URL rules) among the kept matches are dropped as "not a job posting";
3. the page check (page_check.py) over the kept matches still standing (To review): dead postings are dropped,
   and every match the location judge hasn't placed yet (never judged, or unclear last time) is judged: outside
   the home area (hunt.yaml page_check.home_area) is dropped (a starred one is only marked), unclear is kept off Telegram. Pages that need the
   browser past its cap are left for the next recheck, so repeated rechecks work through the backlog.

The judge is a paid call, a dry run included (it must judge to say what would change). A labelled row keeps its
label and its place: it is never dropped or hidden by any pass.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Optional

from src.job_hunt.dedup import ct_key, keys_match
from src.job_hunt.gate import NOT_A_JOB_REASON
from src.job_hunt.http import Fetch
from src.job_hunt.models import Posting
from src.job_hunt.page_check import (
    BROWSER_CAP, MAX_JUDGE_TRIES, MIN_SCORE, PageItem, check_postings, record_verdict,
)
from src.job_hunt.sources.serper import is_non_job_page, title_and_company
from src.job_hunt.store import Store


@dataclass
class Change:
    posting_id: int
    title: str
    what: str     # "key", "duplicate", "not a job", "dead", "location", "starred", "unclear", "pending"
    detail: str = ""


@dataclass
class RecheckReport:
    apply: bool
    changes: list[Change] = field(default_factory=list)
    page_checked: int = 0
    deferred: int = 0          # pages left for the next recheck (the browser cap)
    browser_pages: int = 0
    notices: list[str] = field(default_factory=list)
    stop_reason: Optional[str] = None   # the judge hit a spend stop or a refused key

    def count(self, what: str) -> int:
        return sum(1 for c in self.changes if c.what == what)

    @property
    def changed(self) -> bool:
        return any(c.what != "key" for c in self.changes)


def _derived(row, host: str) -> tuple[Posting, Optional[str], Optional[str]]:
    """The row as a Posting, with the company read out of its stored title when it is only the board's host.
    Returns (posting, new title, new company); the last two are None when nothing was derived."""
    title, company, new_title, new_company = row["title"], row["company"], None, None
    if company.casefold() == host.casefold():
        t, c = title_and_company(title, host)
        if c:
            title, company, new_title, new_company = t, c, t, c
    post = Posting(title=title, company=company, url=row["url"], source=row["source"], location=row["location"],
                   track=row["track"], track_hint=row["track"])
    return post, new_title, new_company


def _dedup_pass(store: Store, now: datetime, since_days: int, apply: bool, out: RecheckReport) -> set[int]:
    """Give keyless Serper rows a key, then mark later copies as duplicates. Returns the ids marked."""
    rows = store.dedup_rows(seen_since=now - timedelta(days=since_days))
    keys: dict[int, str] = {}
    backfilled: set[int] = set()
    for row in rows:
        key = row["ct_key"]
        if not key and row["source"].startswith("serper:"):
            post, new_title, new_company = _derived(row, row["source"].split(":", 1)[1])
            key = ct_key(post, day=row["run_date"])
            if key:
                backfilled.add(row["id"])
                out.changes.append(Change(row["id"], row["title"], "key", key))
                if apply:
                    store.set_ct_key(row["id"], key, title=None if row["labelled"] else new_title,
                                     company=None if row["labelled"] else new_company)
        if key:
            keys[row["id"]] = key
    marked: set[int] = set()
    by_id = {r["id"]: r for r in rows}
    keepers: list[int] = []   # in order: labelled rows first, then oldest
    for row in sorted((r for r in rows if r["id"] in keys and r["dup_of"] is None),
                      key=lambda r: (not r["labelled"], r["id"])):
        match = next((k for k in keepers if keys_match(keys[row["id"]], keys[k])), None)
        if match is None:
            keepers.append(row["id"])
        elif not row["labelled"] and (row["id"] in backfilled or match in backfilled):
            marked.add(row["id"])
            out.changes.append(Change(row["id"], row["title"], "duplicate",
                                      f"copy of #{match} ({by_id[match]['title'][:50]})"))
            if apply:
                store.set_dup_of(row["id"], match)
        else:
            keepers.append(row["id"])   # an old pair the ingest already allowed: left alone
    return marked


def run_recheck(store: Store, fetch: Fetch, *, now: datetime, dedup_days: int, apply: bool, judge: Any = None,
                browser: Any = None, browser_cap: Optional[int] = BROWSER_CAP, rebrowse: bool = False,
                max_tries: int = MAX_JUDGE_TRIES, area_label: str = "the home area") -> RecheckReport:
    """`rebrowse`: let the browser open again a page it already opened on an earlier recheck (by default it
    doesn't, so its cap goes to the pages never opened, those first)."""
    out = RecheckReport(apply=apply)
    gone = _dedup_pass(store, now, dedup_days, apply, out)
    dropped: set[int] = set(gone)
    for row in store.rows_to_page_check(min_score=0):
        if row["id"] in gone or not row["source"].startswith("serper:"):
            continue
        if is_non_job_page(row["title"], row["url"]):
            dropped.add(row["id"])
            out.changes.append(Change(row["id"], row["title"], "not a job", row["url"][:80]))
            if apply:
                store.drop_kept(row["id"], NOT_A_JOB_REASON)
    todo = [r for r in store.rows_to_page_check(min_score=MIN_SCORE) if r["id"] not in dropped]
    todo.sort(key=lambda r: bool(r["location_browsed"]))   # never opened in the browser first; stable: best first
    items = [PageItem(r["id"], r["url"], r["location_check"] in ("", "unclear", "pending"), r["title"], r["company"],
                      r["location"], r["work_type"], r["description"], rebrowse or not r["location_browsed"])
             for r in todo]
    titles = {r["id"]: r["title"] for r in todo}

    def write(pid: int, v: Any) -> None:   # as it comes: a killed recheck keeps what it paid for
        what = record_verdict(store, pid, v, write=apply, max_tries=max_tries, area_label=area_label)
        if what and what != "pending":
            detail = v.gate_reason if what in ("dead", "location") else (v.quote or v.reason)
            out.changes.append(Change(pid, titles[pid], what, detail))
        elif what == "pending":
            out.changes.append(Change(pid, titles[pid], "pending", v.reason))

    run = check_postings(fetch, items, judge=judge, browser=browser, browser_cap=browser_cap, defer_over_cap=True,
                         limit=max(1, len(items)), on_verdict=write)
    out.page_checked = sum(v.status != "deferred" for v in run.verdicts.values())
    out.deferred = len(run.verdicts) - out.page_checked
    out.browser_pages, out.notices, out.stop_reason = run.browser_pages, run.notices, run.stop_reason
    return out

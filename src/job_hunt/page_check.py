"""Read the real page of a kept match once, and say whether it is dead, in the wrong place, unconfirmed, or fine.

Search results (Serper) and thin boards (gamejobs.co, hitmarker, gamesjobsdirect) say little: the posting may be
gone, or the location only appears on the page the Apply button leads to. For each match this fetches the posting
page and, if it has one, the Apply link (the posting's own page and one hop, nothing deeper), then decides:

- dead: HTTP 404/410, a redirect to a generic list or home page, "no longer available" style text, or an Apply
  link that 404s or whose host doesn't resolve;
- location / unclear / ok (only when the location needs checking and there is a judge): the location judge
  (location_judge.py, Haiku) reads the board's own location and work type fields and the main text of both pages,
  menus, footers and "other jobs" lists stripped, and answers with a quote it must take from that text. `wrong` drops the job, `unclear` keeps it off Telegram;
- the browser fallback: when the fetch hit a bot wall (403/429, a challenge page), the page is JavaScript only
  (little text), or it has no Apply link, a headless browser (browser.py) loads it, clicks Apply, and the judge
  reads what that leads to. It never fills or submits anything. At most `browser_cap` pages a run.

A page that can't be judged never drops a job: it can only make it `unclear`.

Bounded: at most MAX_POSTINGS pages per call, WORKERS threads for the fetches, TIMEOUT seconds per request, and the
caller's fetch sets the response size limit (cfg.max_response_bytes). Only http(s) URLs to public hosts are fetched.
The judge and the browser run one page at a time on the calling thread (the spend ledger and Playwright's sync API
both belong to it).
"""

from __future__ import annotations

import html
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Callable, Iterable, NamedTuple, Optional, Protocol, Sequence
from urllib.parse import urlsplit

from src.job_hunt.gate import structured_lines
from src.job_hunt.http import Fetch, FetchError, Response, is_public_http
from src.job_hunt.location_judge import is_about_location
from src.job_hunt.spend import stop_reason_for

log = logging.getLogger(__name__)

MIN_SCORE = 4          # only matches he'd see (the dashboard's bar) are worth a fetch
MAX_POSTINGS = 150
WORKERS = 8
TIMEOUT = 15.0
MAX_TEXT = 800_000     # characters of a page that are read
BROWSER_CAP = 40       # pages the browser may open per run (hunt.yaml page_check.browser_max_pages)
MIN_TEXT_CHARS = 400   # less main text than this on both pages together: a JavaScript-only page
MAIN_MIN_CHARS = 200   # a <main>/<article> with less text than this isn't trusted to hold the job
REGION_FLAG = "remote, region not stated"
def starred_flag(area_label: str) -> str:
    """The flag on a starred job the judge placed outside the home area (hunt.yaml page_check.home_area.label)."""
    return f"location (judge) outside {area_label}, kept because starred"
MAX_JUDGE_TRIES = 3    # a page the judge fails on this many runs is unclear (hunt.yaml page_check.judge_max_tries)
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; job-hunt page check)", "Accept": "text/html,*/*;q=0.5"}

DEAD_TEXT = re.compile(
    r"no longer (?:available|accepting applications|open|active|taking applications)"
    r"|(?:this )?(?:job|position|posting|listing|role|vacancy|opening)(?: has| is| was)(?: been)? "
    r"(?:expired|closed|filled|removed|deleted|taken down)"
    r"|(?:job|position|posting|page) (?:could )?not (?:be )?found",
    re.IGNORECASE)
CHALLENGE = re.compile(
    r"<title>\s*(?:just a moment|attention required|access denied|verify you are human|security check)"
    r"|challenges\.cloudflare\.com|cf-chl-|captcha-delivery\.com|px-captcha", re.IGNORECASE)
APPLY = re.compile(r"""<a\b[^>]*href=["'](https?://[^"']+)["'][^>]*>(?:(?!</a>).){0,200}?apply""",
                   re.IGNORECASE | re.DOTALL)
_STRIP = re.compile(r"(?is)<(script|style|nav|footer|header)\b.*?</\1>")
_TAGS = re.compile(r"<[^>]+>")
_GENERIC_LAST = frozenset({"jobs", "job", "careers", "career", "vacancies", "search", "home", "index", "positions",
                          "openings", "opportunities", "job-search", "open-positions", "en", "us"})
_DNS_FAILURE = re.compile(r"name or service not known|getaddrinfo|name resolution|nodename nor servname|"
                          r"no address associated|11001|-2\]|-3\]", re.IGNORECASE)


class PageItem(NamedTuple):
    posting_id: int
    url: str
    check_location: bool
    title: str = ""
    company: str = ""
    location: str = ""    # the board's own fields (postings.location, postings.work_type): evidence for the judge
    work_type: str = ""
    description: str = ""  # the stored posting text, what the scorer read: evidence for the judge too
    browse: bool = True    # may the browser open it (a recheck doesn't re-open a page it already opened)


@dataclass(frozen=True)
class PageVerdict:
    status: str           # "ok" | "dead" | "location" (wrong place) | "unclear" | "deferred" (browser cap, next run)
    #                       | "pending" (the judge couldn't answer this run: a spend stop, an error; asked again later)
    reason: str = ""      # why, with a short quote
    quote: str = ""       # the judge's quote from the page
    flag: str = ""        # an ok with a doubt (REGION_FLAG)
    judged: bool = False  # the location judge gave (or failed to give) this verdict
    used_browser: bool = False

    @property
    def gate_reason(self) -> str:
        """The text stored as the drop reason ("" when it isn't a drop)."""
        if self.status == "dead":
            return f"dead posting: {self.reason}"
        if self.status == "location":
            return f'location (judge): "{self.quote}"'
        return ""


OK = PageVerdict("ok")


@dataclass(frozen=True)
class BrowserPage:
    posting_html: str
    apply_html: str = ""   # "" when no Apply button was found or it led nowhere readable
    apply_url: str = ""


class Browser(Protocol):
    unavailable: Optional[str]   # why it can't run, once a start failed

    def read(self, url: str) -> Optional[BrowserPage]: ...


class Judge(Protocol):
    def judge(self, title: str, company: str, pages: Sequence[tuple[str, str]], *, location: str = "",
              work_type: str = "", description: str = "") -> Any: ...


@dataclass
class PageCheckRun:
    verdicts: dict[int, PageVerdict] = field(default_factory=dict)
    browser_pages: int = 0
    over_cap: int = 0
    notices: list[str] = field(default_factory=list)
    stop_reason: Optional[str] = None   # the judge hit a spend stop or a refused key: the caller stops LLM work


# --- page text ---

_SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "svg", "select", "iframe"})
_CHROME_TAGS = frozenset({"nav", "aside"})
_MAIN_TAGS = frozenset({"main", "article"})
_VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source",
                   "track", "wbr"})
_CHROME_ROLES = frozenset({"navigation", "banner", "contentinfo", "menu", "menubar", "complementary", "search"})
_CHROME_ATTR = re.compile(r"(?:^|[\s_-])(?:nav|navbar|navigation|menu|footer|breadcrumbs?|cookies?|related|similar|"
                          r"other-jobs|more-jobs|recommended|filters?)(?:$|[\s_-])", re.IGNORECASE)


MAX_DEPTH = 512   # open elements tracked; deeper ones are read as plain text (a hostile page can't make it slow)


class _MainText(HTMLParser):
    """Linear in the page: an end tag with no open match is dropped in O(1) (a count per tag), and nesting past
    MAX_DEPTH isn't tracked. A <header> outside <main>/<article> is held: it is kept when it holds an <h1> or says
    something about the location (a job page's own heading), else dropped as site chrome."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool, bool, bool]] = []   # (tag, skips its content, is main/article, held header)
        self.open: dict[str, int] = {}
        self.skip = self.main = 0
        self.held: Optional[list[str]] = None   # the text of the header being held
        self.held_h1 = False
        self.all: list[str] = []
        self.inside: list[str] = []
        self.jsonld: list[str] = []
        self._ld: Optional[list[str]] = None

    def _is_chrome(self, tag: str, attrs: dict[str, str]) -> bool:
        if tag in _SKIP_TAGS or tag in _CHROME_TAGS or (tag == "footer" and not self.main):
            return True
        if (attrs.get("role") or "").lower() in _CHROME_ROLES or attrs.get("aria-hidden") == "true":
            return True
        return bool(_CHROME_ATTR.search(f"{attrs.get('class') or ''} {attrs.get('id') or ''}"))

    def handle_starttag(self, tag: str, attrs_list: list) -> None:
        attrs = {k: v or "" for k, v in attrs_list}
        if tag == "script" and attrs.get("type", "").lower() == "application/ld+json":
            self._ld = []
        if tag in _VOID or len(self.stack) >= MAX_DEPTH:
            return
        if tag == "h1" and self.held is not None:
            self.held_h1 = True
        skip, main = self._is_chrome(tag, attrs), tag in _MAIN_TAGS
        held = tag == "header" and not skip and not self.main and self.held is None and not self.skip
        if held:
            self.held, self.held_h1 = [], False
        self.stack.append((tag, skip, main, held))
        self.open[tag] = self.open.get(tag, 0) + 1
        self.skip += skip
        self.main += main

    def handle_startendtag(self, tag: str, attrs_list: list) -> None:
        pass   # <br/>, <img/>: no text and no nesting

    def _release(self) -> None:
        text = " ".join(" ".join(self.held or []).split())
        if text and (self.held_h1 or is_about_location(text)):
            self.all.append(text)
        self.held, self.held_h1 = None, False

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._ld is not None:
            self.jsonld.append("".join(self._ld))
            self._ld = None
        if not self.open.get(tag):
            return   # nothing open to close: O(1)
        while self.stack:   # each element is pushed and popped once: linear overall
            name, skip, main, held = self.stack.pop()
            self.open[name] -= 1
            self.skip -= skip
            self.main -= main
            if held:
                self._release()
            if name == tag:
                return

    def handle_data(self, data: str) -> None:
        if self._ld is not None:
            self._ld.append(data)
            return
        if self.skip:
            return
        if self.held is not None:
            self.held.append(data)
            return
        self.all.append(data)
        if self.main:
            self.inside.append(data)


def _as_list(value: Any) -> list:
    return value if isinstance(value, list) else [] if value is None else [value]


def _name(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("name") or value.get("addressCountry") or ""
        return _name(value) if isinstance(value, dict) else str(value)
    return str(value) if isinstance(value, (str, int)) else ""


def _job_postings(data: Any, depth: int = 0) -> Iterable[dict]:
    if depth > 6:
        return
    if isinstance(data, list):
        for item in data:
            yield from _job_postings(item, depth + 1)
    elif isinstance(data, dict):
        types = _as_list(data.get("@type"))
        if "JobPosting" in types:
            yield data
        yield from _job_postings(data.get("@graph"), depth + 1)


def _metadata_line(blobs: Sequence[str]) -> str:
    """The location facts of a page's schema.org JobPosting, as one line the judge may quote."""
    parts: list[str] = []
    for blob in blobs:
        try:
            data = json.loads(blob)
        except ValueError:
            continue
        for job in _job_postings(data):
            places = []
            for place in _as_list(job.get("jobLocation")):
                address = place.get("address") if isinstance(place, dict) else place
                if isinstance(address, dict):
                    bits = [_name(address.get(k)) for k in ("addressLocality", "addressRegion", "addressCountry")]
                    places.append(", ".join(b for b in bits if b))
                elif isinstance(address, str):
                    places.append(address)
            if any(places):
                parts.append("job location: " + "; ".join(p for p in places if p))
            kind = ", ".join(_name(k) for k in _as_list(job.get("jobLocationType")) if _name(k))
            if kind:
                parts.append(f"location type: {kind}")
            who = ", ".join(_name(r) for r in _as_list(job.get("applicantLocationRequirements")) if _name(r))
            if who:
                parts.append(f"applicants from: {who}")
    return ("Page metadata: " + ". ".join(parts) + ".") if parts else ""


def main_text(raw: str) -> str:
    """The text a reader sees as the job: <main>/<article> when they hold enough, else the whole page, with menus,
    footers, "other jobs" lists, scripts and dropdowns left out, plus the page's JobPosting location metadata."""
    parser = _MainText()
    try:
        parser.feed(raw[:MAX_TEXT])
        parser.close()
    except Exception as e:   # noqa: BLE001 - html.parser can trip on very broken markup; keep what it read
        log.debug("html parse stopped early (%s)", e)
    inside = " ".join(" ".join(parser.inside).split())
    text = inside if len(inside) >= MAIN_MIN_CHARS else " ".join(" ".join(parser.all).split())
    meta = _metadata_line(parser.jsonld)
    return f"{meta} {text}".strip() if meta else text


def _visible_text(raw: str) -> str:
    return " ".join(html.unescape(_TAGS.sub(" ", _STRIP.sub(" ", raw))).split())


# --- fetching ---

def _public_http(url: str) -> bool:
    """http(s) to a public host, the name resolved (http.is_public_http): a page's Apply link is third-party text."""
    return is_public_http(url)


def _segments(url: str) -> list[str]:
    return [s for s in urlsplit(url).path.lower().split("/") if s]


def _redirected_to_generic(requested: str, r: Response) -> bool:
    """The fetch ended on a shorter path that is the site's home or a generic list page (a dead job's redirect)."""
    if not r.url or r.url.rstrip("/") == requested.rstrip("/"):
        return False
    final, asked = _segments(r.url), _segments(requested)
    return len(final) < len(asked) and (not final or final[-1] in _GENERIC_LAST)


def _get(fetch: Fetch, url: str) -> Response:
    return fetch("GET", url, headers=HEADERS, timeout=TIMEOUT)


def _dead_reason(requested: str, r: Response) -> Optional[str]:
    if r.status in (404, 410):
        return f"HTTP {r.status}"
    if r.status >= 400:
        return None   # a bot wall or a server error says nothing about the posting
    if _redirected_to_generic(requested, r):
        return f"redirected to {r.url[:80]}"
    m = DEAD_TEXT.search(_visible_text(r.text[:MAX_TEXT]))
    return f'the page says "{m.group(0)[:60]}"' if m else None


def _walled(r: Response) -> bool:
    return r.status >= 400 or bool(CHALLENGE.search(r.text[:30_000]))


@dataclass
class _Read:
    final: Optional[PageVerdict] = None        # settled without the judge (dead, or no location to check)
    pages: list[tuple[str, str]] = field(default_factory=list)
    browser_why: str = ""                      # why the browser should read it ("" = it needn't)


def _read(fetch: Fetch, item: PageItem) -> _Read:
    """The fetch half: dead detection, and the text of the posting and its Apply page. Never raises FetchError."""
    url = item.url
    if not _public_http(url):   # never fetched; the board's own location can still be judged
        board = item.check_location and structured_lines(item.location, item.work_type)
        return _Read(None) if board else _Read(OK)
    try:
        r = _get(fetch, url)
    except FetchError:
        return _Read(None, browser_why="the page didn't load") if item.check_location else _Read(OK)
    why = _dead_reason(url, r)
    if why:
        return _Read(PageVerdict("dead", why))
    if _walled(r):
        return _Read(None, browser_why=f"a bot wall (HTTP {r.status})") if item.check_location else _Read(OK)
    raw = r.text[:MAX_TEXT]
    link = next((html.unescape(u) for u in APPLY.findall(raw) if html.unescape(u).rstrip("/") != url.rstrip("/")), "")
    apply_text = ""
    if link and _public_http(link):
        try:
            r2 = _get(fetch, link)
        except FetchError as e:
            if _DNS_FAILURE.search(str(e)):
                return _Read(PageVerdict("dead", f"its Apply link doesn't resolve ({urlsplit(link).hostname})"))
        else:
            why = _dead_reason(link, r2)
            if why:
                return _Read(PageVerdict("dead", f"its Apply link: {why}"))
            if not _walled(r2):
                apply_text = main_text(r2.text[:MAX_TEXT])
    if not item.check_location:
        return _Read(OK)
    text = main_text(raw)
    pages = [("posting page", text)] + ([("apply page", apply_text)] if apply_text else [])
    if not link:
        return _Read(None, pages, "no Apply link")
    if len(text) + len(apply_text) < MIN_TEXT_CHARS:
        return _Read(None, pages, "little text (a JavaScript page)")
    return _Read(None, pages)


def _with_browser(pages: list[tuple[str, str]], page: BrowserPage) -> list[tuple[str, str]]:
    """The fetched pages, with the browser's rendering where it read more."""
    fetched = dict(pages)

    def text(raw: str) -> str:   # a bot wall the browser hit too is no page (Dexter R2-2)
        return "" if not raw or CHALLENGE.search(raw[:30_000]) else main_text(raw)

    posting, apply = text(page.posting_html), text(page.apply_html)
    out = [("posting page", posting if len(posting) >= len(fetched.get("posting page", "")) else fetched["posting page"])]
    if apply:
        out.append(("apply page", apply))
    elif fetched.get("apply page"):
        out.append(("apply page", fetched["apply page"]))
    return out


def _verdict_from(lv: Any, used_browser: bool) -> PageVerdict:
    if lv.verdict == "wrong":
        return PageVerdict("location", lv.reason, quote=lv.quote, judged=True, used_browser=used_browser)
    if lv.verdict == "ok":
        return PageVerdict("ok", lv.reason, quote=lv.quote, flag=REGION_FLAG if lv.region_unstated else "",
                           judged=True, used_browser=used_browser)
    return PageVerdict("unclear", lv.reason, quote=lv.quote, judged=True, used_browser=used_browser)


def check_postings(fetch: Fetch, items: Sequence[Sequence], *, judge: Optional[Judge] = None,
                   browser: Optional[Browser] = None, browser_cap: Optional[int] = BROWSER_CAP,
                   defer_over_cap: bool = False, limit: int = MAX_POSTINGS, workers: int = WORKERS,
                   on_verdict: Optional[Callable[[int, PageVerdict], None]] = None) -> PageCheckRun:
    """Verdicts for the first `limit` items (PageItem, or (id, url, check the location?) tuples), in order.

    The fetches run `workers` at a time; then, one page at a time, the browser reads the ones that need it (at most
    `browser_cap`, None for no cap; over it a page is judged on what the fetch got, or with `defer_over_cap` left
    as "deferred" for the next run) and the judge decides. Once the judge has failed with a reason to stop (a spend
    stop, a refused key), nothing more is opened or judged: the rest is "pending". `on_verdict` gets each verdict
    as soon as it's known, so a killed run keeps the work it paid for. A check that blows up is ok: the page check
    never drops a job on its own error."""
    todo = [PageItem(*i) for i in items][:limit]

    def one(item: PageItem) -> tuple[int, _Read]:
        try:
            return item.posting_id, _read(fetch, item)
        except Exception as e:   # noqa: BLE001 - one bad page, not the run
            log.warning("page check of #%s failed (%s: %s)", item.posting_id, type(e).__name__, e)
            return item.posting_id, _Read(OK)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        reads = dict(pool.map(one, todo))
    run = PageCheckRun()

    def done(pid: int, v: PageVerdict) -> None:
        run.verdicts[pid] = v
        if on_verdict is not None:
            on_verdict(pid, v)

    browser_down = False
    for item in todo:
        rd = reads[item.posting_id]
        if rd.final is not None or judge is None:
            done(item.posting_id, rd.final or OK)
            continue
        if run.stop_reason:   # before the browser: nothing more is opened once the judge can't answer
            done(item.posting_id, PageVerdict("pending", f"not judged: {run.stop_reason}"[:200]))
            continue
        pages, used = rd.pages, False
        if rd.browser_why and item.browse and browser is not None and not browser_down:
            if browser_cap is not None and run.browser_pages >= browser_cap:
                run.over_cap += 1
                if defer_over_cap:
                    done(item.posting_id, PageVerdict("deferred", "the browser cap was reached"))
                    continue
            else:
                run.browser_pages += 1
                try:
                    page = browser.read(item.url)
                except Exception as e:   # noqa: BLE001 - the browser is best effort
                    log.warning("browser read of #%s failed (%s: %s)", item.posting_id, type(e).__name__, e)
                    page = None
                used = page is not None or not browser.unavailable   # its turn was spent (not a dead browser)
                if page is not None:
                    pages = _with_browser(pages, page)
                elif browser.unavailable:
                    browser_down = True
                    run.notices.append(f"Page check: the browser is unavailable ({browser.unavailable[:160]}):"
                                       " pages were judged on what a plain fetch read.")
        try:
            lv = judge.judge(item.title, item.company, pages, location=item.location, work_type=item.work_type,
                             description=item.description)
            done(item.posting_id, _verdict_from(lv, used))
        except Exception as e:   # noqa: BLE001 - a judge failure is a pending page, never a drop
            run.stop_reason = stop_reason_for(e)
            log.warning("location judge failed on #%s (%s: %s)", item.posting_id, type(e).__name__, e)
            done(item.posting_id, PageVerdict("pending", f"the judge failed ({type(e).__name__})",
                                              used_browser=used))
    if run.over_cap:
        what = "were left for the next run" if defer_over_cap else "were judged on what a plain fetch read"
        run.notices.append(f"Page check: the browser cap ({browser_cap} pages) was reached; {run.over_cap} more"
                           f" page(s) that needed it {what}.")
    return run


def check_page(fetch: Fetch, url: str, *, check_location: bool, judge: Optional[Judge] = None,
               browser: Optional[Browser] = None, title: str = "", company: str = "") -> PageVerdict:
    """One page (and its Apply link). Never raises."""
    run = check_postings(fetch, [PageItem(0, url, check_location, title, company)], judge=judge, browser=browser,
                         workers=1)
    return run.verdicts.get(0, OK)


def record_verdict(store: Any, posting_id: int, v: PageVerdict, *, write: bool = True,
                   max_tries: int = MAX_JUDGE_TRIES, area_label: str = "the home area") -> str:
    """Write one verdict to the store. Returns what happened: "dead" or "location" (dropped), "starred" (outside
    the home area, kept and marked: a starred job is never dropped for its location), "unclear" (kept, off Telegram),
    "pending" (the judge couldn't answer: kept off Telegram and asked again, `max_tries` times at most, then
    unclear), or "". With write=False (a dry run) nothing is written and the would-be outcome is returned."""
    if write and v.used_browser:
        store.mark_browsed(posting_id)
    if v.status == "dead":
        return "dead" if not write or store.drop_kept(posting_id, v.gate_reason) else ""
    if v.status == "pending":
        return store.mark_location_pending(posting_id, v.reason, max_tries=max_tries) if write else "pending"
    if not v.judged or v.status not in ("ok", "location", "unclear"):
        return ""
    if v.status == "location":
        starred = store.is_starred(posting_id)
        if write:
            store.set_location_check(posting_id, "wrong", v.quote)
            if starred:
                store.add_flag(posting_id, f'{starred_flag(area_label)}: "{v.quote}"')
            elif not store.drop_kept(posting_id, v.gate_reason):
                return ""
        return "starred" if starred else "location"
    if v.status == "unclear":
        if write:
            store.set_location_check(posting_id, "unclear", v.reason)
        return "unclear"
    if write:
        store.set_location_check(posting_id, "ok", v.quote)
        if v.flag:
            store.add_flag(posting_id, v.flag)
    return ""

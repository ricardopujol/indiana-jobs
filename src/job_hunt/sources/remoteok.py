"""RemoteOK JSON feed (public). The parser was copied from the owner's own earlier project (no third-party
license) and re-tested here.
Security read 2026-11-07: parsing only; its network call lives in steps.fetch, which isn't copied.

RemoteOK's terms ask for a link back and a mention of Remote OK: every posting
keeps its remoteok.com URL, and the note links it.
"""

from __future__ import annotations

import re

from src.job_hunt.config import Feed
from src.job_hunt.http import Fetch
from src.job_hunt.models import Posting, clean_application_code
from src.job_hunt.normalize import html_to_text, normalize_url, parse_datetime
from src.job_hunt.sources.base import SourceError, get_json


# RemoteOK appends this to every description. It reads like an instruction to whoever reads the posting, but
# it's an application step for the human: "mention the word X and tag Y". The wording is fixed; only the word and
# the tag vary, and the tag appears twice (so a lookalike with a different "(#...)" is not the footer).
_FOOTER = re.compile(
    r"Please\s+mention\s+the\s+word\s+(?:\*\*|<(?:b|strong)>)?(?P<word>[A-Za-z0-9_-]{1,40})"
    r"(?:\*\*|</(?:b|strong)>)?\s+and\s+tag\s+(?P<tag>[A-Za-z0-9_=+/-]{4,64})\s+when\s+applying\s+to\s+show\s+you"
    r"\s+read\s+the\s+job\s+post\s+completely\s+\(#(?P<repeat>[A-Za-z0-9_=+/-]{4,64})\)\.\s+This\s+is\s+a\s+beta\s+feature\s+to\s+avoid\s+spam"
    r"\s+applicants\.\s+Companies\s+can\s+search\s+these\s+words\s+to\s+find\s+applicants\s+that\s+read\s+this\s+and"
    r"\s+see\s+they(?:'|&#0*39;|&apos;|’)re\s+human\.?",
    re.IGNORECASE,
)


# RemoteOK appends the footer at the very end; only closing tags and whitespace may follow it.
_TAIL = re.compile(r"(?:\s|&nbsp;|<br\s*/?>|</[A-Za-z0-9]+>)*", re.IGNORECASE)


def split_application_footer(markup: str) -> tuple[str, str]:
    """(markup without RemoteOK's footer, the code word or '').

    The footer is the LAST exact-shape occurrence, and it must sit at the end of the text. A footer-shaped block
    earlier in the description is the company's own text (say, copied from an older listing): it stays, so the
    guard still sees it, and it can't supply the code word.

    Only the code word is kept. The tag is unique to whoever viewed the posting (it encodes the viewer), so the
    one a server sees isn't the one the owner sees: it is checked against its repeat in "(#tag)" and then dropped.
    The check is case-sensitive on purpose: the pattern ignores case (and so would a back-reference), but a
    base64 tag that differs only in case is a different tag. A word that isn't plain letters and digits gives
    no code (the footer is still stripped).
    """
    exact = [m for m in _FOOTER.finditer(markup) if m["tag"] == m["repeat"]]
    if not exact:
        return markup, ""
    last = exact[-1]
    if not _TAIL.fullmatch(markup, last.end()):
        return markup, ""
    return markup[:last.start()] + markup[last.end():], clean_application_code(last["word"])


_FOOTERISH = re.compile(r"please\s+mention\s+the\s+word", re.IGNORECASE)


def unrecognised_footers(postings: list[Posting]) -> int:
    """How many postings still carry footer-shaped text after the strip.

    The exact pattern is brittle on purpose (it must not eat anything else). If RemoteOK rewords its footer, the
    pattern stops matching and the footer reaches the guard, which flags it. This count is the canary that tells
    a run's reader why, instead of every RemoteOK match quietly waiting behind 'draft anyway'.
    """
    return sum(1 for p in postings if _FOOTERISH.search(p.description))


def _posted_at(item: dict):
    dt = parse_datetime(item.get("date"))
    if dt is None and str(item.get("epoch") or "").isdigit():
        dt = parse_datetime(int(item["epoch"]) * 1000)
    return dt


def fetch_remoteok(feed: Feed, fetch: Fetch) -> list[Posting]:
    data = get_json(fetch, feed.url)
    if not isinstance(data, list):
        raise SourceError("unexpected payload (expected a list)")
    out: list[Posting] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        title = (item.get("position") or "").strip()
        company = (item.get("company") or "").strip()
        url = (item.get("url") or "").strip()
        if not (title and company and url):
            continue  # the first element is RemoteOK's legal notice
        region = (item.get("location") or "").strip()
        # Strip the footer before anything else reads the text, so the guard and the scorer never see it.
        markup, application_code = split_application_footer(item.get("description") or "")
        out.append(Posting(
            title=title,
            company=company,
            url=normalize_url(url),
            source="remoteok",
            description=html_to_text(markup),
            location=f"Remote ({region})" if region else "Remote",
            work_type="Remote",
            posted_at=_posted_at(item),
            raw_html=markup,
            track_hint=feed.track,
            application_code=application_code,
        ))
    return out

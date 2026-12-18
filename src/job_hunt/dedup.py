"""Dedup, ported from automation/src/pipeline/dedup.py.

Layers: URL (canonicalized) against the store and within the batch, then
(company, set of title words, location) against the store and within the
batch. The store side only holds keys seen within dedup_expiry_days.

The location part exists because one board can list the same title in two
cities, and it has to survive the fact that two sources write one place two
ways ("Montréal, Québec, Canada" / "Montréal, QC, CA" / "Montreal, Canada"):

- accents and case are folded; provinces, states and countries become codes;
- every remote form ("Remote", "Remote - Canada", "Remote (Worldwide)") is `remote`;
- the key keeps the city words and the region codes apart. Two locations
  match when their city words are the same and one's region codes are inside
  the other's ("Montreal, Canada" matches "Montréal, QC, CA"; "London, ON"
  doesn't match "London, UK");
- an unspecified location ("Not Specified", empty) is a wildcard: it matches
  any location of the same company + title set, in both directions.

Cost of the trade: two different cities with the same name in the same
region set merge (rare), where the alternative was a visible duplicate.

A Serper result whose company is only its board gets a fallback key,
"~<day>:<track>|<title words>|@<board host>". Its link is often a
google.com/goto redirect with a new session id every day, so the URL can't
recognize it. Two fallback keys name the same job when their track and title
words are the same, whatever the board and the day. The one exception: two
same-titled results from one board in one run are two openings, and both stay.
A second run the same day sees the stored key as its own and keeps neither.
Cost of that trade: a different job with the same 3+ word title on a
board-only result inside the dedup window is hidden (on the VPS DB, 2026-11-30,
every extra merge across boards read as the same job).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable, Optional

from src.job_hunt.models import Posting
from src.job_hunt.normalize import normalize_url

_WORDS = re.compile(r"\w+")
_TOKENS = re.compile(r"[a-z0-9]+")

_US_STATES = {
    "alabama": "al", "alaska": "ak", "arizona": "az", "arkansas": "ar", "california": "ca", "colorado": "co",
    "connecticut": "ct", "delaware": "de", "florida": "fl", "georgia": "ga", "hawaii": "hi", "idaho": "id",
    "illinois": "il", "indiana": "in", "iowa": "ia", "kansas": "ks", "kentucky": "ky", "louisiana": "la",
    "maine": "me", "maryland": "md", "massachusetts": "ma", "michigan": "mi", "minnesota": "mn",
    "mississippi": "ms", "missouri": "mo", "montana": "mt", "nebraska": "ne", "nevada": "nv",
    "new hampshire": "nh", "new jersey": "nj", "new mexico": "nm", "new york": "ny", "north carolina": "nc",
    "north dakota": "nd", "ohio": "oh", "oklahoma": "ok", "oregon": "or", "pennsylvania": "pa",
    "rhode island": "ri", "south carolina": "sc", "south dakota": "sd", "tennessee": "tn", "texas": "tx",
    "utah": "ut", "vermont": "vt", "virginia": "va", "washington": "wa", "west virginia": "wv",
    "wisconsin": "wi", "wyoming": "wy", "district of columbia": "dc", "washington dc": "dc",
}
_CA_PROVINCES = {
    "alberta": "ab", "british columbia": "bc", "manitoba": "mb", "new brunswick": "nb",
    "newfoundland and labrador": "nl", "newfoundland": "nl", "nova scotia": "ns", "northwest territories": "nt",
    "nunavut": "nu", "ontario": "on", "prince edward island": "pe", "quebec": "qc", "saskatchewan": "sk",
    "yukon": "yt",
}
_COUNTRIES = {
    "united states of america": "usa", "united states": "usa", "usa": "usa", "canada": "can",
    "united kingdom": "gbr", "great britain": "gbr", "england": "gbr", "scotland": "gbr", "wales": "gbr",
    "uk": "gbr", "germany": "deu", "france": "fra", "sweden": "swe", "spain": "esp", "chile": "chl",
    "australia": "aus", "ireland": "irl", "netherlands": "nld", "poland": "pol", "finland": "fin",
    "denmark": "dnk", "norway": "nor", "japan": "jpn", "china": "chn", "south korea": "kor", "korea": "kor",
    "brazil": "bra", "mexico": "mex", "argentina": "arg", "india": "ind", "singapore": "sgp",
    "new zealand": "nzl", "italy": "ita", "portugal": "prt", "romania": "rou", "ukraine": "ukr",
    "israel": "isr", "colombia": "col", "belgium": "bel", "austria": "aut", "switzerland": "che",
    "czech republic": "cze", "czechia": "cze", "hungary": "hun", "turkey": "tur",
}
# Two-letter country codes feeds use (JSearch's job_country). Left out: the ones that are also a US state or
# Canadian province code (CA, DE, AR, IN, IL, CO, NL), which stay as the state/province they most often are.
_ISO2 = {"us": "usa", "gb": "gbr", "fr": "fra", "se": "swe", "cl": "chl", "au": "aus", "ie": "irl", "pl": "pol",
         "fi": "fin", "dk": "dnk", "jp": "jpn", "cn": "chn", "kr": "kor", "br": "bra", "mx": "mex", "sg": "sgp",
         "nz": "nzl", "pt": "prt", "ro": "rou", "ua": "ukr", "ch": "che", "cz": "cze", "hu": "hun", "tr": "tur"}
_AMBIGUOUS = frozenset({"ca", "de", "ar", "in", "il", "co", "nl"})   # a state/province code and a country code
# A province or state names its country too, so "Montreal, QC" matches "Montreal, Canada".
_IMPLIES = {**{c: "can" for c in _CA_PROVINCES.values()}, **{c: "usa" for c in _US_STATES.values()}}
for _code in _AMBIGUOUS:
    _IMPLIES.pop(_code, None)
_PHRASES = sorted({**_US_STATES, **_CA_PROVINCES, **_COUNTRIES}.items(), key=lambda kv: -len(kv[0]))
_PHRASE_RES = [(re.compile(rf"\b{re.escape(name)}\b"), f" {code} ") for name, code in _PHRASES]
_REGION_CODES = frozenset(code for _, code in _PHRASES)
_REMOTE = re.compile(r"\b(remote|worldwide|anywhere|telecommut\w*|work from home|home office)\b")
_NOISE = re.compile(r"\b(based in|located in|on-site|onsite|on site)\b")
_STOPWORDS = frozenset({"not", "specified", "unspecified", "tbd", "hybrid", "area", "greater", "metropolitan",
                        "metro", "of", "the", "and", "city", "region", "province", "state", "county", "office"})


# Sources whose URL names one opening and whose company is no real discriminator: dedup by URL alone.
STABLE_URL_SOURCES = frozenset({"micro1"})
# Serper results ("serper:<board host>") get a real company+title key when a company could be read out of the
# result title. When it couldn't, the company is just the board's host and a company+title key would merge distinct
# openings, so the fallback key is narrower (see _serper_fallback_key).
SERPER_PREFIX = "serper:"
FALLBACK_PREFIX = "~"   # no real company: the key is "~<day>:<track>|<title words>|@<board host>"
FALLBACK_MIN_WORDS = 3  # a title of one or two words ("Sound Designer") is too generic to match across companies


def is_url_only(source: str) -> bool:
    return source in STABLE_URL_SOURCES


def url_key(url: str) -> str:
    return normalize_url(url).lower() if url else ""


def title_words(title: str) -> str:
    return " ".join(sorted({w.casefold() for w in _WORDS.findall(title or "")}))


def location_parts(location: Optional[str]) -> tuple[str, str]:
    """(city words, region codes), each a sorted space-joined set. ("", "") means 'not specified'."""
    folded = unicodedata.normalize("NFKD", str(location or ""))
    text = "".join(c for c in folded if not unicodedata.combining(c)).casefold()
    if _REMOTE.search(text):
        return "remote", ""
    text = re.sub(r"\b([a-z])\.", r"\1", text)          # u.s.a. -> usa, n.y. -> ny
    text = _NOISE.sub(" ", text)
    for pattern, code in _PHRASE_RES:
        text = pattern.sub(code, text)
    tokens = [_ISO2.get(t, t) for t in _TOKENS.findall(text) if t not in _STOPWORDS]
    regions = {t for t in tokens if t in _REGION_CODES}
    regions |= {_IMPLIES[t] for t in regions if t in _IMPLIES}
    cities = {t for t in tokens if t not in _REGION_CODES}
    return " ".join(sorted(cities)), " ".join(sorted(regions))


def _serper_fallback_key(posting: Posting, company: str, day: str) -> str:
    """The key of a Serper result whose company is only the board: it matches any copy of the same title under the
    same track, on any board and any day, except the same board's copy in the same run (two openings of one board
    with one title both stay). '' without a day, or for a title under FALLBACK_MIN_WORDS words."""
    host = posting.source[len(SERPER_PREFIX):].casefold()
    words = title_words(re.split(r"\s+[|·•]\s+", posting.title or "")[0])
    if not (day and host and len(words.split()) >= FALLBACK_MIN_WORDS):
        return ""
    return f"{FALLBACK_PREFIX}{day}:{(posting.track_hint or posting.track).casefold()}|{words}|@{host}"


def ct_key(posting: Posting, *, day: str = "") -> str:
    """company|title words, then |cities and |regions when the location is specified.

    micro1 has none: its company is always the marketplace itself and its listing carries no location, so the
    key would merge distinct openings that share a title. Its URL carries the per-opening id and is the key.
    A Serper result whose company is only its board gets the narrower fallback key when `day` is given.
    """
    if is_url_only(posting.source):
        return ""
    # A leading "~" would read as a fallback key (Dexter r2-1: "~Studio" and "~Games" merged on the title alone).
    company = " ".join(posting.company.replace("|", " ").split()).casefold().lstrip(FALLBACK_PREFIX).strip()
    if posting.source.startswith(SERPER_PREFIX) and company == posting.source[len(SERPER_PREFIX):].casefold():
        return _serper_fallback_key(posting, company, day)
    words = title_words(posting.title)
    if not (company and words):
        return ""
    cities, regions = location_parts(posting.location)
    base = f"{company}|{words}"
    if not (cities or regions):
        return base
    return f"{base}|{cities}" + (f"|{regions}" if regions else "")


def _base(key: str) -> str:
    return "|".join(key.split("|", 2)[:2])


def _fallback_parts(key: str) -> tuple[str, str, str]:
    """"~<day>:<track>|<words>|@<host>" -> (day, "<track>|<words>", host)."""
    head, _, rest = key.partition("|")
    words, _, host = rest.partition("|")
    day, _, track = head[len(FALLBACK_PREFIX):].partition(":")
    return day, f"{track}|{words}", host


def _index_base(key: str) -> str:
    """CtIndex's bucket: a fallback key's bucket leaves out the day, so another day's copy is a candidate."""
    return FALLBACK_PREFIX + _fallback_parts(key)[1] if key.startswith(FALLBACK_PREFIX) else _base(key)


def _location_of(key: str) -> Optional[tuple[frozenset[str], frozenset[str]]]:
    parts = key.split("|")
    if len(parts) < 3:
        return None  # the wildcard
    return frozenset(parts[2].split()), frozenset(parts[3].split()) if len(parts) > 3 else frozenset()


def keys_match(a: str, b: str) -> bool:
    """Do two ct keys name the same opening? See the module docstring for the rules."""
    if a.startswith(FALLBACK_PREFIX) or b.startswith(FALLBACK_PREFIX):
        # Fallback keys name no company: the same track and title words are the same job (module docstring),
        # except one board's two results in one run, which are two openings.
        if not (a.startswith(FALLBACK_PREFIX) and b.startswith(FALLBACK_PREFIX)):
            return False
        (day_a, base_a, host_a), (day_b, base_b, host_b) = _fallback_parts(a), _fallback_parts(b)
        same_run_same_board = day_a == day_b and host_a == host_b
        return base_a == base_b and not same_run_same_board
    if a == b:
        return True
    if _base(a) != _base(b):
        return False
    la, lb = _location_of(a), _location_of(b)
    if la is None or lb is None:
        return True
    (cities_a, regions_a), (cities_b, regions_b) = la, lb
    return cities_a == cities_b and (regions_a <= regions_b or regions_b <= regions_a)


class CtIndex:
    """Stored ct keys, indexed by company + title set, answering 'which of them does this key match?'."""

    def __init__(self, keys: Iterable[str] = ()) -> None:
        self._by_base: dict[str, set[str]] = {}
        for key in keys:
            self.add(key)

    def add(self, key: str) -> None:
        if key:
            self._by_base.setdefault(_index_base(key), set()).add(key)

    def matches(self, key: str) -> list[str]:
        if not key:
            return []
        return [stored for stored in self._by_base.get(_index_base(key), ()) if keys_match(key, stored)]


class LabelledIndex:
    """Postings the owner already labelled (applied, not interested), by URL key and by company + title key.

    `find` answers "is this new posting a job he already dealt with?", whichever board it came from: the id of
    the labelled posting, or None. It has no age horizon of its own (the caller drops keys it considers too old).

    A company+title match needs a location both sides state and that fits, or the very same key. A board-only
    Serper fallback key has no location and matches by the fallback rule (module docstring). An unspecified
    location is NOT a wildcard here: a job labelled with no location must not hide the same title in other cities.
    """

    def __init__(self, rows: Iterable[tuple[int, str, str]] = ()) -> None:
        self._by_url: dict[str, int] = {}
        self._by_ct: dict[str, int] = {}
        self._ct = CtIndex()
        for posting_id, url, ct in rows:
            if url:
                self._by_url.setdefault(url, posting_id)
            if ct:
                self._by_ct.setdefault(ct, posting_id)
                self._ct.add(ct)

    def find(self, posting: Posting, *, day: str = "") -> Optional[int]:
        """`day`: the run day, so a Serper result whose company is only its board gets its fallback key."""
        found = self._by_url.get(url_key(posting.url))
        if found is not None:
            return found
        mine = ct_key(posting, day=day)
        stored = [k for k in self._ct.matches(mine) + ([mine] if mine in self._by_ct else [])
                  if k == mine or k.startswith(FALLBACK_PREFIX) or (_location_of(k) and _location_of(mine))]
        return min((self._by_ct[k] for k in stored), default=None)


def dedup(
    candidates: Iterable[Posting],
    existing_url_keys: Iterable[str] = (),
    existing_ct_keys: Iterable[str] = (),
    day: str = "",
) -> list[Posting]:
    seen_urls = set(existing_url_keys)
    stored_ct = set(existing_ct_keys)
    seen_ct = CtIndex(stored_ct)
    kept: list[Posting] = []
    for p in candidates:
        uk, ck = url_key(p.url), ct_key(p, day=day)
        if not uk and not ck:
            continue
        # A stored fallback key equal to this one is an earlier run of the same day (a new goto link, same job).
        rerun = ck.startswith(FALLBACK_PREFIX) and ck in stored_ct
        if (uk and uk in seen_urls) or (ck and seen_ct.matches(ck)) or rerun:
            continue
        kept.append(p)
        if uk:
            seen_urls.add(uk)
        if ck:
            seen_ct.add(ck)
    return kept

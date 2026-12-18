"""Time words (EN/ES) and the locked years sentence.

The only place a CV may state how long the candidate has done something is
``professional_summary.locked_sentence``, copied verbatim (or written as the
``{{LOCKED}}`` placeholder, which code substitutes). Everywhere the model
writes, a time word ("years", "años", "decade", "months", "yearlong"...) or a
year ("since 2024", "2010s") outside that sentence is an error. That's
deliberately lexical: an earlier grammar of "experience claims" couldn't
separate "10 years in game audio" from "5 years of procurement data"
reliably in either direction.

Not covered, by decision: "day(s)" (too common in ordinary prose, e.g.
"day-to-day") and number-less anaphora ("the same again in ML"), which only
the prompt can prevent.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter

LOCKED_PLACEHOLDER = "{{LOCKED}}"


def fold(text: str) -> str:
    """Casefold, strip accents and invisible format characters (soft hyphen,
    zero-width spaces), straighten curly apostrophes."""

    text = text.replace("’", "'").replace("‘", "'").casefold()
    return "".join(
        ch
        for ch in unicodedata.normalize("NFKD", text)
        if not unicodedata.combining(ch) and unicodedata.category(ch) != "Cf"
    )


def _folded(*words: str) -> set[str]:
    return {fold(w) for w in words}


TIME_WORDS = _folded(
    # EN
    "year", "years", "yr", "yrs", "decade", "decades", "month", "months",
    "week", "weeks", "fortnight", "fortnights", "decennium", "decennia",
    "biennium", "biennia", "yearlong", "multiyear", "decadelong", "yearly",
    # ES
    "año", "años", "década", "décadas", "lustro", "lustros", "mes", "meses",
    "semana", "semanas", "semestre", "semestres", "trimestre", "trimestres",
    "decenio", "decenios", "bienio", "bienios", "trienio", "trienios",
    "cuatrienio", "cuatrienios", "quinquenio", "quinquenios", "sexenio", "sexenios",
)
# A calendar year states a span too: "since 2024", "desde 2011", "the 2010s".
_YEAR_RE = re.compile(r"(?:19|20)\d{2}")

# Digit runs (decimals whole: "2.5") and letter runs, split from each other:
# "two-decade" -> two, decade; "10yrs" -> 10, yrs; "2010s" -> 2010, s.
_TOKEN_RE = re.compile(r"\d+(?:[.,]\d+)?|[^\W\d_]+")


def _tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(fold(text))


def _is_time(token: str) -> bool:
    return token in TIME_WORDS or bool(_YEAR_RE.fullmatch(token))


def time_phrases(text: str) -> list[str]:
    """Each time word or year with the token before it: ["10 years",
    "since 2024"]."""

    toks = _tokens(text)
    return [
        f"{toks[i - 1]} {w}" if i > 0 else w
        for i, w in enumerate(toks)
        if _is_time(w)
    ]


# EN<->ES, so a faithful translation keeps the same key.
_UNIT_ALIASES = {
    fold(k): v
    for k, v in {
        "año": "year", "años": "years", "mes": "month", "meses": "months",
        "década": "decade", "décadas": "decades", "semana": "week", "semanas": "weeks",
    }.items()
}
_QUALIFIERS = _folded(
    "over", "nearly", "almost", "about", "around", "approximately", "roughly",
    "under", "than", "least", "most", "más", "casi", "cerca", "menos", "aproximadamente",
)
_HALVES = [["and", "a", "half"], ["and", "half"], ["y", "medio"], ["y", "media"]]


def rewrite_time_keys(text: str) -> Counter[str]:
    """Time phrases keyed for comparing a rewrite with its original: the
    qualifier ("over", "nearly"), the count, the unit (EN/ES aliased) and a
    trailing "and a half", counted with multiplicity."""

    toks = _tokens(text)
    keys: Counter[str] = Counter()
    for i, w in enumerate(toks):
        if not _is_time(w):
            continue
        count = toks[i - 1] if i > 0 else ""
        qualifier = toks[i - 2] if i > 1 and toks[i - 2] in _QUALIFIERS else ""
        half = "+half" if any(toks[i + 1 : i + 1 + len(h)] == h for h in _HALVES) else ""
        keys[f"{qualifier} {count} {_UNIT_ALIASES.get(w, w)}{half}".strip()] += 1
    return keys


def _squash(text: str) -> str:
    text = unicodedata.normalize("NFC", text.replace("’", "'"))
    return " ".join(text.split())


def without_locked(text: str, locked: str | None) -> str:
    """``text`` with every verbatim occurrence of ``locked`` (and of the
    placeholder, when there's a lock) removed, whitespace-insensitively."""

    text = _squash(text)
    if locked and locked.strip():
        text = text.replace(_squash(locked), " ").replace(LOCKED_PLACEHOLDER, " ")
    return text


def fill_locked(text: str, locked: str | None) -> str:
    """Substitute the placeholder with the locked sentence (left as is when
    there's no lock, so the validator can report it)."""

    if locked and locked.strip():
        return text.replace(LOCKED_PLACEHOLDER, locked.strip())
    return text


_YEARS_PLACEHOLDER_RE = re.compile(r"\{years:(\w+)\}")


def resolve_years(text: str, since: dict[str, int], year: int) -> str:
    """Replace ``{years:<key>}`` with ``year - since[key]``, so a locked
    sentence written once ("Over {years:audio} years...") stays current."""

    def sub(m: re.Match[str]) -> str:
        key = m.group(1)
        if key not in since:
            raise ValueError(
                f"{{years:{key}}} has no start year in experience_since ({', '.join(since) or 'empty'})"
            )
        return str(year - since[key])

    return _YEARS_PLACEHOLDER_RE.sub(sub, text)


def numbers_in(text: str) -> list[str]:
    """Digit tokens, sorted: two locks agree when these match."""

    return sorted(t for t in _tokens(text) if t[:1].isdigit())

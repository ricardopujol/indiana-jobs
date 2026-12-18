"""The gates, applied in code from the scorer's stated facts (design: Scorer shape, the junior rule).

A gate fires only on a fact quoted from the posting: a quote that isn't in
the posting text keeps the posting, with a ⚠ to check. "A 9/10 that fails
location is excluded, not ranked first."
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable, Optional

from src.job_hunt.models import Posting, ScoreResult

AUDIO_CRAFT = frozenset({"game_audio", "sound_design", "composition"})
JUNIOR = frozenset({"intern", "entry"})


@dataclass(frozen=True)
class GateDecision:
    kept: bool
    score: int                 # final score, after the `none` cap and any Upwork rate-floor penalty
    reason: Optional[str]      # why it was dropped
    flags: tuple[str, ...]     # ⚠ notes when it's kept with a doubt
    floor_penalty: int = 0     # points the rate floor took off; score + floor_penalty is the score the bar judges


# Every dash-like character reads as "-", curly quotes as straight ones (a quote copied from a posting that
# uses an en dash or smart quotes must still match the model's plain-ASCII copy).
_UNIFY = str.maketrans({
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "―": "-", "−": "-",
    "‘": "'", "’": "'", "‚": "'", "‛": "'", "“": '"', "”": '"', "„": '"',
})


def _fold_accents(text: str) -> str:
    """'Montréal' and 'Montreal' compare equal (NFKD, combining marks dropped): a model often drops an accent."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def _norm(text: str) -> str:
    unified = _fold_accents(str(text or "").translate(_UNIFY))
    return re.sub(r"\s*-\s*", "-", " ".join(unified.split())).casefold()


normalize_quote = _norm   # the one rule a model's quote is matched by (the location judge uses it too)


def quoted(quote: str, text: str) -> bool:
    q = _norm(quote)
    return bool(q) and q in _norm(text)


UNSTATED = frozenset({"", "not specified", "unknown", "n/a"})


def structured_lines(location: object, work_type: object) -> list[str]:
    """The board's own location fields, labelled as the scorer is shown them ("Location: …", "Work type: …"), so
    a quote of either counts as evidence. A field the board left unstated gives no line."""
    out = []
    for label, value in (("Location", location), ("Work type", work_type)):
        text = " ".join(str(value or "").split())
        if text.casefold() not in UNSTATED:
            out.append(f"{label}: {text}")
    return out


def posting_text(p: Posting) -> str:
    """The text a gate's quote is checked against: what the scorer saw, the structured fields included."""
    return "\n".join([p.title, p.company, p.location, *structured_lines(p.location, p.work_type), p.description])


NOT_A_JOB_REASON = "not a job posting"
THIN_FLAG = "thin text: scored on the title, open the posting"


def is_thin(description: Optional[str], limit: int) -> bool:
    """True when the posting's text is shorter than `limit` characters (0 turns the rule off)."""
    return limit > 0 and len((description or "").strip()) < limit


def posting_is_thin(p: Posting, limit: int) -> bool:
    """Thin: a Serper result (always a Google snippet, whatever its length), or text under `limit` characters."""
    return p.source.startswith("serper:") or is_thin(p.description, limit)


PAY_UNSTATED_FLAG = "pay not stated"
PAY_UNQUOTED_FLAG = "pay not quoted from the posting: kept, check it"
PAY_FIGURE_FLAG = "pay figure not in the quoted words: kept, check it"
PAY_NOT_USD_FLAG = "pay not in USD/hr: check it"

_USD = re.compile(r"(?<![A-Za-z])\$|\bUS\$|\bUSD\b", re.I)
_HOURLY = re.compile(r"/\s*(?:hr|hour|h)\b|\bper\s+hour\b|\ban\s+hour\b|\bhourly\b", re.I)
_AMOUNT = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _money(amount: float) -> str:
    return f"{amount:g}"


def _amounts(text: str) -> list[float]:
    out = []
    for m in _AMOUNT.finditer(text):
        try:
            out.append(float(m.group(0).replace(",", "")))
        except ValueError:
            continue
    return out


def upwork_pay(result: ScoreResult, text: str, *, rate_floor: Optional[float], penalty: int) -> tuple[int, Optional[str]]:
    """(points to take off, the ⚠ to show) for an Upwork gig's pay.

    Only an hourly gig whose quoted USD/hr maximum (or, for an open-ended "$30+/hr", minimum) is below the
    track's floor is marked down. It fires only on a fact in the posting: the quote must be in the text and the
    number the model used must be in the quote. Unknown pay is only flagged; a fixed budget is ignored (he
    judges it); another currency or period gets a flag and no penalty.
    """
    if result.pay_type == "fixed":
        return 0, None
    if result.pay_type == "unknown" or (result.pay_min is None and result.pay_max is None):
        return 0, PAY_UNSTATED_FLAG
    if not quoted(result.pay_quote, text):
        return 0, PAY_UNQUOTED_FLAG   # like every gate, it fires only on a fact quoted from the posting
    if not (_USD.search(result.pay_quote) and _HOURLY.search(result.pay_quote)):
        return 0, PAY_NOT_USD_FLAG
    figure = result.pay_max if result.pay_max is not None else result.pay_min
    if not any(abs(figure - a) < 1e-9 for a in _amounts(result.pay_quote)):
        return 0, PAY_FIGURE_FLAG
    if rate_floor is not None and figure < rate_floor:
        said = " ".join(result.pay_quote.split())[:80]
        return penalty, f'below your rate floor (${_money(rate_floor)}/hr): the posting says "{said}"'
    return 0, None


def decide(result: ScoreResult, text: str, *, posted_at_known: bool, none_cap: int,
           thin_text: bool = False, upwork: bool = False, rate_floor: Optional[float] = None,
           floor_penalty: int = 0) -> GateDecision:
    flags: list[str] = []
    score = min(result.score, none_cap) if result.archetype == "none" else result.score

    if not result.is_job_posting:
        return GateDecision(False, score, NOT_A_JOB_REASON, ())

    if result.location == "fail":
        if quoted(result.location_quote, text):
            return GateDecision(False, score, "location", ())
        flags.append("location fail not quoted from the posting: kept, check it")
    elif result.location == "flag":
        flags.append("location unclear")

    if result.seniority in JUNIOR and result.archetype in AUDIO_CRAFT:
        if not quoted(result.seniority_quote, text):
            flags.append("junior not quoted from the posting: kept, check it")
        elif not result.unreal_focus:
            return GateDecision(False, score, "junior audio-craft role", ())
        elif result.unreal_experience_required == "unknown":
            flags.append("junior Unreal role: how much Unreal experience it asks for is unclear")
        elif not quoted(result.unreal_quote, text):
            # Whatever the answer says (major included), no quote from the posting means no drop.
            flags.append("Unreal experience asked not quoted from the posting: kept, check it")
        elif result.unreal_experience_required == "major":
            return GateDecision(False, score, "junior audio-craft role asking for major Unreal experience", ())
        # otherwise: the Unreal exception (none or some experience asked), kept
    elif result.seniority == "unknown":
        flags.append("seniority unclear")

    if not posted_at_known and result.age_days is None:
        flags.append("posting date unknown")
    if thin_text:
        flags.append(THIN_FLAG)  # added in code, not by trusting the model: the score isn't lowered for it
    taken = 0
    if upwork:
        points, pay_flag = upwork_pay(result, text, rate_floor=rate_floor, penalty=floor_penalty)
        taken = min(points, score)
        score -= taken
        if pay_flag:
            flags.append(pay_flag)
    return GateDecision(True, score, None, tuple(flags), floor_penalty=taken)


def is_favorite(result: ScoreResult, always_show: Iterable[str]) -> bool:
    wanted = {a.casefold() for a in always_show}
    return result.archetype == "composition" or any(t.casefold() in wanted for t in result.tools_hit)

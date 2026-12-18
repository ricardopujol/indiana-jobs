"""Grounding checks for the adapted summary, the one free-text field the
model writes.

* **Time words** (error). The summary may state years of experience only by
  copying ``professional_summary.locked_sentence[<language>]`` verbatim (or
  leaving it out). Any other time word ("2 years", "a decade", "18 months",
  "dos años") is an error. See src/time_words.py for why this is lexical.
* **Other numbers** (warning). A number must appear in the CV data with the
  same following word ("2 million players", "9 LLM subagents"), or end a
  phrase with the same preceding word ("Unreal Engine 5").
* **Names** (warning). A capitalised word after its sentence's first word
  must appear somewhere in the CV data ("LangChain").
* **Length** (warning). The summary stays within the drift threshold of its
  source.
"""

from __future__ import annotations

import re

from src.schema import AdaptedCV, MasterCV, SupplementalExperience
from src.time_words import LOCKED_PLACEHOLDER, fold, time_phrases, without_locked


def summary_source_text(adapted: AdaptedCV, master: MasterCV) -> str | None:
    """Text of the summary the adapter chose to edit; None if the source is
    invalid (check_summary_source_valid reports that)."""

    src = adapted.chosen_summary_source
    if src == "summary_text":
        return master.professional_summary.summary_text
    return master.professional_summary.variants.get(src)


# ---------------------------------------------------------------------------
# Time words (error)
# ---------------------------------------------------------------------------


def check_summary_time_words(adapted: AdaptedCV, master: MasterCV) -> list[str]:
    lang = adapted.language.value
    ps = master.professional_summary
    # The lock of this job's mode: its own on a mode that has one, else the default.
    locked = ps.lock_for(adapted.role_archetype, lang)
    name = "professional_summary." + ps.lock_name(adapted.role_archetype, lang)
    if LOCKED_PLACEHOLDER in adapted.summary_text and not (locked and locked.strip()):
        return [f"Summary uses {LOCKED_PLACEHOLDER} but the master CV has no {name} to fill it with."]
    stray = time_phrases(without_locked(adapted.summary_text, locked))
    if not stray:
        return []
    if not locked:
        return [
            f"Summary states time ({', '.join(repr(p) for p in stray)}) but the master CV "
            f"has no {name} to state it with."
        ]
    return [
        f"Summary states time outside the locked sentence "
        f"({', '.join(repr(p) for p in stray)}); copy {name} verbatim or leave it out."
    ]


# ---------------------------------------------------------------------------
# Other numbers (warning)
# ---------------------------------------------------------------------------

# Words keep inner separators ("10,000+", "4.7/5", "c#", "ue5") as one token.
_WORD_RE = re.compile(r"[^\W_](?:[\w+#]|[.,/'-](?=[^\W_]))*[+%]?")
_CLAUSE_SPLIT_RE = re.compile(r"[;:()!?\n]|[.,](?=\s|$)")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n")


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(fold(text))


# Number words (EN/ES) the check treats as numbers. Articles, "one" and
# ambiguous words ("once" is also English) are too common to ground-check.
_NUMBER_WORDS = {
    fold(w)
    for w in (
        "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
        "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
        "seventeen", "eighteen", "nineteen", "twenty", "thirty", "forty",
        "fifty", "sixty", "dozen",
        "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve",
        "diez", "doce", "trece", "catorce", "quince", "dieciséis", "diecisiete",
        "dieciocho", "diecinueve", "veinte", "treinta", "cuarenta", "cincuenta",
        "sesenta", "docena",
    )
}

# EN<->ES unit words, so a faithful Spanish summary stays grounded.
_UNIT_ALIASES = {
    fold(k): v
    for k, v in {
        "año": "year", "años": "years", "millón": "million", "millones": "million",
        "mil": "thousand", "descargas": "downloads", "jugadores": "players",
        "pistas": "tracks", "reseñas": "reviews", "títulos": "titles",
        "activos": "assets",
    }.items()
}


def _alias(word: str) -> str:
    return _UNIT_ALIASES.get(word, word)


def _grounding_texts(
    master: MasterCV, supplemental: SupplementalExperience | None
) -> list[str]:
    """Every string (and number) in the CV data, one entry per field."""

    out: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
        elif isinstance(node, (str, int, float)) and not isinstance(node, bool):
            out.append(str(node))

    walk(master.model_dump(mode="json"))
    if supplemental is not None:
        walk(supplemental.model_dump(mode="json"))
    return out


def _is_number(word: str) -> bool:
    return any(ch.isdigit() for ch in word) or word in _NUMBER_WORDS


def check_summary_numbers_grounded(
    adapted: AdaptedCV,
    master: MasterCV,
    supplemental: SupplementalExperience | None = None,
) -> list[str]:
    after: set[tuple[str, str]] = set()
    ending: set[tuple[str, str]] = set()
    for text in _grounding_texts(master, supplemental):
        for clause in _CLAUSE_SPLIT_RE.split(text):
            ws = [_alias(w) for w in _words(clause)]
            after.update(zip(ws, ws[1:]))
            if len(ws) >= 2:
                ending.add((ws[-2], ws[-1]))

    warnings: list[str] = []
    for clause in _CLAUSE_SPLIT_RE.split(adapted.summary_text):
        ws = [_alias(w) for w in _words(clause)]
        for i, w in enumerate(ws):
            if not _is_number(w):
                continue
            nxt = ws[i + 1] if i + 1 < len(ws) else None
            prev = ws[i - 1] if i > 0 else None
            if (w, nxt) in after or (prev, w) in ending:
                continue
            warnings.append(
                f"Summary number '{w}' doesn't appear in the CV data in this context."
            )
    return warnings


# ---------------------------------------------------------------------------
# Names (warning)
# ---------------------------------------------------------------------------

_ALWAYS_KNOWN_NAMES = {"i", "ia"}  # the pronoun; Spanish for "AI"


def _name_parts(word: str) -> list[str]:
    word = word[:-2] if word.endswith("'s") else word
    return [p for p in re.split(r"[/'-]", word) if p]


def check_summary_proper_nouns(
    adapted: AdaptedCV,
    master: MasterCV,
    supplemental: SupplementalExperience | None = None,
) -> list[str]:
    known: set[str] = set(_ALWAYS_KNOWN_NAMES)
    for text in _grounding_texts(master, supplemental):
        for w in _words(text):
            known.add(w)
            known.update(_name_parts(w))

    warnings: list[str] = []
    text = adapted.summary_text.replace("’", "'")
    for sentence in _SENTENCE_SPLIT_RE.split(text):
        for w in _WORD_RE.findall(sentence)[1:]:
            if not w[0].isupper() or any(ch.isdigit() for ch in w):
                continue
            if all(part in known for part in _name_parts(fold(w))):
                continue
            warnings.append(f"Summary names '{w}', which isn't in the CV data.")
    return warnings


# ---------------------------------------------------------------------------
# Length (warning)
# ---------------------------------------------------------------------------


def check_summary_length_drift(
    adapted: AdaptedCV, master: MasterCV, *, length_drift_pct: int = 25
) -> list[str]:
    source = summary_source_text(adapted, master)
    if not source:
        return []
    ratio = abs(len(adapted.summary_text) - len(source)) / len(source)
    if ratio > length_drift_pct / 100.0:
        return [
            f"Summary length drift {int(ratio * 100)}% "
            f"(>{length_drift_pct}% off source '{adapted.chosen_summary_source}')."
        ]
    return []

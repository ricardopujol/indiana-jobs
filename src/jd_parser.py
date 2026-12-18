"""Parse a raw JD into a structured ParsedJD object."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from pydantic import ValidationError

from src.llm_client import LLMClient, call_claude_json
from src.schema import ParsedJD

_PROMPT_PATH = Path(__file__).parent / "prompts" / "jd_parser.md"
_FENCE_TAG = re.compile(r"<\s*/?\s*job_posting\b", re.IGNORECASE)


def _load_system_prompt() -> str:
    return _PROMPT_PATH.read_text(encoding="utf-8")


def _hash_jd(jd_text: str) -> str:
    return hashlib.sha256(jd_text.encode("utf-8")).hexdigest()


def _detect_language(text: str) -> str:
    """Crude fallback when the model forgets to set ``language``.

    Uses two independent signals with separate thresholds to avoid mixing
    character counts with word counts:
    - Spanish-only diacritics/punctuation (áéíóúüñ¿¡): >= 3 → strong signal
    - Spanish stopwords (space-padded to avoid partial matches): >= 5 → strong signal
    Either signal alone is enough. Anything inconclusive defaults to English.
    """

    sample = text.lower()
    es_marks = sum(sample.count(c) for c in "áéíóúüñ¿¡")
    es_stopwords = (
        " el ", " la ", " los ", " las ", " de ", " que ", " para ", " con ",
        " una ", " un ", " su ", " sus ", " por ", " del ",
    )
    es_hits = sum(sample.count(w) for w in es_stopwords)
    return "es" if (es_marks >= 3 or es_hits >= 5) else "en"


def parse_jd(
    jd_text: str,
    *,
    client: LLMClient | None = None,
    max_tokens: int = 2048,
    temperature: float = 0.2,
) -> ParsedJD:
    """Parse raw JD text into a ``ParsedJD``.

    Raises:
        ValueError: if the JD is empty or whitespace-only.
        LLMError: if the model output cannot be parsed as JSON.
        pydantic.ValidationError: if the JSON does not match the schema.
    """

    if not jd_text or not jd_text.strip():
        raise ValueError("jd_text is empty")

    jd_hash = _hash_jd(jd_text)
    # The posting is third-party text: fence it as data, and stop it from closing or reopening the fence.
    fenced = _FENCE_TAG.sub("[job_posting tag]", jd_text.strip())
    user_msg = f"JD_HASH: {jd_hash}\n---\n<job_posting>\n{fenced}\n</job_posting>"
    system = _load_system_prompt()

    raw = call_claude_json(
        prompt=user_msg,
        system=system,
        max_tokens=max_tokens,
        temperature=temperature,
        client=client,
        label="jd_parser",
    )

    # Defensive: if the model failed to copy the hash, overwrite with the
    # canonical value. The schema requires it.
    if raw.get("raw_jd_hash") != jd_hash:
        raw["raw_jd_hash"] = jd_hash

    # Defensive: language is required by the schema but the model occasionally
    # omits it. Default to 'en' — the user can override with --language es.
    if not raw.get("language"):
        raw["language"] = _detect_language(jd_text)

    try:
        return ParsedJD.model_validate(raw)
    except ValidationError as e:
        raise ValueError(
            f"jd_parser output failed schema validation: {e}\n--- raw ---\n{raw}"
        ) from e



"""Thin Anthropic client wrapper.

Keeps the rest of the codebase unaware of SDK details. Adds:
* JSON-only parsing with defensive ```json fence stripping
* Exponential backoff for transient errors
* Token usage logged to stderr via rich
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any, Callable, Optional

from rich.console import Console
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

try:  # SDK is optional at import time so unit tests can mock it without install
    import anthropic
    from anthropic import (
        APIConnectionError,
        APITimeoutError,
        InternalServerError,
        RateLimitError,
    )

    _HAVE_SDK = True
except ImportError:  # pragma: no cover
    anthropic = None  # type: ignore[assignment]
    APIConnectionError = Exception  # type: ignore[assignment,misc]
    APITimeoutError = Exception  # type: ignore[assignment,misc]
    InternalServerError = Exception  # type: ignore[assignment,misc]
    RateLimitError = Exception  # type: ignore[assignment,misc]
    _HAVE_SDK = False


_console = Console(stderr=True)

DEFAULT_MODEL = "claude-sonnet-4-5-20250929"

# "claude-sonnet-4-5-2025..." and "claude-haiku-5-5" put the major version after the family;
# the older "claude-3-5-sonnet" puts it first.
_MODEL_MAJOR_RE = re.compile(r"^claude-(?:(?:opus|sonnet|haiku)-(\d+)|(\d+))(?:-|$)")

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n(.*?)\n```\s*$", re.DOTALL)


@dataclass
class LLMUsage:
    input_tokens: int
    output_tokens: int

    def total(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True)
class UsageEvent:
    """One billed call, as reported to an ``on_usage`` hook (the spend ledger)."""

    model: str
    label: str
    input_tokens: int
    output_tokens: int


UsageHook = Callable[[UsageEvent], None]


def temperature_supported(model: str) -> bool:
    """Claude 5.x models answer 400 "`temperature` is deprecated for this model"."""
    m = _MODEL_MAJOR_RE.match(model)
    major = int(m.group(1) or m.group(2)) if m else 0  # an unrecognised id keeps today's behaviour
    return major < 5


class LLMError(RuntimeError):
    """Raised when the LLM call fails or returns unparseable output."""


def _strip_fences(text: str) -> str:
    """Remove a single surrounding ```json fence if present."""

    m = _FENCE_RE.match(text)
    if m:
        return m.group(1)
    return text.strip()


def _parse_json(text: str) -> dict:
    cleaned = _strip_fences(text)
    try:
        result = json.loads(cleaned)
    except json.JSONDecodeError as e:
        # Fallback: try to find the first { and last } and parse that slice.
        # This handles models that occasionally prefix with stray prose.
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                result = json.loads(cleaned[start : end + 1])
            except json.JSONDecodeError:
                raise LLMError(
                    f"Could not parse JSON from model output: {e}\n---\n{text[:1000]}"
                ) from e
        else:
            raise LLMError(
                f"Could not parse JSON from model output: {e}\n---\n{text[:1000]}"
            ) from e
    if not isinstance(result, dict):
        raise LLMError(f"Expected JSON object, got {type(result).__name__}")
    return result


class LLMClient:
    """Holds an Anthropic client and exposes JSON helpers."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = DEFAULT_MODEL,
        *,
        on_usage: Optional[UsageHook] = None,
    ) -> None:
        if not _HAVE_SDK:
            raise LLMError(
                "anthropic SDK not installed. Run: pip install -e '.[dev]'"
            )
        key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise LLMError(
                "ANTHROPIC_API_KEY not set. Copy .env.example to .env and fill it in."
            )
        self._client = anthropic.Anthropic(api_key=key)
        self.model = model
        self.on_usage = on_usage

    @retry(
        retry=retry_if_exception_type(
            (RateLimitError, APIConnectionError, APITimeoutError, InternalServerError)
        ),
        wait=wait_exponential(multiplier=1, min=2, max=30),
        stop=stop_after_attempt(4),
        reraise=True,
    )
    def _create_message(
        self,
        system: str,
        user: str,
        max_tokens: int,
        temperature: Optional[float],
    ) -> Any:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        # None leaves the parameter out, and 5.x models never get one (they reject it).
        if temperature is not None and temperature_supported(self.model):
            kwargs["temperature"] = temperature
        return self._client.messages.create(**kwargs)

    def call_json(
        self,
        prompt: str,
        system: str,
        max_tokens: int = 4096,
        temperature: Optional[float] = 0.2,
        label: str = "llm",
    ) -> dict:
        """Call Claude and return parsed JSON.

        The system prompt should instruct the model to emit JSON only; this
        function still strips ```json fences defensively in case the model
        ignores that instruction.
        """

        msg = self._create_message(
            system=system,
            user=prompt,
            max_tokens=max_tokens,
            temperature=temperature,
        )

        # Concatenate text blocks (usually just one)
        text_parts: list[str] = []
        for block in msg.content:
            # SDK exposes .type and .text on text blocks
            if getattr(block, "type", None) == "text":
                text_parts.append(block.text)
        raw = "".join(text_parts)

        usage = LLMUsage(
            input_tokens=getattr(msg.usage, "input_tokens", 0),
            output_tokens=getattr(msg.usage, "output_tokens", 0),
        )
        _console.log(
            f"[dim][{label}] tokens in={usage.input_tokens} "
            f"out={usage.output_tokens} total={usage.total()}[/dim]"
        )
        if self.on_usage is not None:
            self.on_usage(UsageEvent(
                model=self.model,
                label=label,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
            ))

        return _parse_json(raw)


# Functional shorthand used by other modules ---------------------------------


def call_claude_json(
    prompt: str,
    system: str,
    max_tokens: int = 4096,
    *,
    model: str = DEFAULT_MODEL,
    temperature: float = 0.2,
    label: str = "llm",
    client: Optional[LLMClient] = None,
) -> dict:
    """Module-level convenience. Reuses ``client`` if supplied."""

    c = client or LLMClient(model=model)
    return c.call_json(
        prompt=prompt,
        system=system,
        max_tokens=max_tokens,
        temperature=temperature,
        label=label,
    )

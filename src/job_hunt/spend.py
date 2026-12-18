"""The client-side spend ledger rules (design: Money).

- Every LLM call's cost is written to the ledger.
- From the soft cap ($55), drafts pause and scoring carries on.
- At the monthly limit ($60), all LLM work stops. Anthropic enforces this on the
  job-hunt workspace too; the client-side stop covers a key without that limit.
- Fail closed: an unreadable ledger, a failed ledger write or an unpriced model
  stops LLM work for the rest of the run.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Iterable, Mapping, Optional

from src.job_hunt.config import Budget, Pricing
from src.job_hunt.store import LedgerUnreadable, Store, month_of
from src.llm_client import UsageEvent

try:
    import anthropic
except ImportError:  # pragma: no cover
    anthropic = None  # type: ignore[assignment]

# Words in a 400 that mean "the account can't pay", not "the request is wrong".
# VERIFY against the real refusal text in the live smoke run.
_LIMIT_WORDS = ("credit", "billing", "spend", "usage limit")


class SpendStopped(RuntimeError):
    """The spend guard refused an LLM call: the month's limit is reached or the ledger can't be trusted."""


class MeteredClient:
    """Wraps an LLM client so the guard is asked before EVERY call, not just at a loop head.

    A CV draft makes several calls through one client; without this a ledger failure or the monthly limit
    reached by the first call wouldn't stop the second.
    """

    def __init__(self, inner, guard: "SpendGuard") -> None:
        self._inner = inner
        self._guard = guard
        self.model = getattr(inner, "model", None)

    def call_json(self, *args, **kwargs):
        if not self._guard.can_call():
            raise SpendStopped(self._guard.stopped_reason or "LLM work is stopped for this run.")
        return self._inner.call_json(*args, **kwargs)


class UnknownModelPrice(KeyError):
    """hunt.yaml has no price for this model, so its cost can't be recorded."""


def call_cost(pricing: Mapping[str, Pricing], model: str, input_tokens: int, output_tokens: int) -> float:
    try:
        price = pricing[model]
    except KeyError:
        raise UnknownModelPrice(model) from None
    in_rate, out_rate = price.input, price.output
    if price.long_prompt_tokens is not None and input_tokens > price.long_prompt_tokens:
        in_rate, out_rate = price.long_input, price.long_output
    return (input_tokens * in_rate + output_tokens * out_rate) / 1_000_000


def is_api_error(exc: BaseException) -> bool:
    return anthropic is not None and isinstance(exc, anthropic.APIError)


def stop_reason_for(exc: BaseException) -> Optional[str]:
    """Why this error must stop all LLM work this run, or None if it doesn't."""
    if isinstance(exc, SpendStopped):
        return str(exc)
    if anthropic is None:
        return None
    if isinstance(exc, anthropic.AuthenticationError):
        return "Anthropic rejected the API key: LLM work stopped."
    if isinstance(exc, anthropic.PermissionDeniedError):
        return "Anthropic refused the call (permission denied): LLM work stopped."
    if isinstance(exc, anthropic.BadRequestError):
        if any(word in str(exc).lower() for word in _LIMIT_WORDS):
            return f"Anthropic refused the call (spend or credit limit): LLM work stopped. {str(exc)[:160]}"
        return None
    if isinstance(exc, (anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.InternalServerError)):
        return f"Anthropic unavailable after retries ({type(exc).__name__}): LLM work stopped."
    if isinstance(exc, anthropic.APIStatusError) and exc.status_code == 402:
        return "Anthropic refused the call (payment required): LLM work stopped."
    return None


class SpendGuard:
    """Decides whether LLM work may run, and records every call's cost."""

    def __init__(self, store: Store, budget: Budget, pricing: Mapping[str, Pricing], *,
                 run_id: str, now: datetime, required_models: Iterable[str] = ()) -> None:
        self._store = store
        self._budget = budget
        self._pricing = pricing
        self._now = now
        self.run_id = run_id
        self.month = month_of(now)
        self.stopped_reason: Optional[str] = None
        self._spent: Optional[float] = None
        try:
            self._spent = store.month_spend(self.month)
        except LedgerUnreadable as e:
            self.stopped_reason = f"Spend ledger unreadable ({e}): no LLM calls this run."
        # Fail closed: a model with no price can't have its cost recorded, so the run makes no LLM calls at all.
        unpriced = sorted({m for m in required_models if m and m not in pricing})
        if unpriced:
            self.stop(f"No price in hunt.yaml for model {', '.join(unpriced)}: no LLM calls this run."
                      " Add its price row (see the pricing page) and rerun.")

    @property
    def month_spend(self) -> Optional[float]:
        return self._spent

    def has_price(self, model: str) -> bool:
        return model in self._pricing

    def stop(self, reason: str) -> None:
        if self.stopped_reason is None:
            self.stopped_reason = reason

    def can_call(self) -> bool:
        if self.stopped_reason is not None or self._spent is None:
            return False
        if self._spent >= self._budget.monthly_limit_usd:
            self.stop(f"Monthly limit reached (${self._spent:.2f} of ${self._budget.monthly_limit_usd:.2f}):"
                      " LLM work stopped.")
            return False
        return True

    def can_draft(self) -> bool:
        return self.can_call() and self._spent + self._budget.draft_reserve_usd <= self._budget.soft_cap_usd

    def drafts_paused_reason(self) -> Optional[str]:
        if self.stopped_reason:
            return self.stopped_reason
        if self._spent is not None and self._spent + self._budget.draft_reserve_usd > self._budget.soft_cap_usd:
            return (f"Drafts paused: month spend ${self._spent:.2f} is at the"
                    f" ${self._budget.soft_cap_usd:.2f} soft cap. Scoring carries on.")
        return None

    def record(self, event: UsageEvent) -> None:
        """LLMClient's on_usage hook. Never raises: a problem stops LLM work instead."""
        try:
            cost = call_cost(self._pricing, event.model, event.input_tokens, event.output_tokens)
        except UnknownModelPrice:
            self.stop(f"No price for model {event.model} in hunt.yaml: LLM work stopped (its cost can't be recorded).")
            return
        if self._spent is not None:
            self._spent += cost
        try:
            self._store.record_spend(ts=self._now, run_id=self.run_id, model=event.model, label=event.label,
                                     input_tokens=event.input_tokens, output_tokens=event.output_tokens,
                                     cost_usd=cost)
        except sqlite3.Error as e:
            self.stop(f"Spend ledger write failed ({e}): LLM work stopped.")

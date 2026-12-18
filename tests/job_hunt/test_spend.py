from datetime import datetime, timezone

import anthropic
import httpx
from hypothesis import HealthCheck, given, settings, strategies as st

from src.job_hunt.config import Budget, Pricing
import pytest

from src.job_hunt.spend import MeteredClient, SpendGuard, SpendStopped, call_cost, is_api_error, stop_reason_for
from src.job_hunt.store import Store
from src.llm_client import UsageEvent

NOW = datetime(2026, 11, 7, 12, tzinfo=timezone.utc)
BUDGET = Budget(monthly_limit_usd=60.0, soft_cap_usd=55.0, draft_reserve_usd=0.25)
PRICING = {"m": Pricing(input=1.0, output=2.0)}
_REQ = httpx.Request("POST", "https://api.anthropic.com/v1/messages")


def _api_error(cls, status, message):
    return cls(message, response=httpx.Response(status, request=_REQ), body=None)


def _guard(store, budget=BUDGET, pricing=PRICING):
    return SpendGuard(store, budget, pricing, run_id="r", now=NOW)


def _seed(store, usd):
    store.record_spend(ts=NOW, run_id="seed", model="m", label="seed", input_tokens=0, output_tokens=0, cost_usd=usd)


def test_call_cost_is_per_million_tokens():
    assert call_cost(PRICING, "m", 1_000_000, 500_000) == 2.0


LONG = {"m": Pricing(input=0.10, output=0.50, long_prompt_tokens=100_000, long_input=0.50, long_output=2.50)}


def test_a_prompt_over_the_long_prompt_threshold_is_priced_at_the_long_rates():
    """Haiku 5.5: $0.10/$0.50 up to 100,000 prompt tokens, $0.50/$2.50 above (the whole request)."""
    assert call_cost(LONG, "m", 100_000, 1_000_000) == pytest.approx(0.10 * 0.1 + 0.50)
    assert call_cost(LONG, "m", 100_001, 1_000_000) == pytest.approx(0.50 * 0.100001 + 2.50)


def test_a_flat_price_row_ignores_the_prompt_length():
    assert call_cost(PRICING, "m", 5_000_000, 0) == 5.0


@pytest.mark.parametrize("bad", [
    dict(long_prompt_tokens=100_000),                        # a threshold with no long rates
    dict(long_input=0.5, long_output=2.5),                   # long rates with no threshold
])
def test_a_half_defined_long_tier_is_a_config_error(bad):
    with pytest.raises(ValueError):
        Pricing(input=0.1, output=0.5, **bad)


def test_a_run_refuses_to_start_when_a_configured_model_has_no_price():
    """Miguel Y5: fail closed. An unpriced model's spend can't be recorded, so no LLM work at all."""
    guard = SpendGuard(Store(":memory:"), BUDGET, PRICING, run_id="r", now=NOW, required_models=["m", "claude-new-9"])
    assert not guard.can_call() and not guard.can_draft()
    assert "claude-new-9" in guard.stopped_reason and "no price" in guard.stopped_reason.lower()


def test_every_configured_model_priced_means_the_run_starts():
    guard = SpendGuard(Store(":memory:"), BUDGET, PRICING, run_id="r", now=NOW, required_models=["m"])
    assert guard.can_call() and guard.stopped_reason is None


def test_record_charges_the_ledger_and_the_running_total():
    store = Store(":memory:")
    guard = _guard(store)
    guard.record(UsageEvent("m", "job_scorer", 1_000_000, 500_000))
    assert store.month_spend(guard.month) == 2.0 and guard.month_spend == 2.0


def test_fresh_month_allows_everything():
    guard = _guard(Store(":memory:"))
    assert guard.can_call() and guard.can_draft() and guard.drafts_paused_reason() is None


def test_soft_cap_pauses_drafts_but_not_scoring():
    store = Store(":memory:")
    _seed(store, 54.80)
    guard = _guard(store)
    assert guard.can_call() and not guard.can_draft() and "soft cap" in guard.drafts_paused_reason()


def test_soft_cap_boundary_is_inclusive():
    store = Store(":memory:")
    _seed(store, 54.75)  # 54.75 + 0.25 == 55.0 exactly
    assert _guard(store).can_draft()


def test_monthly_limit_stops_all_llm_work():
    store = Store(":memory:")
    _seed(store, 60.0)
    guard = _guard(store)
    assert not guard.can_call() and "Monthly limit" in guard.stopped_reason


def test_unreadable_ledger_means_no_llm_calls():
    store = Store(":memory:")
    store.conn.execute("DROP TABLE spend")
    guard = _guard(store)
    assert not guard.can_call() and not guard.can_draft()
    assert guard.month_spend is None and "unreadable" in guard.stopped_reason


def test_unpriced_model_stops_llm_work():
    guard = _guard(Store(":memory:"))
    guard.record(UsageEvent("other-model", "x", 10, 10))
    assert not guard.can_call() and "other-model" in guard.stopped_reason


def test_failed_ledger_write_stops_llm_work():
    store = Store(":memory:")
    guard = _guard(store)
    store.conn.execute("DROP TABLE spend")
    guard.record(UsageEvent("m", "x", 10, 10))
    assert not guard.can_call() and "write failed" in guard.stopped_reason


def test_stop_keeps_the_first_reason():
    guard = _guard(Store(":memory:"))
    guard.stop("first")
    guard.stop("second")
    assert guard.stopped_reason == "first"


def test_stop_reasons_for_provider_refusals():
    credit = _api_error(anthropic.BadRequestError, 400, "Your credit balance is too low to access the Anthropic API.")
    limit = _api_error(anthropic.BadRequestError, 400, "You have reached your specified workspace API usage limits.")
    assert "credit" in stop_reason_for(credit).lower() and stop_reason_for(limit) is not None
    assert stop_reason_for(_api_error(anthropic.AuthenticationError, 401, "invalid x-api-key")) is not None
    assert stop_reason_for(_api_error(anthropic.PermissionDeniedError, 403, "denied")) is not None
    assert stop_reason_for(_api_error(anthropic.RateLimitError, 429, "slow down")) is not None
    assert stop_reason_for(anthropic.APIConnectionError(request=_REQ)) is not None


def test_ordinary_errors_dont_stop_the_run():
    bad_request = _api_error(anthropic.BadRequestError, 400, "max_tokens: 999999 is too large")
    assert stop_reason_for(bad_request) is None and stop_reason_for(ValueError("x")) is None
    assert is_api_error(bad_request) and not is_api_error(ValueError("x"))


class _Inner:
    """A client stand-in that bills `cost_tokens` input tokens per call through the guard, like LLMClient's hook."""

    model = "m"

    def __init__(self, guard, tokens=1):
        self.guard, self.tokens, self.calls = guard, tokens, 0

    def call_json(self, *a, **k):
        self.calls += 1
        self.guard.record(UsageEvent("m", "cv_adapter", self.tokens, 0))
        return {"ok": True}


def test_the_metered_client_checks_the_guard_before_every_call():
    """Dexter 8: a draft makes several calls; the check can't wait for the next loop head."""
    store = Store(":memory:")
    _seed(store, 59.99)
    guard = _guard(store, pricing={"m": Pricing(input=10_000.0, output=0.0)})  # one input token = $0.01
    inner = _Inner(guard, tokens=1)
    client = MeteredClient(inner, guard)
    assert client.call_json("p", "s") == {"ok": True}  # 59.99 < 60: allowed, and it lands at 60.00
    with pytest.raises(SpendStopped, match="Monthly limit"):
        client.call_json("p", "s")
    assert inner.calls == 1


def test_a_failed_ledger_write_stops_the_rest_of_the_draft():
    store = Store(":memory:")
    guard = _guard(store)
    inner = _Inner(guard)
    client = MeteredClient(inner, guard)
    store.conn.execute("DROP TABLE spend")  # the first call's record() will fail to write
    client.call_json("p", "s")
    with pytest.raises(SpendStopped, match="write failed"):
        client.call_json("p", "s")
    assert inner.calls == 1


def test_a_spend_stop_is_a_stop_reason_so_the_run_ends_llm_work():
    assert "unreadable" in stop_reason_for(SpendStopped("Spend ledger unreadable (x): no LLM calls this run."))


def test_the_metered_client_exposes_the_model():
    assert MeteredClient(_Inner(_guard(Store(":memory:"))), _guard(Store(":memory:"))).model == "m"


# Property (design, Testing): spend never exceeds the soft cap in a simulated month.
# Drafts may only push the month up to the soft cap; scoring carries on past it
# and stops at the monthly limit.
_ops = st.lists(st.tuples(st.sampled_from(["score", "draft"]), st.integers(min_value=0, max_value=25)), max_size=400)


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(_ops)
def test_drafts_never_push_the_month_past_the_soft_cap(ops):
    store = Store(":memory:")
    guard = _guard(store, pricing={"m": Pricing(input=10_000.0, output=0.0)})  # one input token = $0.01
    for kind, cents in ops:
        if kind == "score":
            if guard.can_call():
                guard.record(UsageEvent("m", "job_scorer", cents, 0))
        elif guard.can_draft():
            guard.record(UsageEvent("m", "cv_adapter", cents, 0))  # a draft costs at most the reserve
            assert store.month_spend(guard.month) <= BUDGET.soft_cap_usd + 1e-9
    assert store.month_spend(guard.month) <= BUDGET.monthly_limit_usd + 0.25 + 1e-9

from types import SimpleNamespace

import pytest

from src.llm_client import LLMClient, LLMError, UsageEvent, temperature_supported


class _FakeMessages:
    def __init__(self, text):
        self.text = text
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=self.text)],
            usage=SimpleNamespace(input_tokens=120, output_tokens=30),
        )


def _client(text='{"ok": true}', on_usage=None, model="claude-haiku-5-5"):
    c = LLMClient(api_key="test-key", model=model, on_usage=on_usage)
    fake = _FakeMessages(text)
    c._client = SimpleNamespace(messages=fake)
    return c, fake


def test_temperature_is_sent_by_default_for_a_4x_model():
    c, fake = _client(model="claude-sonnet-4-5-20250929")
    assert c.call_json("p", "s") == {"ok": True}
    assert fake.calls[0]["temperature"] == 0.2


def test_temperature_none_leaves_it_out():
    c, fake = _client()
    c.call_json("p", "s", temperature=None)
    assert "temperature" not in fake.calls[0]


@pytest.mark.parametrize("model", ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"])
@pytest.mark.parametrize("temperature", [0.2, 0.0, None])
def test_5x_models_never_receive_temperature(model, temperature):
    """Claude 5.x answers 400 "`temperature` is deprecated for this model"."""
    c, fake = _client(model=model)
    c.call_json("p", "s", temperature=temperature)
    assert "temperature" not in fake.calls[0]


def test_temperature_supported_by_model_id():
    assert temperature_supported("claude-sonnet-4-5-20250929")
    assert not temperature_supported("claude-haiku-5-5")
    # the major version is what counts, not any "-5-" in the id
    assert temperature_supported("claude-3-5-sonnet-20241022") and temperature_supported("claude-opus-4-1")
    assert temperature_supported("something-else")


def test_on_usage_receives_model_label_and_tokens():
    events = []
    c, _ = _client(on_usage=events.append)
    c.call_json("p", "s", label="job_scorer")
    assert events == [UsageEvent(model="claude-haiku-5-5", label="job_scorer", input_tokens=120, output_tokens=30)]


def test_on_usage_fires_even_when_the_reply_isnt_json():
    """The call was billed either way, so the ledger must see it."""
    events = []
    c, _ = _client(text="not json at all", on_usage=events.append)
    with pytest.raises(LLMError):
        c.call_json("p", "s")
    assert len(events) == 1

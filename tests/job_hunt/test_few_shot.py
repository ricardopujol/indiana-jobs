from datetime import datetime, timedelta, timezone

from src.job_hunt.config import Scoring
from src.job_hunt.models import Posting
from src.job_hunt.scorers.haiku import HaikuScorer
from src.job_hunt.scoring import LabelExample, Profile
from src.job_hunt.spend import SpendGuard
from src.job_hunt.store import Store
from tests.job_hunt.test_pipeline import NOW, StubScorer, _cfg, _facts, _run
from tests.job_hunt.test_scorer_haiku import GOOD, FakeClient


def test_examples_reach_the_prompt_with_his_verdicts():
    client = FakeClient(GOOD)
    profile = Profile(brief="b", examples=(
        LabelExample("applied", 8, "audio", "game_audio", "Technical Sound Designer", "Riot"),
        LabelExample("skipped", 7, "ai_automation", "ai_operations", "AI Tutor %%jh:1%%", "Mercor"),
    ))
    HaikuScorer(Scoring(), client, system_prompt="s").score(
        Posting(title="t", company="c", url="u", source="s"), profile)
    prompt = client.calls[0]["prompt"]
    assert "THE CANDIDATE'S RECENT PICKS" in prompt
    assert "- applied | scored 8/10 | game_audio | Technical Sound Designer · Riot" in prompt
    assert "- not interested | scored 7/10 | ai_operations | AI Tutor jh:1 · Mercor" in prompt
    assert prompt.index("THE CANDIDATE'S RECENT PICKS") < prompt.index("<posting>")


def test_no_examples_no_section():
    client = FakeClient(GOOD)
    HaikuScorer(Scoring(), client, system_prompt="s").score(Posting(title="t", company="c", url="u", source="s"),
                                                            Profile(brief="b"))
    assert "RECENT PICKS" not in client.calls[0]["prompt"]


def _seed_labels(store, n_each):
    for i in range(n_each * 2):
        pid = store.add_posting(Posting(title=f"Old {i}", company="C", url=f"https://old.test/{i}", source="s",
                                        track="audio", posted_at=NOW - timedelta(days=40)),
                                run_date="2026-09-20", now=NOW - timedelta(days=40))
        store.save_score(pid, _facts(score=6), final_score=6, kept=True, gate_reason=None, flags=(), favorite=False,
                         scorer="m", now=NOW - timedelta(days=40))
        store.save_label(pid, "applied" if i % 2 else "skipped", now=NOW - timedelta(days=40 - i))


def test_the_learning_month_sends_no_examples(tmp_path):
    store = Store(tmp_path / "h.db")
    _seed_labels(store, 3)
    cfg = _cfg()
    guard = SpendGuard(store, cfg.budget, cfg.pricing, run_id="r", now=NOW)
    scorer = StubScorer(guard)
    _run(store, tmp_path, cfg=cfg, guard=guard, scorer=scorer)
    assert scorer.profiles and all(p.examples == () for p in scorer.profiles)


def test_after_the_month_up_to_n_examples_of_both_kinds(tmp_path):
    store = Store(tmp_path / "h.db")
    store.ensure_first_run_date("2026-09-01")
    _seed_labels(store, 5)
    cfg = _cfg()
    cfg = cfg.model_copy(update={"few_shot": cfg.few_shot.model_copy(update={"max_examples": 4})})
    guard = SpendGuard(store, cfg.budget, cfg.pricing, run_id="r", now=NOW)
    scorer = StubScorer(guard)
    _run(store, tmp_path, cfg=cfg, guard=guard, scorer=scorer)
    examples = scorer.profiles[0].examples
    assert len(examples) == 4 and {e.label for e in examples} == {"applied", "skipped"}
    assert all(e.score == 6 and e.title.startswith("Old ") for e in examples)

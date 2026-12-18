from pathlib import Path

import pytest

from src.job_hunt import scoring
from src.job_hunt.config import load_config
from src.job_hunt.models import Posting, ScoreResult
from src.job_hunt.scoring import Profile, Scorer, UnknownScoringMethod, build_scorer, load_profile

ROOT = Path(__file__).resolve().parents[2]
CFG = load_config(ROOT / "config" / "job_hunt" / "hunt.example.yaml", root=ROOT)


class _Fixed:
    name = "fixed"

    def score(self, posting, profile):
        return ScoreResult(age_days=None, seniority="mid", seniority_quote="", location="pass", location_quote="",
                           archetype="other", unreal_focus=False, unreal_experience_required="unknown",
                           unreal_quote="", tools_hit=(), score=7, why="fixed")


def test_any_object_with_name_and_score_is_a_scorer():
    scorer: Scorer = _Fixed()
    result = scorer.score(Posting(title="t", company="c", url="u", source="s"), Profile(brief="b"))
    assert isinstance(scorer, Scorer) and result.score == 7


def test_load_profile_reads_the_brief_with_no_examples():
    profile = load_profile(CFG, root=ROOT)
    assert "Job hunt brief" in profile.brief and profile.examples == ()


def test_missing_brief_raises_os_error(tmp_path):
    cfg = CFG.model_copy(update={"scoring": CFG.scoring.model_copy(update={"brief_file": str(tmp_path / "nope.md")})})
    with pytest.raises(OSError):
        load_profile(cfg, root=ROOT)


def test_an_unregistered_method_says_so(monkeypatch):
    monkeypatch.setattr(scoring, "_FACTORIES", {})
    with pytest.raises(UnknownScoringMethod, match="haiku"):
        build_scorer(CFG, root=ROOT, on_usage=lambda event: None)

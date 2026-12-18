"""The scoring seam: the pipeline only knows this interface.

A scorer takes a Posting and the owner's Profile and returns a ScoreResult
(which validates itself). Methods register in _FACTORIES; hunt.yaml's
scoring.method picks one.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Protocol, runtime_checkable

from src.job_hunt.config import HuntConfig, resolve
from src.job_hunt.models import Posting, ScoreResult
from src.llm_client import UsageHook
from src.sources import require_private


@dataclass(frozen=True)
class LabelExample:
    """One of his past picks, shown to the scorer after the learning month."""

    label: str  # applied | skipped (not interested)
    score: int
    track: str
    archetype: Optional[str]
    title: str
    company: str


@dataclass(frozen=True)
class Profile:
    """What every posting is judged against."""

    brief: str
    examples: tuple[LabelExample, ...] = ()


@runtime_checkable
class Scorer(Protocol):
    name: str  # recorded with each score, e.g. the model id

    def score(self, posting: Posting, profile: Profile) -> ScoreResult: ...


class UnknownScoringMethod(LookupError):
    """hunt.yaml names a scoring method this build doesn't have."""


ScorerFactory = Callable[[HuntConfig, Path, UsageHook], Scorer]

def _haiku(cfg: HuntConfig, root: Path, on_usage: UsageHook) -> Scorer:
    from src.job_hunt.scorers.haiku import HaikuScorer
    from src.llm_client import LLMClient

    prompt = resolve(root, cfg.scoring.prompt_file).read_text(encoding="utf-8")
    return HaikuScorer(cfg.scoring, LLMClient(model=cfg.scoring.model, on_usage=on_usage), system_prompt=prompt)


# method name -> factory
_FACTORIES: dict[str, ScorerFactory] = {"haiku": _haiku}


def load_profile(cfg: HuntConfig, *, root: Path) -> Profile:
    """Raises OSError when the brief can't be read: no brief, no scoring. The brief is private (gitignored), so a
    missing one names its example (MissingPrivateFile, an OSError)."""
    return Profile(brief=require_private(resolve(root, cfg.scoring.brief_file)).read_text(encoding="utf-8"))


def build_scorer(cfg: HuntConfig, *, root: Path, on_usage: UsageHook) -> Scorer:
    """May also raise LLMError when the method's client can't start (no key)."""
    factory = _FACTORIES.get(cfg.scoring.method)
    if factory is None:
        raise UnknownScoringMethod(f"Scoring method '{cfg.scoring.method}' isn't built: postings stay unscored.")
    return factory(cfg, root, on_usage)

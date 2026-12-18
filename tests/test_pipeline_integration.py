"""End-to-end test with a mocked LLM, exercising adapt_cv + render_markdown."""

from __future__ import annotations

import json
from pathlib import Path

from src import cv_adapter, jd_parser
from src.renderer import render_markdown
from src.schema import MasterCV, ParsedJD
from src.validator import validate_all


FIXTURES = Path(__file__).parent / "fixtures"


def _load_master() -> MasterCV:
    raw = json.loads((FIXTURES / "sample_master_cv.json").read_text(encoding="utf-8"))
    raw.pop("_comment", None)
    return MasterCV.model_validate(raw)


def _fake_parsed_jd_payload() -> dict:
    return {
        "must_have_skills": [
            "Wwise",
            "Python",
            "Unreal Engine 5",
            "5+ years game audio implementation",
        ],
        "nice_to_have_skills": ["live-service", "spatial audio", "mentorship"],
        "keywords_verbatim": [
            "Wwise",
            "Unreal Engine 5",
            "Perforce",
            "Python",
            "RTPCs",
            "live-service",
        ],
        "role_archetype": "implementation",
        "seniority": "senior",
        "tone_signals": ["remote-first", "audio-led", "async-leaning"],
        "language": "en",
        "red_flags": [],
        "raw_jd_hash": "0" * 64,
    }


def _fake_adapted_cv_payload() -> dict:
    return json.loads(
        (FIXTURES / "sample_adapted_cv.json").read_text(encoding="utf-8")
    )


def test_parse_jd_uses_canonical_hash(monkeypatch):
    """If the model returns a wrong hash, jd_parser must overwrite it."""

    def fake_call(prompt, system, max_tokens, temperature=0.2, client=None, label=""):  # noqa: ARG001
        payload = _fake_parsed_jd_payload()
        payload["raw_jd_hash"] = "deadbeef" * 8
        return payload

    monkeypatch.setattr(jd_parser, "call_claude_json", fake_call)

    jd_text = (FIXTURES / "sample_jd.txt").read_text(encoding="utf-8")
    parsed = jd_parser.parse_jd(jd_text)

    import hashlib

    expected = hashlib.sha256(jd_text.encode("utf-8")).hexdigest()
    assert parsed.raw_jd_hash == expected
    assert parsed.role_archetype.value == "implementation"


def test_full_pipeline_with_mocked_llm(monkeypatch, tmp_path):
    master = _load_master()

    def fake_jd_call(prompt, system, max_tokens, temperature=0.2, client=None, label=""):  # noqa: ARG001
        return _fake_parsed_jd_payload()

    monkeypatch.setattr(jd_parser, "call_claude_json", fake_jd_call)

    def fake_adapt_call(prompt, system, max_tokens, temperature=0.2, client=None, label=""):  # noqa: ARG001
        return _fake_adapted_cv_payload()

    monkeypatch.setattr(cv_adapter, "call_claude_json", fake_adapt_call)

    jd_text = (FIXTURES / "sample_jd.txt").read_text(encoding="utf-8")
    parsed = jd_parser.parse_jd(jd_text)
    assert isinstance(parsed, ParsedJD)

    adapted = cv_adapter.adapt_cv(master, parsed, jd_text=jd_text)
    report = validate_all(adapted, master)
    assert report.errors == [], report.errors

    md_path = tmp_path / "out.md"
    md = render_markdown(master, adapted, md_path)

    assert "Jamie Rivera" in md
    assert "Pixelpond Studios" in md
    # Skills section reordered: scripting (Python) ahead of audio_middleware.
    # Labels are uppercase to match the design template.
    skills_idx = md.index("## Technical Skills")
    skills_section = md[skills_idx : skills_idx + 600]
    assert "SCRIPTING" in skills_section
    assert skills_section.index("SCRIPTING") < skills_section.index("AUDIO MIDDLEWARE")
    # Pixelpond responsibility reorder: Python pipeline bullet (002) before
    # the Wwise integration bullet (001).
    assert (
        md.index("Python-based asset validation")
        < md.index("Owned Wwise integration")
    )
    # Soft skills section appears
    assert "## Soft Skills" in md
    assert "Mentorship" in md

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.job_hunt.config import TrackFilter, load_config
from src.job_hunt.filter import assign_track, filter_postings, is_blocked, track_accepts
from src.job_hunt.models import Posting

ROOT = Path(__file__).resolve().parents[2]
CFG = load_config(ROOT / "config" / "job_hunt" / "hunt.example.yaml", root=ROOT)
NOW = datetime(2026, 11, 7, 12, tzinfo=timezone.utc)


def _p(title="", company="", description="", url="https://example.com", posted_at=NOW - timedelta(days=1), hint=""):
    return Posting(title=title, company=company, description=description, url=url, source="test",
                   posted_at=posted_at, track_hint=hint)


def _kept(*postings):
    return filter_postings(list(postings), CFG, now=NOW).kept


# --- ported from automation/tests/test_filter.py (now the audio track) --------

def test_accepts_audio_keyword_in_title():
    assert [p.track for p in _kept(_p(title="Senior Sound Designer"))] == ["audio"]


def test_rejects_when_no_positive_keyword():
    assert _kept(_p(title="Senior Frontend Engineer", description="React, TypeScript")) == []


def test_rejects_negative_keyword_even_with_positive():
    assert _kept(_p(title="Voice Actor for Music Production")) == []


def test_skips_empty_haystack():
    assert _kept(_p()) == []


def test_company_field_counts_as_haystack():
    assert len(_kept(_p(title="Engineer", company="Audiokinetic", description="Wwise tooling"))) == 1


def test_audiobook_narrator_is_rejected():
    assert _kept(_p(title="Audiobook Narrator", description="record audio for books")) == []


def test_voice_director_is_accepted():
    assert len(_kept(_p(title="Voice Director (Games)", description="direct VO sessions"))) == 1


# --- audio negatives veto on the title only (the owner, 2026-11-07) --------------

def test_audio_negative_in_description_does_not_reject():
    posting = _p(title="Sound Designer - Unpublished R&D Product (Contract)",
                 description="You will also record voice over and support live sound")
    assert [p.track for p in _kept(posting)] == ["audio"]


def test_audio_negative_in_company_does_not_reject():
    assert len(_kept(_p(title="Sound Designer", company="Voice Actor Studios"))) == 1


# --- "mask, don't veto": a negative outside veto_fields is blanked, not a veto ---

def test_default_vetoes_over_match_fields():
    f = TrackFilter(positive_keywords=["sound"], negative_keywords=["voice over"])
    assert f.veto_fields is None
    assert track_accepts(_p(title="Sound Designer", description="voice over"), f) is False


def test_veto_fields_veto_in_title_only_and_mask_elsewhere():
    f = TrackFilter(positive_keywords=["sound"], negative_keywords=["voice over"], veto_fields=["title"])
    assert track_accepts(_p(title="Sound Designer", description="voice over"), f) is True
    assert track_accepts(_p(title="Sound Designer voice over"), f) is False


def test_masking_is_case_insensitive_and_removes_every_occurrence():
    f = TrackFilter(positive_keywords=["sound"], negative_keywords=["live sound"], veto_fields=["title"])
    assert track_accepts(_p(title="Coordinator", description="Live Sound and LIVE SOUND crews"), f) is False
    assert track_accepts(_p(title="Coordinator", description="Live sound, plus sound design"), f) is True


def test_masking_respects_whole_words():
    f = TrackFilter(positive_keywords=["sound"], negative_keywords=["live sound"], veto_fields=["title"],
                    whole_words=True)
    assert track_accepts(_p(title="Coordinator", description="live sound"), f) is False
    assert track_accepts(_p(title="Coordinator", description="olive sound"), f) is True


def test_empty_veto_fields_is_rejected():
    with pytest.raises(ValidationError):
        TrackFilter(positive_keywords=["sound"], negative_keywords=["x"], veto_fields=[])


def test_veto_field_may_lie_outside_match_fields():
    f = TrackFilter(positive_keywords=["sound"], negative_keywords=["voice over"],
                    match_fields=["title"], veto_fields=["description"])
    assert track_accepts(_p(title="Sound Designer", description="voice over"), f) is False


# Dexter 1: the negatives that contain a positive must not become the reason to accept.
def test_negative_phrase_alone_is_not_an_audio_signal():
    assert _kept(_p(title="Customer Success Manager", company="SoundCloud", description="Help creators grow")) == []
    assert _kept(_p(title="Event Coordinator", description="Coordinate live sound and lighting vendors")) == []
    assert _kept(_p(title="Elementary School Teacher", description="Support our music education program")) == []
    assert _kept(_p(title="Production Assistant", description="Daily work on our sound stage")) == []


# Dexter 2: those postings fall through to ai_automation as they did on develop.
def test_ai_postings_with_negative_phrases_stay_ai_automation():
    assert assign_track(_p(title="AI Automation Engineer", company="SoundCloud"), CFG.tracks) == "ai_automation"
    micro1 = _p(title="AI Tutor", company="micro1", description="Music Education, Pedagogy")
    assert assign_track(micro1, CFG.tracks) == "ai_automation"


# Dexter 4: an empty title no longer lets a negative phrase through.
def test_empty_title_with_negative_phrase_is_rejected():
    assert _kept(_p(title="", company="Acme", description="Live sound engineer for touring concerts")) == []


# Dexter 5 / Miguel Y1
def test_module_docstring_describes_masking():
    from src.job_hunt import filter as filter_module
    assert "mask" in filter_module.__doc__.lower() and "veto_fields" in filter_module.__doc__


# --- the AI-and-automation track ---------------------------------------------

def test_ai_track_accepts_automation_titles():
    assert [p.track for p in _kept(_p(title="AI Automation Specialist (n8n)"))] == ["ai_automation"]


def test_ai_track_reads_titles_only_and_whole_words():
    assert _kept(_p(title="Backend Engineer", description="We use AI and LLM agents everywhere")) == []
    assert _kept(_p(title="Email Marketing Manager")) == []   # "ai" inside "email"
    assert _kept(_p(title="HTML Developer")) == []            # "ml" inside "html"


def test_ai_track_negative_keywords():
    assert _kept(_p(title="AI Sales Executive")) == []


def test_the_sources_track_is_tried_first():
    posting = _p(title="AI Audio Data Rater")
    assert assign_track(posting, CFG.tracks) == "audio"
    hinted = _p(title="AI Audio Data Rater", hint="ai_automation")
    assert assign_track(hinted, CFG.tracks) == "ai_automation"


# --- domains, recency, accounting --------------------------------------------

def test_blocked_domain_and_subdomains_are_dropped_but_lookalikes_are_not():
    assert is_blocked("https://learn4good.com/jobs/1", ["learn4good.com"])
    assert is_blocked("https://www.Learn4Good.com/jobs/1", ["learn4good.com"])
    assert not is_blocked("https://notlearn4good.com/jobs/1", ["learn4good.com"])


def test_recency_boundary():
    edge = _p(title="Sound Designer", posted_at=NOW - timedelta(days=CFG.recency_days))
    stale = _p(title="Sound Designer", posted_at=NOW - timedelta(days=CFG.recency_days, seconds=1))
    assert [p.title for p in _kept(edge, stale)] == ["Sound Designer"]


def test_counts_why_postings_were_dropped_and_keeps_undated_ones():
    result = filter_postings([
        _p(title="Sound Designer", url="https://learn4good.com/1"),
        _p(title="Frontend Engineer"),
        _p(title="Sound Designer", posted_at=NOW - timedelta(days=CFG.recency_days + 1)),
        _p(title="Sound Designer", posted_at=None),
        _p(title="Sound Designer"),
    ], CFG, now=NOW)
    assert len(result.kept) == 2 and result.undated == 1
    assert result.dropped == {"blocked_domain": 1, "keywords": 1, "older_than_recency": 1}


# --- Serper: the board's host is not the employer (Miguel I1) ----------------------------------------------------

def _serper_p(title, host="audio.dev", description="A short snippet."):
    return Posting(title=title, company=host, url=f"https://{host}/x", source=f"serper:{host}", description=description,
                   posted_at=NOW - timedelta(days=1), track_hint="audio")


@pytest.mark.parametrize("host", ["audio.dev", "audiogang.org", "soundlister.com", "theaudioprogrammer.com", "asoundeffect.com"])
def test_a_serper_host_with_audio_or_sound_in_it_does_not_pass_the_filter(host):
    assert _kept(_serper_p("Barista", host=host)) == []


def test_a_serper_result_still_passes_on_its_title_or_snippet():
    assert len(_kept(_serper_p("Sound Designer", host="dice.com"))) == 1
    assert len(_kept(_serper_p("Barista", host="dice.com", description="We need an audio programmer."))) == 1


def test_other_sources_still_match_on_the_company():
    assert len(_kept(_p(title="Barista", company="Audio Co"))) == 1

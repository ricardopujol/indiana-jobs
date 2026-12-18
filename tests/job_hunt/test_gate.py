from itertools import product

import pytest
from hypothesis import given, strategies as st

from src.job_hunt.gate import AUDIO_CRAFT, THIN_FLAG, decide, is_favorite, is_thin, posting_is_thin, quoted
from src.job_hunt.models import ARCHETYPES, SENIORITIES, ScoreResult

TEXT = ("Junior Sound Designer\nRemote worldwide\n"
        "You'll work in Unreal Engine 5. No prior Unreal experience needed. Wwise a plus.")


def _r(**over):
    base = dict(age_days=2, seniority="mid", seniority_quote="Junior Sound Designer", location="pass",
                location_quote="Remote worldwide", archetype="game_audio", unreal_focus=False,
                unreal_experience_required="unknown", unreal_quote="No prior Unreal experience needed",
                tools_hit=(), score=8, why="w")
    base.update(over)
    return ScoreResult(**base)


def _decide(result, text=TEXT, posted_at_known=True):
    return decide(result, text, posted_at_known=posted_at_known, none_cap=2)


# --- the junior rule, every archetype x seniority x Unreal case ----------------
# Oracle: the owner's table in the design doc, written out independently of gate.py.
UNREAL = [(False, "unknown"), (True, "none"), (True, "some"), (True, "major"), (True, "unknown")]


def _owner(archetype, seniority, focus, asked):
    if seniority not in ("intern", "entry"):
        return True
    if archetype not in ("game_audio", "sound_design", "composition"):
        return True                              # junior is fine in any other field
    return focus and asked in ("none", "some", "unknown")   # the Unreal exception ("unknown" kept with ⚠)


@pytest.mark.parametrize("archetype,seniority,unreal", list(product(ARCHETYPES, SENIORITIES, UNREAL)))
def test_junior_rule_table(archetype, seniority, unreal):
    focus, asked = unreal
    d = _decide(_r(archetype=archetype, seniority=seniority, unreal_focus=focus, unreal_experience_required=asked))
    assert d.kept is _owner(archetype, seniority, focus, asked)
    if d.kept and seniority in ("intern", "entry") and archetype in AUDIO_CRAFT and asked == "unknown":
        assert any("unclear" in f for f in d.flags)
    if not d.kept:
        assert "junior" in d.reason


def test_explicit_rows():
    assert not _decide(_r(seniority="entry", archetype="sound_design")).kept
    assert _decide(_r(seniority="entry", archetype="ai_automation")).kept
    assert _decide(_r(seniority="intern", archetype="game_audio", unreal_focus=True, unreal_experience_required="some")).kept
    assert not _decide(_r(seniority="entry", archetype="composition", unreal_focus=True, unreal_experience_required="major")).kept


# --- quotes: a gate fires only on a stated fact --------------------------------

def test_location_fail_with_a_real_quote_drops():
    d = _decide(_r(location="fail", location_quote="remote worldwide"))  # case and spacing don't matter
    assert not d.kept and d.reason == "location"


def _jsearch_917():
    from src.job_hunt.gate import posting_text
    from src.job_hunt.models import Posting

    return posting_text(Posting(title="Sound Designer", company="Acme Games", url="https://a.test/917", source="jsearch",
                                location="New York, New York, US", work_type="On-site",
                                description="Design sound for our next title. Wwise a plus."))


@pytest.mark.parametrize("quote", ["Work type: On-site", "Location: New York, New York, US", "New York, New York, US"])
def test_a_location_fail_quoted_from_the_structured_fields_drops(quote):
    """#917 (jsearch, 2026-11-11): the scorer quoted the "Work type: On-site" header it was shown; the gate's text
    must hold the same labelled lines, or the fail is kept as 'not quoted'."""
    d = _decide(_r(location="fail", location_quote=quote), text=_jsearch_917())
    assert not d.kept and d.reason == "location"


def test_an_empty_structured_field_adds_no_quotable_line():
    from src.job_hunt.gate import posting_text
    from src.job_hunt.models import Posting

    text = posting_text(Posting(title="T", company="C", url="https://a.test/1", source="greenhouse", description="d"))
    assert "Work type:" not in text and "Location:" not in text


def test_location_fail_without_a_real_quote_keeps_with_a_flag():
    d = _decide(_r(location="fail", location_quote="US only"))
    assert d.kept and any("location" in f for f in d.flags)


def test_junior_without_a_real_quote_keeps_with_a_flag():
    d = _decide(_r(seniority="entry", seniority_quote="entry level", archetype="game_audio"))
    assert d.kept and any("junior" in f for f in d.flags)


def test_unreal_exception_without_a_real_quote_keeps_with_a_flag():
    d = _decide(_r(seniority="entry", archetype="game_audio", unreal_focus=True,
                   unreal_experience_required="none", unreal_quote="no Unreal needed at all"))
    assert d.kept and any("Unreal" in f for f in d.flags)


@pytest.mark.parametrize("asked", ["major", "none", "some", "unknown"])
def test_an_unquoted_unreal_answer_never_drops_whatever_it_says(asked):
    """Dexter 5: only 'major' used to drop without a quote."""
    d = _decide(_r(seniority="entry", archetype="game_audio", unreal_focus=True,
                   unreal_experience_required=asked, unreal_quote="a sentence the posting never says"))
    assert d.kept and d.flags


def test_a_quoted_major_unreal_requirement_still_drops():
    d = _decide(_r(seniority="entry", archetype="game_audio", unreal_focus=True,
                   unreal_experience_required="major", unreal_quote="No prior Unreal experience needed"))
    assert not d.kept and "Unreal" in d.reason


def test_quoted_needs_a_non_empty_quote():
    assert not quoted("", TEXT) and not quoted("   ", TEXT) and quoted("REMOTE  worldwide", TEXT)


# --- flags, caps, favorites ----------------------------------------------------

def test_flag_location_unknown_seniority_and_missing_date_keep_with_flags():
    d = _decide(_r(location="flag", seniority="unknown", age_days=None), posted_at_known=False)
    assert d.kept and len(d.flags) == 3


def test_other_keeps_a_high_score_and_none_is_clamped_to_2():
    assert _decide(_r(archetype="other", score=9)).score == 9
    assert _decide(_r(archetype="none", score=9)).score == 2
    assert _decide(_r(archetype="none", score=1)).score == 1


def test_favorites_are_the_always_show_tools_or_composition():
    always = ["Wwise", "FMOD", "Unity", "composition"]
    assert is_favorite(_r(tools_hit=("wwise",)), always)
    assert is_favorite(_r(archetype="composition"), always)
    assert not is_favorite(_r(tools_hit=("Unreal",)), always)


# --- properties --------------------------------------------------------------

_results = st.builds(
    _r,
    archetype=st.sampled_from(ARCHETYPES), seniority=st.sampled_from(SENIORITIES),
    unreal_focus=st.booleans(), unreal_experience_required=st.sampled_from(["none", "some", "major", "unknown"]),
    score=st.integers(0, 10),
)


@given(_results)
def test_a_non_audio_archetype_is_never_dropped_for_seniority(result):
    if result.archetype not in AUDIO_CRAFT:
        assert _decide(result).kept  # location is "pass" in _r


@given(_results, st.text(max_size=40))
def test_nothing_is_dropped_on_a_quote_missing_from_the_posting(result, quote):
    text = "a posting that says nothing quotable"
    r = _r(**{**result.__dict__, "location": "fail", "location_quote": quote + "§", "seniority_quote": quote + "§"})
    assert _decide(r, text=text).kept


# --- thin text: scored on the title and flagged, never dropped for it ---------------------------------------------

def test_thin_text_adds_the_flag_and_keeps_the_score():
    d = decide(_r(), TEXT, posted_at_known=True, none_cap=2, thin_text=True)
    assert d.kept and d.score == 8 and THIN_FLAG in d.flags
    assert THIN_FLAG == "thin text: scored on the title, open the posting"


def test_full_text_has_no_thin_flag():
    assert THIN_FLAG not in _decide(_r()).flags


@pytest.mark.parametrize("text, limit, thin", [
    ("x" * 299, 300, True), ("x" * 300, 300, False), ("", 300, True), (None, 300, True),
    ("   " + "x" * 10 + "   ", 300, True), ("  " + "x" * 300 + "  ", 300, False), ("x", 0, False), ("", 0, False),
])
def test_is_thin_counts_stripped_characters_against_the_limit(text, limit, thin):
    assert is_thin(text, limit) is thin


def _posting(source, description):
    from src.job_hunt.models import Posting

    return Posting(title="Sound Designer", company="c", url="u", source=source, description=description)


def test_every_serper_posting_is_thin_whatever_its_length():
    """Dexter 10: a 400-character Google snippet is still a snippet."""
    assert posting_is_thin(_posting("serper:dice.com", "x" * 400), 300) is True
    assert posting_is_thin(_posting("serper:dice.com", "x" * 400), 0) is True


def test_other_sources_are_thin_by_length_only():
    assert posting_is_thin(_posting("greenhouse:riot", "x" * 400), 300) is False
    assert posting_is_thin(_posting("greenhouse:riot", "x" * 299), 300) is True
    assert posting_is_thin(_posting("greenhouse:riot", "x" * 5), 0) is False


# --- Upwork: the hourly rate floor (marked down, never hidden) -----------------------------------------------

def _up(result, *, floor=40.0, penalty=2, text=None, upwork=True):
    text = text if text is not None else f"Sound designer for an indie game. Pay: {result.pay_quote}. Remote worldwide."
    return decide(result, text, posted_at_known=True, none_cap=2, upwork=upwork, rate_floor=floor,
                  floor_penalty=penalty)


def _hourly(pay_max, quote=None, **over):
    quote = quote if quote is not None else f"${pay_max:g}/hr"
    base = dict(pay_type="hourly", pay_min=min(30, pay_max), pay_max=pay_max, pay_quote=quote)
    base.update(over)
    return _r(**base)


def _floor_flags(d):
    return [f for f in d.flags if f.startswith("below your rate floor")]


def test_an_hourly_gig_below_the_floor_loses_the_penalty_and_the_flag_shows_what_it_pays():
    d = _up(_hourly(35, quote="$25-$35/hr"))
    assert d.kept and d.score == 6 and d.floor_penalty == 2
    assert _floor_flags(d) == ['below your rate floor ($40/hr): the posting says "$25-$35/hr"']


@pytest.mark.parametrize("pay_max,marked", [(39.99, True), (40, False), (45, False), (0, True)])
def test_the_floor_is_strictly_below(pay_max, marked):
    d = _up(_r(pay_type="hourly", pay_min=0, pay_max=pay_max, pay_quote=f"${pay_max:g}/hr"))
    assert (d.score == 6) is marked and bool(_floor_flags(d)) is marked
    assert d.floor_penalty == (2 if marked else 0)


def test_the_floor_reads_the_maximum_not_the_minimum():
    assert _up(_hourly(45, quote="$30-$45/hr")).score == 8


def test_unknown_pay_is_flagged_but_never_marked_down():
    d = _up(_r(pay_type="unknown"), text="no pay here")
    assert d.score == 8 and "pay not stated" in d.flags
    d = _up(_r(pay_type="hourly", pay_min=None, pay_max=None, pay_quote="hourly rate"), text="an hourly rate")
    assert d.score == 8 and "pay not stated" in d.flags


def test_a_fixed_budget_is_ignored_whatever_it_is():
    d = _up(_r(pay_type="fixed", pay_min=5, pay_max=5, pay_quote="$5"), text="Fixed price $5")
    assert d.score == 8 and not any("pay" in f or "floor" in f for f in d.flags)


def test_the_penalty_cannot_take_the_score_below_zero_and_floor_penalty_is_what_was_taken():
    d = _up(_hourly(10, score=1), penalty=2)
    assert (d.score, d.floor_penalty) == (0, 1)
    assert _up(_hourly(10, score=0), penalty=2).score == 0


def test_a_zero_penalty_or_no_floor_changes_no_score():
    assert _up(_hourly(10), penalty=0).score == 8
    d = _up(_hourly(10), floor=None)
    assert d.score == 8 and not _floor_flags(d)
    assert _up(_hourly(10), floor=0.0).score == 8


def test_a_pay_quote_that_is_not_in_the_posting_marks_nothing_down():
    d = _up(_hourly(10, quote="$10/hr flat"), text="Sound designer wanted, $25/hr")
    assert d.score == 8 and "pay not quoted from the posting: kept, check it" in d.flags and not _floor_flags(d)


def test_the_pay_figure_itself_must_be_in_the_quote():
    """Dexter 2: the quote is in the posting, but the number the model used isn't in the quote."""
    text = "Pay: Hourly. Budget $45.00 - $60.00"
    d = _up(_r(pay_type="hourly", pay_min=None, pay_max=15, pay_quote="Hourly"), text=text)
    assert d.score == 8 and not _floor_flags(d) and d.flags       # no penalty, and it says why
    # the reverse: an invented high maximum can't cancel a real below-floor penalty either
    d = _up(_r(pay_type="hourly", pay_min=10, pay_max=90, pay_quote="$10-$15/hr"), text="Pay $10-$15/hr")
    assert d.score == 8 and not _floor_flags(d) and "pay figure not in the quoted words: kept, check it" in d.flags
    d = _up(_r(pay_type="hourly", pay_min=10, pay_max=15, pay_quote="$15/hr"), text="Pay $15/hr")
    assert d.score == 6


def test_dashes_spaces_and_quote_marks_do_not_break_the_quote_match():
    assert quoted("$15-25/hr", "Pay $15–25/hr")
    assert quoted("$15-25/hr", "Pay $15‐25/hr and more")
    assert quoted("“we’re hiring”", "Note: \"we're hiring\" now")
    assert quoted("$15 - 25/hr", "Pay $15 — 25/hr")   # an em dash with spaces around it
    d = _up(_hourly(25, quote="$15-25/hr"), text="Pay $15–25/hr, remote")
    assert d.score == 6 and _floor_flags(d)


@pytest.mark.parametrize("quote,pay_max", [
    ("₹1,500/hr", 1500), ("$3,000/month", 3000), ("€35/hr", 35), ("CA$30/hr", 30), ("$30/day", 30)])
def test_only_a_usd_hourly_figure_is_compared_with_the_floor(quote, pay_max):
    d = _up(_r(pay_type="hourly", pay_min=None, pay_max=pay_max, pay_quote=quote), text=f"Pay {quote}")
    assert d.score == 8 and not _floor_flags(d) and "pay not in USD/hr: check it" in d.flags


@pytest.mark.parametrize("quote", ["$20 per hour", "USD 20/hr", "20 USD hourly", "$20/hr", "US$20/hr", "$20 an hour"])
def test_the_usd_hourly_shapes_that_count(quote):
    d = _up(_r(pay_type="hourly", pay_min=None, pay_max=20, pay_quote=quote), text=quote)
    assert d.score == 6 and _floor_flags(d)


def test_an_open_ended_rate_compares_its_minimum_with_the_floor():
    below = _up(_r(pay_type="hourly", pay_min=30, pay_max=None, pay_quote="$30+/hr"), text="Pay $30+/hr")
    assert below.score == 6 and _floor_flags(below) and "pay not stated" not in below.flags
    ok = _up(_r(pay_type="hourly", pay_min=45, pay_max=None, pay_quote="$45+/hr"), text="Pay $45+/hr")
    assert ok.score == 8 and ok.flags == ()


def test_a_non_upwork_posting_is_never_touched_by_the_pay_rule():
    d = _up(_hourly(10), upwork=False)
    assert d.score == 8 and d.flags == () and d.floor_penalty == 0


def test_the_penalty_stacks_on_the_none_cap():
    d = _up(_hourly(10, archetype="none", score=9), penalty=1)
    assert d.score == 1


def test_a_dropped_posting_stays_dropped():
    assert not _up(_hourly(10, location="fail", location_quote="Remote worldwide")).kept


def test_a_page_that_is_not_a_job_posting_is_dropped_whatever_else_it_says():
    d = _decide(_r(is_job_posting=False, score=9))
    assert (d.kept, d.reason) == (False, "not a job posting")


def test_a_job_posting_is_the_default():
    assert _r().is_job_posting is True and _decide(_r()).kept



def test_a_quote_matches_with_or_without_accents():
    """Dexter R2-3: the scorer's quote rule (shared with the location judge) folds accents on both sides."""
    assert quoted("Montreal, QC", "Studio in Montréal, QC") and quoted("Montréal", "based in Montreal")
    assert not quoted("Toronto", "Studio in Montréal, QC")

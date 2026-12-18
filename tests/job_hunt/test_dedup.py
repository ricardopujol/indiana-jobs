from dataclasses import replace

import pytest
from hypothesis import HealthCheck, given, settings, strategies as st

from src.job_hunt.dedup import CtIndex, LabelledIndex, ct_key, dedup, keys_match, url_key
from src.job_hunt.models import Posting


def _p(url="", title="", company="", location="Not Specified"):
    return Posting(title=title, company=company, url=url, source="test", description="x", location=location)


# --- ported from automation/tests/test_dedup.py -------------------------------

def test_drops_exact_url_match_against_store():
    existing = {url_key("https://example.com/job/1")}
    batch = [_p("https://example.com/job/1", "A", "X"), _p("https://example.com/job/2", "B", "Y")]
    assert [p.url for p in dedup(batch, existing)] == ["https://example.com/job/2"]


def test_drops_url_with_only_tracking_param_difference():
    assert dedup([_p("https://example.com/job/1?utm_source=foo", "A", "X")], {url_key("https://example.com/job/1")}) == []


def test_within_batch_url_dedup():
    assert len(dedup([_p("https://example.com/job/1", "A", "X"), _p("https://example.com/job/1", "A", "X")])) == 1


def test_within_batch_company_title_dedup():
    batch = [_p("https://board-a.com/x", "Sound Designer", "Acme"), _p("https://board-b.com/y", "Sound Designer", "Acme")]
    assert len(dedup(batch)) == 1


def test_company_title_dedup_against_store():
    assert dedup([_p("https://board-b.com/y", "Sound Designer", "Acme")], (), {"acme|designer sound"}) == []


def test_empty_company_or_title_does_not_dedup():
    batch = [_p("https://a.com/1", "Sound Designer", ""), _p("https://a.com/2", "Sound Designer", "")]
    assert len(dedup(batch)) == 2


# --- new ----------------------------------------------------------------------

def test_title_word_order_and_punctuation_dont_matter():
    assert ct_key(_p(title="Sound Designer, Senior", company="ACME ")) == ct_key(_p(title="senior sound designer", company="Acme"))


def test_different_cities_stay_separate():
    assert ct_key(_p(title="Sound Designer (Munich)", company="A")) != ct_key(_p(title="Sound Designer (Berlin)", company="A"))


def test_same_title_in_different_cities_both_survive():
    """Dexter 1: one Greenhouse board, two openings, the city lives in the location field, not the title."""
    toronto = _p("https://boards.test/jobs/111", "Sound Designer", "Ubisoft", location="Toronto, Canada")
    montreal = _p("https://boards.test/jobs/222", "Sound Designer", "Ubisoft", location="Montréal, Canada")
    assert [p.url for p in dedup([toronto, montreal])] == [toronto.url, montreal.url]
    assert ct_key(toronto) != ct_key(montreal)


def test_location_spelling_accents_case_and_order_dont_split_one_opening():
    a = _p("https://a.test/1", "Sound Designer", "Ubisoft", location="Montréal, Canada")
    b = _p("https://b.test/2", "Sound Designer", "Ubisoft", location="canada, MONTREAL")
    assert ct_key(a) == ct_key(b) and len(dedup([a, b])) == 1


# --- R1: the same opening from two sources writes its location two ways ---------------------

def _same_opening(a_location, b_location):
    a = _p("https://custom-domain.test/ubisoft/111", "Sound Designer", "Ubisoft", location=a_location)
    b = _p("https://boards.greenhouse.io/ubisoft/jobs/111", "Sound Designer", "Ubisoft", location=b_location)
    return [p.url for p in dedup([a, b])]


@pytest.mark.parametrize("a,b", [
    ("Montréal, Québec, Canada", "Montréal, QC, CA"),            # Greenhouse vs JSearch
    ("Montréal, Québec, Canada", "Montreal, Canada"),
    ("Montréal, QC, CA", "Montreal, Canada"),
    ("Remote", "Remote - Canada"),                                # RemoteOK vs Lever
    ("Remote (Worldwide)", "Remote"),
    ("Remote (Anywhere in the World)", "Remote - Canada"),
    ("Not Specified", "Toronto"),                                 # the wildcard
    ("", "Toronto, ON, Canada"),
    ("San Francisco, California, United States", "San Francisco, CA, US"),
    ("  MONTRÉAL ,  canada ", "montreal, quebec"),
])
def test_one_opening_from_two_sources_is_one_posting(a, b):
    assert len(_same_opening(a, b)) == 1, (a, b)


@pytest.mark.parametrize("a,b", [
    ("Toronto, Canada", "Montréal, Canada"),                      # Dexter's round-1 counterexample
    ("Toronto, ON, CA", "Montréal, QC, CA"),
    ("London, ON, Canada", "London, United Kingdom"),
    ("Portland, OR", "Portland, ME"),
    ("Remote", "Montréal, QC"),                                   # a remote opening and an office one differ
])
def test_different_real_places_stay_separate(a, b):
    assert len(_same_opening(a, b)) == 2, (a, b)


def test_an_unspecified_location_is_a_wildcard_in_both_directions_and_over_many_cities():
    toronto = _p("https://a.test/1", "Sound Designer", "Ubisoft", location="Toronto")
    montreal = _p("https://a.test/2", "Sound Designer", "Ubisoft", location="Montréal")
    unknown = _p("https://a.test/3", "Sound Designer", "Ubisoft", location="Not Specified")
    assert [p.url for p in dedup([unknown, toronto, montreal])] == [unknown.url]
    assert [p.url for p in dedup([toronto, unknown])] == [toronto.url]
    assert [p.url for p in dedup([toronto, montreal, unknown])] == [toronto.url, montreal.url]
    other_title = _p("https://a.test/4", "Composer", "Ubisoft", location="Not Specified")
    assert len(dedup([toronto, other_title])) == 2          # the wildcard is per company + title set


def test_a_stored_unspecified_key_also_blocks_a_located_newcomer():
    stored = {ct_key(_p(title="Sound Designer", company="Ubisoft", location="Not Specified"))}
    assert dedup([_p("https://a.test/9", "Sound Designer", "Ubisoft", location="Toronto")], (), stored) == []


def test_matches_lists_the_stored_keys_a_posting_hits():
    toronto = ct_key(_p(title="Sound Designer", company="Ubisoft", location="Toronto, ON"))
    montreal = ct_key(_p(title="Sound Designer", company="Ubisoft", location="Montréal"))
    index = CtIndex([toronto, montreal])
    assert index.matches(ct_key(_p(title="Sound Designer", company="Ubisoft", location="Toronto, Canada"))) == [toronto]
    assert sorted(index.matches(ct_key(_p(title="Sound Designer", company="Ubisoft")))) == sorted([toronto, montreal])
    assert index.matches(ct_key(_p(title="Composer", company="Ubisoft"))) == []


def test_a_company_name_with_a_pipe_cannot_corrupt_the_key():
    a = ct_key(_p(title="Composer", company="A|B", location="Toronto"))
    b = ct_key(_p(title="Composer", company="A B", location="Montréal"))
    assert len(dedup([_p("u1", "Composer", "A|B", location="Toronto"), _p("u2", "Composer", "A B", location="Montréal")])) == 2
    assert a.count("|") == b.count("|")


def test_an_unspecified_location_adds_nothing_to_the_key():
    assert ct_key(_p(title="Composer", company="Acme", location="Not Specified")) == "acme|composer"
    assert ct_key(_p(title="Composer", company="Acme", location="")) == "acme|composer"


def test_posting_with_no_url_and_no_company_title_is_dropped():
    assert dedup([_p(title="Sound Designer")]) == []


_postings = st.lists(
    st.builds(
        _p,
        url=st.sampled_from(["", "https://a.test/1", "https://A.test/1/", "https://a.test/1?utm_source=x", "https://b.test/2"]),
        title=st.sampled_from(["", "Sound Designer", "designer, sound", "Composer", "Sound Designer (Berlin)"]),
        company=st.sampled_from(["", "Acme", "acme ", "Beta"]),
        location=st.sampled_from(["Not Specified", "", "Toronto, Canada", "Montréal, Canada", "montreal canada",
                                  "Montréal, QC, CA", "Remote", "Remote - Canada", "Toronto", "London, ON", "London, UK"]),
    ),
    max_size=12,
)


@settings(suppress_health_check=[HealthCheck.too_slow])   # the strategy is slow to build on a busy machine
@given(_postings)
def test_dedup_is_idempotent(batch):
    once = dedup(batch)
    assert dedup(once) == once


@settings(suppress_health_check=[HealthCheck.too_slow])   # the strategy is slow to build on a busy machine
@given(_postings)
def test_a_second_run_against_the_store_adds_nothing(batch):
    kept = dedup(batch)
    urls = {url_key(p.url) for p in kept} - {""}
    cts = {ct_key(p) for p in kept} - {""}
    assert dedup(batch, urls, cts) == []


@settings(suppress_health_check=[HealthCheck.too_slow])   # the strategy is slow to build on a busy machine
@given(_postings)
def test_kept_postings_share_no_key(batch):
    kept = dedup(batch)
    urls = [url_key(p.url) for p in kept if url_key(p.url)]
    cts = [ct_key(p) for p in kept if ct_key(p)]
    assert len(urls) == len(set(urls)) and len(cts) == len(set(cts))


@settings(suppress_health_check=[HealthCheck.too_slow])   # the strategy is slow to build on a busy machine
@given(_postings)
def test_no_two_kept_postings_match_each_other(batch):
    """With wildcards and subset-compatible regions, 'different keys' isn't enough: none may match."""
    cts = [ct_key(p) for p in dedup(batch) if ct_key(p)]
    for i, a in enumerate(cts):
        assert not any(keys_match(a, b) for b in cts[i + 1:])


# --- micro1: one marketplace company, a stable id per opening ----------------------------------------------------

def _m1(job_id, title="AI Trainer (Spanish)", source="micro1"):
    return Posting(title=title, company="micro1", url=f"https://jobs.micro1.ai/post/{job_id}", source=source,
                   description="x", location="Not Specified")


def test_micro1_openings_with_one_title_and_different_ids_are_all_kept():
    kept = dedup([_m1("A"), _m1("B"), _m1("C", title="Spanish AI Trainer")])
    assert [p.url[-1] for p in kept] == ["A", "B", "C"]


def test_a_micro1_repeat_is_still_dropped_by_its_url():
    assert dedup([_m1("A"), _m1("A")]) == [_m1("A")]
    assert dedup([_m1("A")], existing_url_keys=[url_key(_m1("A").url)]) == []


def test_micro1_postings_carry_no_company_title_key_so_nothing_else_collides_with_them():
    assert ct_key(_m1("A")) == ""
    other = _m1("A", source="tims")  # the same text from any other source keeps the company+title key
    assert ct_key(other) == "micro1|ai spanish trainer"
    assert dedup([_m1("A", source="tims"), _m1("B", source="tims")]) == [_m1("A", source="tims")]


def test_b_is_kept_on_a_later_run_when_a_is_already_stored():
    stored_ct = [ct_key(p) for p in [_m1("A")]]
    stored_url = [url_key(_m1("A").url)]
    assert dedup([_m1("A"), _m1("B")], stored_url, [k for k in stored_ct if k]) == [_m1("B")]


# --- Serper: company is the board's host, so the URL is the only key (Dexter 1 / Miguel B1) ------------------------

def _serper(url, title="Sound Designer - Remote | Work With Indies", host="workwithindies.com"):
    return Posting(title=title, company=host, url=url, source=f"serper:{host}", description="snippet")


def test_serper_has_no_ct_key():
    assert ct_key(_serper("https://workwithindies.com/careers/a")) == ""


def test_two_serper_postings_with_one_title_and_different_urls_are_both_kept():
    a, b = _serper("https://workwithindies.com/careers/sound-designer-4821"), _serper("https://workwithindies.com/careers/sound-designer-5230")
    assert dedup([a, b]) == [a, b]


def test_a_stored_serper_posting_does_not_block_another_with_the_same_title():
    stored_urls = {url_key("https://workwithindies.com/careers/sound-designer-4821")}
    b = _serper("https://workwithindies.com/careers/sound-designer-5230")
    assert dedup([b], stored_urls, {ct_key(_serper("https://workwithindies.com/careers/sound-designer-4821"))}) == [b]


def test_the_same_serper_url_is_still_a_duplicate():
    a = _serper("https://workwithindies.com/careers/sound-designer-4821?utm_source=google")
    assert dedup([a], {url_key("https://workwithindies.com/careers/sound-designer-4821")}) == []


def test_micro1_is_still_url_only():
    assert ct_key(Posting(title="T", company="micro1", url="u", source="micro1")) == ""


# --- Serper company+title keys and the narrower fallback -------------------------------------------------------------

def _sp(title, company, host, day="2026-11-09"):
    return Posting(title=title, company=company, url=f"https://{host}/{title}", source=f"serper:{host}",
                   track_hint="audio"), day


def test_a_serper_posting_with_a_company_gets_the_normal_key():
    p, day = _sp("Freelance Sound Designer", "Softgames", "startup.jobs")
    assert ct_key(p, day=day) == "softgames|designer freelance sound"


def test_a_fallback_key_matches_another_boards_copy_but_not_the_same_boards_second_opening_in_one_run():
    (a, day), (b, _) = _sp("Freelance Sound Designer", "gamejobs.co", "gamejobs.co"), _sp("Freelance Sound Designer", "hitmarker.net", "hitmarker.net")
    ka, kb = ct_key(a, day=day), ct_key(b, day=day)
    assert ka.startswith("~") and keys_match(ka, kb)
    assert not keys_match(ka, ka)                                   # one board's two openings in one run both stay
    assert len(dedup([a, b], day=day)) == 1 and len(dedup([a, replace(a, url="https://gamejobs.co/other")], day=day)) == 2


_GOTO = "https://www.google.com/goto?url=abc&gsessionid=xyz"


def test_a_fallback_key_matches_the_same_job_on_a_later_day_on_any_board():
    """The VPS DB, 2026-11-30: Serper links are google.com/goto redirects with a new session id every day, so the
    same board-only result came back daily as a new row, was scored again and shown again, labelled or not."""
    a, day = _sp("Experienced Sound Designer | Work With Indies", "workwithindies.com", "workwithindies.com")
    later = replace(a, url=_GOTO)
    stored, again = ct_key(a, day=day), ct_key(later, day="2026-11-27")
    assert keys_match(again, stored) and keys_match(stored, again)
    assert dedup([later], (), {stored}, day="2026-11-27") == []
    assert not keys_match(ct_key(replace(later, track_hint="ai"), day="2026-11-27"), stored)
    elsewhere, _ = _sp("Experienced Sound Designer", "hitmarker.net", "hitmarker.net")
    assert keys_match(ct_key(elsewhere, day="2026-11-27"), stored)


def test_a_job_on_two_boards_does_not_come_back_through_the_second_board():
    """Dexter 1 / Miguel B1: day 1 keeps board X's copy and drops board Y's, so only X's key is stored. Day 2 brings
    Y's copy alone: it is still the stored job."""
    (x, day), (y, _) = (_sp("Experienced Sound Designer", "workwithindies.com", "workwithindies.com"),
                        _sp("Experienced Sound Designer", "hitmarker.net", "hitmarker.net"))
    assert dedup([x, y], day=day) == [x]
    assert dedup([replace(y, url=_GOTO)], (), {ct_key(x, day=day)}, day="2026-11-10") == []


def test_a_second_run_the_same_day_with_a_new_goto_link_is_a_repeat():
    """Dexter 2: the stored key is identical (same day, same board), which keys_match keeps apart in one batch."""
    a, day = _sp("Experienced Sound Designer", "workwithindies.com", "workwithindies.com")
    assert dedup([replace(a, url=_GOTO)], (), {ct_key(a, day=day)}, day=day) == []


def test_a_labelled_fallback_job_is_found_on_a_later_day_on_any_board():
    a, day = _sp("Experienced Sound Designer | Work With Indies", "workwithindies.com", "workwithindies.com")
    index = LabelledIndex([(7, url_key(a.url), ct_key(a, day=day))])
    assert index.find(replace(a, url=_GOTO), day="2026-11-27") == 7
    assert index.find(replace(a, url=_GOTO), day=day) == 7                     # a rerun the same day
    elsewhere, _ = _sp("Experienced Sound Designer", "hitmarker.net", "hitmarker.net")
    assert index.find(replace(elsewhere, url=_GOTO), day="2026-11-27") == 7
    assert index.find(replace(a, url=_GOTO)) is None                           # no day: no fallback key


def test_a_company_name_starting_with_a_tilde_is_not_a_fallback_key():
    """Dexter r2-1: "~Studio" and "~Games" must not merge on their title alone."""
    a = Posting(title="Sound Designer", company="~Studio", url="https://a.test/1", source="greenhouse:x")
    b = replace(a, company="~Games", url="https://b.test/2")
    assert ct_key(a) == "studio|designer sound" and len(dedup([a, b])) == 2


def test_the_labelled_index_takes_a_fallback_key_with_no_host_part():
    """Dexter r2-3: the fallback branch of find, not the location check, lets a fallback key through."""
    index = LabelledIndex([(5, "", "~2026-11-26:audio|a b c")])
    p = Posting(title="A B C", company="x.test", url="https://www.google.com/goto?u=1", source="serper:x.test",
                track_hint="audio")
    assert index.find(p, day="2026-11-27") == 5


_fallback_keys = st.builds(
    lambda day, track, words, host: f"~2026-11-{day:02d}:{track}|{words}|@{host}",
    st.integers(1, 3), st.sampled_from(["audio", "ai"]), st.sampled_from(["a b c", "a b d"]),
    st.sampled_from(["x.test", "y.test"]))


@given(_fallback_keys, _fallback_keys)
def test_fallback_matching_is_symmetric_and_a_match_shares_the_index_bucket(a, b):
    """Miguel I4: CtIndex only finds what sits in the same bucket, so a match must imply the same bucket."""
    assert keys_match(a, b) == keys_match(b, a)
    if keys_match(a, b):
        assert CtIndex([b]).matches(a) == [b]


def test_the_fallback_needs_a_day_and_three_title_words_and_the_same_track():
    a, day = _sp("Freelance Sound Designer", "gamejobs.co", "gamejobs.co")
    assert ct_key(a) == "" and ct_key(_sp("Sound Designer", "gamejobs.co", "gamejobs.co")[0], day=day) == ""
    other = Posting(title=a.title, company="hitmarker.net", url="u", source="serper:hitmarker.net", track_hint="ai")
    assert not keys_match(ct_key(a, day=day), ct_key(other, day=day))


def test_a_fallback_title_ignores_the_board_s_site_tail():
    a, day = _sp("Freelance Sound Designer | startup.jobs", "startup.jobs", "startup.jobs")
    b, _ = _sp("Freelance Sound Designer", "gamejobs.co", "gamejobs.co")
    assert keys_match(ct_key(a, day=day), ct_key(b, day=day))

import math
from datetime import date, datetime, timedelta, timezone

from hypothesis import given, strategies as st

from src.job_hunt.config import JSearchCfg
from src.job_hunt.http import Response, build_url
from src.job_hunt.sources.jsearch import URL, fetch_jsearch, plan_queries, query_params
from tests.job_hunt.helpers import fetch_serving, fixture_text

SEARCH = URL.format(host="jsearch.p.rapidapi.com")
DAY = date(2026, 11, 7)
ONE = [("audio", "sound designer games")]
TWO = [("audio", "sound designer games"), ("ai_automation", "n8n automation")]


def _route(query, body="jsearch_sound_designer_games.json"):
    return (SEARCH, query_params(query), body)


def _run(queries, fetch, **kw):
    kw.setdefault("api_key", "k")
    kw.setdefault("requests_left", 10)
    return fetch_jsearch(kw.pop("cfg", JSearchCfg()), queries, fetch, day=DAY, **kw)


def test_parses_results_like_the_old_port_and_tags_the_track():
    res = _run(ONE, fetch_serving(_route("sound designer games")))
    first, second = res.postings
    assert first.url == "https://www.linkedin.com/jobs/view/4000000001"
    assert (first.company, first.source, first.track_hint) == ("Behaviour Interactive", "jsearch", "audio")
    assert (first.work_type, first.location) == ("On-site", "Montreal, QC, CA")
    assert first.posted_at == datetime(2026, 11, 6, 14, tzinfo=timezone.utc)
    assert (second.url, second.work_type, second.location) == ("https://www.google.com/search?q=junior+audio", "Remote", "US")
    assert (res.requests_made, res.stopped_reason) == (1, None)


def test_without_a_key_it_makes_no_calls():
    fetch = fetch_serving()
    res = _run(TWO, fetch, api_key=None)
    assert fetch.calls == [] and "JSEARCH_API_KEY" in res.stopped_reason


def test_stops_at_the_monthly_cap():
    fetch = fetch_serving(_route("sound designer games"), _route("n8n automation"))
    res = _run(TWO, fetch, requests_left=1)
    assert len(fetch.calls) == 1 and "cap" in res.stopped_reason


def test_quota_refusal_stops_without_retrying():
    fetch = fetch_serving(_route("sound designer games", Response(429, "{}")), _route("n8n automation", Response(429, "{}")))
    res = _run(TWO, fetch)
    assert len(fetch.calls) == 1 and res.postings == [] and "429" in res.stopped_reason


def test_zero_requests_left_header_stops_the_rest():
    body = Response(200, fixture_text("jsearch_sound_designer_games.json"), {"x-ratelimit-requests-remaining": "0"})
    fetch = fetch_serving(_route("sound designer games", body), _route("n8n automation", body))
    res = _run(TWO, fetch)
    assert len(fetch.calls) == 1 and "0 requests left" in res.stopped_reason


def test_daily_cap_limits_requests():
    queries = [("audio", f"q{i}") for i in range(5)]
    fetch = fetch_serving()
    _run(queries, fetch, cfg=JSearchCfg(daily_request_cap=2))
    assert len(fetch.calls) == 2


def test_a_listing_with_fields_of_the_wrong_type_costs_that_listing_only():
    """Dexter 2: job_city as an int used to raise out of the source."""
    body = Response(200, '{"data": [{"job_title": "Sound Designer", "employer_name": "A", "job_city": 123},'
                         ' {"job_title": 5, "employer_name": "B"},'
                         ' {"job_title": "Composer", "employer_name": "C", "job_apply_link": "https://c.test/1"}]}')
    res = _run(ONE, fetch_serving(_route("sound designer games", body)))
    assert [p.company for p in res.postings] == ["C"] and res.requests_made == 1


def test_the_result_object_can_be_shared_so_requests_survive_a_crash():
    from src.job_hunt.sources.jsearch import JSearchResult

    shared = JSearchResult()

    class Boom(Exception):
        pass

    def exploding_fetch(*a, **k):
        raise Boom()

    try:
        _run(ONE, exploding_fetch, result=shared)
    except Boom:
        pass
    assert shared.requests_made == 1  # counted before the request went out


def test_query_url_shape():
    assert build_url(SEARCH, query_params("sound designer games")) == (
        "https://jsearch.p.rapidapi.com/search?date_posted=week&num_pages=1&page=1&query=sound+designer+games"
    )


AUDIO6 = [("audio", f"a{i}") for i in range(6)]
AI6 = [("ai_automation", f"i{i}") for i in range(6)]


def _count(plan, track):
    return sum(1 for t, _ in plan if t == track)


def test_every_day_runs_three_audio_and_three_ai_queries():
    for d in range(14):
        plan = plan_queries(AUDIO6 + AI6, day=DAY + timedelta(days=d), daily_cap=6)
        assert (_count(plan, "audio"), _count(plan, "ai_automation"), len(plan)) == (3, 3, 6)


def test_over_two_days_every_query_runs_when_no_run_is_cut_short():
    """The plan covers the list; a 429/quota stop mid-run isn't modelled here (same as develop)."""
    queries = AUDIO6 + AI6
    seen = {q for d in range(2) for q in plan_queries(queries, day=DAY + timedelta(days=d), daily_cap=6)}
    assert seen == set(queries)


def test_an_odd_cap_gives_one_track_the_extra_and_the_extra_moves_by_day():
    per_day = []
    for d in range(2):
        plan = plan_queries(AUDIO6 + AI6, day=DAY + timedelta(days=d), daily_cap=5)
        per_day.append((_count(plan, "audio"), _count(plan, "ai_automation")))
    assert sorted(per_day[0]) == [2, 3] and per_day[0] != per_day[1]
    assert sum(a for a, _ in per_day) == 5 and sum(b for _, b in per_day) == 5


def test_a_cap_of_one_still_reaches_every_query_of_every_track():
    queries = AUDIO6 + AI6
    plans = [plan_queries(queries, day=DAY + timedelta(days=d), daily_cap=1) for d in range(12)]
    assert all(len(p) == 1 for p in plans)
    assert {q for p in plans for q in p} == set(queries)


def test_the_plan_interleaves_the_tracks_so_a_cut_run_hits_both():
    plan = plan_queries(AUDIO6 + AI6, day=DAY, daily_cap=6)
    assert [t for t, _ in plan] == ["audio", "ai_automation"] * 3


def test_a_cap_of_two_with_three_tracks_reaches_all_of_them():
    queries = AUDIO6 + AI6 + [("x", f"x{i}") for i in range(6)]
    plans = [plan_queries(queries, day=DAY + timedelta(days=d), daily_cap=2) for d in range(18)]
    assert {q for p in plans for q in p} == set(queries)


def test_a_track_with_fewer_queries_than_its_share_gives_the_spare_to_the_other():
    plan = plan_queries([("audio", "a0")] + AI6, day=DAY, daily_cap=6)
    assert (_count(plan, "audio"), _count(plan, "ai_automation")) == (1, 5)
    plan = plan_queries(AUDIO6 + [("ai_automation", "i0")], day=DAY, daily_cap=6)
    assert (_count(plan, "audio"), _count(plan, "ai_automation")) == (5, 1)


def test_a_single_track_behaves_as_before():
    queries = [("audio", f"q{i}") for i in range(5)]
    plan = plan_queries(queries, day=DAY, daily_cap=2)
    start = (DAY.toordinal() * 2) % 5
    assert plan == [queries[start], queries[(start + 1) % 5]]


def test_a_cap_of_zero_runs_nothing():
    assert plan_queries(AUDIO6 + AI6, day=DAY, daily_cap=0) == []


def test_a_cap_larger_than_all_queries_runs_each_once():
    plan = plan_queries(TWO, day=DAY, daily_cap=6)
    assert sorted(plan) == sorted(TWO)


@given(st.integers(1, 8), st.integers(1, 8), st.integers(0, 10), st.integers(0, 3000))
def test_plan_never_exceeds_cap_or_repeats_and_uses_what_exists(na, nb, cap, offset):
    queries = [("audio", f"a{i}") for i in range(na)] + [("ai_automation", f"i{i}") for i in range(nb)]
    plan = plan_queries(queries, day=date(2026, 1, 1) + timedelta(days=offset), daily_cap=cap)
    assert len(plan) == len(set(plan)) == min(cap, na + nb)
    assert set(plan) <= set(queries)


def _tracks(sizes):
    return [(f"t{n}", f"t{n}q{i}") for n, size in enumerate(sizes) for i in range(size)]


@given(st.lists(st.integers(1, 6), min_size=2, max_size=3), st.integers(1, 12), st.integers(0, 3000))
def test_every_query_of_every_track_runs_within_a_bounded_number_of_days(sizes, cap, offset):
    queries = _tracks(sizes)
    start = date(2026, 1, 1) + timedelta(days=offset)
    days = len(sizes) * max(sizes)  # every track gets >= 1 request per len(sizes) days
    seen = {q for d in range(days) for q in plan_queries(queries, day=start + timedelta(days=d), daily_cap=cap)}
    assert seen == set(queries)


@given(st.lists(st.integers(1, 6), min_size=2, max_size=3), st.integers(1, 12), st.integers(0, 3000))
def test_shares_differ_by_at_most_one_and_the_extra_rotates(sizes, cap, offset):
    queries = _tracks(sizes)
    k = len(sizes)
    start = date(2026, 1, 1) + timedelta(days=offset)
    plans = [plan_queries(queries, day=start + timedelta(days=d), daily_cap=cap) for d in range(k)]
    counts = [[_count(p, f"t{n}") for n in range(k)] for p in plans]
    if cap <= k * min(sizes):  # nobody is short of queries, so no spare hand-out
        assert all(max(c) - min(c) <= 1 and sum(c) == cap for c in counts)
        assert len({sum(c[n] for c in counts) for n in range(k)}) == 1  # extra visits each track equally


@given(st.integers(1, 20), st.integers(1, 10), st.integers(0, 3000))
def test_rotation_covers_every_query_within_a_few_days(n, daily, offset):
    queries = [("t", f"q{i}") for i in range(n)]
    start = date(2026, 1, 1) + timedelta(days=offset)
    days = math.ceil(n / daily)
    seen = {q for d in range(days) for q in plan_queries(queries, day=start + timedelta(days=d), daily_cap=daily)}
    assert seen == set(queries)

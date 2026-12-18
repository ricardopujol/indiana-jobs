import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.job_hunt.config import SerperCfg, Studio, load_config
from src.job_hunt.http import FetchError, FixtureFetch, Response
from src.job_hunt.sources.serper import SerperResult, fetch_serper, parse_serper_date, site_host
from tests.job_hunt.helpers import fixture_text

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 11, 7, 12, tzinfo=timezone.utc)
URL = "https://google.serper.dev/search"
SITES = ["site:workwithindies.com", "site:hitmarker.net", "site:reddit.com/r/gamedevclassifieds"]


def _cfg(**kw):
    kw.setdefault("enabled", True)
    kw.setdefault("sites", SITES)
    return SerperCfg(**kw)


def _serving(body=None, status=200):
    text = fixture_text("serper_search.json") if body is None else body
    return FixtureFetch({f"POST {URL}": Response(status, text)})


def _run(cfg, fetch, key="k"):
    return fetch_serper(cfg, fetch, api_key=key, now=NOW)


# --- dates -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("3 days ago", datetime(2026, 11, 4, 12, tzinfo=timezone.utc)),
    ("1 day ago", datetime(2026, 11, 6, 12, tzinfo=timezone.utc)),
    ("2 weeks ago", datetime(2026, 10, 24, 12, tzinfo=timezone.utc)),
    ("5 hours ago", datetime(2026, 11, 7, 7, tzinfo=timezone.utc)),
    ("30 minutes ago", datetime(2026, 11, 7, 11, 30, tzinfo=timezone.utc)),
    ("1 month ago", datetime(2026, 10, 7, 12, tzinfo=timezone.utc)),    # N x 30 + 1 days: past the 30-day window
    ("2 months ago", datetime(2026, 9, 7, 12, tzinfo=timezone.utc)),
    ("1 year ago", datetime(2025, 11, 6, 12, tzinfo=timezone.utc)),
    ("Nov 7, 2026", datetime(2026, 11, 7, tzinfo=timezone.utc)),     # today, earlier than now: fine
    ("Nov 3, 2026", datetime(2026, 11, 3, tzinfo=timezone.utc)),
    ("November 3, 2026", datetime(2026, 11, 3, tzinfo=timezone.utc)),
    ("Nov 03, 2026", datetime(2026, 11, 3, tzinfo=timezone.utc)),
    ("2026-11-03", datetime(2026, 11, 3, tzinfo=timezone.utc)),
    ("  3 Days Ago ", datetime(2026, 11, 4, 12, tzinfo=timezone.utc)),
])
def test_serper_dates_parse(text, expected):
    assert parse_serper_date(text, NOW) == expected


@pytest.mark.parametrize("text", [None, "", "yesterday-ish", "soon", "3 fortnights ago", 5, "Nov 99, 2026",
                                  "Dec 15, 2026", "2026-12-15", "9999 years ago", "2100 years ago"])
def test_unreadable_dates_are_none(text):
    assert parse_serper_date(text, NOW) is None


def test_site_host_drops_the_prefix_and_the_path():
    assert site_host("site:workwithindies.com") == "workwithindies.com"
    assert site_host("site:reddit.com/r/gamedevclassifieds") == "reddit.com"
    assert site_host("site:WWW.Ten.gg") == "ten.gg"


# --- the source --------------------------------------------------------------------------------------------------

def _body(*items):
    return json.dumps({"organic": list(items)})


def _item(title="Sound Designer", link="https://a.test/1", **extra):
    return {"title": title, "link": link, "snippet": "A snippet.", **extra}


def _notices(res):
    return " | ".join(res.notices)


def test_maps_results_to_postings():
    res = _run(_cfg(sites=SITES[:1]), _serving())
    first, second, third = res.postings
    assert len(res.postings) == 3  # the result without a link is skipped
    assert first.title == "Sound Designer - Remote | Work With Indies"
    assert first.url == "https://workwithindies.com/careers/sound-designer-4821"  # utm_source dropped
    assert first.description.startswith("Indie studio seeks a Sound Designer")
    assert (first.company, first.source, first.track_hint) == ("workwithindies.com", "serper:workwithindies.com", "audio")
    assert first.posted_at == datetime(2026, 11, 4, 12, tzinfo=timezone.utc)
    assert second.posted_at == datetime(2026, 11, 3, tzinfo=timezone.utc)
    assert (third.posted_at, third.location) == (None, "Toronto, ON")
    assert first.location == "Not Specified"


def test_the_request_is_a_keyed_json_post_with_the_site_query():
    fetch = _serving()
    cfg = _cfg(sites=SITES[:1])
    seen = {}
    real = fetch.__call__

    def spy(method, url, **kw):
        seen.update(method=method, url=url, **kw)
        return real(method, url, **kw)

    _run(cfg, spy)
    assert (seen["method"], seen["url"]) == ("POST", URL)
    assert seen["headers"] == {"X-API-KEY": "k", "Content-Type": "application/json"}
    assert seen["json_body"] == {"q": 'site:workwithindies.com "audio" OR "sound" OR "music" OR "composer"',
                                 "num": 10, "tbs": "qdr:m"}


def test_one_request_per_site_up_to_the_cap():
    fetch = _serving()
    res = _run(_cfg(max_queries_per_run=2), fetch)
    assert len(fetch.calls) == 2 and res.requests_made == 2
    assert "2 of 3" in _notices(res) and "max_queries_per_run" in _notices(res)


def test_the_requests_left_today_caps_the_run_and_says_so():
    fetch = _serving()
    res = fetch_serper(_cfg(), fetch, api_key="k", now=NOW, requests_left=1)
    assert len(fetch.calls) == 1 and "1 of 3" in _notices(res) and "daily" in _notices(res)


def test_no_requests_left_today_makes_no_calls():
    fetch = _serving()
    res = fetch_serper(_cfg(), fetch, api_key="k", now=NOW, requests_left=0)
    assert fetch.calls == [] and res.requests_made == 0 and "today" in _notices(res)


def test_a_zero_cap_makes_no_calls():
    fetch = _serving()
    res = _run(_cfg(max_queries_per_run=0), fetch)
    assert fetch.calls == [] and res.requests_made == 0 and "0 of 3" in _notices(res)


def test_no_key_means_no_calls_and_a_notice():
    fetch = _serving()
    res = _run(_cfg(), fetch, key=None)
    assert fetch.calls == [] and "SERPER_API_KEY" in _notices(res) and res.postings == []


def test_disabled_makes_no_calls():
    fetch = _serving()
    res = _run(_cfg(enabled=False), fetch)
    assert fetch.calls == [] and res.postings == []


@pytest.mark.parametrize("status", [401, 403, 429])
def test_a_refusal_stops_the_remaining_queries_and_says_how_far_it_got(status):
    fetch = _serving("{}", status)
    res = _run(_cfg(), fetch)
    assert len(fetch.calls) == 1 and res.failures == []
    note = _notices(res)
    assert f"HTTP {status}" in note and "after 1 of 3" in note and "2 were not queried" in note


def test_a_credits_exhausted_body_stops_the_remaining_queries():
    fetch = _serving('{"message":"Not enough credits","statusCode":400}', 400)
    res = _run(_cfg(), fetch)
    assert len(fetch.calls) == 1 and "credits" in _notices(res)


def test_a_refusal_keeps_the_earlier_cap_notice():
    """Miguel N1: the 'only N of M' notice used to be overwritten by the refusal."""
    res = _run(_cfg(max_queries_per_run=2), _serving("{}", 429))
    assert "max_queries_per_run" in _notices(res) and "HTTP 429" in _notices(res)


def test_another_http_error_is_a_failure_and_the_next_site_still_runs():
    calls = []

    def fetch(method, url, **kw):
        calls.append(kw["json_body"]["q"])
        return Response(500, "boom") if len(calls) == 1 else Response(200, fixture_text("serper_search.json"))

    res = _run(_cfg(sites=SITES[:2]), fetch)
    assert len(calls) == 2 and len(res.postings) == 3 and res.failures == ["HTTP 500"]


def test_a_network_failure_is_a_failure_not_a_crash():
    def fetch(method, url, **kw):
        raise FetchError("timeout")

    res = _run(_cfg(sites=SITES[:1]), fetch)
    assert res.failures == ["network error"] and res.postings == []


@pytest.mark.parametrize("body, failures", [
    ("not json", ["invalid JSON"]),
    ("[]", []),
    ('{"organic": "x"}', []),
    ('{"organic": [5, {"title": 7, "link": "https://a.test/1"}]}', []),
])
def test_bad_json_and_odd_shapes_cost_that_site_only(body, failures):
    res = _run(_cfg(sites=SITES[:1]), _serving(body))
    assert res.postings == [] and res.failures == failures


def test_the_failure_summary_counts_by_reason():
    res = SerperResult(requests_made=50, failures=["HTTP 500", "network error", "HTTP 500"])
    assert res.failure_summary() == "3 of 50 searches failed (HTTP 500 ×2, network error ×1)"
    assert SerperResult().failure_summary() == ""


def test_a_result_with_fields_of_the_wrong_type_costs_that_result_only():
    body = _body({"title": "Sound Designer", "link": "https://a.test/1", "snippet": 5, "date": 7},
                 {"title": "Composer", "link": "https://a.test/2", "snippet": "Score it.", "location": {"x": 1}})
    res = _run(_cfg(sites=SITES[:1]), _serving(body))
    assert [p.title for p in res.postings] == ["Sound Designer", "Composer"]
    assert res.postings[0].description == "" and res.postings[0].posted_at is None
    assert res.postings[1].location == "Not Specified"


def test_the_result_object_can_be_shared_so_requests_survive_a_crash():
    shared = SerperResult()

    def boom(*a, **k):
        raise KeyError("x")

    with pytest.raises(KeyError):
        fetch_serper(_cfg(), boom, api_key="k", now=NOW, result=shared)
    assert shared.requests_made == 1


# --- results other sources already cover (Dexter 2) ---------------------------------------------------------------

STUDIOS = [Studio(name="Riot Games", ats="greenhouse", slug="riotgames"), Studio(name="Kabam", ats="lever", slug="kabam"),
           Studio(name="ElevenLabs", ats="ashby", slug="elevenlabs"),
           Studio(name="Devoted", ats="workable", slug="devoted-studios-1")]


def _covered_run(*links, feed_hosts=("remoteok.com", "weworkremotely.com")):
    body = _body(*[_item(f"Audio {i}", link) for i, link in enumerate(links)])
    return fetch_serper(_cfg(sites=SITES[:1]), _serving(body), api_key="k", now=NOW, studios=STUDIOS,
                        feed_hosts=feed_hosts)


@pytest.mark.parametrize("link", [
    "https://boards.greenhouse.io/riotgames/jobs/9000001",
    "https://job-boards.greenhouse.io/RiotGames/jobs/9000001",
    "https://jobs.lever.co/kabam/b1f0c0de",
    "https://jobs.ashbyhq.com/elevenlabs/7d1c0000",
    "https://apply.workable.com/devoted-studios-1/j/AB12CD34EF",
    "https://weworkremotely.com/remote-jobs/acme-ai-junior-automation-engineer",
    "https://www.weworkremotely.com/remote-jobs/x",
    "https://remoteok.com/remote-jobs/remote-junior-ai-2000001",
])
def test_a_result_on_a_board_the_engine_already_reads_is_dropped_as_covered(link):
    res = _covered_run(link)
    assert res.postings == [] and res.covered == 1


@pytest.mark.parametrize("link, company", [
    ("https://boards.greenhouse.io/acme-games/jobs/1", "Acme Games"),
    ("https://jobs.lever.co/pixel_forge/abc", "Pixel Forge"),
    ("https://jobs.ashbyhq.com/newstudio/abc", "Newstudio"),
    ("https://apply.workable.com/indie-co/j/ABC", "Indie Co"),
])
def test_a_result_on_an_ats_board_not_in_studios_is_kept_with_the_slug_as_company(link, company):
    res = _covered_run(link)
    assert [p.company for p in res.postings] == [company] and res.covered == 0
    assert res.postings[0].source == "serper:workwithindies.com"


def test_a_workable_aggregator_page_is_kept_with_the_host_as_company():
    res = _covered_run("https://jobs.workable.com/view/abc123/audio-designer-in-toronto-at-some-co")
    assert [p.company for p in res.postings] == ["workwithindies.com"] and res.covered == 0


def test_an_ats_board_with_no_slug_in_the_path_is_kept():
    res = _covered_run("https://boards.greenhouse.io/")
    assert len(res.postings) == 1 and res.covered == 0


# --- listing and category pages (Dexter 3) -------------------------------------------------------------------------

@pytest.mark.parametrize("title, link", [
    ("12 Sound Designer jobs in Toronto, ON", "https://ca.example.test/abc"),
    ("1,234 Audio jobs", "https://example.test/a"),
    ("Sound Designer Jobs in Toronto, ON | Built In", "https://builtin.com/jobs/toronto/sound-designer"),
    ("Audio Jobs near Montreal", "https://example.test/a"),
    ("Highdive Careers & Jobs: 9 open roles", "https://example.test/highdive"),
    ("Acme Careers and Jobs", "https://example.test/acme"),
    ("Careers & Jobs | Acme", "https://example.test/acme2"),
    ("Acme: 12 open positions", "https://example.test/acme3"),
    ("1 open role at Acme", "https://example.test/acme4"),
    ("Jobs at Highdive", "https://example.test/hd"),
    ("Jobs at Highdive | Built In", "https://example.test/hd2"),
    ("Sound Designer", "https://example.test/search?q=sound+designer"),
    ("Sound Designer", "https://example.test/jobs/search/sound-designer"),
    ("Sound Designer", "https://example.test/category/audio"),
    ("Sound Designer", "https://example.test/categories/audio"),
    ("Sound Designer", "https://example.test/tag/audio"),
    ("Sound Designer", "https://example.test/browse/audio"),
    ("Sound Designer", "https://example.test/sound-designer-jobs"),
    ("Sound Designer", "https://example.test/jobs-in-toronto"),
])
def test_listing_and_category_pages_are_dropped_and_counted(title, link):
    res = fetch_serper(_cfg(sites=SITES[:1]), _serving(_body(_item(title, link))), api_key="k", now=NOW)
    assert res.postings == [] and res.listing_pages == 1


@pytest.mark.parametrize("title, link", [
    ("Sound Designer", "https://example.test/careers/sound-designer-4821"),
    ("Sound Designer - Remote | Work With Indies", "https://workwithindies.com/careers/sound-designer-4821"),
    ("3D Audio Programmer", "https://example.test/careers/3d-audio"),
    ("Audio Job in Montreal", "https://example.test/careers/audio-job-montreal"),
    ("Technical Sound Designer", "https://www.reddit.com/r/gamedevclassifieds/comments/abc/hiring_sound_designer/"),
    ("Composer", "https://example.test/jobs/12345"),
    ("Sound Designer", "https://www.ubisoft.com/en-us/company/careers/search/744000095957024-senior-technical-sound-designer-m-f-nb-beyond-good-evil-2-montpellier"),
    ("Voice Designer - Far Cry", "https://montreal.ubisoft.com/en/jobs/voice-designer-far-cry/"),
    ("Sound Designer", "https://example.test/jobs/743999-sound-designer"),
    ("Sound Designer", "https://example.test/category/98765-sound-designer"),
    ("Audio Designer", "https://example.test/remote-jobs/audio-designer-123"),
    ("Sound Designer", "https://example.test/careers/highdive-sound-designer"),
    ("Jobs Coordinator, Audio Team", "https://example.test/careers/jobs-coordinator-7"),
    ("Sound Designer (open role)", "https://example.test/careers/sd-open-role"),
    ("Junior Sound Designer (2 open positions)", "https://example.test/careers/jsd-77"),
    ("Audio Designer - 3 open roles", "https://example.test/careers/ad-3"),
    ("Sound Designer – 2 open jobs", "https://example.test/careers/sd-2"),
    ("Technical Sound Designer at Jobs Games", "https://gamejobs.co/technical-sound-designer-jobs-games"),
])
def test_real_postings_are_kept(title, link):
    res = fetch_serper(_cfg(sites=SITES[:1]), _serving(_body(_item(title, link))), api_key="k", now=NOW)
    assert len(res.postings) == 1 and res.listing_pages == 0


# --- config ------------------------------------------------------------------------------------------------------

def test_defaults_are_safe_and_match_the_brief():
    cfg = SerperCfg()
    assert (cfg.enabled, cfg.url, cfg.tbs, cfg.num, cfg.track, cfg.max_queries_per_run) == (
        False, URL, "qdr:m", 10, "audio", 50)
    assert cfg.daily_query_cap is None  # None means "as many as there are sites"


def test_the_example_config_lists_the_old_sites_in_order_minus_the_dead_one():
    cfg = load_config(ROOT / "config" / "job_hunt" / "hunt.example.yaml", root=ROOT).serper
    assert cfg.enabled and len(cfg.sites) == 49 and len(set(cfg.sites)) == 49
    assert cfg.sites[0] == "site:airwiggles.com/c/opportunities" and cfg.sites[-1] == "site:jobs.christran.gg"
    assert "site:hitmarker.net" in cfg.sites
    assert not any("canadiananimationresources" in s for s in cfg.sites)   # only returned category pages: 1 credit a day for nothing
    assert cfg.max_queries_per_run >= len(cfg.sites)           # the cap must not cut the last site
    assert cfg.query_suffix == '"audio" OR "sound" OR "music" OR "composer"'


def test_the_fixture_config_has_the_same_serper_keys_as_the_shipped_one_except_enabled():
    shipped = load_config(ROOT / "config" / "job_hunt" / "hunt.example.yaml", root=ROOT).serper.model_dump()
    fixture = load_config(ROOT / "tests" / "fixtures" / "job_hunt" / "hunt.yaml", root=ROOT).serper.model_dump()
    assert fixture["enabled"] is False
    assert {k: v for k, v in shipped.items() if k != "enabled"} == {k: v for k, v in fixture.items() if k != "enabled"}


def test_an_unknown_serper_track_is_refused():
    cfg = load_config(ROOT / "config" / "job_hunt" / "hunt.example.yaml", root=ROOT)
    with pytest.raises(ValueError, match="serper"):
        type(cfg).model_validate({**cfg.model_dump(), "serper": {**cfg.serper.model_dump(), "track": "nope"}})


def test_one_month_ago_falls_outside_the_recency_window():
    """Dexter 7: Google's "1 month ago" means 30 to 59 days; it must not sit on the 30-day cut and be kept."""
    from src.job_hunt.filter import filter_postings
    from src.job_hunt.models import Posting

    cfg = load_config(ROOT / "config" / "job_hunt" / "hunt.example.yaml", root=ROOT)
    p = Posting(title="Sound Designer", company="x", url="https://x.test/1", source="serper:x",
                posted_at=parse_serper_date("1 month ago", NOW), track_hint="audio")
    result = filter_postings([p], cfg, now=NOW)
    assert result.kept == [] and result.dropped == {"older_than_recency": 1}


def test_a_crazy_date_costs_that_field_only():
    body = json.dumps({"organic": [{"title": "Sound Designer", "link": "https://a.test/1", "date": "9999 years ago"},
                                   {"title": "Composer", "link": "https://a.test/2", "date": "Dec 15, 2026"}]})
    res = _run(_cfg(sites=SITES[:1]), _serving(body))
    assert [(p.title, p.posted_at) for p in res.postings] == [("Sound Designer", None), ("Composer", None)]


def test_the_callback_runs_once_per_search_before_it_is_sent():
    order = []

    def fetch(method, url, **kw):
        order.append("fetch")
        return Response(200, "{}")

    fetch_serper(_cfg(), fetch, api_key="k", now=NOW, on_request=lambda: order.append("count"))
    assert order == ["count", "fetch"] * 3


# --- the real company, read from the title (2026-11-08) ----------------------------------------------------------

def _one(title, site, link="https://a.test/1"):
    res = fetch_serper(_cfg(sites=[site]), _serving(_body(_item(title, link))), api_key="k", now=NOW)
    assert len(res.postings) == 1
    return res.postings[0]


@pytest.mark.parametrize("site, title, want_title, want_company", [
    ("site:workwithindies.com", "Up One Games is hiring a Technical Sound Designer (Unity)",
     "Technical Sound Designer (Unity)", "Up One Games"),
    ("site:workwithindies.com", "Mad Hat is hiring an Audio Engineer", "Audio Engineer", "Mad Hat"),
    ("site:gamejobs.co", "Sound Designer at Aristocrat", "Sound Designer", "Aristocrat"),
    ("site:gamejobs.co", "Wwise Audio Engineer at Crytivo", "Wwise Audio Engineer", "Crytivo"),
    ("site:skillshot.pl", "Sound Designer - PARASIGHT", "Sound Designer", "PARASIGHT"),
    ("site:hitmarker.net", "Audio Artist – EA SPORTS FC - Electronic Arts", "Audio Artist – EA SPORTS FC",
     "Electronic Arts"),
])
def test_the_company_and_title_are_read_from_a_known_board_shape(site, title, want_title, want_company):
    p = _one(title, site)
    assert (p.title, p.company) == (want_title, want_company)
    assert p.source == f"serper:{site_host(site)}"          # the host stays as the source


@pytest.mark.parametrize("site, title", [
    ("site:workwithindies.com", "Sound Designer - Remote | Work With Indies"),   # not the "is hiring" shape
    ("site:gamejobs.co", "Sound Designer"),
    ("site:hitmarker.net", "Sound Designer"),
    ("site:hitmarker.net", "Sound Designer -"),
    ("site:reddit.com/r/gamedevclassifieds", "Composer at Acme"),                # free text: the host stays
    ("site:startup.jobs", "Sound Designer at our studio in Berlin"),             # "our studio" is no company
    ("site:startup.jobs", "Audio Designer - Sound Studio"),                      # both sides hold a role word
])
def test_the_host_stays_when_no_shape_fits(site, title):
    p = _one(title, site)
    assert (p.title, p.company) == (title, site_host(site))


def test_a_derived_company_gives_serper_a_company_title_key_so_boards_dedup():
    from src.job_hunt.dedup import ct_key, dedup
    a = _one("Sound Designer at Aristocrat", "site:gamejobs.co", "https://gamejobs.co/a")
    b = _one("Sound Designer at Aristocrat", "site:startup.jobs", "https://startup.jobs/b")
    assert a.company == "Aristocrat" and ct_key(a) == "aristocrat|designer sound"
    assert len(dedup([a, b])) == 1                            # the same opening on two boards is one


@pytest.mark.parametrize("site, title, want_title, want_company", [
    ("site:startup.jobs", "Freelance Sound Designer at Softgames | startup.jobs", "Freelance Sound Designer", "Softgames"),
    ("site:startup.jobs", "Softgames is hiring a Freelance Sound Designer", "Freelance Sound Designer", "Softgames"),
    ("site:startup.jobs", "Freelance Sound Designer - Softgames", "Freelance Sound Designer", "Softgames"),
    ("site:startup.jobs", "Softgames - Freelance Sound Designer", "Freelance Sound Designer", "Softgames"),
])
def test_any_board_gets_the_generic_company_shapes(site, title, want_title, want_company):
    p = _one(title, site)
    assert (p.title, p.company) == (want_title, want_company)


@pytest.mark.parametrize("title, link", [
    ("[FOR HIRE] Composer and sound designer", "https://www.reddit.com/r/gamedevclassifieds/comments/1/x"),
    ("Jobs — Producer (69 vacancies) November 2026", "https://ingamejob.com/jobs/producer"),
    ("Vevo Jobs (November 2026)", "https://startup.jobs/companies/vevo"),
    ("Report on 808 Remote Roles", "https://jobs.christran.gg/report"),
    ("Videos & Audio - Some Game", "https://www.indiedb.com/games/some-game/videos"),
    ("Changing sound levels in Some Game", "https://www.ubisoft.com/en-us/help/some-game/article/1"),
    ("How to design game sound", "https://www.asoundeffect.com/game-audio-article/"),
    ("Boston", "https://gamedevmap.com/boston"),
    ("A talk on audio", "https://audio.dev/talks/x"),
])
def test_non_job_pages_are_dropped_before_scoring(title, link):
    from src.job_hunt.sources.serper import is_non_job_page
    assert is_non_job_page(title, link)


@pytest.mark.parametrize("title, link", [
    ("Audio Designer - 3 open roles", "https://gamejobs.co/audio-designer-at-x-123"),
    ("[HIRING] Composer for an indie game", "https://www.reddit.com/r/gamedevclassifieds/comments/1/x"),
    ("Sound Designer", "https://gamedevmap.com/jobs/sound-designer-123"),
    ("Jobs and careers at the studio of sound", "https://www.ubisoft.com/en-us/company/careers/x"),
    ("Senior Audio Programmer at Acme", "https://startup.jobs/senior-audio-programmer-acme-1234"),
])
def test_real_postings_with_similar_words_stay(title, link):
    from src.job_hunt.sources.serper import is_non_job_page
    assert not is_non_job_page(title, link)


# --- a derived company has to look like a company ------------------------------------------------------------------

@pytest.mark.parametrize("site, title", [
    ("site:hitmarker.net", "Senior Technical Sound Designer – EA SPORTS FC - Electronic ..."),
    ("site:hitmarker.net", "Senior Technical Sound Designer – EA SPORTS FC - Electronic…"),
    ("site:gamejobs.co", "Senior Technical Sound Designer at Aristocrat Gami..."),
    ("site:skillshot.pl", "Audio Lead - Remote"),
    ("site:hitmarker.net", "Audio Lead - Hybrid"),
    ("site:hitmarker.net", "Audio Lead - Onsite"),
    ("site:skillshot.pl", "Audio Programmer - Warsaw"),
    ("site:hitmarker.net", "Sound Designer - Canada"),
    ("site:gamejobs.co", "Sound Designer at Remote"),
    ("site:gamejobs.co", "Sound Designer at One Two Three Four Five Six Seven"),     # more than 6 words
])
def test_a_derived_company_that_is_truncated_a_place_a_work_mode_or_too_long_keeps_the_host(site, title):
    p = _one(title, site)
    assert (p.title, p.company) == (title, site_host(site))


@pytest.mark.parametrize("title, company", [
    ("Sound Designer at Aristocrat in Las Vegas", "Aristocrat"),
    ("Sound Designer at Crytivo in Toronto, ON", "Crytivo"),
    ("Sound Designer at Studio in the Sky", "Studio in the Sky"),     # not a place: left alone
    ("Sound Designer at Six Words Make A Studio Name", "Six Words Make A Studio Name"),   # exactly 6 words
])
def test_an_in_place_suffix_is_stripped_from_a_derived_company(title, company):
    assert _one(title, "site:gamejobs.co").company == company

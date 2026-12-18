from datetime import datetime, timezone

import anthropic
import httpx
import pytest

from src.job_hunt.http import FetchError, FixtureFetch, Response
from src.job_hunt.location_judge import LocationJudge
from src.job_hunt.models import Posting, ScoreResult
from src.job_hunt.page_check import (
    REGION_FLAG, BrowserPage, PageItem, PageVerdict, check_page, check_postings, main_text, record_verdict,
)
from src.job_hunt.spend import SpendStopped
from src.job_hunt.store import Store
from tests.job_hunt.helpers import FIXTURES

JOB = "https://gamejobs.co/Sound-Designer-at-Aristocrat-3813"
APPLY = "https://track.example-recruit.com/go/1"
CAREERS = "https://careers.aristocrat.com/job/123"
PAGES = FIXTURES / "location_check"
NOW = datetime(2026, 11, 11, 12, tzinfo=timezone.utc)
FILLER = ("You will design and implement sound effects for our games, work with the audio director and the "
          "composers, and own the mix of each level from the first pass to ship. ") * 4


def _fixture(name):
    return (PAGES / name).read_text(encoding="utf-8")


def _page(body, apply=None):
    link = f'<a class="btn" href="{apply}">Apply now</a>' if apply else ""
    return Response(200, f"<html><body><nav>menu</nav><main>{body}{link}</main></body></html>")


def _fetch(routes):
    return FixtureFetch({f"GET {u}": r for u, r in routes.items()})


class FakeClient:
    """Answers like Haiku would, from what is in the prompt: the plumbing is under test, not the model."""

    def __init__(self, rules):
        self.rules, self.prompts = rules, []

    def call_json(self, prompt, system, max_tokens=0, temperature=None, label=""):
        self.prompts.append(prompt)
        for needle, answer in self.rules:
            if needle in prompt:
                return answer
        return {"verdict": "unclear", "reason": "no location on the page"}


RULES = [
    ("Warsaw studio", {"verdict": "wrong", "quote": "working primarily from the Warsaw studio", "reason": "Poland"}),
    ("Remote (USA)", {"verdict": "wrong", "quote": "Remote (USA) 🌎 Remote (Europe)", "reason": "US or Europe"}),
    ("San Mateo", {"verdict": "wrong", "quote": "San Mateo, California, United States", "reason": "California"}),
    ("Montréal studio", {"verdict": "ok", "quote": "3 days a week at our Montréal studio", "reason": "hybrid MTL"}),
    ("Vancouver studio", {"verdict": "ok", "quote": "3 days a week at our Vancouver studio", "reason": "hybrid, home"}),
    ("North America", {"verdict": "ok", "quote": "Remote, North America", "remote_region_unstated": True}),
]


def _judge(rules=RULES):
    client = FakeClient(rules)
    return LocationJudge(client, system_prompt="rules"), client


class FakeBrowser:
    def __init__(self, pages=None, unavailable=None):
        self.pages, self.unavailable, self.reads = pages or {}, unavailable, []

    def read(self, url):
        self.reads.append(url)
        return None if self.unavailable else self.pages.get(url)


# --- dead postings (unchanged rules) ---

def test_a_404_or_410_is_dead_but_a_bot_wall_is_not():
    assert check_page(_fetch({JOB: Response(404, "")}), JOB, check_location=False).status == "dead"
    assert check_page(_fetch({JOB: Response(410, "")}), JOB, check_location=False).status == "dead"
    assert check_page(_fetch({JOB: Response(403, "")}), JOB, check_location=False).status == "ok"
    assert check_page(FixtureFetch({}), JOB, check_location=False).status == "dead"   # fixtures answer 404


def test_expired_text_is_dead_with_a_quote():
    for text in ("This job has expired", "Sorry, this position has been filled.", "No longer accepting applications",
                 "Job not found", "This posting is closed", "The role is no longer available"):
        v = check_page(_fetch({JOB: _page(text)}), JOB, check_location=False)
        assert v.status == "dead" and v.gate_reason.startswith("dead posting: "), text


def test_a_redirect_to_a_home_or_list_page_is_dead_but_a_canonical_redirect_is_not():
    home = Response(200, "<p>Find your next job</p>", url="https://www.jobleads.com/us")
    assert check_page(_fetch({"https://www.jobleads.com/us/job/ai-audio-analyst-123": home}),
                      "https://www.jobleads.com/us/job/ai-audio-analyst-123", check_location=False).status == "dead"
    moved = Response(200, "<p>Sound Designer at Acme</p>", url="https://gamejobs.co/sound-designer-at-acme-1")
    assert check_page(_fetch({JOB: moved}), JOB, check_location=False).status == "ok"


def test_a_dead_apply_link_makes_the_posting_dead():
    page = _page("Sound Designer", apply=APPLY)
    assert check_page(_fetch({JOB: page, APPLY: Response(404, "")}), JOB, check_location=False).status == "dead"

    class DnsDown(FixtureFetch):
        def __call__(self, method, url, **kw):
            if url == APPLY:
                raise FetchError(f"GET {url}: <urlopen error [Errno -2] Name or service not known>")
            return super().__call__(method, url, **kw)

    v = check_page(DnsDown({f"GET {JOB}": page}), JOB, check_location=False)
    assert v.status == "dead" and "Apply link" in v.reason


def test_a_timeout_on_the_apply_link_is_not_dead():
    class Slow(FixtureFetch):
        def __call__(self, method, url, **kw):
            if url == APPLY:
                raise FetchError(f"GET {url}: timed out")
            return super().__call__(method, url, **kw)

    assert check_page(Slow({f"GET {JOB}": _page("Sound Designer", apply=APPLY)}), JOB, check_location=False).status == "ok"


def test_private_and_local_hosts_are_never_fetched():
    fetch, browser = FixtureFetch({}), FakeBrowser()
    for url in ("http://localhost/x", "http://127.0.0.1/x", "http://10.0.0.5/x", "ftp://example.com/x"):
        assert check_page(fetch, url, check_location=True, judge=_judge()[0], browser=browser).status == "ok"
    assert fetch.calls == [] and browser.reads == []


# --- the page text the judge reads ---

def test_main_text_drops_the_menu_footer_and_related_jobs_and_keeps_the_job():
    text = main_text(_fixture("christran_cdpr_warsaw.html"))
    assert "working primarily from the Warsaw studio" in text
    assert "Remote jobs" not in text                 # the site menu
    assert "Warsaw, Masovian Voivodeship" in text    # the JSON-LD address, or the job's own location line
    sledge = main_text(_fixture("sledgehammer_san_mateo.html"))
    assert "San Mateo, California" in sledge and "Similar jobs" not in sledge and "Montréal" not in sledge
    assert "Fully Remote" not in main_text(_fixture("trass_remote_usa.html"))


def test_main_text_reads_the_jobposting_metadata():
    raw = ('<script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"JobPosting",'
           '"jobLocationType":"TELECOMMUTE","applicantLocationRequirements":{"@type":"Country","name":"USA"},'
           '"jobLocation":[{"@type":"Place","address":{"addressLocality":"Austin","addressCountry":"US"}}]}]}'
           '</script><main><p>Sound Designer</p></main>')
    text = main_text(raw)
    assert "Austin, US" in text and "TELECOMMUTE" in text and "applicants from: USA" in text


def test_main_text_survives_broken_html_and_bad_json_ld():
    assert "hello" in main_text('<script type="application/ld+json">{nope</script><div><p>hello<div></span>')


# --- the judge over real-case fixtures ---

def test_warsaw_is_wrong_and_the_menu_never_reaches_the_judge():
    judge, client = _judge()
    url = "https://jobs.christran.gg/jobs/58542"
    apply = "https://jobs.smartrecruiters.com/cdprojektred/744000160673443"
    fetch = _fetch({url: Response(200, _fixture("christran_cdpr_warsaw.html")),
                    apply: Response(200, _fixture("smartrecruiters_cdpr.html"))})
    browser = FakeBrowser()
    v = check_page(fetch, url, check_location=True, judge=judge, browser=browser, title="Senior Tech QA Analyst - Audio",
                   company="CD PROJEKT RED")
    assert v.status == "location" and v.judged
    assert v.gate_reason == 'location (judge): "working primarily from the Warsaw studio"'
    assert "Remote jobs" not in client.prompts[0] and browser.reads == []   # an Apply link and text: no browser


def test_remote_usa_is_wrong():
    judge, _ = _judge()
    url = "https://jobs.lever.co/trassgames/0000-sound"
    fetch = _fetch({url: Response(200, _fixture("trass_remote_usa.html")),
                    "https://jobs.lever.co/trassgames/0000-sound/apply": Response(200, "<form>Resume</form>")})
    v = check_page(fetch, url, check_location=True, judge=judge, browser=FakeBrowser())
    assert v.status == "location" and "Remote (USA)" in v.gate_reason


def test_a_hybrid_in_the_home_area_is_ok_and_judged():
    judge, _ = _judge()
    url = "https://studionord.example/jobs/42"
    fetch = _fetch({url: Response(200, _fixture("vancouver_hybrid.html")),
                    "https://studionord.example/jobs/42/apply": Response(200, "<p>Apply to Studio Nord</p>")})
    v = check_page(fetch, url, check_location=True, judge=judge, browser=FakeBrowser())
    assert (v.status, v.judged, v.flag) == ("ok", True, "")


def test_remote_with_no_country_limit_is_ok_with_the_flag():
    judge, _ = _judge()
    fetch = _fetch({JOB: _page("Remote, North America. " + FILLER, apply=APPLY), APPLY: _page("Apply")})
    v = check_page(fetch, JOB, check_location=True, judge=judge, browser=FakeBrowser())
    assert (v.status, v.flag) == ("ok", REGION_FLAG) and REGION_FLAG == "remote, region not stated"


def test_a_quote_the_page_does_not_have_is_unclear_never_a_drop():
    judge, _ = _judge([("audio", {"verdict": "wrong", "quote": "On-site in Las Vegas", "reason": "made up"})])
    fetch = _fetch({JOB: _page("Join our audio team. " + FILLER, apply=APPLY), APPLY: _page("Apply")})
    v = check_page(fetch, JOB, check_location=True, judge=judge, browser=FakeBrowser())
    assert v.status == "unclear" and v.gate_reason == ""


def test_a_clear_pass_is_not_judged():
    judge, client = _judge()
    v = check_page(_fetch({JOB: _page("Warsaw studio " + FILLER)}), JOB, check_location=False, judge=judge,
                   browser=FakeBrowser())
    assert (v.status, v.judged) == ("ok", False) and client.prompts == []


def test_without_a_judge_the_location_is_not_checked():
    v = check_page(_fetch({JOB: _page("Warsaw studio " + FILLER)}), JOB, check_location=True)
    assert (v.status, v.judged) == ("ok", False)


# --- the browser fallback ---

def _rendered(body, apply_body="", apply_url=""):
    return BrowserPage(posting_html=f"<main>{body}</main>", apply_html=f"<main>{apply_body}</main>" if apply_body else "",
                       apply_url=apply_url)


def test_a_bot_wall_goes_to_the_browser_and_its_pages_are_judged():
    judge, client = _judge()
    url = "https://startup.jobs/sound-designer-trueshort"
    fetch = _fetch({url: Response(403, _fixture("startup_jobs_403.html"))})
    browser = FakeBrowser({url: _rendered("Sound Designer at TrueShort. " + FILLER,
                                          "Location: San Mateo, California, United States", "https://ats.example/1")})
    v = check_page(fetch, url, check_location=True, judge=judge, browser=browser)
    assert browser.reads == [url] and v.status == "location" and v.used_browser
    assert "Just a moment" not in client.prompts[0]


def test_a_challenge_page_served_with_200_is_a_bot_wall_too():
    judge, _ = _judge()
    fetch = _fetch({JOB: Response(200, _fixture("startup_jobs_403.html"))})
    browser = FakeBrowser({JOB: _rendered("Hybrid: 3 days a week at our Montréal studio. " + FILLER)})
    assert check_page(fetch, JOB, check_location=True, judge=judge, browser=browser).status == "ok"
    assert browser.reads == [JOB]


def test_a_js_only_page_and_a_page_with_no_apply_link_go_to_the_browser():
    judge, _ = _judge()
    for page in (Response(200, _fixture("js_only.html")), _page("Sound Designer. Remote, North America. " + FILLER)):
        browser = FakeBrowser({JOB: _rendered("Remote, North America. " + FILLER)})
        v = check_page(_fetch({JOB: page}), JOB, check_location=True, judge=judge, browser=browser)
        assert browser.reads == [JOB] and v.status == "ok" and v.flag == REGION_FLAG


def test_a_bot_wall_with_no_browser_is_unclear_and_costs_no_call():
    judge, client = _judge()
    fetch = _fetch({JOB: Response(403, _fixture("startup_jobs_403.html"))})
    for browser in (None, FakeBrowser(unavailable="Chromium isn't installed")):
        v = check_page(fetch, JOB, check_location=True, judge=judge, browser=browser)
        assert v.status == "unclear" and client.prompts == []


def test_check_postings_caps_the_browser_and_says_so():
    judge, _ = _judge()
    fetch = _fetch({f"https://a.test/{i}": _page("Remote, North America. " + FILLER) for i in range(4)})
    browser = FakeBrowser({f"https://a.test/{i}": _rendered("Remote, North America. " + FILLER) for i in range(4)})
    items = [PageItem(i, f"https://a.test/{i}", True) for i in range(4)]
    run = check_postings(fetch, items, judge=judge, browser=browser, browser_cap=2)
    assert len(browser.reads) == 2 and run.browser_pages == 2 and run.over_cap == 2
    assert all(v.status == "ok" for v in run.verdicts.values())   # judged on the fetched text instead
    assert any("cap" in n for n in run.notices)


def test_check_postings_can_defer_what_is_over_the_cap_to_the_next_run():
    judge, _ = _judge()
    fetch = _fetch({f"https://a.test/{i}": _page("Remote, North America. " + FILLER) for i in range(3)})
    browser = FakeBrowser({f"https://a.test/{i}": _rendered("Remote, North America. " + FILLER) for i in range(3)})
    run = check_postings(fetch, [PageItem(i, f"https://a.test/{i}", True) for i in range(3)], judge=judge,
                         browser=browser, browser_cap=1, defer_over_cap=True)
    assert [run.verdicts[i].status for i in range(3)] == ["ok", "deferred", "deferred"]
    assert check_postings(fetch, [PageItem(0, "https://a.test/0", True)], judge=judge, browser=browser,
                          browser_cap=None).browser_pages == 1   # None: no cap


def test_a_browser_that_cannot_start_is_tried_once_and_noticed():
    judge, _ = _judge()
    fetch = _fetch({f"https://a.test/{i}": _page("Remote, North America. " + FILLER) for i in range(3)})
    browser = FakeBrowser(unavailable="Executable doesn't exist")
    run = check_postings(fetch, [PageItem(i, f"https://a.test/{i}", True) for i in range(3)], judge=judge,
                         browser=browser)
    assert len(browser.reads) == 1 and any("Executable doesn't exist" in n for n in run.notices)
    assert all(v.status == "ok" for v in run.verdicts.values())


# --- the judge failing ---

def test_a_judge_error_is_pending_for_that_page_only():
    class Flaky:
        def __init__(self):
            self.n = 0

        def call_json(self, **kw):
            self.n += 1
            if self.n == 1:
                raise RuntimeError("bad JSON")
            return {"verdict": "ok", "quote": "Remote, North America", "remote_region_unstated": True}

    judge = LocationJudge(Flaky(), system_prompt="s")
    fetch = _fetch({f"https://a.test/{i}": _page("Remote, North America. " + FILLER, apply=APPLY) for i in range(2)}
                   | {APPLY: _page("Apply")})
    run = check_postings(fetch, [PageItem(i, f"https://a.test/{i}", True) for i in range(2)], judge=judge,
                         browser=FakeBrowser())
    assert [run.verdicts[i].status for i in range(2)] == ["pending", "ok"] and run.stop_reason is None


def test_a_spend_stop_ends_the_judging_and_reports_why():
    class Stopped:
        calls = 0

        def call_json(self, **kw):
            Stopped.calls += 1
            raise SpendStopped("Monthly limit reached")

    fetch = _fetch({f"https://a.test/{i}": _page("Remote. " + FILLER, apply=APPLY) for i in range(3)}
                   | {APPLY: _page("Apply")})
    run = check_postings(fetch, [PageItem(i, f"https://a.test/{i}", True) for i in range(3)],
                         judge=LocationJudge(Stopped(), system_prompt="s"), browser=FakeBrowser())
    assert Stopped.calls == 1 and run.stop_reason == "Monthly limit reached"
    assert all(v.status == "pending" for v in run.verdicts.values())


def test_a_credit_refusal_stops_the_judging_too():
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")

    class Broke:
        def call_json(self, **kw):
            raise anthropic.BadRequestError("Your credit balance is too low", response=httpx.Response(400, request=req),
                                            body=None)

    fetch = _fetch({JOB: _page("Remote. " + FILLER, apply=APPLY), APPLY: _page("Apply")})
    run = check_postings(fetch, [PageItem(1, JOB, True)], judge=LocationJudge(Broke(), system_prompt="s"),
                         browser=FakeBrowser())
    assert run.verdicts[1].status == "pending" and "credit" in run.stop_reason


def test_check_postings_is_bounded_and_survives_a_broken_page():
    class Boom(FixtureFetch):
        def __call__(self, method, url, **kw):
            if url.endswith("/boom"):
                raise RuntimeError("bug")
            return super().__call__(method, url, **kw)

    fetch = Boom({f"GET https://a.test/{i}": _page("fine") for i in range(5)})
    items = [PageItem(i, f"https://a.test/{i}", False) for i in range(5)] + [PageItem(9, "https://a.test/boom", False)]
    got = check_postings(fetch, items, limit=4).verdicts
    assert sorted(got) == [0, 1, 2, 3] and all(v == PageVerdict("ok") for v in got.values())
    assert check_postings(fetch, [PageItem(9, "https://a.test/boom", False)]).verdicts[9].status == "ok"


# --- writing a verdict ---

def _stored(store, title="Sound Designer"):
    pid = store.add_posting(Posting(title=title, company="Acme", url=f"https://a.test/{title}", source="serper:a.test",
                                    track="audio"), run_date="2026-11-11", now=NOW)
    result = ScoreResult(age_days=1, seniority="mid", seniority_quote="", location="flag", location_quote="",
                         archetype="sound_design", unreal_focus=False, unreal_experience_required="unknown",
                         unreal_quote="", tools_hit=(), score=6, why="Fit.")
    store.save_score(pid, result, final_score=6, kept=True, gate_reason=None, flags=("location unclear",),
                     favorite=False, scorer="s", now=NOW)
    return pid


def _state(store, pid):
    row = store.row(pid)
    return row["gate"], row["gate_reason"], row["location_check"], row["location_check_note"], row["flags"]


WRONG = PageVerdict("location", "Poland", quote="Warsaw studio", judged=True)


def test_a_wrong_verdict_drops_the_job_and_stores_the_quote():
    store = Store(":memory:")
    pid = _stored(store)
    assert record_verdict(store, pid, WRONG) == "location"
    gate, reason, check, note, _ = _state(store, pid)
    assert (gate, reason, check, note) == ("dropped", 'location (judge): "Warsaw studio"', "wrong", "Warsaw studio")


def test_a_starred_job_is_never_dropped_for_its_location_only_marked():
    store = Store(":memory:")
    pid = _stored(store)
    store.set_star(pid, True, now=NOW)
    assert record_verdict(store, pid, WRONG) == "starred"
    gate, reason, check, _, flags = _state(store, pid)
    assert (gate, reason, check) == ("kept", None, "wrong") and "kept because starred" in flags


def test_unclear_is_stored_and_ok_carries_its_flag_once():
    store = Store(":memory:")
    a, b = _stored(store, "A"), _stored(store, "B")
    assert record_verdict(store, a, PageVerdict("unclear", "no location", judged=True)) == "unclear"
    assert _state(store, a)[:3] == ("kept", None, "unclear")
    ok = PageVerdict("ok", "remote NA", quote="Remote, North America", flag=REGION_FLAG, judged=True)
    record_verdict(store, b, ok)
    record_verdict(store, b, ok)
    assert _state(store, b)[2] == "ok" and _state(store, b)[4].count(REGION_FLAG) == 1


def test_a_dead_page_drops_and_an_unjudged_ok_or_a_deferral_writes_nothing():
    store = Store(":memory:")
    a, b = _stored(store, "A"), _stored(store, "B")
    assert record_verdict(store, a, PageVerdict("dead", "HTTP 404")) == "dead"
    assert _state(store, a)[:2] == ("dropped", "dead posting: HTTP 404")
    before = _state(store, b)
    assert record_verdict(store, b, PageVerdict("ok")) == "" and record_verdict(store, b, PageVerdict("deferred")) == ""
    assert _state(store, b) == before


def test_a_dry_run_records_nothing():
    store = Store(":memory:")
    pid = _stored(store)
    before = _state(store, pid)
    assert record_verdict(store, pid, WRONG, write=False) == "location"
    assert _state(store, pid) == before


# --- the board's structured location (scope addition 2026-11-11: the live To review list) ---

STRUCTURED = [   # (case, title, company, location, work type) as stored
    ("#917 jsearch", "Sound Designer", "Acme Games", "New York, New York, US", "On-site"),
    ("#539", "Sound Designer", "Wildlife Studios", "São Paulo, Brazil", "Not Specified"),
    ("#1104", "Senior Sound Designer", "Twitch", "San Francisco, CA", "Not Specified"),
    ("#433", "Audio Engineer", "Perplexity", "San Francisco", "Not Specified"),
    ("#956", "Audio AI Engineer", "ElevenLabs", "Australia", "Remote"),
    ("#1102", "Sound Designer", "Mob Entertainment", "United States", "Not Specified"),
]


class BoardClient:
    """Places a job outside Canada from the board's Location line, quoting it, as the prompt asks."""

    def __init__(self):
        self.prompts = []

    def call_json(self, prompt, system, max_tokens=0, temperature=None, label=""):
        self.prompts.append(prompt)
        line = next((ln for ln in prompt.splitlines() if ln.startswith("Location: ")), "")
        return ({"verdict": "wrong", "quote": line, "reason": "outside Canada"} if line
                else {"verdict": "unclear", "reason": "no location"})


@pytest.mark.parametrize("case,title,company,location,work_type", STRUCTURED, ids=[c[0] for c in STRUCTURED])
def test_the_structured_location_places_the_job_when_the_page_says_nothing(case, title, company, location,
                                                                           work_type):
    client = BoardClient()
    judge = LocationJudge(client, system_prompt="s")
    page = _page(f"Join our audio team at our {location} office. " + FILLER, apply=APPLY)
    fetch = _fetch({JOB: page, APPLY: _page("Send your reel.")})
    run = check_postings(fetch, [PageItem(1, JOB, True, title, company, location, work_type)], judge=judge,
                         browser=FakeBrowser())
    v = run.verdicts[1]
    assert v.status == "location" and v.gate_reason == f'location (judge): "Location: {location}"', case
    # a read page that says nothing at all about where (Dexter R2-1): the board's line alone is unclear
    silent = _fetch({JOB: _page("Join our audio team. " + FILLER, apply=APPLY), APPLY: _page("Send your reel.")})
    run = check_postings(silent, [PageItem(1, JOB, True, title, company, location, work_type)], judge=judge,
                         browser=FakeBrowser())
    assert run.verdicts[1].status == "unclear", case
    assert f"Location: {location}" in client.prompts[0]
    if work_type != "Not Specified":
        assert f"Work type: {work_type}" in client.prompts[0]


def test_the_structured_location_reaches_the_judge_next_to_the_pages():
    client = BoardClient()
    fetch = _fetch({JOB: _page("Join our audio team. " + FILLER, apply=APPLY), APPLY: _page("Apply")})
    check_postings(fetch, [PageItem(1, JOB, True, "T", "Twitch", "San Francisco, CA", "On-site")],
                   judge=LocationJudge(client, system_prompt="s"), browser=FakeBrowser())
    assert "Location: San Francisco, CA" in client.prompts[0] and "Join our audio team" in client.prompts[0]


@pytest.mark.parametrize("case,title,company,location,work_type", STRUCTURED, ids=[c[0] for c in STRUCTURED])
def test_the_structured_location_alone_never_drops_when_no_page_was_read(case, title, company, location, work_type):
    """Dexter 1: a page that can't be read never drops a job, whatever the listing says."""
    client = BoardClient()
    fetch = _fetch({JOB: Response(403, _fixture("startup_jobs_403.html"))})
    run = check_postings(fetch, [PageItem(1, JOB, True, title, company, location, work_type)],
                         judge=LocationJudge(client, system_prompt="s"))
    assert run.verdicts[1].status == "unclear" and len(client.prompts) == 1, case


def test_a_url_that_is_never_fetched_is_judged_on_the_listing_but_never_dropped():
    client = BoardClient()
    run = check_postings(FixtureFetch({}), [PageItem(1, "http://10.0.0.5/job", True, "T", "C", "United States")],
                         judge=LocationJudge(client, system_prompt="s"))
    assert run.verdicts[1].status == "unclear" and client.prompts
    assert check_postings(FixtureFetch({}), [PageItem(2, "http://10.0.0.5/job", True)],
                          judge=LocationJudge(client, system_prompt="s")).verdicts[2].status == "ok"   # nothing to judge: as before



# --- review fixes: the flow ---

def test_after_a_spend_stop_no_more_pages_are_opened_in_the_browser():
    """Dexter 8 / Miguel I3: the stop is checked before the browser, not after."""
    class Stopped:
        def call_json(self, **kw):
            raise SpendStopped("Monthly limit reached")

    urls = [f"https://a.test/{i}" for i in range(5)]
    fetch = _fetch({u: _page("Remote. " + FILLER) for u in urls})   # no Apply link: every one wants the browser
    browser = FakeBrowser({u: _rendered("Remote. " + FILLER) for u in urls})
    run = check_postings(fetch, [PageItem(i, u, True) for i, u in enumerate(urls)],
                         judge=LocationJudge(Stopped(), system_prompt="s"), browser=browser)
    assert len(browser.reads) == 1 and all(v.status == "pending" for v in run.verdicts.values())


def test_each_verdict_is_handed_over_as_soon_as_it_is_known():
    """Miguel I4: a run killed on the third page has already handed over the first two."""
    class Killed:
        def __init__(self):
            self.n = 0

        def call_json(self, **kw):
            self.n += 1
            if self.n == 3:
                raise KeyboardInterrupt   # a TERM, an OOM: not an error the page check catches
            return {"verdict": "ok", "quote": "Remote, North America"}

    urls = [f"https://a.test/{i}" for i in range(4)]
    fetch = _fetch({u: _page("Remote, North America. " + FILLER, apply=APPLY) for u in urls} | {APPLY: _page("Apply")})
    seen = []
    with pytest.raises(KeyboardInterrupt):
        check_postings(fetch, [PageItem(i, u, True) for i, u in enumerate(urls)],
                       judge=LocationJudge(Killed(), system_prompt="s"), browser=FakeBrowser(),
                       on_verdict=lambda pid, v: seen.append((pid, v.status)))
    assert seen == [(0, "ok"), (1, "ok")]


def test_a_page_not_allowed_the_browser_is_judged_on_the_fetch():
    judge, _ = _judge()
    fetch = _fetch({JOB: _page("Remote, North America. " + FILLER)})
    browser = FakeBrowser({JOB: _rendered("Remote, North America. " + FILLER)})
    run = check_postings(fetch, [PageItem(1, JOB, True, browse=False)], judge=judge, browser=browser)
    assert browser.reads == [] and run.verdicts[1].status == "ok"


def test_a_job_header_outside_main_is_kept_but_a_site_header_is_not():
    """Dexter 11: the job's own heading and location line can sit in a <header> with no <main>."""
    raw = ('<body><header class="job-header"><h1>Level Designer</h1><span>Montréal, QC · Hybrid</span></header>'
           '<div class="content"><p>You will build levels for our next game.</p></div></body>')
    assert "Montréal, QC · Hybrid" in main_text(raw)
    site = ('<body><header class="site"><a href="/">Acme</a><nav><a>Remote jobs</a></nav><span>Sign in</span></header>'
            '<div><p>You will build levels for our next game.</p></div></body>')
    assert "Sign in" not in main_text(site) and "Remote jobs" not in main_text(site)
    located = '<body><header><span>Remote, Canada</span></header><div><p>Build levels.</p></div></body>'
    assert "Remote, Canada" in main_text(located)


def test_main_text_stays_linear_on_hostile_markup():
    """Miguel I5: 800 kB of unclosed tags and stray end tags."""
    import time

    hostile = "<a>" * 150_000 + "</b>" * 50_000 + "<p>Montréal, hybrid</p>"
    start = time.perf_counter()
    main_text(hostile[:800_000])
    assert time.perf_counter() - start < 1.0
    deep = "<div>" * 5000 + "<p>Remote, Canada</p>" + "</div>" * 5000
    assert "Remote, Canada" in main_text(deep)


def test_a_pending_verdict_is_stored_and_retried_then_unclear():
    """Dexter 5: a judge that failed is not 'can't tell': asked again, max_tries runs at most."""
    store = Store(":memory:")
    pid = _stored(store)
    failed = PageVerdict("pending", "the judge failed (LLMError)")
    assert record_verdict(store, pid, failed, max_tries=3) == "pending"
    assert record_verdict(store, pid, failed, max_tries=3) == "pending"
    assert store.row(pid)["location_check"] == "pending"
    assert record_verdict(store, pid, failed, max_tries=3) == "unclear"
    assert store.row(pid)["location_check"] == "unclear" and "failed 3 times" in store.row(pid)["location_check_note"]
    record_verdict(store, pid, PageVerdict("ok", quote="Hybrid, Montréal", judged=True))
    assert (store.row(pid)["location_check"], store.row(pid)["location_check_tries"]) == ("ok", 0)


def test_a_dry_run_never_marks_pending():
    store = Store(":memory:")
    pid = _stored(store)
    assert record_verdict(store, pid, PageVerdict("pending", "x"), write=False) == "pending"
    assert store.row(pid)["location_check"] == ""


def test_a_browsed_page_is_remembered():
    store = Store(":memory:")
    pid = _stored(store)
    record_verdict(store, pid, PageVerdict("unclear", "challenge page", judged=True, used_browser=True))
    assert store.row(pid)["location_browsed"] == 1



def test_a_challenge_page_the_browser_got_is_not_a_read_page():
    """Dexter R2-2 (b): Cloudflare served the browser the same wall: the listing alone still can't drop the job."""
    client = BoardClient()
    fetch = _fetch({JOB: Response(403, _fixture("startup_jobs_403.html"))})
    browser = FakeBrowser({JOB: BrowserPage(_fixture("startup_jobs_403.html"))})
    run = check_postings(fetch, [PageItem(1, JOB, True, "Audio Engineer", "Acme", "United States", "Remote")],
                         judge=LocationJudge(client, system_prompt="s"), browser=browser)
    assert browser.reads == [JOB] and run.verdicts[1].status == "unclear"
    assert "Just a moment" not in client.prompts[0]

from datetime import datetime, timezone

import pytest

from src.job_hunt import cli as hunt_cli
from src.job_hunt.http import FixtureFetch, Response
from src.job_hunt.models import Posting, ScoreResult
from src.job_hunt.recheck import run_recheck
from src.job_hunt.store import Store
from tests.job_hunt.test_cli import _invoke, _tmp_config

NOW = datetime(2026, 11, 9, 12, tzinfo=timezone.utc)
DAY = "2026-11-09"


class Pages(FixtureFetch):
    """Every URL is a fine page unless a route says otherwise."""

    def __call__(self, method, url, **kw):
        super().__call__(method, url, **kw)
        return self.routes.get(f"{method} {url}", Response(200, "<p>Freelance sound designer wanted.</p>"))


def _add(store, i, title, *, host="startup.jobs", company=None, score=6, location="flag", kept=True):
    p = Posting(title=title, company=company or host, url=f"https://{host}/job/{i}", source=f"serper:{host}",
                track="audio", track_hint="audio")
    pid = store.add_posting(p, run_date=DAY, now=NOW)
    with store.conn:
        store.conn.execute("UPDATE postings SET ct_key = '' WHERE id = ?", (pid,))   # stored before the fix
    result = ScoreResult(age_days=1, seniority="mid", seniority_quote="", location=location, location_quote="",
                         archetype="sound_design", unreal_focus=False, unreal_experience_required="unknown",
                         unreal_quote="", tools_hit=(), score=score, why="Fit.")
    store.save_score(pid, result, final_score=score, kept=kept, gate_reason=None if kept else "x", flags=(),
                     favorite=False, scorer="s", now=NOW)
    return pid


def _row(store, pid):
    return store.conn.execute(
        "SELECT p.ct_key, p.dup_of, p.company, sc.gate, sc.gate_reason FROM postings p"
        " JOIN scores sc ON sc.posting_id = p.id WHERE p.id = ?", (pid,)).fetchone()


def _softgames(store):
    return [_add(store, 1, "Freelance Sound Designer at Softgames | startup.jobs"),
            _add(store, 2, "Freelance Sound Designer - Softgames", host="hitmarker.net"),
            _add(store, 3, "Softgames is hiring a Freelance Sound Designer", host="workwithindies.com"),
            _add(store, 4, "Freelance Sound Designer at Softgames", host="gamejobs.co")]


def test_the_backfill_keys_the_rows_and_marks_later_copies_keeping_the_earliest():
    store = Store(":memory:")
    a, b, c, d = _softgames(store)
    run_recheck(store, Pages({}), now=NOW, dedup_days=30, apply=True)
    assert _row(store, a)["ct_key"] == "softgames|designer freelance sound" and _row(store, a)["company"] == "Softgames"
    assert _row(store, a)["dup_of"] is None
    assert [_row(store, x)["dup_of"] for x in (b, c, d)] == [a, a, a]


def test_the_backfill_keeps_the_labelled_copy_and_never_marks_it():
    store = Store(":memory:")
    a, b, c, d = _softgames(store)
    store.set_status(c, "applied", origin="db", now=NOW)
    run_recheck(store, Pages({}), now=NOW, dedup_days=30, apply=True)
    assert _row(store, c)["dup_of"] is None
    assert [_row(store, x)["dup_of"] for x in (a, b, d)] == [c, c, c]
    assert store.status_of(c) == "applied"


def test_a_row_with_no_company_matches_only_another_boards_copy_of_the_same_day_and_track():
    store = Store(":memory:")
    a = _add(store, 1, "Freelance Sound Designer", host="gamejobs.co")
    b = _add(store, 2, "Freelance Sound Designer", host="hitmarker.net")
    c = _add(store, 3, "Freelance Sound Designer", host="gamejobs.co")   # a second opening on the first board: stays
    run_recheck(store, Pages({}), now=NOW, dedup_days=30, apply=True)
    assert (_row(store, a)["dup_of"], _row(store, b)["dup_of"], _row(store, c)["dup_of"]) == (None, a, None)   # c is not a copy


def test_a_dry_run_writes_nothing_and_apply_writes():
    store = Store(":memory:")
    a, b, c, d = _softgames(store)
    dead = _add(store, 5, "Wwise Audio Engineer at Crytivo", host="gamejobs.co")
    listing = _add(store, 6, "Vevo Jobs (November 2026)")
    before = [tuple(_row(store, x)) for x in (a, b, c, d, dead, listing)]
    fetch = Pages({"GET https://gamejobs.co/job/5": Response(404, "")})
    dry = run_recheck(store, fetch, now=NOW, dedup_days=30, apply=False)
    assert [tuple(_row(store, x)) for x in (a, b, c, d, dead, listing)] == before
    assert (dry.count("duplicate"), dry.count("dead"), dry.count("not a job")) == (3, 1, 1)
    done = run_recheck(store, fetch, now=NOW, dedup_days=30, apply=True)
    assert (done.count("duplicate"), done.count("dead"), done.count("not a job")) == (3, 1, 1)
    assert _row(store, dead)["gate"] == "dropped" and _row(store, dead)["gate_reason"].startswith("dead posting: ")
    assert _row(store, listing)["gate_reason"] == "not a job posting"


FILLER = "You will design and implement sound for our games and own the mix of each level. " * 6


class JudgeClient:
    def __init__(self):
        self.prompts = []

    def call_json(self, prompt, system, max_tokens=0, temperature=None, label=""):
        self.prompts.append(prompt)
        if "Las Vegas" in prompt:
            return {"verdict": "wrong", "quote": "on-site in Las Vegas", "reason": "Nevada"}
        if "Montréal" in prompt:
            return {"verdict": "ok", "quote": "3 days in office, Montréal"}
        return {"verdict": "unclear", "reason": "no location"}


def _judge():
    from src.job_hunt.location_judge import LocationJudge

    client = JudgeClient()
    return LocationJudge(client, system_prompt="s"), client


def _job(text, n):
    return Response(200, f'<main><p>{text} {FILLER}</p><a href="https://ats.test/{n}">Apply now</a></main>')


class Browser:
    unavailable = None

    def __init__(self):
        self.reads = []

    def read(self, url):
        from src.job_hunt.page_check import BrowserPage

        self.reads.append(url)
        return BrowserPage(f"<main>This role is on-site in Las Vegas. {FILLER}</main>")


def test_the_page_check_judges_every_unplaced_match_and_never_touches_a_labelled_row():
    store = Store(":memory:")
    vegas = _add(store, 1, "Sound Designer at Aristocrat", host="gamejobs.co", location="flag")
    montreal = _add(store, 2, "Sound Designer at Ubisoft", host="gamejobs.co", location="flag")
    passed = _add(store, 3, "Sound Designer at Remote Co", host="gamejobs.co", location="pass")
    labelled = _add(store, 4, "Sound Designer at Old Co", host="gamejobs.co")
    store.set_status(labelled, "applied", origin="db", now=NOW)
    fetch = Pages({
        "GET https://gamejobs.co/job/1": _job("This role is on-site in Las Vegas.", 1),
        "GET https://gamejobs.co/job/2": _job("Hybrid, 3 days in office, Montréal.", 2),
        "GET https://gamejobs.co/job/3": _job("On-site tours of the studio.", 3),
        "GET https://gamejobs.co/job/4": Response(404, ""),
    })
    judge, client = _judge()
    report = run_recheck(store, fetch, now=NOW, dedup_days=30, apply=True, judge=judge)
    assert _row(store, vegas)["gate_reason"] == 'location (judge): "on-site in Las Vegas"'
    assert [_row(store, x)["gate"] for x in (montreal, passed, labelled)] == ["kept"] * 3
    assert store.row(passed)["location_check"] == "unclear"   # the scorer's pass is judged too: all of To review
    assert store.status_of(labelled) == "applied" and len(client.prompts) == 3
    assert (report.count("location"), report.count("unclear")) == (1, 1)
    again = run_recheck(store, fetch, now=NOW, dedup_days=30, apply=True, judge=judge)
    assert len(client.prompts) == 4 and again.count("unclear") == 1   # only the unclear one is judged again


def test_a_starred_job_outside_the_home_area_is_marked_not_dropped():
    store = Store(":memory:")
    pid = _add(store, 1, "Sound Designer at Aristocrat", host="gamejobs.co")
    store.set_star(pid, True, now=NOW)
    judge, _ = _judge()
    report = run_recheck(store, Pages({"GET https://gamejobs.co/job/1": _job("This role is on-site in Las Vegas.", 1)}),
                         now=NOW, dedup_days=30, apply=True, judge=judge, area_label="Testland")
    assert _row(store, pid)["gate"] == "kept" and report.count("starred") == 1
    assert store.row(pid)["location_check"] == "wrong"
    assert "location (judge) outside Testland, kept because starred" in store.row(pid)["flags"]


def test_the_browser_cap_leaves_the_rest_for_the_next_recheck():
    store = Store(":memory:")
    ids = [_add(store, i, f"Sound Designer {i} at Acme", host="gamejobs.co") for i in range(1, 4)]
    fetch = Pages({f"GET https://gamejobs.co/job/{i}": Response(200, f"<main>{FILLER}</main>") for i in range(1, 4)})
    judge, _ = _judge()
    browser = Browser()
    first = run_recheck(store, fetch, now=NOW, dedup_days=30, apply=True, judge=judge, browser=browser, browser_cap=2)
    assert (first.deferred, first.browser_pages, first.count("location")) == (1, 2, 2)
    assert [store.row(i)["location_check"] for i in ids].count("") == 1
    second = run_recheck(store, fetch, now=NOW, dedup_days=30, apply=True, judge=judge, browser=browser, browser_cap=2)
    assert (second.deferred, second.count("location")) == (0, 1) and len(browser.reads) == 3
    assert [_row(store, i)["gate"] for i in ids] == ["dropped"] * 3


def test_a_dry_run_judges_but_writes_nothing():
    store = Store(":memory:")
    pid = _add(store, 1, "Sound Designer at Aristocrat", host="gamejobs.co")
    judge, client = _judge()
    fetch = Pages({"GET https://gamejobs.co/job/1": _job("This role is on-site in Las Vegas.", 1)})
    report = run_recheck(store, fetch, now=NOW, dedup_days=30, apply=False, judge=judge)
    assert report.count("location") == 1 and len(client.prompts) == 1
    assert _row(store, pid)["gate"] == "kept" and store.row(pid)["location_check"] == ""


def _seeded_db(tmp_path):
    store = Store(tmp_path / "hunt.db")
    _add(store, 1, "Wwise Audio Engineer at Crytivo", host="gamejobs.co")
    store.close()


def _stub_network(monkeypatch):
    monkeypatch.setattr(hunt_cli, "load_dotenv", lambda *a, **k: None)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)   # no paid judge call from a test, ever
    monkeypatch.setattr(hunt_cli, "urllib_fetch", lambda *a, **k: Response(404, ""))


def _gate(tmp_path):
    store = Store(tmp_path / "hunt.db")
    try:
        return store.conn.execute("SELECT gate FROM scores").fetchone()[0]
    finally:
        store.close()


def test_the_cli_recheck_is_a_dry_run_by_default(monkeypatch, tmp_path):
    cfg = _tmp_config(tmp_path)
    _seeded_db(tmp_path)
    _stub_network(monkeypatch)
    res = _invoke("recheck", "--config", str(cfg), "--now", "2026-11-09T12:00:00+00:00")
    assert res.exit_code == 0, res.output
    assert "dry run" in res.output and "dead" in res.output and _gate(tmp_path) == "kept"


def test_the_cli_recheck_apply_writes(monkeypatch, tmp_path):
    cfg = _tmp_config(tmp_path)
    _seeded_db(tmp_path)
    _stub_network(monkeypatch)
    res = _invoke("recheck", "--apply", "--config", str(cfg), "--now", "2026-11-09T12:00:00+00:00")
    assert res.exit_code == 0, res.output
    assert "(applied)" in res.output and _gate(tmp_path) == "dropped"


class FakeLLM:
    """Stands in for LLMClient in the CLI: a judge answer, billed through on_usage like the real one."""

    def __init__(self, api_key=None, model="", *, on_usage=None):
        self.model, self.on_usage = model, on_usage

    def call_json(self, prompt, system, max_tokens=4096, temperature=0.2, label="llm"):
        from src.llm_client import UsageEvent

        self.on_usage(UsageEvent(self.model, label, 2000, 50))
        return {"verdict": "wrong", "quote": "on-site in Las Vegas", "reason": "Nevada"}


def test_the_cli_recheck_judges_with_haiku_bills_its_own_label_and_can_lift_the_browser_cap(monkeypatch, tmp_path):
    cfg = _tmp_config(tmp_path)
    store = Store(tmp_path / "hunt.db")
    _add(store, 1, "Sound Designer at Aristocrat", host="gamejobs.co")
    store.close()
    monkeypatch.setattr(hunt_cli, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(hunt_cli, "urllib_fetch", lambda *a, **k: _job("This role is on-site in Las Vegas.", 1)
                        if "gamejobs" in a[1] else Response(200, "<main>Send your reel.</main>"))
    monkeypatch.setattr(hunt_cli, "LLMClient", FakeLLM)
    caps = []
    real = hunt_cli.run_recheck
    monkeypatch.setattr(hunt_cli, "run_recheck", lambda *a, **k: caps.append(k["browser_cap"]) or real(*a, **k))
    monkeypatch.setattr(hunt_cli, "_page_browser", lambda cfg: None)
    res = _invoke("recheck", "--apply", "--no-browser-cap", "--config", str(cfg), "--now", "2026-11-09T12:00:00+00:00")
    assert res.exit_code == 0, res.output
    assert "1 outside British Columbia" in res.output and caps == [None]   # the fixture's home_area.label
    store = Store(tmp_path / "hunt.db")
    try:
        assert store.conn.execute("SELECT gate_reason FROM scores").fetchone()[0] == 'location (judge): "on-site in Las Vegas"'
        assert [tuple(r) for r in store.conn.execute("SELECT model, label FROM spend")] == [
            ("claude-haiku-5-5", "location_judge")]
    finally:
        store.close()


def test_the_backfill_judges_on_the_boards_own_location():
    """#1102 Mob Entertainment "United States": a page with nothing on it, the stored field decides."""
    store = Store(":memory:")
    pid = _add(store, 1, "Sound Designer at Mob Entertainment", host="gamejobs.co")
    with store.conn:
        store.conn.execute("UPDATE postings SET location = 'United States' WHERE id = ?", (pid,))

    class Board(JudgeClient):
        def call_json(self, prompt, system, max_tokens=0, temperature=None, label=""):
            self.prompts.append(prompt)
            return ({"verdict": "wrong", "quote": "Location: United States"} if "Location: United States" in prompt
                    else {"verdict": "unclear"})

    from src.job_hunt.location_judge import LocationJudge

    page = Response(200, "<main><p>Freelance sound designer for our US office.</p></main>")
    run_recheck(store, Pages({"GET https://gamejobs.co/job/1": page}), now=NOW, dedup_days=30,   # a page about where
                apply=True, judge=LocationJudge(Board(), system_prompt="s"))
    assert _row(store, pid)["gate_reason"] == 'location (judge): "Location: United States"'



def test_the_browser_turn_goes_to_pages_never_opened_and_a_stubborn_wall_is_not_reopened():
    """Dexter 7: A (score 9) stays unclear behind a wall the browser can't pass either; B (score 5) needs the
    browser. With a cap of 1, the second recheck opens B, not A again."""
    from src.job_hunt.location_judge import LocationJudge
    from src.job_hunt.page_check import BrowserPage

    store = Store(":memory:")
    a = _add(store, 1, "Sound Designer at Walled Co", host="gamejobs.co", score=9)
    b = _add(store, 2, "Sound Designer at Quiet Co", host="gamejobs.co", score=5)
    fetch = Pages({f"GET https://gamejobs.co/job/{i}": Response(200, f"<main>{FILLER}</main>") for i in (1, 2)})

    class Wall:
        unavailable = None

        def __init__(self):
            self.reads = []

        def read(self, url):
            self.reads.append(url)
            return BrowserPage(f"<main>{FILLER}</main>")   # nothing about the location, either job

    browser, client = Wall(), JudgeClient()
    judge = LocationJudge(client, system_prompt="s")
    run_recheck(store, fetch, now=NOW, dedup_days=30, apply=True, judge=judge, browser=browser, browser_cap=1)
    run_recheck(store, fetch, now=NOW, dedup_days=30, apply=True, judge=judge, browser=browser, browser_cap=1)
    assert browser.reads == ["https://gamejobs.co/job/1", "https://gamejobs.co/job/2"]
    assert store.row(a)["location_browsed"] == 1 and store.row(b)["location_browsed"] == 1
    run_recheck(store, fetch, now=NOW, dedup_days=30, apply=True, judge=judge, browser=browser, browser_cap=1,
                rebrowse=True)
    assert len(browser.reads) == 3   # asked for: opened again


def test_a_killed_recheck_keeps_the_verdicts_it_paid_for():
    """Miguel I4: the first page's verdict is in the store before the second page is judged."""
    from src.job_hunt.location_judge import LocationJudge

    store = Store(":memory:")
    first = _add(store, 1, "Sound Designer at Aristocrat", host="gamejobs.co", score=9)
    _add(store, 2, "Sound Designer at Other", host="gamejobs.co", score=8)

    class DiesOnTheSecond(JudgeClient):
        def call_json(self, prompt, system, max_tokens=0, temperature=None, label=""):
            if self.prompts:
                raise KeyboardInterrupt
            return super().call_json(prompt, system, max_tokens, temperature, label)

    fetch = Pages({"GET https://gamejobs.co/job/1": _job("This role is on-site in Las Vegas.", 1),
                   "GET https://gamejobs.co/job/2": _job("Join us.", 2)})
    with pytest.raises(KeyboardInterrupt):
        run_recheck(store, fetch, now=NOW, dedup_days=30, apply=True, judge=LocationJudge(DiesOnTheSecond(),
                                                                                           system_prompt="s"))
    assert _row(store, first)["gate_reason"] == 'location (judge): "on-site in Las Vegas"'


def test_the_recheck_judges_pending_rows_again():
    from src.job_hunt.location_judge import LocationJudge

    store = Store(":memory:")
    pid = _add(store, 1, "Sound Designer at Aristocrat", host="gamejobs.co")
    store.mark_location_pending(pid, "spend stop", max_tries=3)
    judge = LocationJudge(JudgeClient(), system_prompt="s")
    run_recheck(store, Pages({"GET https://gamejobs.co/job/1": _job("This role is on-site in Las Vegas.", 1)}),
                now=NOW, dedup_days=30, apply=True, judge=judge)
    assert store.row(pid)["location_check"] == "wrong"

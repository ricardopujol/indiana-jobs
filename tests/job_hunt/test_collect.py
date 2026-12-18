from datetime import date, datetime, timezone
from pathlib import Path

from src.job_hunt.config import Feed, Micro1Cfg, Studio, TimsCfg, load_config
from src.job_hunt.http import Response, build_url
from src.job_hunt.sources import collect_all, jsearch_queries
from src.job_hunt.sources.greenhouse import URL as GH
from src.job_hunt.sources.jsearch import URL as JS, query_params
from tests.job_hunt.helpers import fetch_serving

ROOT = Path(__file__).resolve().parents[2]
TIMS_URL = "https://sheet.test/csv"
ROK = "https://remoteok.com/api"
WWR = "https://weworkremotely.com/remote-jobs.rss"
DAY = date(2026, 11, 7)


def _cfg(studios):
    cfg = load_config(ROOT / "config" / "job_hunt" / "hunt.example.yaml", root=ROOT)
    tracks = {
        "audio": cfg.tracks["audio"].model_copy(update={"jsearch_queries": ["sound designer games"]}),
        "ai_automation": cfg.tracks["ai_automation"].model_copy(update={"jsearch_queries": []}),
    }
    return cfg.model_copy(update={
        "studios": studios, "tracks": tracks,
        "feeds": [Feed(name="RemoteOK", kind="remoteok", url=ROK), Feed(name="WWR", kind="wwr_rss", url=WWR)],
        "tims_spreadsheet": TimsCfg(url=TIMS_URL, track="audio"),
        "micro1": cfg.micro1.model_copy(update={"enabled": False}),
        "serper": cfg.serper.model_copy(update={"enabled": False}),
    })


def _routes(greenhouse_body="greenhouse_riotgames.json"):
    return fetch_serving(
        (GH.format(slug="riotgames"), {"content": "true"}, greenhouse_body),
        (JS.format(host="jsearch.p.rapidapi.com"), query_params("sound designer games"), "jsearch_sound_designer_games.json"),
        (TIMS_URL, None, "tims.csv"),
        (ROK, None, "remoteok.json"),
        (WWR, None, "wwr.rss"),
    )


def _collect(cfg, fetch, key="k"):
    return collect_all(cfg, fetch, jsearch_key=key, jsearch_requests_left=5, day=DAY)


def test_the_shipped_hunt_yaml_gives_three_audio_and_three_ai_a_day():
    from src.job_hunt.sources.jsearch import plan_queries

    cfg = load_config(ROOT / "config" / "job_hunt" / "hunt.example.yaml", root=ROOT)
    for d in range(4):
        plan = plan_queries(jsearch_queries(cfg), day=DAY.replace(day=7 + d), daily_cap=cfg.jsearch.daily_request_cap)
        assert [t for t, _ in plan].count("audio") == 3 and [t for t, _ in plan].count("ai_automation") == 3


def test_jsearch_queries_are_tagged_with_their_track():
    cfg = load_config(ROOT / "config" / "job_hunt" / "hunt.example.yaml", root=ROOT)
    queries = jsearch_queries(cfg)
    assert ("audio", "game audio designer Wwise remote") in queries and ("ai_automation", "n8n automation") in queries


def test_collects_every_source_and_isolates_a_missing_board():
    studios = [Studio(name="Riot Games", ats="greenhouse", slug="riotgames"),
               Studio(name="Ghost", ats="lever", slug="ghost")]
    out = _collect(_cfg(studios), _routes())
    assert len(out.postings) == 2 + 2 + 2 + 2 + 3  # greenhouse, remoteok, wwr, jsearch, tims
    assert out.errors == ["lever:ghost (Ghost): HTTP 404"]
    assert out.jsearch_requests == 1 and out.notes == []


def test_malformed_payload_costs_one_source_not_the_run():
    bad = Response(200, '{"jobs": [{"title": "Sound Designer", "location": "not-a-dict"}]}')
    out = _collect(_cfg([Studio(name="Riot Games", ats="greenhouse", slug="riotgames")]), _routes(bad))
    assert len(out.errors) == 1 and out.errors[0].startswith("greenhouse:riotgames")
    assert len(out.postings) == 2 + 2 + 2 + 3


def test_micro1_is_collected_when_enabled():
    from src.job_hunt.sources.micro1 import page_params

    cfg = _cfg([])
    cfg = cfg.model_copy(update={"micro1": cfg.micro1.model_copy(update={"enabled": True, "mode": "http", "page_size": 50})})
    fetch = _routes()
    fetch.routes["POST " + build_url(cfg.micro1.url, page_params(cfg.micro1, 1))] = Response(
        200, (Path(__file__).resolve().parents[1] / "fixtures" / "job_hunt" / "micro1_page1.json").read_text(encoding="utf-8"))
    out = _collect(cfg, fetch)
    assert sum(p.source == "micro1" for p in out.postings) == 3


def _serper_cfg(sites):
    cfg = _cfg([])
    return cfg.model_copy(update={"serper": cfg.serper.model_copy(update={"enabled": True, "sites": sites})})


def test_serper_is_collected_when_enabled():
    from src.job_hunt.http import FixtureFetch
    from tests.job_hunt.helpers import fixture_text

    fetch = _routes()
    fetch.routes["POST https://google.serper.dev/search"] = Response(200, fixture_text("serper_search.json"))
    out = collect_all(_serper_cfg(["site:workwithindies.com"]), fetch, jsearch_key="k", jsearch_requests_left=5,
                      day=DAY, serper_key="sk", now=datetime(2026, 11, 7, 12, tzinfo=timezone.utc))
    assert sum(p.source == "serper:workwithindies.com" for p in out.postings) == 3
    assert out.errors == [] and isinstance(fetch, FixtureFetch)


def test_serper_without_a_key_is_a_note_and_makes_no_call():
    fetch = _routes()
    out = collect_all(_serper_cfg(["site:workwithindies.com"]), fetch, jsearch_key="k", jsearch_requests_left=5,
                      day=DAY, serper_key=None)
    assert "Serper: SERPER_API_KEY isn't set; skipped" in out.notes
    assert not any("serper" in url for _, url, _ in fetch.calls)


def test_serper_failures_are_one_summary_line_so_the_other_errors_still_show():
    """Miguel I4: fifty per-site lines used to crowd out Tim's and micro1's errors."""
    studios = [Studio(name="Ghost", ats="lever", slug="ghost")]
    cfg = _serper_cfg([f"site:b{i}.test" for i in range(4)])
    cfg = cfg.model_copy(update={"studios": studios})
    fetch = _routes()
    fetch.routes["POST https://google.serper.dev/search"] = Response(500, "boom")
    out = collect_all(cfg, fetch, jsearch_key="k", jsearch_requests_left=5, day=DAY, serper_key="sk")
    assert out.errors == ["lever:ghost (Ghost): HTTP 404", "serper: 4 of 4 searches failed (HTTP 500 ×4)"]
    assert out.serper_requests == 4
    assert len(out.postings) == 2 + 2 + 2 + 3  # remoteok, wwr, jsearch, tims; Serper's 500s added none


def test_serper_results_on_a_studio_board_or_a_feed_host_are_dropped_and_counted():
    import json

    body = json.dumps({"organic": [
        {"title": "Senior Sound Designer", "link": "https://boards.greenhouse.io/riotgames/jobs/9000001"},
        {"title": "Audio Dev", "link": "https://weworkremotely.com/remote-jobs/x"},
        {"title": "12 Sound Designer jobs in Toronto", "link": "https://builtin.com/jobs/x"},
        {"title": "Sound Designer", "link": "https://boards.greenhouse.io/newco/jobs/1"},
    ]})
    cfg = _serper_cfg(["site:boards.greenhouse.io"])
    cfg = cfg.model_copy(update={"studios": [Studio(name="Riot Games", ats="greenhouse", slug="riotgames")]})
    fetch = _routes()
    fetch.routes["POST https://google.serper.dev/search"] = Response(200, body)
    out = collect_all(cfg, fetch, jsearch_key="k", jsearch_requests_left=5, day=DAY, serper_key="sk")
    serper = [p for p in out.postings if p.source.startswith("serper:")]
    assert [p.company for p in serper] == ["Newco"]
    assert (out.serper_covered, out.serper_listing_pages, out.serper_requests) == (2, 1, 1)


def test_a_serper_crash_is_one_error_line(monkeypatch):
    from src.job_hunt import sources

    def crashing(cfg, fetch, *, api_key, now, result=None, **kwargs):
        raise AttributeError("'int' object has no attribute 'strip'")

    monkeypatch.setattr(sources, "fetch_serper", crashing)
    out = collect_all(_serper_cfg(["site:a.test"]), _routes(), jsearch_key="k", jsearch_requests_left=5, day=DAY,
                      serper_key="sk")
    assert [e for e in out.errors if e.startswith("serper")] == ["serper: 'int' object has no attribute 'strip'"]


def test_the_fixture_config_has_the_same_micro1_keys_as_the_shipped_one():
    """Dexter 5: the fixture differs from the real config only where its header says (here: enabled)."""
    shipped = load_config(ROOT / "config" / "job_hunt" / "hunt.example.yaml", root=ROOT).micro1.model_dump()
    fixture = load_config(ROOT / "tests" / "fixtures" / "job_hunt" / "hunt.yaml", root=ROOT).micro1.model_dump()
    assert {k: v for k, v in shipped.items() if k != "enabled"} == {k: v for k, v in fixture.items() if k != "enabled"}


def test_the_shipped_config_reads_micro1_from_the_vault_file():
    cfg = _cfg([])
    assert (cfg.micro1.mode, cfg.micro1.source_file, cfg.micro1.max_file_age_hours) == (
        "file", "Job Hunt/_sources/micro1.json", 48)
    assert Micro1Cfg().mode == "http"


def _file_cfg(vault, fetched_at):
    import json
    cfg = _cfg([])
    cfg = cfg.model_copy(update={"micro1": cfg.micro1.model_copy(update={"enabled": True, "mode": "file"})})
    path = vault / cfg.micro1.source_file
    path.parent.mkdir(parents=True)
    body = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "job_hunt" / "micro1_page1.json").read_text(encoding="utf-8"))
    path.write_text(json.dumps({"fetched_at": fetched_at, "total": 3, "data": body["data"]}), encoding="utf-8")
    return cfg


def _collect_file(cfg, vault, now):
    return collect_all(cfg, _routes(), jsearch_key="k", jsearch_requests_left=5, day=DAY, vault=vault, now=now)


def test_micro1_file_mode_reads_the_vault_file_without_any_http_call(tmp_path):
    cfg = _file_cfg(tmp_path, "2026-11-07T06:00:00+00:00")
    fetch = _routes()
    out = collect_all(cfg, fetch, jsearch_key="k", jsearch_requests_left=5, day=DAY, vault=tmp_path,
                      now=datetime(2026, 11, 7, 12, tzinfo=timezone.utc))
    assert sum(p.source == "micro1" for p in out.postings) == 3
    assert not any("micro1" in url for _, url, _ in fetch.calls)
    assert not any(e.startswith("micro1") for e in out.errors) and not any("micro1" in n for n in out.notes)


def test_micro1_file_mode_adds_a_stale_notice_but_keeps_the_postings(tmp_path):
    cfg = _file_cfg(tmp_path, "2026-11-01T06:00:00+00:00")
    out = _collect_file(cfg, tmp_path, datetime(2026, 11, 7, 12, tzinfo=timezone.utc))
    assert sum(p.source == "micro1" for p in out.postings) == 3
    assert out.notes == ["micro1 file is 6 days old: is the PC's daily fetch running?"]


def test_micro1_file_mode_with_unmappable_items_is_one_error_line(tmp_path):
    """Dexter 2: a renamed title field is an error line, not a quiet zero."""
    import json
    cfg = _file_cfg(tmp_path, "2026-11-07T06:00:00+00:00")
    path = tmp_path / cfg.micro1.source_file
    path.write_text(json.dumps({"fetched_at": "2026-11-07T06:00:00+00:00", "total": 1,
                                "data": [{"job_id": "a", "title": "AI Trainer"}]}), encoding="utf-8")
    out = _collect_file(cfg, tmp_path, datetime(2026, 11, 7, 12, tzinfo=timezone.utc))
    assert len(out.errors) == 1 and "no usable listings" in out.errors[0] and not any(p.source == "micro1" for p in out.postings)


def test_micro1_file_mode_with_no_file_is_one_error_line(tmp_path):
    cfg = _cfg([])
    cfg = cfg.model_copy(update={"micro1": cfg.micro1.model_copy(update={"enabled": True, "mode": "file"})})
    out = _collect_file(cfg, tmp_path, datetime(2026, 11, 7, 12, tzinfo=timezone.utc))
    assert len(out.errors) == 1 and out.errors[0].startswith("micro1: ") and "micro1.json" in out.errors[0]


def test_a_jsearch_crash_is_one_error_line_and_its_requests_still_count(monkeypatch):
    """Dexter 2: JSearch sat outside the per-source guard and its requests vanished from the monthly counter."""
    from src.job_hunt import sources

    def crashing(cfg, queries, fetch, *, api_key, requests_left, day, result=None):
        result.requests_made = 3
        raise AttributeError("'int' object has no attribute 'strip'")

    monkeypatch.setattr(sources, "fetch_jsearch", crashing)
    out = _collect(_cfg([]), _routes())
    assert out.jsearch_requests == 3
    assert [e for e in out.errors if e.startswith("jsearch")] == ["jsearch: 'int' object has no attribute 'strip'"]
    assert len(out.postings) == 2 + 2 + 3  # the other sources carried on: remoteok, wwr, tims


def test_an_unrecognised_remoteok_footer_is_a_run_warning_not_a_silent_flag_on_every_match():
    """Miguel Y3: if RemoteOK rewords its footer, the pattern stops matching and the text reaches the guard.
    The run must say so, instead of every RemoteOK match quietly waiting behind 'draft anyway'."""
    from src.job_hunt.http import Response
    from tests.job_hunt.helpers import fixture_text

    fetch = _routes()
    fetch.routes["GET " + ROK] = Response(200, fixture_text("remoteok_footer.json"))
    out = _collect(_cfg([]), fetch)
    warnings = [n for n in out.notes if n.startswith("RemoteOK footer not recognised")]
    assert warnings == ["RemoteOK footer not recognised in 1 posting(s): its wording may have changed, and those "
                        "postings keep the footer text (the guard will flag it)."]   # Lookalike Co only


def test_a_reworded_footer_trips_the_warning_and_a_normal_feed_does_not():
    import json

    from src.job_hunt.http import Response

    reworded = [{"legal": "x"}, {"id": "1", "company": "A", "position": "Sound Designer", "url": "https://remoteok.com/1",
                                 "date": "2026-11-06T10:00:00+00:00",
                                 "description": "<p>Please mention the word **ABC** and tag XYZ12345 when applying "
                                                "(#XYZ12345). This is an experimental feature.</p>"}]
    fetch = _routes()
    fetch.routes["GET " + ROK] = Response(200, json.dumps(reworded))
    assert any(n.startswith("RemoteOK footer not recognised in 1") for n in _collect(_cfg([]), fetch).notes)
    assert not any("RemoteOK" in n for n in _collect(_cfg([]), _routes()).notes)       # remoteok.json has no footer


def test_jsearch_skip_becomes_a_note():
    out = _collect(_cfg([]), _routes(), key=None)
    assert out.notes == ["JSearch: JSEARCH_API_KEY isn't set; skipped"] and out.jsearch_requests == 0

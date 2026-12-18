import json
import os
from datetime import datetime, timezone

import pytest

from src.job_hunt.config import Micro1Cfg
from src.job_hunt.http import FixtureFetch, Response, build_url
from src.job_hunt.normalize import normalize_url, parse_datetime
from src.job_hunt.sources.base import SourceError
from src.job_hunt.sources.micro1 import fetch_micro1, page_params, read_micro1_file, write_micro1_file
from tests.job_hunt.helpers import fixture_text

CFG = Micro1Cfg(page_size=2, max_pages=5)


def _key(page):
    return "POST " + build_url(CFG.url, page_params(CFG, page))


def test_maps_the_recorded_response_fields():
    fetch = FixtureFetch({_key(1): Response(200, fixture_text("micro1_page1.json")),
                          _key(2): Response(200, '{"total": 3, "data": []}')})
    first, second, third = fetch_micro1(CFG, fetch)
    assert (first.title, first.company, first.source, first.track_hint) == (
        "Paid Photo Contributor Opportunity (Cousins)", "micro1", "micro1", "")
    assert first.url == normalize_url(
        "https://jobs.micro1.ai/post/fc5ff2a7-42c3-47dc-b313-122ff814d9ee?utm_source=micro1&utm_medium=job_portal")
    assert "utm_" not in first.url
    assert first.posted_at == datetime(2026, 11, 7, 3, 25, 58, tzinfo=timezone.utc)
    assert first.location == "Not Specified"
    assert second.title == "PhD Scientist – STEM Expert"
    assert third.title == "Computational Bioscience Expert (Python)"


def test_a_skills_list_becomes_a_skills_line_and_the_pay_a_second_line():
    fetch = FixtureFetch({_key(1): Response(200, fixture_text("micro1_page1.json")),
                          _key(2): Response(200, '{"total": 3, "data": []}')})
    first, _, third = fetch_micro1(CFG, fetch)
    assert first.description == ("Skills: Selfies, Video Recordings, Attention to Detail, Follow Instructions\n"
                                 "Pay: $139–140/hour")
    assert third.description == "Skills: Python, Biology, Medicine, Materials, Neuroscience\nPay: $60–120/hour"
    assert first.raw_html == ""


def test_pay_is_left_out_when_the_rate_is_missing_or_not_numeric():
    cfg = Micro1Cfg(page_size=10, max_pages=1)
    items = [
        {"job_id": "a", "job_name": "A", "skills": ["x"], "ideal_hourly_rate": None},
        {"job_id": "b", "job_name": "B", "skills": ["x"], "ideal_hourly_rate": {"min": None, "max": "n/a"}},
        {"job_id": "c", "job_name": "C", "skills": ["x"]},
        {"job_id": "d", "job_name": "D", "skills": ["x"], "ideal_hourly_rate": {"min": 12.5, "max": 20}},
    ]
    fetch = FixtureFetch({"POST " + build_url(cfg.url, page_params(cfg, 1)):
                          Response(200, json.dumps({"total": 4, "data": items}))})
    a, b, c, d = fetch_micro1(cfg, fetch)
    assert a.description == b.description == c.description == "Skills: x"
    assert d.description == "Skills: x\nPay: $12.5–20/hour"


def test_a_string_description_still_goes_through_the_html_path():
    cfg = Micro1Cfg(page_size=10, max_pages=1, fields={"id": "id", "title": "title", "description": "description"})
    body = '{"total": 1, "data": [{"id": "a", "title": "AI Trainer", "description": "<p>Grade tasks.</p>"}]}'
    fetch = FixtureFetch({"POST " + build_url(cfg.url, page_params(cfg, 1)): Response(200, body)})
    (p,) = fetch_micro1(cfg, fetch)
    assert p.description == "Grade tasks." and p.raw_html == "<p>Grade tasks.</p>"
    assert p.url == "https://jobs.micro1.ai/post/a"  # url_template fallback


def test_the_naive_listing_timestamp_reads_as_utc():
    assert parse_datetime("2026-11-07 03:25:58") == datetime(2026, 11, 7, 3, 25, 58, tzinfo=timezone.utc)


def test_posts_the_documented_body_and_query():
    fetch = FixtureFetch({_key(1): Response(200, '{"total": 0, "data": []}')})
    fetch_micro1(CFG, fetch)
    method, url, body = fetch.calls[0]
    assert (method, body) == ("POST", {"action": "get_all_jobs", "filters": {"type": ["EXPERT"]}})
    assert url == "https://prod-api.micro1.ai/api/v1/job/portal?keyword=&limit=2&page=1"


def _page(*job_ids, total):
    items = [{"job_id": j, "job_name": f"AI Trainer {j}", "skills": ["d"]} for j in job_ids]
    return Response(200, json.dumps({"total": total, "data": items}))


def test_stops_at_total_and_at_the_page_cap():
    fetch = FixtureFetch({_key(p): _page("x", "y", total=1000) for p in range(1, 10)})
    fetch_micro1(CFG, fetch)
    assert len(fetch.calls) == 5  # max_pages
    two = Micro1Cfg(page_size=3, max_pages=5)
    fetch2 = FixtureFetch({"POST " + build_url(two.url, page_params(two, 1)): Response(200, fixture_text("micro1_page1.json"))})
    fetch_micro1(two, fetch2)
    assert len(fetch2.calls) == 1  # total 3 reached after page 1


def test_a_server_that_caps_pages_below_page_size_is_still_read_up_to_total():
    """Dexter 3: page_size 5 but the server sends 2 a page, total 6: three requests, six items."""
    cfg = Micro1Cfg(page_size=5, max_pages=5)

    def key(n):
        return "POST " + build_url(cfg.url, page_params(cfg, n))

    fetch = FixtureFetch({key(1): _page("a", "b", total=6), key(2): _page("c", "d", total=6), key(3): _page("e", "f", total=6)})
    assert [p.title for p in fetch_micro1(cfg, fetch)] == [f"AI Trainer {j}" for j in "abcdef"]
    assert len(fetch.calls) == 3


def test_without_a_total_a_short_page_is_the_last_one():
    cfg = Micro1Cfg(page_size=5, max_pages=5)
    key = "POST " + build_url(cfg.url, page_params(cfg, 1))
    fetch = FixtureFetch({key: Response(200, '{"data": [{"job_id": "a", "job_name": "AI Trainer", "skills": ["d"]}]}')})
    assert len(fetch_micro1(cfg, fetch)) == 1 and len(fetch.calls) == 1


def test_items_missing_a_title_are_skipped_and_dotted_paths_work():
    cfg = Micro1Cfg(page_size=10, max_pages=1, fields={"id": "id", "title": "job.name", "description": "job.text"})
    body = '{"total": 2, "data": [{"id": "a", "job": {"name": "AI Trainer", "text": "t"}}, {"id": "b", "job": {}}]}'
    fetch = FixtureFetch({"POST " + build_url(cfg.url, page_params(cfg, 1)): Response(200, body)})
    assert [p.title for p in fetch_micro1(cfg, fetch)] == ["AI Trainer"]


# --- mode: file (the PC fetches, the VPS reads the vault file) -------------------------------------------------

FILE_NOW = datetime(2026, 11, 8, 12, tzinfo=timezone.utc)


def _items():
    return json.loads(fixture_text("micro1_page1.json"))["data"]


def _write_file(path, fetched_at, items=None, total=3):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"fetched_at": fetched_at, "total": total, "data": _items() if items is None else items}),
                    encoding="utf-8")


def test_file_mode_reads_and_maps_exactly_like_the_http_path(tmp_path):
    path = tmp_path / "micro1.json"
    _write_file(path, "2026-11-08T06:00:00+00:00")
    postings, notices = read_micro1_file(CFG, path, FILE_NOW)
    assert [p.title for p in postings] == [
        "Paid Photo Contributor Opportunity (Cousins)", "PhD Scientist – STEM Expert",
        "Computational Bioscience Expert (Python)"]
    assert postings[0].description.startswith("Skills: Selfies") and postings[0].source == "micro1"
    assert notices == []


def test_a_missing_file_is_a_source_error_naming_the_path(tmp_path):
    with pytest.raises(SourceError, match="micro1.json"):
        read_micro1_file(CFG, tmp_path / "micro1.json", FILE_NOW)


@pytest.mark.parametrize("text", ["not json", "[]", '{"data": "x"}', '{"fetched_at": "2026-11-08T06:00:00Z"}'])
def test_an_unparseable_file_is_a_source_error(tmp_path, text):
    path = tmp_path / "micro1.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(SourceError):
        read_micro1_file(CFG, path, FILE_NOW)


def test_a_file_whose_items_all_fail_to_map_is_a_source_error(tmp_path):
    """Dexter 2: a renamed title field must not read as 'no jobs today'."""
    path = tmp_path / "micro1.json"
    _write_file(path, "2026-11-08T06:00:00+00:00", items=[{"job_id": "a", "title": "AI Trainer"}], total=1)
    with pytest.raises(SourceError, match="no usable listings"):
        read_micro1_file(CFG, path, FILE_NOW)
    _write_file(path, "2026-11-08T06:00:00+00:00", items=[], total=0)
    with pytest.raises(SourceError, match="no usable listings"):
        read_micro1_file(CFG, path, FILE_NOW)


def test_a_file_older_than_the_limit_is_still_used_with_a_notice(tmp_path):
    path = tmp_path / "micro1.json"
    _write_file(path, "2026-11-05T06:00:00+00:00")  # 3 days and 6 hours old
    postings, notices = read_micro1_file(CFG, path, FILE_NOW)
    assert len(postings) == 3
    assert notices == ["micro1 file is 3 days old: is the PC's daily fetch running?"]


def test_the_age_limit_is_inclusive_and_comes_from_the_config(tmp_path):
    path = tmp_path / "micro1.json"
    _write_file(path, "2026-11-06T12:00:00+00:00")  # exactly 48 hours
    assert read_micro1_file(CFG, path, FILE_NOW)[1] == []
    tight = Micro1Cfg(page_size=2, max_pages=5, max_file_age_hours=24)
    assert read_micro1_file(tight, path, FILE_NOW)[1] == ["micro1 file is 2 days old: is the PC's daily fetch running?"]


@pytest.mark.parametrize("fetched_at, wording", [
    ("2026-11-07T06:00:00+00:00", "1 day"),    # 1 day 6 hours
    ("2026-11-08T10:30:00+00:00", "1 hour"),   # 1 hour 30 minutes
    ("2026-11-08T07:00:00+00:00", "5 hours"),
])
def test_the_notice_pluralises_days_and_hours(tmp_path, fetched_at, wording):
    path = tmp_path / "micro1.json"
    _write_file(path, fetched_at)
    tight = Micro1Cfg(page_size=2, max_pages=5, max_file_age_hours=1)
    assert read_micro1_file(tight, path, FILE_NOW)[1] == [f"micro1 file is {wording} old: is the PC's daily fetch running?"]


def test_a_file_without_a_readable_fetched_at_counts_as_stale(tmp_path):
    path = tmp_path / "micro1.json"
    _write_file(path, "garbage")
    postings, notices = read_micro1_file(CFG, path, FILE_NOW)
    assert len(postings) == 3 and len(notices) == 1 and "age is unknown" in notices[0]


def test_a_file_holding_fewer_listings_than_the_api_total_says_so(tmp_path):
    path = tmp_path / "micro1.json"
    _write_file(path, "2026-11-08T06:00:00+00:00", total=368)
    _, notices = read_micro1_file(CFG, path, FILE_NOW)
    assert notices == ["micro1 file holds 3 of 368 listings: max_pages cut the fetch short."]


def test_write_micro1_file_writes_every_item_with_a_utc_timestamp_and_no_temp_left(tmp_path):
    fetch = FixtureFetch({_key(1): Response(200, fixture_text("micro1_page1.json")),
                          _key(2): Response(200, '{"total": 3, "data": []}')})
    path = tmp_path / "Job Hunt" / "_sources" / "micro1.json"
    result = write_micro1_file(CFG, fetch, path, FILE_NOW)
    assert (result.listings, result.raw, result.total, result.truncated) == (3, 3, 3, False)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["fetched_at"] == "2026-11-08T12:00:00+00:00" and saved["total"] == 3
    assert saved["data"] == _items()
    assert [p.name for p in path.parent.iterdir()] == ["micro1.json"]


def test_the_file_is_ascii_so_a_lone_surrogate_cannot_break_the_write(tmp_path):
    """Dexter 4: a half emoji from an upstream substring() made json.dump raise UnicodeEncodeError."""
    items = [{"job_id": "a", "job_name": "Data Labeling \ud83d", "skills": ["x"]}]
    fetch = FixtureFetch({_key(1): Response(200, json.dumps({"total": 1, "data": items}))})
    path = tmp_path / "micro1.json"
    write_micro1_file(CFG, fetch, path, FILE_NOW)
    assert path.read_bytes().isascii()
    assert read_micro1_file(CFG, path, FILE_NOW)[0][0].title.startswith("Data Labeling")


def test_the_count_is_of_mapped_postings_and_unmappable_items_are_refused(tmp_path):
    """Dexter 2: three raw items but no title field means the mapping broke; the old file stays."""
    path = tmp_path / "micro1.json"
    path.write_text("OLD", encoding="utf-8")
    bad = [{"job_id": j, "title": "AI Trainer"} for j in "abc"]
    fetch = FixtureFetch({_key(1): Response(200, json.dumps({"total": 3, "data": bad}))})
    with pytest.raises(SourceError, match="no usable listings"):
        write_micro1_file(CFG, fetch, path, FILE_NOW)
    assert path.read_text(encoding="utf-8") == "OLD"
    mixed = [{"job_id": "a", "job_name": "AI Trainer", "skills": ["x"]}, {"job_id": "b"}]
    fetch = FixtureFetch({_key(1): Response(200, json.dumps({"total": 2, "data": mixed}))})
    result = write_micro1_file(CFG, fetch, path, FILE_NOW)
    assert (result.listings, result.raw) == (1, 2)


def test_a_truncated_listing_is_reported(tmp_path):
    cfg = Micro1Cfg(page_size=2, max_pages=2)
    fetch = FixtureFetch({_key(1): _page("a", "b", total=9), _key(2): _page("c", "d", total=9)})
    result = write_micro1_file(cfg, fetch, tmp_path / "micro1.json", FILE_NOW)
    assert (result.raw, result.total, result.truncated) == (4, 9, True)
    assert json.loads((tmp_path / "micro1.json").read_text(encoding="utf-8"))["total"] == 9


@pytest.mark.parametrize("page2", [Response(500, "boom"), Response(200, "not json"), Response(200, "[1, 2]")])
def test_a_failure_on_page_two_keeps_the_old_file(tmp_path, page2):
    path = tmp_path / "micro1.json"
    path.write_text("OLD", encoding="utf-8")
    fetch = FixtureFetch({_key(1): _page("a", "b", total=4), _key(2): page2})
    with pytest.raises(SourceError):
        write_micro1_file(CFG, fetch, path, FILE_NOW)
    assert path.read_text(encoding="utf-8") == "OLD"
    assert [p.name for p in tmp_path.iterdir()] == ["micro1.json"]


def test_a_failed_fetch_keeps_the_old_file(tmp_path):
    path = tmp_path / "micro1.json"
    path.write_text("OLD", encoding="utf-8")
    fetch = FixtureFetch({_key(1): Response(403, "forbidden")})
    with pytest.raises(SourceError, match="403"):
        write_micro1_file(CFG, fetch, path, FILE_NOW)
    assert path.read_text(encoding="utf-8") == "OLD"
    assert [p.name for p in tmp_path.iterdir()] == ["micro1.json"]


def test_a_fetch_that_returns_no_items_does_not_overwrite_the_old_file(tmp_path):
    path = tmp_path / "micro1.json"
    path.write_text("OLD", encoding="utf-8")
    fetch = FixtureFetch({_key(1): Response(200, '{"total": 0, "data": []}')})
    with pytest.raises(SourceError, match="no usable listings"):
        write_micro1_file(CFG, fetch, path, FILE_NOW)
    assert path.read_text(encoding="utf-8") == "OLD"


def test_an_os_error_during_the_replace_is_a_source_error_and_cleans_up(tmp_path, monkeypatch):
    """Dexter 4 / Miguel Y5: Obsidian or Defender holding the file open makes os.replace raise PermissionError."""
    path = tmp_path / "micro1.json"
    path.write_text("OLD", encoding="utf-8")

    def locked(src, dst):
        raise PermissionError("file in use")

    monkeypatch.setattr(os, "replace", locked)
    fetch = FixtureFetch({_key(1): Response(200, fixture_text("micro1_page1.json"))})
    with pytest.raises(SourceError, match="cannot write .*micro1.json.*file in use"):
        write_micro1_file(CFG, fetch, path, FILE_NOW)
    assert path.read_text(encoding="utf-8") == "OLD"
    assert [p.name for p in tmp_path.iterdir()] == ["micro1.json"]  # the dot-prefixed temp file is gone


def test_the_temp_file_is_dot_prefixed_so_a_half_written_one_is_easy_to_ignore(tmp_path, monkeypatch):
    seen = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda src, dst: (seen.append(os.path.basename(src)), real(src, dst))[1])
    fetch = FixtureFetch({_key(1): Response(200, fixture_text("micro1_page1.json"))})
    write_micro1_file(CFG, fetch, tmp_path / "micro1.json", FILE_NOW)
    assert seen == [".micro1.json.tmp"]

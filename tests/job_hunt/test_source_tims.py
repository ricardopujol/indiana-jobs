from datetime import datetime, timezone

import pytest

from src.job_hunt.config import TimsCfg
from src.job_hunt.http import Response
from src.job_hunt.sources.base import SourceError
from src.job_hunt.sources.tims import NO_DESC_PLACEHOLDER, _parse_csv, fetch_tims, parse_rows
from tests.job_hunt.helpers import fetch_serving, fixture_text

HEADER = "Company,Company Category,Job Category,Job,Job Type,Remote,Link,Added"
CFG = TimsCfg(url="https://sheet.test/export?format=csv", track="audio")


def _rows():
    return parse_rows(_parse_csv(fixture_text("tims.csv")), track="audio")


def _csv(*body_lines):
    return "\n".join([HEADER, *body_lines]) + "\n"


def test_skips_preamble_and_keeps_audio_rows_only():
    assert [j.company for j in _rows()] == ["BRIGHTLOOP", "Moonkettle Studios", "Old Audio Co"]


def test_region_becomes_a_remote_location_and_the_track_is_tagged():
    first = _rows()[0]
    assert (first.work_type, first.location, first.source, first.track_hint) == (
        "Remote", "Remote (Worldwide)", "tims", "audio")


def test_day_first_date_and_undated_row():
    jobs = _rows()
    assert jobs[0].posted_at == datetime(2026, 11, 5, tzinfo=timezone.utc)
    assert jobs[2].posted_at is None  # never stamped "now"


def test_strips_bom_and_trailing_carriage_returns():
    rows = _parse_csv("﻿" + _csv('Acme,Dev,Audio,"Sound Designer\r",FT,Worldwide,https://a.com/1,20.10.2026'))
    only = parse_rows(rows, track="audio")[0]
    assert (only.company, only.title) == ("Acme", "Sound Designer")


def test_quoted_commas_in_title():
    assert _rows()[1].title == "Audio Designer, Senior"


def test_short_row_is_skipped():
    assert parse_rows([HEADER.split(","), ["Acme", "Dev", "Audio"]], track="audio") == []


def test_description_placeholder_is_set():
    assert _rows()[0].description == NO_DESC_PLACEHOLDER


def test_without_a_header_row_the_first_row_is_skipped():
    rows = [["x"] * 8, ["Acme", "Dev", "Audio", "Composer", "FT", "Worldwide", "https://a.com/1", "20.10.2026"]]
    assert [j.title for j in parse_rows(rows, track="audio")] == ["Composer"]


def test_fetch_reads_the_csv():
    assert len(fetch_tims(CFG, fetch_serving((CFG.url, None, "tims.csv")))) == 3


def test_fetch_http_error_raises_source_error():
    with pytest.raises(SourceError, match="500"):
        fetch_tims(CFG, fetch_serving((CFG.url, None, Response(500, "oops"))))

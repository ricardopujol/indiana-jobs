from datetime import datetime, timezone

import pytest

from src.job_hunt.config import Studio
from src.job_hunt.http import Response
from src.job_hunt.sources.base import SourceError
from src.job_hunt.sources.greenhouse import URL, fetch_greenhouse
from tests.job_hunt.helpers import fetch_serving

RIOT = Studio(name="Riot Games", ats="greenhouse", slug="riotgames", track="audio")
ROUTE = (URL.format(slug="riotgames"), {"content": "true"})


def test_parses_jobs_into_postings():
    first, second = fetch_greenhouse(RIOT, fetch_serving((*ROUTE, "greenhouse_riotgames.json")))
    assert first.title == "Senior Sound Designer" and first.company == "Riot Games"
    assert first.url == "https://www.riotgames.com/en/work-with-us/job/9000001?gh_jid=9000001"
    assert first.source == "greenhouse:riotgames" and first.track_hint == "audio"
    assert first.location == "Remote - North America" and first.work_type == "Remote"
    assert first.posted_at == datetime(2026, 11, 5, 13, tzinfo=timezone.utc)  # first_published
    assert first.description == "Design sound for a live game. Wwise required.\n5+ years of game audio"
    assert "<strong>Wwise</strong>" in first.raw_html  # unescaped once: real markup for the guard
    assert second.posted_at == datetime(2026, 11, 4, 17, tzinfo=timezone.utc)  # falls back to updated_at
    assert second.work_type == "Not Specified"


def test_requests_the_content_endpoint():
    fetch = fetch_serving((*ROUTE, "greenhouse_riotgames.json"))
    fetch_greenhouse(RIOT, fetch)
    assert fetch.calls[0][1] == "https://boards-api.greenhouse.io/v1/boards/riotgames/jobs?content=true"


def test_missing_board_raises_source_error():
    with pytest.raises(SourceError, match="404"):
        fetch_greenhouse(RIOT, fetch_serving())


@pytest.mark.parametrize("body", ["[]", '"nope"', "42", "null"])
def test_a_non_object_payload_raises_a_clear_source_error(body):
    with pytest.raises(SourceError, match="unexpected payload"):
        fetch_greenhouse(RIOT, fetch_serving((*ROUTE, Response(200, body))))


def test_invalid_json_raises_source_error():
    with pytest.raises(SourceError, match="invalid JSON"):
        fetch_greenhouse(RIOT, fetch_serving((*ROUTE, Response(200, "<html>"))))

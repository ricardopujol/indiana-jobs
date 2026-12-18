from datetime import datetime, timezone

from src.job_hunt.config import Studio
from src.job_hunt.sources.ashby import URL, fetch_ashby
from tests.job_hunt.helpers import fetch_serving

ELEVEN = Studio(name="ElevenLabs", ats="ashby", slug="elevenlabs", track="audio")
ROUTE = (URL.format(slug="elevenlabs"), None)


def test_parses_listed_jobs_only():
    postings = fetch_ashby(ELEVEN, fetch_serving((*ROUTE, "ashby_elevenlabs.json")))
    assert [p.title for p in postings] == ["Audio Data Specialist (Contract)", "Account Executive"]


def test_fields_map_to_posting():
    first, third = fetch_ashby(ELEVEN, fetch_serving((*ROUTE, "ashby_elevenlabs.json")))
    assert (first.company, first.source, first.track_hint) == ("ElevenLabs", "ashby:elevenlabs", "audio")
    assert first.url == "https://jobs.ashbyhq.com/elevenlabs/7d1c0000-0000-4000-8000-00000000000a"
    assert (first.work_type, first.location) == ("Remote", "Remote")
    assert first.posted_at == datetime(2026, 11, 6, 8, 30, tzinfo=timezone.utc)
    assert "Trained ears required." in first.description and first.raw_html.startswith("<p>Rate")
    assert third.work_type == "Hybrid"
    assert third.description == "Sell software."  # falls back to descriptionHtml

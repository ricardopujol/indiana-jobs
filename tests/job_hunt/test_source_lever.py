from datetime import datetime, timezone

import pytest

from src.job_hunt.config import Studio
from src.job_hunt.http import Response
from src.job_hunt.sources.base import SourceError
from src.job_hunt.sources.lever import URL, _description, fetch_lever
from tests.job_hunt.helpers import fetch_serving

KABAM = Studio(name="Kabam", ats="lever", slug="kabam", track="audio")
ROUTE = (URL.format(slug="kabam"), {"mode": "json"})


def test_parses_postings():
    first, second = fetch_lever(KABAM, fetch_serving((*ROUTE, "lever_kabam.json")))
    assert (first.title, first.company, first.source, first.track_hint) == (
        "Audio Designer (Wwise)", "Kabam", "lever:kabam", "audio")
    assert first.url == "https://jobs.lever.co/kabam/b1f0c0de-0000-4000-8000-000000000001"
    assert (first.location, first.work_type) == ("Vancouver, Canada", "Hybrid")
    assert first.posted_at == datetime(2026, 11, 5, 15, tzinfo=timezone.utc)
    assert first.description == (
        "You will build sound for our games in Wwise.\n\n"
        "Requirements\n3+ years of game audio\nUnity\n\n"
        "Hybrid in Vancouver."
    )
    assert "<li>Unity</li>" in first.raw_html and "<div>Hybrid in Vancouver.</div>" in first.raw_html
    assert second.work_type == "Remote" and second.raw_html == ""
    assert second.posted_at == datetime(2026, 9, 1, tzinfo=timezone.utc)


def test_description_falls_back_to_opening_and_body():
    assert _description({"openingPlain": "Hello.", "descriptionBodyPlain": "Wwise work."}) == "Hello.\n\nWwise work."


def test_non_list_payload_raises_source_error():
    with pytest.raises(SourceError, match="unexpected"):
        fetch_lever(KABAM, fetch_serving((*ROUTE, Response(200, '{"ok": false}'))))

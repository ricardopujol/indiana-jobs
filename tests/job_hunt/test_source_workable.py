from datetime import datetime, timezone

from src.job_hunt.config import Studio
from src.job_hunt.sources.workable import URL, fetch_workable
from tests.job_hunt.helpers import fetch_serving

DEVOTED = Studio(name="Devoted Studios", ats="workable", slug="devoted-studios-1", track="audio")
ROUTE = (URL.format(slug="devoted-studios-1"), {"details": "true"})


def test_parses_jobs():
    first, second = fetch_workable(DEVOTED, fetch_serving((*ROUTE, "workable_devoted.json")))
    assert (first.title, first.company, first.source) == (
        "Senior Technical Sound Designer", "Devoted Studios", "workable:devoted-studios-1")
    assert first.url == "https://apply.workable.com/j/AB12CD34EF"
    assert (first.location, first.work_type) == ("Montreal, Quebec, Canada", "Remote")  # telecommuting
    assert first.posted_at == datetime(2026, 11, 3, tzinfo=timezone.utc)
    assert first.description == "Implement audio in Unity with FMOD."
    assert "<strong>Unity</strong>" in first.raw_html and first.track_hint == "audio"
    assert second.work_type == "Not Specified"


def test_asks_for_details():
    fetch = fetch_serving((*ROUTE, "workable_devoted.json"))
    fetch_workable(DEVOTED, fetch)
    assert fetch.calls[0][1].endswith("/accounts/devoted-studios-1?details=true")

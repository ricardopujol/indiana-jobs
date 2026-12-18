"""Shared test helpers for the job-hunt tests."""

from pathlib import Path

from src.job_hunt.http import FixtureFetch, Response, build_url

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "job_hunt"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fetch_serving(*routes) -> FixtureFetch:
    """routes: (url, params, fixture file name or Response) for GET requests."""
    table = {}
    for url, params, body in routes:
        table["GET " + build_url(url, params)] = body if isinstance(body, Response) else Response(200, fixture_text(body))
    return FixtureFetch(table)

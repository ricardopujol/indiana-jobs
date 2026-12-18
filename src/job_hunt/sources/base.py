"""Shared helpers for the job sources."""

from __future__ import annotations

from typing import Any, Mapping, Optional

from src.job_hunt.http import Fetch, FetchError


class SourceError(RuntimeError):
    """A source couldn't be read this run; the run carries on without it."""


def get_text(fetch: Fetch, url: str, *, params: Optional[Mapping[str, str]] = None,
             headers: Optional[Mapping[str, str]] = None) -> str:
    try:
        r = fetch("GET", url, params=params, headers=headers)
    except FetchError as e:
        raise SourceError(str(e)) from e
    if r.status != 200:
        raise SourceError(f"HTTP {r.status}")
    return r.text


def get_json(fetch: Fetch, url: str, *, params: Optional[Mapping[str, str]] = None,
             headers: Optional[Mapping[str, str]] = None) -> Any:
    import json

    text = get_text(fetch, url, params=params, headers=headers)
    try:
        return json.loads(text)
    except ValueError as e:
        raise SourceError(f"invalid JSON ({e})") from e

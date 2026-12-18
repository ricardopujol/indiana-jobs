"""No test resolves a real host name: every name resolves to one public documentation address unless a test says
otherwise (http.resolve_host is the seam the SSRF guard uses)."""

import pytest

from src.job_hunt import http

PUBLIC_IP = "93.184.216.34"


@pytest.fixture(autouse=True)
def _offline_resolver(monkeypatch):
    names: dict[str, list[str]] = {}

    def resolve(host):
        if host in names:
            if not names[host]:
                raise OSError(f"[Errno -2] Name or service not known: {host}")
            return names[host]
        return [PUBLIC_IP]

    monkeypatch.setattr(http, "resolve_host", resolve)
    return names   # a test sets names["evil.test"] = ["172.17.0.1"], or [] for a name that doesn't resolve

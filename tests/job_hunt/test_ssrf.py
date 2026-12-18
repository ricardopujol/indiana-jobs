"""Miguel B1: a third-party URL is fetched (or opened in the browser) only when its host resolves to public
addresses only. The resolver is faked (conftest: every name is public unless a test maps it)."""

import urllib.error
import urllib.request

import pytest

from src.job_hunt.http import _SafeRedirectHandler, host_is_public, is_public_http
from src.job_hunt.http import FixtureFetch, Response
from src.job_hunt.page_check import check_page


@pytest.mark.parametrize("url", [
    "http://localhost/x", "http://localhost./x", "http://LOCALHOST./x", "http://app.localhost/x",
    "http://printer.local/x", "http://metadata.google.internal/x", "http://127.0.0.1/x", "http://10.0.0.5/x",
    "http://172.17.0.1:3000/", "http://192.168.1.1/", "http://169.254.169.254/latest/meta-data/",
    "http://100.64.0.1/", "http://[::1]/", "http://[fe80::1]/", "http://0.0.0.0/",
    "file:///etc/passwd", "javascript:alert(1)", "data:text/html,hi", "ftp://example.com/x", "http:///x",
])
def test_these_are_never_public(url):
    assert not is_public_http(url) and not is_public_http(url, unresolved_ok=False)


@pytest.mark.parametrize("addresses", [["127.0.0.1"], ["172.17.0.1"], ["10.1.2.3"], ["93.184.216.34", "192.168.0.9"],
                                       ["::1"], ["fd00::1"], ["169.254.1.1"]])
def test_a_name_that_resolves_to_any_private_address_is_refused(_offline_resolver, addresses):
    _offline_resolver["evil.test"] = addresses
    assert not is_public_http("https://evil.test/job")
    assert not host_is_public("evil.test.")   # the trailing dot is the same name


def test_a_public_name_passes_and_an_unresolvable_one_only_where_allowed(_offline_resolver):
    _offline_resolver["gone.test"] = []
    assert is_public_http("https://jobs.example/1")
    assert is_public_http("https://gone.test/1")                           # the fetch reports the DNS failure itself
    assert not is_public_http("https://gone.test/1", unresolved_ok=False)  # the browser refuses it


def test_the_page_check_never_fetches_a_name_that_resolves_inside(_offline_resolver):
    _offline_resolver["rebind.test"] = ["172.17.0.1"]
    fetch = FixtureFetch({"GET https://rebind.test/job": Response(200, "<p>x</p>")})
    assert check_page(fetch, "https://rebind.test/job", check_location=False).status == "ok"
    assert fetch.calls == []


def test_an_apply_link_into_the_docker_network_is_never_fetched(_offline_resolver):
    _offline_resolver["dokploy.test"] = ["172.17.0.1"]
    job = "https://jobs.example/1"
    page = Response(200, '<main><p>Sound Designer</p><a href="https://dokploy.test:3000/">Apply now</a></main>')
    fetch = FixtureFetch({f"GET {job}": page})
    check_page(fetch, job, check_location=False)
    assert [c[1] for c in fetch.calls] == [job]


def _redirect(handler, old, new):
    req = urllib.request.Request(old)
    return handler.redirect_request(req, None, 302, "Found", {}, new)


def test_the_plain_fetch_refuses_a_public_redirect_into_a_private_host(_offline_resolver):
    _offline_resolver["evil.test"] = ["10.0.0.7"]
    h = _SafeRedirectHandler()
    for target in ("http://10.0.0.5/admin", "http://localhost./", "https://evil.test/x"):
        with pytest.raises(urllib.error.HTTPError):
            _redirect(h, "https://jobs.example/1", target)
    assert _redirect(h, "https://jobs.example/1", "https://careers.example/2") is not None
    assert _redirect(h, "http://127.0.0.1:8000/a", "http://127.0.0.1:8000/b") is not None   # local to local: tests

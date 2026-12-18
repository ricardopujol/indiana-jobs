import io
import urllib.error

import pytest

from src.job_hunt import http as jh_http
from src.job_hunt.http import FetchError, FixtureFetch, Response, build_url, urllib_fetch


def test_build_url_sorts_params_and_keeps_existing_query():
    assert build_url("https://a.test/x", {"b": "2", "a": "x y"}) == "https://a.test/x?a=x+y&b=2"
    assert build_url("https://a.test/x?mode=json", {"z": "1"}) == "https://a.test/x?mode=json&z=1"
    assert build_url("https://a.test/x", None) == "https://a.test/x"


def test_fixture_fetch_serves_routes_and_records_calls():
    f = FixtureFetch({"GET https://a.test/x?a=1": Response(200, '{"ok": true}')})
    r = f("GET", "https://a.test/x", params={"a": "1"})
    assert r.status == 200 and r.json() == {"ok": True}
    assert f.calls == [("GET", "https://a.test/x?a=1", None)]


def test_fixture_fetch_unknown_route_is_404():
    assert FixtureFetch({})("GET", "https://a.test/nope").status == 404


def test_fixture_fetch_from_dir_reads_manifest(tmp_path):
    (tmp_path / "x.json").write_text('{"jobs": []}', encoding="utf-8")
    (tmp_path / "manifest.json").write_text(
        '{"GET https://a.test/x": "x.json",'
        ' "GET https://a.test/q": {"file": "x.json", "status": 429,'
        ' "headers": {"X-Ratelimit-Requests-Remaining": "0"}}}',
        encoding="utf-8",
    )
    f = FixtureFetch.from_dir(tmp_path)
    assert f("GET", "https://a.test/x").json() == {"jobs": []}
    r = f("GET", "https://a.test/q")
    assert r.status == 429 and r.headers["x-ratelimit-requests-remaining"] == "0"


def test_urllib_fetch_turns_http_errors_into_responses(monkeypatch):
    def boom(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {"X-A": "1"}, io.BytesIO(b"nope"))

    monkeypatch.setattr(jh_http, "_urlopen", boom)
    r = urllib_fetch("GET", "https://a.test/x")
    assert (r.status, r.text, r.headers["x-a"]) == (404, "nope", "1")


def test_urllib_fetch_raises_fetch_error_on_network_failure(monkeypatch):
    def down(req, timeout):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(jh_http, "_urlopen", down)
    with pytest.raises(FetchError):
        urllib_fetch("GET", "https://a.test/x")


class _BigResp:
    status = 200
    headers = {}

    def __init__(self, size):
        self.size = size

    def read(self, n=-1):
        return b"x" * (self.size if n < 0 else min(self.size, n))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_an_oversize_response_is_a_fetch_error(monkeypatch):
    """Miguel Y4: a hostile or broken feed controls the body size; cap what's read."""
    monkeypatch.setattr(jh_http, "_urlopen", lambda req, timeout: _BigResp(10_000))
    with pytest.raises(FetchError, match="larger than 1000 bytes"):
        urllib_fetch("GET", "https://a.test/x", max_bytes=1000)


def test_a_response_exactly_at_the_cap_is_fine(monkeypatch):
    monkeypatch.setattr(jh_http, "_urlopen", lambda req, timeout: _BigResp(1000))
    assert len(urllib_fetch("GET", "https://a.test/x", max_bytes=1000).text) == 1000


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://a.test/x", "javascript:alert(1)", "//a.test/x", "a.test/x", ""])
def test_only_http_and_https_urls_are_fetched(monkeypatch, url):
    """Miguel Y7: urllib would happily open file: and ftp: URLs."""
    def never(req, timeout):
        raise AssertionError("urlopen was reached")

    monkeypatch.setattr(jh_http, "_urlopen", never)
    with pytest.raises(FetchError, match="http"):
        urllib_fetch("GET", url)


def _redirect(req, newurl):
    return jh_http._SafeRedirectHandler().redirect_request(req, io.BytesIO(b""), 302, "Found", {}, newurl)


def test_a_cross_host_redirect_drops_the_api_key_and_every_other_credential():
    import urllib.request

    req = urllib.request.Request("https://jsearch.p.rapidapi.com/search", headers={
        "X-RapidAPI-Key": "SECRET", "X-RapidAPI-Host": "jsearch.p.rapidapi.com", "Authorization": "Bearer T",
        "Cookie": "s=1", "User-Agent": "ua", "Accept": "application/json"})
    moved = _redirect(req, "https://evil.test/collect")
    names = {k.lower() for k in moved.headers} | {k.lower() for k in moved.unredirected_hdrs}
    assert names == {"user-agent", "accept"}


def test_a_same_host_redirect_keeps_the_headers():
    import urllib.request

    req = urllib.request.Request("https://jsearch.p.rapidapi.com/search", headers={"X-RapidAPI-Key": "SECRET"})
    assert "SECRET" in _redirect(req, "https://jsearch.p.rapidapi.com/v2/search").headers.values()


def test_a_redirect_to_a_non_http_url_is_refused():
    import urllib.error
    import urllib.request

    with pytest.raises(urllib.error.HTTPError):
        _redirect(urllib.request.Request("https://a.test/x"), "file:///etc/passwd")


def test_the_default_cap_is_five_megabytes():
    assert jh_http.DEFAULT_MAX_BYTES == 5_000_000


def test_urllib_fetch_sends_json_body(monkeypatch):
    seen = {}

    class _Resp:
        status = 200
        headers = {"Content-Type": "application/json"}

        def read(self, n=-1):
            return b"{}"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def ok(req, timeout):
        seen.update(method=req.get_method(), data=req.data, ctype=req.get_header("Content-type"))
        return _Resp()

    monkeypatch.setattr(jh_http, "_urlopen", ok)
    assert urllib_fetch("POST", "https://a.test/send", json_body={"a": 1}).status == 200
    assert seen == {"method": "POST", "data": b'{"a": 1}', "ctype": "application/json"}


def test_multipart_carries_the_fields_and_the_file_bytes(tmp_path):
    from src.job_hunt.http import build_multipart

    f = tmp_path / "CV – Acme.docx"
    f.write_bytes(b"PK\x03\x04binary\r\n--not-a-boundary")
    body, content_type = build_multipart({"chat_id": "42", "caption": "héllo"}, "document", f)
    boundary = content_type.split("boundary=")[1]
    assert content_type.startswith("multipart/form-data; boundary=") and body.count(f"--{boundary}".encode()) == 4   # two fields, the file, the end
    assert b'name="chat_id"\r\n\r\n42\r\n' in body
    assert "héllo".encode() in body
    assert b'name="document"; filename="CV - Acme.docx"' in body   # a plain ASCII file name
    assert b"PK\x03\x04binary\r\n--not-a-boundary" in body and body.endswith(f"--{boundary}--\r\n".encode())


def test_an_upload_to_a_non_http_url_is_refused(tmp_path):
    from src.job_hunt.http import urllib_upload

    f = tmp_path / "a.docx"
    f.write_bytes(b"x")
    with pytest.raises(FetchError):
        urllib_upload("file:///etc/passwd", {}, "document", f)

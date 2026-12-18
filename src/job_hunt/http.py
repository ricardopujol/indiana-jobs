"""The one door to the network. Sources and the Telegram sender take a Fetch,
so tests and `hunt run --fixtures` swap in recorded responses."""

from __future__ import annotations

import ipaddress
import json
import socket
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Protocol
from urllib.parse import urlencode, urlsplit

USER_AGENT = "resume-adapter-job-hunt/0.1"
DEFAULT_MAX_BYTES = 5_000_000  # a response bigger than this is a failure, not something to parse


class FetchError(RuntimeError):
    """The request never got an HTTP answer (DNS, refused, timeout)."""


@dataclass(frozen=True)
class Response:
    status: int
    text: str
    headers: Mapping[str, str] = field(default_factory=dict)  # lower-cased names
    url: str = ""   # where the answer came from after any redirects ("" when the fetch doesn't say)

    def json(self) -> Any:
        return json.loads(self.text)


class Fetch(Protocol):
    def __call__(
        self,
        method: str,
        url: str,
        *,
        params: Optional[Mapping[str, str]] = None,
        headers: Optional[Mapping[str, str]] = None,
        json_body: Any = None,
        timeout: float = 30.0,
    ) -> Response: ...


# Headers that may follow a redirect to another host. Everything else (API keys, Authorization, Cookie) stops.
_SAFE_ACROSS_HOSTS = frozenset({"user-agent", "accept", "accept-language", "content-type"})


def _getaddrinfo(host: str) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, None)]


# Host name -> its addresses. Raises OSError when it doesn't resolve. Tests swap it (no DNS in a test).
resolve_host: Callable[[str], list[str]] = _getaddrinfo


def host_is_public(host: str, *, unresolved_ok: bool = True) -> bool:
    """A host every address of which is global: never localhost (with or without the trailing dot), *.localhost,
    *.local, *.internal, a loopback/private/link-local/CGNAT literal, or a name that resolves to one (the Docker
    bridge 172.17/16 included). A name that doesn't resolve is `unresolved_ok` (the plain fetch reports it as a
    DNS failure; the browser refuses it)."""
    host = (host or "").strip().lower().rstrip(".")
    if not host or host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return False
    try:
        return ipaddress.ip_address(host.strip("[]")).is_global
    except ValueError:
        pass
    try:
        addresses = resolve_host(host)
    except (OSError, UnicodeError):
        return unresolved_ok
    if not addresses:
        return unresolved_ok
    try:
        return all(ipaddress.ip_address(a.split("%", 1)[0]).is_global for a in addresses)
    except ValueError:
        return False


def is_public_http(url: str, *, unresolved_ok: bool = True) -> bool:
    """http(s) to a host that is public when checked (host_is_public resolves the name now). Third-party URLs (an
    Apply link, a redirect hop, a page's request) must pass it before they are fetched. It can't stop a name that
    answers public now and private when the connection resolves it again (DNS rebinding): only a network egress
    rule closes that (accepted risk, see the Dockerfile)."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and host_is_public(host, unresolved_ok=unresolved_ok)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow redirects only to http(s), never from a public host into a private one, and never hand credentials
    to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme.lower() not in ("http", "https"):
            raise urllib.error.HTTPError(newurl, code, "redirect to a non-http(s) URL refused", headers, fp)
        if is_public_http(req.full_url) and not is_public_http(newurl):
            raise urllib.error.HTTPError(newurl, code, "redirect to a non-public host refused", headers, fp)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urlsplit(newurl).netloc.lower() != urlsplit(req.full_url).netloc.lower():
            for store in (new.headers, new.unredirected_hdrs):
                for name in [n for n in store if n.lower() not in _SAFE_ACROSS_HOSTS]:
                    del store[name]
        return new


_OPENER = urllib.request.build_opener(_SafeRedirectHandler)


def _urlopen(req, timeout):
    return _OPENER.open(req, timeout=timeout)


def build_url(url: str, params: Optional[Mapping[str, str]] = None) -> str:
    """Append params sorted by name, so fixture keys are predictable."""
    if not params:
        return url
    query = urlencode(sorted((str(k), str(v)) for k, v in params.items()))
    return f"{url}{'&' if '?' in url else '?'}{query}"


def urllib_fetch(
    method: str,
    url: str,
    *,
    params: Optional[Mapping[str, str]] = None,
    headers: Optional[Mapping[str, str]] = None,
    json_body: Any = None,
    timeout: float = 30.0,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> Response:
    full = build_url(url, params)
    if urlsplit(full).scheme.lower() not in ("http", "https") or not urlsplit(full).netloc:
        raise FetchError(f"{method} {full[:80]}: only http and https URLs are fetched")
    hdrs = {"User-Agent": USER_AGENT, **(headers or {})}
    data = None
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(full, data=data, headers=hdrs, method=method)
    try:
        with _urlopen(req, timeout) as r:
            data = r.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise FetchError(f"{method} {full}: response larger than {max_bytes} bytes")
            body = data.decode("utf-8", "replace")
            return Response(r.status, body, {k.lower(): v for k, v in r.headers.items()},
                            r.geturl() if hasattr(r, "geturl") else "")
    except urllib.error.HTTPError as e:
        body = e.read(max_bytes).decode("utf-8", "replace") if e.fp else ""
        return Response(e.code, body, {k.lower(): v for k, v in (e.headers or {}).items()})
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FetchError(f"{method} {full}: {e}") from e


class FixtureFetch:
    """Serves recorded responses keyed 'METHOD url-with-sorted-params'.

    Unknown routes answer 404, like a board that doesn't exist.
    """

    def __init__(self, routes: Mapping[str, Response]) -> None:
        self.routes = dict(routes)
        self.calls: list[tuple[str, str, Any]] = []

    @classmethod
    def from_dir(cls, directory: Path) -> "FixtureFetch":
        directory = Path(directory)
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        routes: dict[str, Response] = {}
        for key, spec in manifest.items():
            spec = {"file": spec} if isinstance(spec, str) else spec
            text = (directory / spec["file"]).read_text(encoding="utf-8")
            hdrs = {str(k).lower(): str(v) for k, v in (spec.get("headers") or {}).items()}
            routes[key] = Response(int(spec.get("status", 200)), text, hdrs)
        return cls(routes)

    def __call__(self, method, url, *, params=None, headers=None, json_body=None, timeout=30.0,
                 max_bytes=None) -> Response:
        full = build_url(url, params)
        self.calls.append((method, full, json_body))
        return self.routes.get(f"{method} {full}", Response(404, '{"error": "no fixture"}'))


def build_multipart(fields: Mapping[str, str], file_field: str, path: Path) -> tuple[bytes, str]:
    """A multipart/form-data body (the text fields, then one file) and its Content-Type header value."""
    boundary = "----jobhunt" + uuid.uuid4().hex
    name = "".join(c if 32 <= ord(c) < 127 and c not in ('"', "\\") else "-" for c in Path(path).name)   # a plain ASCII name
    parts: list[bytes] = []
    for key, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode("utf-8"))
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{name}"\r\n'
                 "Content-Type: application/octet-stream\r\n\r\n".encode("utf-8"))
    parts.append(Path(path).read_bytes())
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def urllib_upload(url: str, fields: Mapping[str, str], file_field: str, path: Path, *, timeout: float = 120.0,
                  max_bytes: int = DEFAULT_MAX_BYTES) -> Response:
    """POST a file with urllib (Telegram's sendDocument). Same rules as urllib_fetch: http(s) only, a size cap."""
    if urlsplit(url).scheme.lower() not in ("http", "https") or not urlsplit(url).netloc:
        raise FetchError("POST: only http and https URLs are fetched")
    body, content_type = build_multipart(fields, file_field, path)
    req = urllib.request.Request(url, data=body, headers={"User-Agent": USER_AGENT, "Content-Type": content_type},
                                 method="POST")
    try:
        with _urlopen(req, timeout) as r:
            return Response(r.status, r.read(max_bytes).decode("utf-8", "replace"),
                            {k.lower(): v for k, v in r.headers.items()})
    except urllib.error.HTTPError as e:
        return Response(e.code, e.read(max_bytes).decode("utf-8", "replace") if e.fp else "")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FetchError(f"POST upload failed: {type(e).__name__}") from None


MAX_RETRY_WAIT = 30.0   # never sleep longer than this for a rate limit: the press or the digest can wait that long


def retry_after_seconds(response: "Response") -> Optional[float]:
    """How long a 429 says to wait (Telegram: parameters.retry_after, or a Retry-After header), capped. None if
    the response isn't a rate limit."""
    if response.status != 429:
        return None
    wait: float = 1.0
    try:
        wait = float(response.json()["parameters"]["retry_after"])
    except (ValueError, KeyError, TypeError):
        try:
            wait = float(response.headers.get("retry-after", 1))
        except (TypeError, ValueError):
            wait = 1.0
    return min(max(wait, 0.0), MAX_RETRY_WAIT)

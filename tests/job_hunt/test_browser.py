import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from src.job_hunt.browser import APPLY_NAME, MAX_TABS, PlaywrightBrowser
from src.job_hunt.page_check import main_text


def test_a_private_url_is_never_opened_and_the_browser_never_starts(_offline_resolver):
    _offline_resolver["dokploy.test"] = ["172.17.0.1"]
    b = PlaywrightBrowser()
    for url in ("http://localhost:8090/", "http://localhost./", "http://10.0.0.1/job", "https://dokploy.test/",
                "file:///etc/passwd", "javascript:alert(1)"):
        assert b.read(url) is None, url
    assert b.unavailable is None   # refused before any start


def test_no_playwright_means_unavailable_with_the_reason(monkeypatch):
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)   # makes the import fail
    b = PlaywrightBrowser()
    assert b.read("https://example.com/job") is None
    assert "Playwright isn't installed" in b.unavailable
    assert b.read("https://example.com/job") is None   # not retried


def test_the_apply_name_rule():
    for name in ("Apply", "Apply now", "Apply for this job", "  apply on company site", "APPLY HERE"):
        assert APPLY_NAME.match(name), name
    for name in ("Apply filters", "Apply filter", "Easy apply", "Reapply", "Save", "Apply " + "x" * 60):
        assert not APPLY_NAME.match(name), name


# --- the route guard, with fake Playwright objects (no Chromium) ---

class FakeResponse:
    def __init__(self, status=200, location=None):
        self.status, self.headers = status, ({"location": location} if location else {})


class FakeRoute:
    def __init__(self, url, method="GET", resource_type="document", response=None):
        self.request = type("R", (), {"url": url, "method": method, "resource_type": resource_type})()
        self.response, self.did = response or FakeResponse(), []

    def abort(self):
        self.did.append("abort")

    def fetch(self, max_redirects=None):
        self.did.append(f"fetch:{max_redirects}")
        return self.response

    def fulfill(self, response=None):
        self.did.append("fulfill")

    def continue_(self):
        self.did.append("continue")


class FakeApi:
    """The context's request client: answers each hop from a {url: FakeResponse} map."""

    def __init__(self, route, hops):
        self.route, self.hops = route, hops

    def get(self, url, max_redirects=None):
        self.route.did.append(f"get:{url}:{max_redirects}")
        return self.hops[url]


def _routed(route, hops=None):
    PlaywrightBrowser()._route(route, FakeApi(route, hops or {}))
    return route.did


def test_the_route_lets_a_public_get_through_with_redirects_off():
    assert _routed(FakeRoute("https://jobs.example/1")) == ["fetch:0", "fulfill"]


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "post"])
def test_the_route_aborts_anything_but_a_get(method):
    assert _routed(FakeRoute("https://jobs.example/apply", method=method)) == ["abort"]


@pytest.mark.parametrize("kind", ["image", "media", "font"])
def test_the_route_skips_heavy_resources(kind):
    assert _routed(FakeRoute("https://cdn.example/x", resource_type=kind)) == ["abort"]


def test_the_route_aborts_a_subresource_or_navigation_to_a_private_host(_offline_resolver):
    _offline_resolver["rebind.test"] = ["172.17.0.1"]
    for url in ("http://172.17.0.1:3000/api", "http://localhost./", "https://rebind.test/x", "http://[::1]/"):
        for kind in ("document", "xhr", "script", "fetch"):
            assert _routed(FakeRoute(url, resource_type=kind)) == ["abort"], (url, kind)


def test_a_redirect_into_a_private_host_is_aborted_at_any_hop(_offline_resolver):
    _offline_resolver["inside.test"] = ["10.0.0.9"]
    for target in ("http://127.0.0.1:3000/", "https://inside.test/", "file:///etc/passwd", "http://localhost./"):
        assert _routed(FakeRoute("https://jobs.example/go", response=FakeResponse(302, target))) == [
            "fetch:0", "abort"], target
    assert _routed(FakeRoute("https://jobs.example/go", response=FakeResponse(302))) == ["fetch:0", "abort"]
    # public -> public -> private: the second hop is checked too
    route = FakeRoute("https://jobs.example/go", response=FakeResponse(302, "https://ats.example/1"))
    assert _routed(route, {"https://ats.example/1": FakeResponse(302, "http://172.17.0.1:3000/")}) == [
        "fetch:0", "get:https://ats.example/1:0", "abort"]


def test_a_public_redirect_chain_is_walked_and_only_its_end_reaches_the_browser():
    route = FakeRoute("https://jobs.example/go", response=FakeResponse(301, "http://ats.example/1"))
    hops = {"http://ats.example/1": FakeResponse(302, "/apply"), "http://ats.example/apply": FakeResponse(200)}
    assert _routed(route, hops) == ["fetch:0", "get:http://ats.example/1:0", "get:http://ats.example/apply:0",
                                    "fulfill"]


def test_an_endless_redirect_loop_is_aborted():
    route = FakeRoute("https://jobs.example/a", response=FakeResponse(302, "/a"))
    assert _routed(route, {"https://jobs.example/a": FakeResponse(302, "/a")})[-1] == "abort"


def test_a_route_fetch_that_fails_is_aborted():
    class Down(FakeRoute):
        def fetch(self, max_redirects=None):
            raise RuntimeError("connection refused")

    assert _routed(Down("https://jobs.example/1")) == ["abort"]


# --- the context, the controls and the tabs (fakes) ---

class FakeEl:
    def __init__(self, *, visible=True, formish=False, href=None):
        self.visible, self.formish, self.href = visible, formish, href

    def is_visible(self):
        return self.visible

    def evaluate(self, js):
        return self.formish

    def get_attribute(self, name):
        return self.href if name == "href" else None


class FakePage:
    url = "https://jobs.example/1"


@pytest.mark.parametrize("el,safe", [
    (FakeEl(), True), (FakeEl(href="/apply"), True), (FakeEl(href="#apply"), True),
    (FakeEl(href="https://ats.example/1"), True),
    (FakeEl(visible=False), False), (FakeEl(formish=True), False),
    (FakeEl(href="javascript:document.forms[0].submit()"), False), (FakeEl(href="file:///etc/passwd"), False),
    (FakeEl(href="data:text/html,x"), False), (FakeEl(href="http://172.17.0.1:3000/"), False),
])
def test_only_a_visible_control_with_no_form_and_a_public_link_is_clicked(el, safe):
    assert PlaywrightBrowser()._safe_control(FakePage(), el) is safe


def test_the_form_check_covers_owner_forms_formaction_and_script_posts():
    from src.job_hunt.browser import _FORMISH

    for needle in ("e.form", "closest('form')", "'form'", "formaction", "data-method", "data-remote"):
        assert needle in _FORMISH


class FakeBrowserObj:
    def __init__(self, fail=None):
        self.fail, self.kwargs = fail, None

    def new_context(self, **kwargs):
        if self.fail:
            raise self.fail
        self.kwargs = kwargs
        raise RuntimeError("stop here")   # the test only looks at the arguments


def test_a_context_never_accepts_downloads_and_blocks_service_workers():
    b = PlaywrightBrowser()
    b._browser = fake = FakeBrowserObj()
    assert b.read("https://jobs.example/1") is None
    assert fake.kwargs["accept_downloads"] is False and fake.kwargs["service_workers"] == "block"


def test_a_dead_chromium_is_noticed_once_and_never_used_again():
    b = PlaywrightBrowser()
    b._browser = FakeBrowserObj(fail=RuntimeError("Target page, context or browser has been closed"))
    assert b.read("https://jobs.example/1") is None
    assert "Chromium stopped" in b.unavailable and "has been closed" in b.unavailable
    assert b.read("https://jobs.example/2") is None and b._browser is None


class FakeTab:
    def __init__(self, ctx):
        self.ctx, self.closed = ctx, False

    def close(self):
        self.closed = True


def test_a_page_that_opens_tabs_has_the_extra_ones_closed():
    ctx = type("C", (), {})()
    ctx.pages = []
    b = PlaywrightBrowser()
    tabs = []
    for _ in range(MAX_TABS + 2):
        tab = FakeTab(ctx)
        ctx.pages.append(tab)
        tabs.append(tab)
        b._limit_tabs(ctx, tab)
    assert [t.closed for t in tabs] == [False] * MAX_TABS + [True, True]


class ClickCtx:
    def __init__(self, page, popup_before=None, popup_after=None):
        self.pages = [page] + ([popup_before] if popup_before else [])
        self._after = popup_after

    def clicked(self):
        if self._after:
            self.pages.append(self._after)


class ClickPage:
    def __init__(self, url="https://jobs.example/1"):
        self.url, self.loaded = url, 0

    def wait_for_load_state(self, *a, **k):
        self.loaded += 1

    def wait_for_timeout(self, ms):
        pass


def test_the_tab_read_is_the_one_the_click_opened_not_a_popup_from_before():
    page, early, opened = ClickPage(), ClickPage("https://ads.example/"), ClickPage("https://ats.example/1")
    ctx = ClickCtx(page, popup_before=early, popup_after=opened)
    control = type("Ctl", (), {"click": lambda self, timeout=0: ctx.clicked()})()
    assert PlaywrightBrowser()._click_through(ctx, page, control) is opened


# --- WebSockets, the host cache and the read deadline (Miguel R2-1, R2-2) ---

class RecordingContext:
    """Records what read() installs on a context, in order, and stops it at new_page()."""

    def __init__(self):
        self.calls, self.ws_handler = [], None

    def set_default_timeout(self, ms):
        self.calls.append("timeout")

    def route(self, pattern, handler):
        self.calls.append(f"route:{pattern}")

    def route_web_socket(self, pattern, handler):
        self.calls.append(f"route_web_socket:{pattern}")
        self.ws_handler = handler

    def on(self, event, handler):
        self.calls.append(f"on:{event}")

    def new_page(self):
        self.calls.append("new_page")
        raise RuntimeError("stop here")

    def close(self):
        self.calls.append("close")

    request = None


class FakeWs:
    def __init__(self):
        self.closed = self.connected = False

    def close(self):
        self.closed = True

    def connect_to_server(self):
        self.connected = True


def test_every_websocket_is_routed_never_connected_and_installed_before_the_page():
    ctx = RecordingContext()
    b = PlaywrightBrowser()
    b._browser = type("B", (), {"new_context": lambda self, **kw: ctx})()
    assert b.read("https://jobs.example/1") is None
    assert "route_web_socket:**/*" in ctx.calls
    assert ctx.calls.index("route_web_socket:**/*") < ctx.calls.index("new_page")
    assert ctx.calls.index("route:**/*") < ctx.calls.index("new_page")
    ws = FakeWs()
    ctx.ws_handler(ws)
    assert not ws.connected   # a routed socket reaches its server only through connect_to_server()


def test_one_lookup_per_host_per_read(monkeypatch):
    import src.job_hunt.browser as browser_mod

    looked = []
    monkeypatch.setattr(browser_mod, "_public_only", lambda url: looked.append(url) or True)
    b = PlaywrightBrowser()
    for i in range(50):
        assert _routed_with(b, FakeRoute(f"https://cdn.example/asset/{i}", resource_type="script")) == [
            "fetch:0", "fulfill"]
    assert len(looked) == 1
    b._host_ok = {}   # what read() does for each new page
    b._allow("https://cdn.example/x")
    assert len(looked) == 2


def test_a_read_past_its_budget_aborts_every_new_request():
    import time

    b = PlaywrightBrowser()
    b._deadline = time.monotonic() - 1
    assert _routed_with(b, FakeRoute("https://jobs.example/1")) == ["abort"]


def _routed_with(b, route):
    b._route(route, FakeApi(route, {}))
    return route.did


# --- the real browser, against local pages (opt-in: --run-browser; skipped when Chromium isn't installed) ---

JOB = """<html><body><main>
<h1>Sound Designer</h1><p id="loc"></p>
<form action="/submitted" method="post"><input name="email"><button>Apply</button></form>
<form id="owned" action="/submitted-owned" method="post"></form>
<button type="submit" form="owned">Apply</button>
<form action="/submitted-js" method="post"><button type="button" onclick="this.form.submit()">Apply now</button></form>
<a href="/submitted-ujs" data-method="post">Apply</a>
<a href="javascript:fetch('/submitted-js-link',{method:'POST'})">Apply</a>
<img src="/pixel.png">
<button id="go">Apply now</button>
<script>
document.getElementById('loc').textContent = 'Location: Lyon, France (on-site)';
fetch('/private/secret').catch(() => {});
try { new WebSocket(location.origin.replace('http', 'ws') + '/ws'); } catch (e) {}
document.getElementById('go').onclick = () => window.open('/go', '_blank');
</script></main></body></html>"""
APPLY_PAGE = "<html><body><main><p>Applying to Sound Designer, on-site in our Lyon studio.</p></main></body></html>"


@pytest.fixture
def site():
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def _send(self, body, status=200, location=None):
            data = body.encode()
            self.send_response(status)
            if location:
                self.send_header("Location", location)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            hits.append(("GET", self.path))
            if self.path == "/go":
                self._send("", 302, "/apply")   # the Apply button goes through a redirect, like a tracker
            elif self.path == "/apply":
                self._send(APPLY_PAGE)
            else:
                self._send(JOB)

        def do_POST(self):
            hits.append(("POST", self.path))
            self._send("submitted")

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", hits
    server.shutdown()


@pytest.mark.browser
def test_the_real_browser_clicks_the_one_safe_apply_follows_its_redirect_and_never_submits(site):
    base, hits = site

    def allow(url):   # the local test server stands for "public"; its /private paths for the inside network
        return url.startswith(base) and "/private" not in url

    with PlaywrightBrowser(timeout_seconds=15, allow=allow) as b:
        page = b.read(f"{base}/job")
        if page is None and b.unavailable:
            pytest.skip(f"Chromium isn't available here: {b.unavailable}")
    assert page is not None
    assert "Lyon, France" in main_text(page.posting_html)          # rendered by the page's script
    # the redirect was walked inside the route: the tab keeps the tracker URL, the text is the Apply page's
    assert page.apply_url == f"{base}/go" and "Lyon studio" in main_text(page.apply_html)
    assert not [p for m, p in hits if m == "POST"] and not [p for _, p in hits if p.startswith("/submitted")]
    assert ("GET", "/private/secret") not in hits and ("GET", "/pixel.png") not in hits
    assert not [p for _, p in hits if p.startswith("/ws")]   # the WebSocket never reached the server

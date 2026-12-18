"""The page check's headless browser: load a posting, click its Apply button, read where that leads. Nothing else.

Used only when a plain fetch can't read the posting (a bot wall, a JavaScript-only page, no Apply link): see
page_check.py. One Chromium for the whole run, started on the first page that needs it, a fresh context (no cookies,
no storage, no downloads, no service workers) per page, a short timeout.

It never types, fills or submits:
- it clicks one visible link or button whose name starts with "Apply" and that has nothing to do with a form (not
  inside one, not tied to one with form=/formaction=, no Rails-style data-method), and whose link, if it has one,
  goes to a public http(s) page (never file:, javascript:, data:);
- every HTTP(S) request the page makes goes through `_route`: anything but a GET, and anything to a host whose
  name, resolved when we check it, isn't public (localhost, the Docker network, private ranges: http.is_public_http)
  is aborted, at every redirect hop and for subresources too; images, media and fonts aren't loaded. Every
  WebSocket is routed and never connected to its server (`_ws_route`). What isn't closed: a name that resolves to a public address
  when we check it and to a private one when Playwright connects (DNS rebinding); only a network egress rule closes
  that (accepted risk, written in the Dockerfile);
- it reads the tab the click opened (or the same tab), closes every other tab the page opens, and stops there.

Playwright is an optional extra (`pip install '.[browser]'`, then `playwright install --with-deps --only-shell
chromium`); without it, or when Chromium can't start or dies, `unavailable` says why and `read` returns None: the
page check then judges what the plain fetch read.
"""

from __future__ import annotations

import logging
import re
import sys
import time
from typing import Any, Callable, Optional, Sequence
from urllib.parse import urljoin, urlsplit

from src.job_hunt.http import is_public_http
from src.job_hunt.page_check import HEADERS, BrowserPage

log = logging.getLogger(__name__)

APPLY_NAME = re.compile(r"^\s*apply\b(?!.*\bfilters?\b).{0,40}$", re.IGNORECASE | re.DOTALL)
_SKIPPED_RESOURCES = frozenset({"image", "media", "font"})
# Anything tied to a form: inside one, owned by one (form=), its own action (formaction=), or a link a script turns
# into a POST (Rails UJS data-method, data-remote).
_FORMISH = ("e => !!(e.form || e.closest('form') || e.hasAttribute('form') || e.hasAttribute('formaction')"
            " || e.hasAttribute('data-method') || e.hasAttribute('data-remote'))")
MAX_CANDIDATES = 5
MAX_TABS = 3              # the page's own tab, the one the click opened, and one spare; any more are closed
MAX_REDIRECTS = 10
NEW_TAB_WAIT_MS = 3000
READ_BUDGET_TIMEOUTS = 4  # one read may run this many page timeouts; after that every new request is aborted


def _public_only(url: str) -> bool:
    return is_public_http(url, unresolved_ok=False)


class PlaywrightBrowser:
    def __init__(self, *, timeout_seconds: float = 20.0, allow: Optional[Callable[[str], bool]] = None,
                 launch_args: Sequence[str] = ()) -> None:
        """`allow`: a URL check that replaces the public-host guard (tests); the default guard resolves each host
        once per read (`_host_ok` cache)."""
        self.unavailable: Optional[str] = None
        self._timeout_ms = int(timeout_seconds * 1000)
        self._allow = allow or self._public_cached
        self._host_ok: dict[tuple[str, str], bool] = {}   # (scheme, host) -> public, for the current read
        self._deadline: Optional[float] = None
        # --disable-dev-shm-usage: Docker's /dev/shm is 64 MB, too small for Chromium's shared memory (Linux only).
        # Not --disable-gpu: on Windows it leaves the headless shell with no network at all.
        self._args = [*(["--disable-dev-shm-usage"] if sys.platform.startswith("linux") else []), *launch_args]
        self._pw: Any = None
        self._browser: Any = None

    def __enter__(self) -> "PlaywrightBrowser":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _start(self) -> bool:
        if self._browser is not None:
            return True
        if self.unavailable:
            return False
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.unavailable = "Playwright isn't installed (pip install '.[browser]')"
            return False
        try:
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(headless=True, args=self._args)
        except Exception as e:   # noqa: BLE001 - a missing executable, a missing system library, no memory
            self._down(e, "couldn't start")
            return False
        return True

    def _down(self, e: BaseException, what: str) -> None:
        first = (str(e).strip().splitlines() or [""])[0]
        self.unavailable = f"Chromium {what}: {type(e).__name__}: {first}"[:300]
        self.close()

    def close(self) -> None:
        """Stop the Playwright driver, which ends the browser it launched. Not Browser.close(): on Windows it was
        seen to hang for minutes, where stopping the driver returns."""
        if self._pw is not None:
            try:
                self._pw.stop()
            except Exception:   # noqa: BLE001 - closing is best effort
                pass
        self._browser = self._pw = None

    def _public_cached(self, url: str) -> bool:
        """_public_only, one DNS lookup per host per read: a page naming one host a hundred times costs one."""
        try:
            parts = urlsplit(url)
            key = (parts.scheme.lower(), (parts.hostname or "").lower())
        except ValueError:
            return False
        if key not in self._host_ok:
            self._host_ok[key] = _public_only(url)
        return self._host_ok[key]

    @staticmethod
    def _ws_route(ws: Any) -> None:
        """Every WebSocket (context.route() only sees HTTP): routed here and never connected to its server. A routed
        socket reaches its server only through ws.connect_to_server(), which is never called; the page gets a socket
        to nowhere. Not ws.close(): called from this sync handler it hangs the read (seen on Playwright 1.63)."""

    def _route(self, route: Any, api: Any = None) -> None:
        """Every request of the page: only GETs to public hosts, no images, media or fonts. Redirects are walked
        here, hop by hop, each target checked (route.continue_() would follow them inside the network stack unseen,
        and a redirect handed back to the browser isn't routed again): the browser only ever gets the final answer.
        `api` is the context's request client, for the hops after the first."""
        request = route.request
        if self._deadline is not None and time.monotonic() > self._deadline:
            route.abort()   # this read has used its time: a page of slow names can't stall the run
            return
        if (request.method.upper() != "GET" or request.resource_type in _SKIPPED_RESOURCES
                or not self._allow(request.url)):
            route.abort()
            return
        url = request.url
        try:
            response = route.fetch(max_redirects=0)
            for _ in range(MAX_REDIRECTS):
                if not 300 <= response.status < 400:
                    route.fulfill(response=response)
                    return
                location = (response.headers or {}).get("location", "")
                url = urljoin(url, location)
                if not location or not self._allow(url) or api is None:
                    break
                response = api.get(url, max_redirects=0)
        except Exception:   # noqa: BLE001 - a refused connection, a timeout
            pass
        route.abort()

    def _settle(self, page: Any) -> None:
        try:
            page.wait_for_load_state("networkidle", timeout=min(self._timeout_ms, 5000))
        except Exception:   # noqa: BLE001 - a page that keeps polling is read as it is
            pass

    def _safe_control(self, page: Any, el: Any) -> bool:
        if not el.is_visible() or el.evaluate(_FORMISH):
            return False
        href = el.get_attribute("href")
        return href is None or href.strip().startswith("#") or self._allow(urljoin(page.url, href.strip()))

    def _apply_control(self, page: Any) -> Any:
        """The first visible link or button named Apply… that is safe to click (`_safe_control`), or None."""
        for role in ("link", "button"):
            found = page.get_by_role(role, name=APPLY_NAME)
            for i in range(min(found.count(), MAX_CANDIDATES)):
                el = found.nth(i)
                try:
                    if self._safe_control(page, el):
                        return el
                except Exception:   # noqa: BLE001 - detached while we looked
                    continue
        return None

    def _click_through(self, context: Any, page: Any, control: Any) -> Any:
        """Click once; the tab that click opened, or the same tab. Tabs the page opened before the click are not it."""
        before = {id(p) for p in context.pages}
        start_url = page.url
        control.click(timeout=self._timeout_ms)
        waited = 0
        while waited < NEW_TAB_WAIT_MS:
            opened = [p for p in context.pages if id(p) not in before]
            if opened:
                target = opened[0]
                target.wait_for_load_state("domcontentloaded", timeout=self._timeout_ms)
                return target
            if page.url != start_url:
                break
            page.wait_for_timeout(250)
            waited += 250
        page.wait_for_load_state("domcontentloaded", timeout=self._timeout_ms)
        return page

    def _limit_tabs(self, context: Any, new_page: Any) -> None:
        if len(context.pages) > MAX_TABS:
            try:
                new_page.close()
            except Exception:   # noqa: BLE001
                pass

    def read(self, url: str) -> Optional[BrowserPage]:
        """The posting's rendered HTML and, when an Apply button led somewhere readable, that page's. None when the
        browser can't run, has died (then `unavailable` says so), or the page fails to load."""
        self._host_ok = {}
        self._deadline = time.monotonic() + READ_BUDGET_TIMEOUTS * self._timeout_ms / 1000
        if not self._allow(url) or not self._start():
            return None
        try:
            context = self._browser.new_context(user_agent=HEADERS["User-Agent"], accept_downloads=False,
                                                service_workers="block")
        except Exception as e:   # noqa: BLE001 - Chromium died (an OOM on a hostile page): stop using it
            self._down(e, "stopped")
            return None
        try:
            context.set_default_timeout(self._timeout_ms)
            context.route("**/*", lambda route: self._route(route, context.request))
            context.route_web_socket("**/*", self._ws_route)   # before new_page: only later sockets are routed
            context.on("page", lambda p: self._limit_tabs(context, p))
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=self._timeout_ms)
            self._settle(page)
            posting = page.content()
            control = self._apply_control(page)
            if control is None:
                return BrowserPage(posting)
            try:
                target = self._click_through(context, page, control)
            except Exception as e:   # noqa: BLE001 - the click led nowhere: the posting alone is still worth judging
                log.info("Apply click on %s failed (%s)", url[:80], type(e).__name__)
                return BrowserPage(posting)
            self._settle(target)
            if not self._allow(target.url):
                return BrowserPage(posting)
            landed = target.content()
            return BrowserPage(posting, "" if landed == posting else landed, target.url)
        except Exception as e:   # noqa: BLE001 - one page, not the run
            log.warning("browser read of %s failed (%s: %s)", url[:80], type(e).__name__, str(e)[:160])
            return None
        finally:
            try:
                context.close()
            except Exception:   # noqa: BLE001
                pass

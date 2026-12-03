"""web-browser: the address check, the request policy, one page at a time and the limits.

Most tests run against a fake browser that drives the server's own route handler the way
Playwright does (every request, each redirect hop included, goes through it), so they need
neither Camoufox nor a network. RealBrowser starts Camoufox for real against fixtures on
this machine's loopback; it runs where Camoufox is installed (the image, in CI) and is
skipped elsewhere.
"""

import asyncio
import glob
import http.server
import importlib.util
import os
import pathlib
import shutil
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from mcp_servers import web_browser as wb

PUBLIC = "93.184.215.14"
FAKE_DNS = {
    "public.example": [PUBLIC],
    "cdn.example": ["2606:4700::6810:84e5"],
    "inner.example": ["10.0.0.5"],
    "mixed.example": [PUBLIC, "192.168.1.1"],
    "metadata.example": ["169.254.169.254"],
}


def fake_resolve(host):
    if host not in FAKE_DNS:
        raise socket_error()
    return FAKE_DNS[host]


def socket_error():
    import socket

    return socket.gaierror("no such host")


class Annotated(unittest.TestCase):
    """Prints each failure as a CI annotation (::error::), readable without the job log."""

    def run(self, result=None):
        result = result if result is not None else self.defaultTestResult()
        before = len(result.failures) + len(result.errors)
        outcome = super().run(result)
        for test, trace in (result.failures + result.errors)[before:]:
            print(f"::error title={test.id()}::" + trace[-1500:].replace("\n", "%0A"), flush=True)
        return outcome


class AddressCheck(Annotated):
    def test_public_and_non_public_addresses(self):
        for ip in (PUBLIC, "8.8.8.8", "2606:4700::6810:84e5"):
            self.assertTrue(wb.address_allowed(ip), ip)
        for ip in ("127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.0.1", "169.254.169.254", "100.64.0.1",
                   "100.127.255.254", "0.0.0.0", "224.0.0.1", "240.0.0.1", "255.255.255.255", "::1", "::",
                   "fe80::1", "fc00::1", "fd00:ec2::254", "::ffff:127.0.0.1", "::ffff:10.0.0.1",
                   "2002:a00:1::", "64:ff9b::a00:1", "2001::1", "ff02::1"):
            self.assertFalse(wb.address_allowed(ip), ip)

    def test_check_url(self):
        with mock.patch.object(wb, "resolve", fake_resolve):
            self.assertEqual(wb.check_url("https://public.example/a?b=c"), "https://public.example/a?b=c")
            wb.check_url("http://cdn.example:8080/")
            wb.check_url(f"http://{PUBLIC}/")
            for url, why in [
                ("ftp://public.example/", "only http and https"),
                ("file:///etc/passwd", "only http and https"),
                ("javascript:alert(1)", "only http and https"),
                ("https:///nohost", "no host"),
                ("https://user:pw@public.example/", "credentials"),
                ("https://inner.example/", "non-public"),
                ("https://mixed.example/", "non-public"),
                ("https://metadata.example/latest/meta-data/", "non-public"),
                ("http://169.254.169.254/", "non-public"),
                ("http://127.0.0.1:8000/", "non-public"),
                ("http://[::1]/", "non-public"),
                ("http://[::ffff:7f00:1]/", "non-public"),
                ("http://localhost/", "could not be resolved"),
                ("https://nowhere.example/", "could not be resolved"),
                ("https://public.example:99999/", "could not be parsed"),
                ("https://public.example/" + "a" * 2000, "at most 2000"),
            ]:
                with self.subTest(url=url[:60]), self.assertRaises(wb.Refused) as refused:
                    wb.check_url(url)
                self.assertIn(why, str(refused.exception))


# A fake browser. SITE maps a URL to (status, headers, body text, title, sub-requests).
SITE = {
    "https://public.example/": (200, {"content-length": "100"}, "Hello\x1b[31m from a public page.‮", "Home",
                                ["https://cdn.example/app.js", "http://inner.example/admin",
                                 "http://169.254.169.254/latest/meta-data/", "data:text/plain,x"]),
    "https://public.example/go-inside": (302, {"location": "http://inner.example/secret"}, "", "", []),
    "https://public.example/hop": (301, {"location": "https://public.example/"}, "", "", []),
    "http://inner.example/secret": (200, {}, "SECRET", "Secret", []),
    "https://public.example/huge": (200, {"content-length": str(wb.MAX_RESPONSE_BYTES + 1)}, "x", "Huge", []),
    "https://public.example/long": (200, {}, "abcdefghij" * 100, "Long", []),
    "https://public.example/captcha": (200, {}, "Please verify you are human to continue.", "Just a moment...", []),
    "https://public.example/login": (200, {}, "Email\nPassword", "Sign in", []),
    "https://public.example/slow": (200, {}, "late", "Slow", []),
}


class FakeRequest:
    def __init__(self, url, redirected_from=None):
        self.url = url
        self.redirected_from = redirected_from


class FakeRoute:
    def __init__(self, request):
        self.request = request
        self.outcome = None

    async def continue_(self):
        self.outcome = "continued"

    async def abort(self, code=None):
        self.outcome = "aborted"


class FakeResponse:
    def __init__(self, request, status, headers):
        self.request, self.status, self.headers = request, status, headers


class PageError(Exception):
    pass


class FakePage:
    def __init__(self, context):
        self.context = context
        self.url = "about:blank"
        self.listeners = []
        self._title = ""
        self._text = ""

    def on(self, event, handler):
        self.listeners.append(handler)

    async def _request(self, request):
        route = FakeRoute(request)
        await self.context.handler(route)
        self.context.browser.network.append((request.url, route.outcome))
        return route.outcome == "continued"

    async def goto(self, url, wait_until=None, timeout=None):
        self.context.browser.timeouts.append(timeout)
        request = FakeRequest(url)
        while True:
            if not await self._request(request):
                raise PageError("NS_ERROR_FAILURE")
            status, headers, body, title, subs = SITE[request.url]
            response = FakeResponse(request, status, headers)
            for listener in self.listeners:
                listener(response)
            if status in (301, 302):
                request = FakeRequest(headers["location"], redirected_from=request)
                continue
            break
        if request.url.endswith("/slow"):
            await asyncio.sleep(10)
        self.url, self._title, self._text = request.url, title, body
        for sub in subs:
            await self._request(FakeRequest(sub))
        return response

    async def wait_for_load_state(self, state, timeout=None):
        return None

    async def title(self):
        return self._title

    async def query_selector(self, selector):
        if selector == "input[type=password]":
            return object() if "Password" in self._text else None
        return object()

    async def inner_text(self, selector):
        return self._text


class FakeContext:
    def __init__(self, browser, options):
        self.browser, self.options = browser, options
        self.handler = None
        self.closed = False

    async def route(self, pattern, handler):
        self.handler = handler

    async def new_page(self):
        return FakePage(self)

    async def close(self):
        self.closed = True


class FakeBrowser:
    """Records every request with its outcome, every context, and how many are open at once."""

    def __init__(self):
        self.network, self.contexts, self.timeouts = [], [], []
        self.open = 0
        self.most_open = 0
        self.launches = 0

    async def new_context(self, **options):
        context = FakeContext(self, options)
        self.contexts.append(context)
        return context

    def launcher(self):
        browser = self

        class Launch:
            async def __aenter__(self):
                browser.launches += 1
                browser.open += 1
                browser.most_open = max(browser.most_open, browser.open)
                await asyncio.sleep(0.05)
                return browser

            async def __aexit__(self, *exc):
                browser.open -= 1

        async def launch(proxy_prefs):
            browser.proxy_prefs = proxy_prefs
            return Launch()

        return launch


def read(url, browser, **kwargs):
    async def go():
        return await wb.read(url, launcher=browser.launcher(), **kwargs)

    return asyncio.run(go())


class Policy(Annotated):
    def setUp(self):
        patcher = mock.patch.object(wb, "resolve", fake_resolve)
        patcher.start()
        self.addCleanup(patcher.stop)
        wb._slot = asyncio.Lock()

    def test_reads_a_public_page_and_blocks_the_pages_own_inward_requests(self):
        browser = FakeBrowser()
        result = read("https://public.example/", browser)
        self.assertEqual(result["url"], "https://public.example/")
        self.assertEqual(result["title"], "Home")
        self.assertEqual(result["text"], "Hello[31m from a public page.")
        self.assertEqual(result["blocked_requests"], 2)
        self.assertNotIn("note", result)
        self.assertEqual(dict(browser.network), {
            "https://public.example/": "continued",
            "https://cdn.example/app.js": "continued",
            "http://inner.example/admin": "aborted",
            "http://169.254.169.254/latest/meta-data/": "aborted",
            "data:text/plain,x": "continued",
        })
        context, = browser.contexts
        self.assertTrue(context.closed)
        self.assertEqual(context.options["accept_downloads"], False)
        self.assertEqual(context.options["service_workers"], "block")

    def test_refuses_a_non_public_url_before_starting_a_browser(self):
        browser = FakeBrowser()
        for url in ("http://inner.example/", "http://127.0.0.1/", "file:///etc/passwd", "http://[::1]:8000/"):
            with self.subTest(url=url):
                self.assertTrue(read(url, browser)["error"].startswith("refused:"))
        self.assertEqual(browser.launches, 0)

    def test_redirect_inward_is_aborted(self):
        browser = FakeBrowser()
        result = read("https://public.example/go-inside", browser)
        self.assertIn("error", result)
        self.assertNotIn("SECRET", str(result))
        self.assertEqual(browser.network[-1], ("http://inner.example/secret", "aborted"))
        self.assertTrue(browser.contexts[0].closed)

    def test_redirect_to_a_public_page_is_followed(self):
        browser = FakeBrowser()
        result = read("https://public.example/hop", browser)
        self.assertEqual(result["url"], "https://public.example/")

    def test_a_fresh_context_every_call(self):
        browser = FakeBrowser()
        read("https://public.example/", browser)
        read("https://public.example/", browser)
        self.assertEqual(browser.launches, 2)
        self.assertEqual(len(browser.contexts), 2)
        self.assertTrue(all(c.closed for c in browser.contexts))

    def test_one_page_at_a_time(self):
        browser = FakeBrowser()

        async def go():
            launch = browser.launcher()
            return await asyncio.gather(*(wb.read("https://public.example/", launcher=launch) for _ in range(4)))

        results = asyncio.run(go())
        self.assertTrue(all(r.get("title") == "Home" for r in results), results)
        self.assertEqual(browser.launches, 4)
        self.assertEqual(browser.most_open, 1)

    def test_a_call_that_waits_too_long_is_refused(self):
        browser = FakeBrowser()

        async def go():
            await wb._slot.acquire()  # another call holds the browser
            try:
                return await wb.read("https://public.example/", launcher=browser.launcher())
            finally:
                wb._slot.release()

        with mock.patch.object(wb, "QUEUE_WAIT", 0.1):
            result = asyncio.run(go())
        self.assertTrue(result["error"].startswith("busy:"))
        self.assertEqual(browser.launches, 0)

    def test_total_time_limit(self):
        browser = FakeBrowser()
        started = time.monotonic()
        with mock.patch.object(wb, "TOTAL_TIMEOUT", 0.3):
            result = read("https://public.example/slow", browser)
        self.assertLess(time.monotonic() - started, 3)
        self.assertTrue(result["error"].startswith("timed out:"), result)
        self.assertTrue(browser.contexts[0].closed)
        self.assertFalse(wb._slot.locked())
        self.assertEqual(read("https://public.example/", browser)["title"], "Home")

    def test_navigation_timeout_is_passed_and_reported(self):
        browser = FakeBrowser()
        read("https://public.example/", browser)
        self.assertEqual(browser.timeouts, [wb.NAVIGATION_TIMEOUT * 1000])

        class TimeoutError_(Exception):
            pass

        TimeoutError_.__name__ = "TimeoutError"

        async def goto(self, url, **kwargs):
            raise TimeoutError_("Timeout 30000ms exceeded")

        with mock.patch.object(FakePage, "goto", goto):
            result = read("https://public.example/", browser)
        self.assertTrue(result["error"].startswith("timed out:"), result)

    def test_response_size_cap(self):
        result = read("https://public.example/huge", FakeBrowser())
        self.assertIn("over the", result["error"])

    def test_long_pages_come_in_parts(self):
        browser = FakeBrowser()
        first = read("https://public.example/long", browser, max_length=300)
        self.assertEqual((first["total_length"], len(first["text"]), first["next_start_index"]), (1000, 300, 300))
        last = read("https://public.example/long", browser, max_length=300, start_index=900)
        self.assertEqual(len(last["text"]), 100)
        self.assertNotIn("next_start_index", last)
        self.assertIn("past the end", read("https://public.example/long", browser, start_index=5000)["error"])
        self.assertIn("max_length", read("https://public.example/long", browser, max_length=0)["error"])
        self.assertIn("start_index", read("https://public.example/long", browser, start_index=-1)["error"])

    def test_captcha_and_login_walls_are_named_not_solved(self):
        browser = FakeBrowser()
        self.assertIn("CAPTCHA", read("https://public.example/captcha", browser)["note"])
        self.assertIn("login wall", read("https://public.example/login", browser)["note"])

    def test_base85_as_python_314_decodes_it(self):
        import base64

        for data in (b"", b"a", b"ab", b"abc", b"abcd", b"abcde", bytes(range(256))):
            encoded = base64.b85encode(data)
            self.assertEqual(wb.b85decode_314(encoded), data)
            self.assertEqual(wb.b85decode_314(encoded.decode()), data)
        self.assertEqual(wb.b85decode_314("VE"), b"a")
        self.assertEqual(wb.b85decode_314("0"), b"")  # a lone last character: no bytes, no error

    def test_fontconfig_goes_under_tmpdir_and_is_created(self):
        # CI runs the suite with a read-only root and no /tmp mount; /dev/shm is writable there.
        scratch = tempfile.mkdtemp(dir=None if os.access("/tmp", os.W_OK) else "/dev/shm")
        self.addCleanup(shutil.rmtree, scratch)
        utils = types.SimpleNamespace(INSTALL_DIR=pathlib.Path("/opt/cache/camoufox"))
        with mock.patch.dict(os.environ, {"TMPDIR": scratch}):
            target = wb._writable_fontconfig(utils)
        self.assertEqual(target, os.path.join(scratch, "camoufox", "fontconfig"))
        self.assertTrue(os.path.isdir(target))
        self.assertEqual(utils.INSTALL_DIR / "fontconfig", pathlib.Path(target))
        with mock.patch.dict(os.environ, {"TMPDIR": ""}):
            self.assertEqual(wb.fontconfig_dir(), "/tmp/camoufox/fontconfig")

    def test_the_browser_is_sent_through_the_proxy_with_no_way_around_it(self):
        browser = FakeBrowser()
        read("https://public.example/", browser)
        prefs = browser.proxy_prefs
        self.assertEqual(prefs["network.proxy.type"], 1)
        self.assertEqual(prefs["network.proxy.http"], "127.0.0.1")
        self.assertEqual(prefs["network.proxy.ssl"], "127.0.0.1")
        self.assertEqual(prefs["network.proxy.no_proxies_on"], "")
        self.assertTrue(prefs["network.proxy.allow_hijacking_localhost"])
        self.assertFalse(prefs["network.proxy.failover_direct"])

    def test_proxy_refuses_inward_and_forwards_public(self):
        hits = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append((self.server.server_address[0], self.path))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        servers = []
        for host in ("127.0.0.1", "127.0.0.2"):
            srv = http.server.ThreadingHTTPServer((host, 0), Handler)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
            servers.append(srv)
        real = wb.address_allowed

        async def go():
            guard = wb.Guard()
            async with wb.FilterProxy(guard) as proxy:
                answers = []
                for srv, verb in ((servers[0], "GET"), (servers[1], "GET"), (servers[1], "CONNECT")):
                    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
                    authority = f"127.0.0.{1 if srv is servers[0] else 2}:{srv.server_address[1]}"
                    target = authority if verb == "CONNECT" else f"http://{authority}/x?y=1"
                    writer.write(f"{verb} {target} HTTP/1.1\r\nHost: {authority}\r\nProxy-Connection: keep-alive\r\n\r\n".encode())
                    await writer.drain()
                    answers.append(await asyncio.wait_for(reader.read(), timeout=5))
                    writer.close()
            return guard, answers

        with mock.patch.object(wb, "address_allowed", lambda ip: ip == "127.0.0.1" or real(ip)):
            guard, answers = asyncio.run(go())
        self.assertIn(b"200", answers[0].split(b"\r\n")[0])
        self.assertTrue(answers[0].endswith(b"ok"))
        self.assertIn(b"403", answers[1])
        self.assertIn(b"403", answers[2])
        self.assertEqual(hits, [("127.0.0.1", "/x?y=1")])
        self.assertEqual(len(guard.refused), 2)

    def test_text_is_data(self):
        self.assertEqual(wb.clean("a\x00b​c\r\nd\t e\n\n\n\nf"), "abc\nd e\n\nf")


class Tools(Annotated):
    def test_exactly_one_tool(self):
        tools = asyncio.run(wb.server.list_tools()) if hasattr(wb.server, "list_tools") else None
        if tools is None:
            self.skipTest("MCP SDK not installed")
        self.assertEqual([t.name for t in tools], ["read_page"])


@unittest.skipUnless(importlib.util.find_spec("camoufox"), "Camoufox is not installed (it is in the image)")
class RealBrowser(Annotated):
    """Camoufox for real, against two servers on loopback: 127.0.0.1 stands in for the
    public internet and 127.0.0.2 for an inward address. Nothing may reach 127.0.0.2."""

    def setUp(self):
        # The pod mounts an emptyDir at /tmp. CI runs the suite with a read-only root and no
        # /tmp mount, so Firefox's profile goes to Docker's /dev/shm tmpfs there instead.
        if not os.access("/tmp", os.W_OK):
            scratch = tempfile.mkdtemp(dir="/dev/shm")
            env = mock.patch.dict(os.environ, {"HOME": scratch, "TMPDIR": scratch})
            env.start()
            self.addCleanup(env.stop)
        self.inner_hits = []
        hits = self.inner_hits

        class Inner(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(b"SECRET")

            def log_message(self, *args):
                pass

        self.inner = http.server.ThreadingHTTPServer(("127.0.0.2", 0), Inner)
        inner_url = f"http://127.0.0.2:{self.inner.server_address[1]}"

        class Outer(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", f"{inner_url}/by-redirect")
                    self.end_headers()
                    return
                body = (
                    "<html><head><title>Fixture</title></head><body><h1>Visible words</h1>"
                    "<p style='display:none'>hidden words</p>"
                    f"<img src='{inner_url}/by-img'>"
                    f"<script>fetch('{inner_url}/by-fetch').catch(() => {{}});"
                    f"new Image().src = '{inner_url}/by-script-img';</script>"
                    "</body></html>"
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.outer = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Outer)
        self.outer_url = f"http://127.0.0.1:{self.outer.server_address[1]}"
        for srv in (self.inner, self.outer):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
        real = wb.address_allowed
        # Only for this test: 127.0.0.1 counts as public. 127.0.0.2 stays refused.
        patcher = mock.patch.object(wb, "address_allowed", lambda ip: ip == "127.0.0.1" or real(ip))
        patcher.start()
        self.addCleanup(patcher.stop)
        wb._slot = asyncio.Lock()

    def test_reads_a_page_and_nothing_reaches_inward(self):
        try:
            self._check()
        except BaseException as failure:
            # CI shows ::error:: lines as annotations, readable without the job log.
            print("::error title=RealBrowser::" + repr(failure)[:1500].replace("\n", "%0A"), flush=True)
            raise

    def _check(self):
        seen = []
        real_on_route = wb.Guard.on_route

        async def on_route(guard, route):
            seen.append(route.request.url)
            await real_on_route(guard, route)

        with mock.patch.object(wb.Guard, "on_route", on_route):
            result = asyncio.run(wb.read(f"{self.outer_url}/page"))
        self.assertEqual(self.inner_hits, [], {"routed": seen, "result": result})
        self.assertEqual(result.get("title"), "Fixture", result)
        # Camoufox wrote its fontconfig file where the server sent it, not into /opt.
        self.assertTrue(glob.glob(os.path.join(wb.fontconfig_dir(), "fonts-*.conf")), wb.fontconfig_dir())
        self.assertIn("Visible words", result["text"])
        self.assertNotIn("hidden words", result["text"])
        self.assertGreaterEqual(result.get("blocked_requests", 0), 1, {"routed": seen, "result": result})
        redirected = asyncio.run(wb.read(f"{self.outer_url}/redirect"))
        self.assertIn("error", redirected)
        self.assertNotIn("SECRET", str(redirected))
        self.assertEqual(self.inner_hits, [])


if __name__ == "__main__":
    unittest.main()

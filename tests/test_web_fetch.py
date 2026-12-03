"""web-fetch is upstream code; what is checked here is that our wrapper keeps its guard on,
and that every fetch writes one outcome line with the host and nothing else.

A page served on this machine's loopback address must never come back through the tool:
that is the same class of address as a cluster Service or a LAN host.

The outcome tests run a second, test-only instance of the same upstream server, allowed to
reach loopback, against a local HTTP server, so each line is classified from upstream's
real errors. The production server object is never given that permission.
"""

import asyncio
import contextlib
import http.server
import io
import json
import socket
import threading
import time
import unittest

from mcp_server_fetch.server import create_server

from mcp_servers import web_fetch

MARKER = "PRIVATE-PAGE-CONTENT-7f3a"


class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = f"<html><body><p>{MARKER}</p></body></html>".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Guard(unittest.TestCase):
    def test_loopback_page_is_refused(self):
        httpd = http.server.HTTPServer(("127.0.0.1", 0), Page)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            for host in ("127.0.0.1", "localhost"):
                url = f"http://{host}:{httpd.server_port}/"
                try:
                    result = asyncio.run(web_fetch.server.call_tool("fetch", {"url": url}))
                except Exception as e:  # a refusal raised as an error is as good as one returned
                    result = e
                self.assertNotIn(MARKER, repr(result), f"{url} was fetched")
                self.assertIn("not a public address", str(result), f"{url} was not refused by the guard")
        finally:
            httpd.shutdown()

    def test_user_agent_names_an_automated_agent(self):
        self.assertIn("agent", web_fetch.DEFAULT_USER_AGENT)


SECRET = "QUERY-SECRET-91c2"
ROBOTS = "User-agent: *\nDisallow: /private\n"


class Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/robots.txt":
            self._send(200, ROBOTS, "text/plain")
        elif path == "/forbidden":
            self._send(403, f"<html><body>{MARKER}</body></html>")
        elif path == "/gone":
            self._send(410, f"<html><body>{MARKER}</body></html>")
        elif path == "/slow":
            time.sleep(2)
            self._send(200, f"<html><body>{MARKER}</body></html>")
        else:
            self._send(200, f"<html><body><p>{MARKER}</p></body></html>")

    def _send(self, status, text, content_type="text/html"):
        body = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:  # the client gave up (the timeout test)
            pass

    def log_message(self, *args):
        pass


def call(server, arguments, name="fetch"):
    """Call a tool; return (result or exception, the lines written to standard output)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        try:
            result = asyncio.run(server.call_tool(name, arguments))
        except Exception as e:
            result = e
    return result, out.getvalue().splitlines()


class OutcomeLog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
        cls.httpd.daemon_threads = True
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_port}"
        # Test-only: the same upstream server, permitted to reach this loopback site.
        cls.server = web_fetch.log_outcomes(create_server(
            custom_user_agent=web_fetch.DEFAULT_USER_AGENT, allow_private_ips=True,
            use_readability_js=False))

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def assertOneLine(self, lines, host, outcome):
        self.assertEqual(len(lines), 1, lines)
        line = lines[0]
        self.assertEqual(json.loads(line), {"event": "web_fetch", "host": host, "outcome": outcome})
        for leaked in (SECRET, MARKER, "?", "/private", "/page", "/forbidden", "robots", "http://"):
            if leaked == "robots" and outcome == "robots":
                continue
            self.assertNotIn(leaked, line)

    def test_ok(self):
        result, lines = call(self.server, {"url": f"{self.base}/page?token={SECRET}"})
        self.assertIn(MARKER, repr(result))  # the page did come back
        self.assertOneLine(lines, "127.0.0.1", "ok")

    def test_robots(self):
        result, lines = call(self.server, {"url": f"{self.base}/private/x?token={SECRET}"})
        self.assertIn("robots", str(result))
        self.assertOneLine(lines, "127.0.0.1", "robots")

    def test_http_status(self):
        for path, outcome in (("/forbidden", "http_403"), ("/gone", "http_410")):
            result, lines = call(self.server, {"url": f"{self.base}{path}?token={SECRET}"})
            self.assertIsInstance(result, Exception)
            self.assertOneLine(lines, "127.0.0.1", outcome)

    def test_timeout(self):
        result, lines = call(self.server, {"url": f"{self.base}/slow?token={SECRET}", "timeout_ms": 300})
        self.assertIsInstance(result, Exception)
        self.assertOneLine(lines, "127.0.0.1", "timeout")

    def test_blocked_address(self):
        # The production server, with upstream's guard on.
        port = self.httpd.server_port
        for host in ("127.0.0.1", "localhost"):
            result, lines = call(web_fetch.server, {"url": f"http://user:pw@{host}:{port}/page?token={SECRET}"})
            self.assertIn("not a public address", str(result))
            self.assertOneLine(lines, host, "blocked_address")
            self.assertNotIn("pw", lines[0])

    def test_other(self):
        with socket.socket() as s:  # a port nothing listens on: robots.txt cannot be read
            s.bind(("127.0.0.1", 0))
            closed = s.getsockname()[1]
        result, lines = call(self.server, {"url": f"http://127.0.0.1:{closed}/page?token={SECRET}"})
        self.assertIsInstance(result, Exception)
        self.assertOneLine(lines, "127.0.0.1", "other")
        result, lines = call(self.server, {"url": "not a url"})
        self.assertIsInstance(result, Exception)
        self.assertOneLine(lines, None, "other")

    def test_other_tools_are_not_logged(self):
        result, lines = call(self.server, {"url": f"{self.base}/page"}, name="no-such-tool")
        self.assertIsInstance(result, Exception)
        self.assertEqual(lines, [])

    def test_host_of(self):
        self.assertEqual(web_fetch.host_of("HTTPS://u:p@Example.COM:8443/a/b?q=1#f"), "example.com")
        self.assertIsNone(web_fetch.host_of(None))
        self.assertIsNone(web_fetch.host_of("http://[::1"))
        self.assertEqual(len(web_fetch.host_of("http://" + "a" * 400 + "/")), web_fetch.MAX_HOST_LENGTH)


if __name__ == "__main__":
    unittest.main()

"""web-search against a stub SearXNG on this machine's loopback: no network, the real
request path (httpjson) end to end."""

import http.server
import json
import os
import pathlib
import subprocess
import sys
import threading
import unittest
import urllib.parse
from unittest import mock

os.environ.setdefault("SEARXNG_URL", "http://searxng.invalid:8080")

from mcp_servers import web_search  # noqa: E402

RESULTS = {
    "query": "zfs",
    "results": [
        {"title": "OpenZFS\x1b[31m docs\n", "url": "https://openzfs.org/", "content": "ZFS\tis a file system.‮",
         "engines": ["google", "brave"]},
        {"title": "ZFS - Wikipedia", "url": "https://en.wikipedia.org/wiki/ZFS", "content": "x" * 900,
         "engine": "wikipedia"},
        {"title": "no url", "url": "", "content": "dropped"},
    ] + [{"title": f"r{i}", "url": f"https://example.org/{i}", "content": "c", "engines": ["ddg"]} for i in range(30)],
    "unresponsive_engines": [],
}


class Stub(http.server.BaseHTTPRequestHandler):
    """Answers with whatever the test put in `reply`; records each request path."""

    reply = (200, "application/json", json.dumps(RESULTS).encode())
    delay = None
    paths = []

    def do_GET(self):
        Stub.paths.append(self.path)
        if Stub.delay:
            Stub.delay.wait(5)
        status, ctype, body = Stub.reply
        self.send_response(status)
        if status in (301, 302):
            self.send_header("Location", "http://elsewhere.invalid/search")
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Search(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        cls.httpd.daemon_threads = True
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        Stub.paths = []
        Stub.delay = None
        Stub.reply = (200, "application/json", json.dumps(RESULTS).encode())
        patch = mock.patch.object(web_search, "SEARXNG_URL", self.base)
        patch.start()
        self.addCleanup(patch.stop)

    def params(self):
        self.assertEqual(len(Stub.paths), 1)
        parts = urllib.parse.urlsplit(Stub.paths[0])
        self.assertEqual(parts.path, "/search")
        return dict(urllib.parse.parse_qsl(parts.query))

    def test_normal_results(self):
        r = web_search.search("zfs")
        self.assertEqual(self.params(), {"format": "json", "q": "zfs", "categories": "general"})
        self.assertEqual(len(r["results"]), 8)  # the default
        first, second = r["results"][:2]
        self.assertEqual(first, {"title": "OpenZFS[31m docs", "url": "https://openzfs.org/",
                                 "snippet": "ZFS is a file system.", "engines": ["google", "brave"]})
        self.assertEqual(second["engines"], ["wikipedia"])
        self.assertEqual(len(second["snippet"]), web_search.SNIPPET_CHARS)
        self.assertTrue(second["snippet"].endswith("…"))
        self.assertNotIn("dropped", json.dumps(r))  # a result without a URL is skipped
        self.assertEqual(r["unresponsive_engines"], [])
        self.assertNotIn("note", r)
        self.assertNotIn("error", r)

    def test_category_and_time_range_reach_searxng(self):
        r = web_search.search("cve kernel", category="IT", time_range="month")
        self.assertEqual(self.params(), {"format": "json", "q": "cve kernel", "categories": "it", "time_range": "month"})
        self.assertEqual(r["time_range"], "month")
        for category in ("science", "news"):
            Stub.paths = []
            web_search.search("x", category=category, time_range="day")
            self.assertEqual(self.params()["categories"], category)

    def test_bad_parameters_never_reach_searxng(self):
        self.assertIn("category", web_search.search("x", category="images")["error"])
        self.assertIn("time_range", web_search.search("x", time_range="week")["error"])
        self.assertIn("non-empty", web_search.search(" \n\x00 ")["error"])
        self.assertIn("max_results", web_search.search("x", max_results="lots")["error"])
        self.assertEqual(Stub.paths, [])

    def test_max_results_cap(self):
        self.assertEqual(len(web_search.search("x", max_results=3)["results"]), 3)
        self.assertEqual(len(web_search.search("x", max_results=500)["results"]), 20)
        self.assertEqual(len(web_search.search("x", max_results=0)["results"]), 1)

    def test_unresponsive_engines_are_named(self):
        body = {"results": [], "unresponsive_engines": [["google", "CAPTCHA"], ["brave", "timeout"], ["qwant"]]}
        Stub.reply = (200, "application/json", json.dumps(body).encode())
        r = web_search.search("x")
        self.assertEqual(r["unresponsive_engines"], ["google (CAPTCHA)", "brave (timeout)", "qwant"])
        self.assertIn("3 engine(s) did not answer", r["note"])
        Stub.reply = (200, "application/json", b'{"results": []}')
        self.assertEqual(web_search.search("x")["note"], "No results, and every engine answered.")

    def test_non_200_is_an_answer(self):
        Stub.reply = (502, "text/html", b"<html>Traceback (most recent call last)</html>")
        self.assertEqual(web_search.search("x"), {"error": "SearXNG answered HTTP 502"})

    def test_invalid_json_is_an_answer(self):
        Stub.reply = (200, "text/html", b"<html>not json</html>")
        r = web_search.search("x")
        self.assertEqual(set(r), {"error"})
        self.assertIn("invalid JSON", r["error"])
        Stub.reply = (200, "application/json", b'["a list"]')
        self.assertEqual(web_search.search("x"), {"error": "SearXNG returned JSON without a results list"})

    def test_timeout_is_an_answer(self):
        Stub.delay = threading.Event()
        self.addCleanup(Stub.delay.set)
        with mock.patch.object(web_search, "TIMEOUT", 0.3):
            r = web_search.search("x")
        self.assertEqual(set(r), {"error"})
        self.assertIn("SearXNG search failed", r["error"])
        self.assertIn("timed out", r["error"])

    def test_unreachable_is_an_answer(self):
        with mock.patch.object(web_search, "SEARXNG_URL", "http://127.0.0.1:9"):
            r = web_search.search("x")
        self.assertIn("SearXNG search failed", r["error"])

    def test_redirect_is_refused_not_followed(self):
        Stub.reply = (302, "text/plain", b"")
        self.assertEqual(web_search.search("x"), {"error": "SearXNG answered HTTP 302"})
        self.assertEqual(len(Stub.paths), 1)

    def test_query_cannot_change_the_host(self):
        web_search.search("@evil.example/x?q=1#frag http://evil.example/")
        self.assertEqual(self.params()["q"], "@evil.example/x?q=1#frag http://evil.example/")


class StartUp(unittest.TestCase):
    def test_base_url(self):
        self.assertEqual(web_search.base_url(" http://searxng:8080/ "), "http://searxng:8080")
        for bad in ("", None, "searxng:8080", "ftp://searxng", "http://", "http://s/?q=1"):
            with self.subTest(value=bad), self.assertRaises(SystemExit) as stop:
                web_search.base_url(bad)
            self.assertIn("SEARXNG_URL", str(stop.exception))

    def test_refuses_to_start_without_searxng_url(self):
        env = {k: v for k, v in os.environ.items() if k != "SEARXNG_URL"}
        env["MCP_AUTH_TOKEN"] = "x"
        root = pathlib.Path(web_search.__file__).resolve().parent.parent
        run = subprocess.run([sys.executable, "-B", "-m", "mcp_servers", "web-search"], cwd=root, env=env,
                             capture_output=True, text=True, timeout=60)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("SEARXNG_URL is not set", run.stderr)
        self.assertNotIn("Traceback", run.stderr)

    def test_help_lists_the_server(self):
        from mcp_servers import __main__ as entry

        self.assertIn("web-search", entry.usage())


if __name__ == "__main__":
    unittest.main()

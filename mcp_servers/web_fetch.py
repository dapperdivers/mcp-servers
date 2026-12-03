"""web-fetch: read a public web page as Markdown.

This is the upstream `mcp-server-fetch` package, unchanged, served by this repository's
HTTP layer instead of over stdio. All fetching, robots.txt handling and the refusal of
private, loopback, link-local and metadata addresses (re-checked on every redirect) are
upstream's; nothing here loosens them. A network policy on the pod should be the second layer.

HTML is extracted with the pure-Python extractor: the image has no Node.js.

Every call of the `fetch` tool writes one JSON line to standard output saying which host
was asked for and how it ended (see `log_fetch`), so the cluster's log store can count
which sites could not be read and why. The outcome is read from what upstream returns or
raises; upstream itself is not patched.

Environment (optional):
  FETCH_USER_AGENT  User-Agent sent with every request. The default names the client as an
                    automated agent, so sites that refuse bots can do so.
"""

import json
import os
import re
import sys
from urllib.parse import urlsplit

import httpx
from mcp_server_fetch.server import create_server
from pydantic import ValidationError

DEFAULT_USER_AGENT = "Mozilla/5.0 (compatible; homelab-research-agent)"

TOOL = "fetch"
LOG_EVENT = "web_fetch"
MAX_HOST_LENGTH = 253  # the longest valid DNS name; anything longer is cut

# Upstream's messages, matched on the ToolError it raises (mcp-server-fetch 2026.11.27).
# A private-address refusal, from the request hook or at connect time:
BLOCKED_MARK = "which is not a public address"
# robots.txt disallows the page, or answered 401, 403 or 5xx (both mean "do not fetch"):
ROBOTS_MARKS = ("specifies that autonomous fetching of this page is not allowed",
                "so assuming that autonomous fetching is not allowed")
# The page answered with an error status ("Failed to fetch <url> - status code 404"):
STATUS_RE = re.compile(r" - status code (\d{3})\Z")


def host_of(url):
    """The host name of a URL the caller passed, lower case, without scheme, user, password,
    port, path or query; None when there is no readable host."""
    if not isinstance(url, str):
        return None
    try:
        host = urlsplit(url.strip()).hostname
    except ValueError:
        return None
    return host[:MAX_HOST_LENGTH] if host else None


def _chain(exc):
    """The exception and everything it was raised from or while handling, outermost first."""
    seen = []
    while exc is not None and not any(exc is s for s in seen):
        seen.append(exc)
        exc = exc.__cause__ or exc.__context__
    return seen


def classify(exc):
    """The outcome of a fetch that raised `exc`: blocked_address, timeout, robots,
    http_<status> or other. The SDK wraps upstream's ToolError in its own
    ("Error executing tool fetch: ...") with upstream's as the cause, so the whole chain
    is read: the messages upstream wrote, and the httpx exception it was handling."""
    chain = _chain(exc)
    if any(isinstance(e, ValidationError) for e in chain):
        # Rejected arguments: the SDK's message quotes the caller's input, so it is not
        # matched against upstream's messages at all.
        return "other"
    messages = [str(e) for e in chain]
    if any(BLOCKED_MARK in m for m in messages):
        return "blocked_address"
    if any(isinstance(e, httpx.TimeoutException) for e in chain):
        return "timeout"
    if any(mark in m for m in messages for mark in ROBOTS_MARKS):
        return "robots"
    for m in messages:
        status = STATUS_RE.search(m)
        if status:
            return f"http_{status.group(1)}"
    return "other"


def log_fetch(host, outcome):
    """One JSON object on one line, to standard output. Only the host and the outcome: never
    the full URL (its path and query can carry tokens or personal data) and never page text."""
    print(json.dumps({"event": LOG_EVENT, "host": host, "outcome": outcome}, sort_keys=True),
          file=sys.stdout, flush=True)


def log_outcomes(server):
    """Wrap the server's `call_tool`, which the SDK's tools/call handler calls, so every call
    of the fetch tool is logged once. Results and errors pass through untouched."""
    upstream_call_tool = server.call_tool

    async def call_tool(name, arguments, context=None):
        if name != TOOL:
            return await upstream_call_tool(name, arguments, context)
        host = host_of((arguments or {}).get("url"))
        try:
            result = await upstream_call_tool(name, arguments, context)
        except BaseException as exc:  # a cancelled call is logged too, as other
            log_fetch(host, classify(exc))
            raise
        log_fetch(host, "other" if getattr(result, "is_error", False) else "ok")
        return result

    server.call_tool = call_tool
    return server


server = log_outcomes(create_server(
    custom_user_agent=os.environ.get("FETCH_USER_AGENT") or DEFAULT_USER_AGENT,
    use_readability_js=False,
))

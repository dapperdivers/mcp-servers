"""A small JSON-over-HTTPS client on the standard library, shared by the servers."""

import json
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "dapperdivers-mcp-servers/1.0 (personal homelab tools)"


class FetchError(RuntimeError):
    """A request failed. The message is safe to hand back to the calling agent.

    `status` and `body` are set when the server answered with an HTTP error, so a caller can
    tell "not found" from "broken".
    """

    def __init__(self, message, status=None, body=""):
        super().__init__(message)
        self.status = status
        self.body = body


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """A 3xx comes back as an HTTPError instead of being followed to another address."""

    def redirect_request(self, *args, **kwargs):
        return None


_NO_REDIRECTS = urllib.request.build_opener(_RefuseRedirect)


def get_json(url, *, data=None, headers=None, timeout=45, follow_redirects=True):
    """GET (or POST when `data` is given) and parse the JSON body. Raises FetchError.

    follow_redirects=False keeps the request on the host of `url`: a redirect is an error.
    """
    host = urllib.parse.urlsplit(url).netloc
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})})
    open_url = urllib.request.urlopen if follow_redirects else _NO_REDIRECTS.open
    try:
        with open_url(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body = e.read(300).decode("utf-8", "replace")
        raise FetchError(f"HTTP {e.code} from {host}: {body}", status=e.code, body=body) from None
    except json.JSONDecodeError as e:
        raise FetchError(f"invalid JSON from {host}: {e}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FetchError(f"request to {host} failed: {e}") from None

# mcp-servers

Custom [MCP](https://modelcontextprotocol.io) tool servers for a homelab's AI agents. One
repository, one image (`ghcr.io/dapperdivers/mcp-servers`); the container's argument picks
which server runs.

| Server      | Tools                                             | What it reads                                                                                                    |
| ----------- | ------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| `cve`       | `cve_lookup`, `kev_recent`                        | NVD severity, CISA known-exploited status and EPSS score for a CVE; recent KEV additions.                        |
| `deals`     | `ebay_search`, `ebay_item`, `gsa_auctions_search` | Live eBay US listings and auctions, and one listing in full (eBay Browse API); active federal surplus lots (GSA Auctions API). |
| `weather`   | `weather_outlook`, `night_sky`                    | US forecast and alerts for a point; tonight's sky (moon, planets, ISS passes, clouds).                            |
| `web-browser` | `read_page`                                    | A public web page opened in Camoufox (a Firefox build), for pages `web-fetch` cannot read: final URL, title and visible text. |
| `web-fetch` | `fetch`                                           | Any public web page, returned as Markdown (the upstream `mcp-server-fetch`, unchanged; each fetch's host and outcome are logged). |
| `web-search` | `search`                                         | Web search results (title, URL, snippet, engines) from the cluster's own SearXNG.                                |

Every server here is read-only.

## Running one

```bash
docker run --rm -p 8000:8000 -e MCP_AUTH_TOKEN=change-me ghcr.io/dapperdivers/mcp-servers deals
```

- MCP Streamable HTTP at `/mcp` (stateless, JSON responses). Every request must send
  `Authorization: Bearer $MCP_AUTH_TOKEN`; the server refuses to start without the variable.
- `/healthz` answers `ok` without a token, for probes.
- `PORT` changes the listen port (default 8000).
- Runs as uid 65534 with a read-only root filesystem. Only `web-browser` needs a writable
  path: `/tmp` (an `emptyDir`); everything it writes is under it (see web-browser below).
  The other servers need none.

Each server stays its own Deployment in the cluster, with its own secret and network
policy, so one server's network access and credentials are never shared with another.

## Servers

### deals

| Variable                               | Needed for            | Without it                                                              |
| -------------------------------------- | --------------------- | ----------------------------------------------------------------------- |
| `EBAY_CLIENT_ID`, `EBAY_CLIENT_SECRET` | `ebay_search`, `ebay_item` | Both tools answer "eBay is not configured".                        |
| `GSA_API_KEY`                          | `gsa_auctions_search` | The shared `DEMO_KEY` is used, which allows only a few dozen calls a day. |

- **`ebay_search`** returns Buy It Now listings located in the US, cheapest first, with
  "for parts" excluded. Shipping, total and price per TB are computed in code. Lots and
  bundles are flagged and left out of the summary. These are asking prices; eBay's sold-price
  API is not open to ordinary developers.
  - `listing_type` is `buy_it_now` (the default), `auction` or `both`. Auctions come back
    in their own `auctions` list, ending soonest first, with current bid, bid count, end
    time (UTC) and time remaining.
  - Auction bids are not prices. Every figure is labelled `asking` or `current_bid`, an
    auction record has no price, total or price per TB, and the summary is computed from
    Buy It Now asking prices only.
  - `include_non_us` also returns items located outside the US that ship to the US; every
    result says `outside_us` true or false.
- **`ebay_item`** opens one listing from its item number (the digits in
  `https://www.ebay.com/itm/<number>`) or its URL: price and what kind it is, buying options,
  condition and the seller's condition notes, quantity available and sold, every shipping
  option with its cost, item location, seller feedback, return terms, item specifics, the
  description as plain text (cut at 1500 characters, and it says so), image count and, for
  an auction, bid count and end time. A field eBay did not send is left out or reads "not
  stated". eBay prices calculated shipping only for a destination, so the caller may pass
  `ship_to_zip`; nothing about a location is stored or configured here. A listing with
  variations returns the list of them. A listing that is not found or has ended says so.
- Both eBay tools only read (search and item lookups with an application token). Nothing
  here can bid, watch, offer or buy.
- **`gsa_auctions_search`** matches whole words or phrases against every active lot (name
  and, optionally, description) and returns closing date, pickup location and link. The full
  list is cached for an hour.
- Network: `api.ebay.com`, `api.gsa.gov` and the S3 address it redirects to, all on 443.

The eBay keys are a production keyset from <https://developer.ebay.com> (App ID and Cert
ID); the GSA key is free from <https://api.data.gov/signup>.

### cve

| Variable      | Needed for | Without it                                              |
| ------------- | ---------- | ------------------------------------------------------- |
| `NVD_API_KEY` | nothing    | NVD allows 5 requests per 30 seconds instead of 50.     |

- **`cve_lookup`** takes up to five CVE ids and returns, for each: the NVD record (CVSS score,
  severity and vector from the newest version present, weaknesses, dates), whether it is in
  CISA's Known Exploited Vulnerabilities catalogue, and its EPSS score. If one source fails,
  the others are still returned and the failure is named.
- **`kev_recent`** lists what CISA added to the catalogue in the last N days.
- Answers are cached for an hour.
- Network: `services.nvd.nist.gov`, `api.first.org`, `www.cisa.gov`, all on 443. No key needed.

### weather

- **`weather_outlook`** takes a latitude and longitude and returns active alerts (most severe
  first), the forecast in 12-hour periods, and a summary with each night's low and each
  day's high as numbers. One tool on purpose: a caller that asks for the forecast cannot
  skip the alerts.
- **`night_sky`** says what is worth looking up at tonight from the same point: when it gets
  dark, the moon (phase, rise, set), which naked-eye planets are up and where, visible passes
  of the International Space Station, forecast cloud cover for the dark hours, the
  geomagnetic (Kp) forecast, and the day's closest asteroid flybys. Darkness, moon, planets
  and ISS passes are computed with [Skyfield](https://rhodesmill.org/skyfield/) from JPL's
  DE421 ephemeris, which is baked into the image; the rest is fetched, and a source that fails
  is named in `errors` while everything else still comes back.
- The caller passes the coordinates; nothing about a location is stored or configured here.
- US only (a point outside National Weather Service coverage returns an error).
- Network, all on 443: `api.weather.gov`, `celestrak.org` (ISS orbit),
  `services.swpc.noaa.gov` (Kp), `api.nasa.gov` (asteroids).

| Variable       | Needed for | Without it                                                  |
| -------------- | ---------- | ----------------------------------------------------------- |
| `NASA_API_KEY` | nothing    | The asteroid list uses the shared `DEMO_KEY` (a few dozen calls a day). An api.data.gov key works. |

### web-browser

No variables. Writable path: `/tmp`, for an `emptyDir`; the root filesystem stays read-only
and nothing is written under `/opt`. What it writes there:

- `/tmp`: `HOME` and `TMPDIR`. Firefox's throwaway profile and Camoufox's `~/.camoufox`.
- `/tmp/camoufox/fontconfig`: the fontconfig file Camoufox writes at each launch. Camoufox
  has no setting for that directory, so the server points it under `TMPDIR` and creates it
  before each launch.

Camoufox, its pinned browser build (the `camoufox` package version pins it) and the system
libraries Firefox needs are installed in the one image at build time; nothing is downloaded
at run time (Camoufox 0.5.7 sends no telemetry; `CAMOUFOX_TELEMETRY=0` keeps it off in
later versions). One image, not a second: CI builds, tests and
publishes this image, so the browser is tested in the image it runs from; the cost is a
larger image for every server. Firefox's own sandbox does not start under gVisor, so this
server runs without it.

- **`read_page`** takes `url` (`http` or `https`), `max_length` (characters of text to
  return, default 5000, at most 100000) and `start_index` (where to continue in a long
  page; each answer gives `next_start_index` while there is more). It loads the page, waits
  for the network to go quiet (at most 10 seconds after the page has loaded) and returns the
  final URL, the HTTP status, the title and the page's visible text (what `innerText` gives:
  text hidden with CSS is not returned), with its total length.
- It reads pages; it does not operate them. There is no other tool: no script execution, no
  clicking or typing, no form submission, no screenshots, no downloads, and no cookies or
  sessions kept between calls.
- **Public addresses only.** A URL whose host resolves to any private, loopback,
  link-local, carrier-grade NAT, multicast, reserved or metadata address (IPv4 inside IPv6
  included) is refused before a browser starts. Every request the browser makes then goes
  through a filtering proxy the server runs on 127.0.0.1 for that call, set in Firefox's
  own preferences with no direct fallback and no exception for loopback: each redirect
  hop, and every request the page itself makes (images, scripts, `fetch`). This proxy is
  the address guard. It allows ports 80 and 443 only, resolves the host, refuses (403)
  unless every address is public, and connects to the address it checked, so a host that changes its address between the check and the
  connection cannot point the browser inward. Playwright's request routing is not used for
  this: CI showed this Camoufox build never calls a route handler. The redirect chain and
  the final URL are checked again after loading. HTTP/3 (QUIC), WebSockets, WebRTC, service
  workers, DNS prefetching, link prefetching, the network predictor, DNS over HTTPS and
  speculative connections are switched off, so nothing goes round the proxy. The answer says
  how many requests were blocked (`blocked_requests`). The cluster's network policy is the
  second layer: give the pod one that excludes the cluster and LAN ranges.
- **A fresh browser for every call**, with one fresh context, closed afterwards. Nothing
  persists.
- **One page at a time.** Calls queue; a call that has waited 90 seconds for the browser is
  refused with `busy`.
- **Limits:** 30 seconds for the page to load, 75 seconds for the whole call (browser start
  and close included), and 10 MB for any one response (40 MB for all of a page's responses
  together, as their `Content-Length` says). A page over either cap is not returned.
- **No CAPTCHA solving and no logins.** A page that looks like a CAPTCHA or bot check, or
  like a login wall, is returned as it is with a short `note` saying so.
- **Page text is untrusted.** Control and formatting characters are stripped and the text
  is returned as data; nothing is added to it. Errors are short (`refused: ...`,
  `timed out: ...`, `busy: ...`), never a traceback.
- Network: any public address on 80 and 443. Without gVisor (Firefox's own sandbox does not
  start under it), the checks above, a read-only root filesystem, dropped capabilities and
  no service account token are what protect the node.

### web-fetch

The upstream [`mcp-server-fetch`](https://pypi.org/project/mcp-server-fetch/) package, served
by this repository's HTTP layer instead of over stdio. Fetching, `robots.txt` handling and
the refusal of private, loopback, link-local and metadata addresses (re-checked on every
redirect) are upstream's and are left on; a test here fails if a loopback page ever comes
back. HTML is extracted with the pure-Python extractor (the image has no Node.js).

| Variable           | Default                                            | Meaning                              |
| ------------------ | -------------------------------------------------- | ------------------------------------ |
| `FETCH_USER_AGENT` | `Mozilla/5.0 (compatible; homelab-research-agent)` | User-Agent sent with every request.  |

- Network: any public address on 80 and 443. Give the pod a network policy that excludes the
  cluster and LAN ranges as a second layer.

**Outcome log.** Every call of `fetch` writes one JSON object on one line to standard
output, so the log store can count which sites could not be read and why:

```json
{"event": "web_fetch", "host": "example.com", "outcome": "http_403"}
```

- `host` is the host name the caller asked for, lower case, without scheme, user,
  password, port, path, query or fragment (cut at 253 characters), or `null` when the
  argument has no readable host. After a redirect it is still the host asked for.
- `outcome` is one of:
  - `ok`: the page came back.
  - `robots`: refused by upstream's robots.txt handling, either because robots.txt
    disallows the page (or a redirect hop) or because robots.txt answered 401, 403 or 5xx.
  - `http_<status>`: the page answered with that error status, e.g. `http_403`.
  - `timeout`: a connect or read timed out, for the page or for its robots.txt.
  - `blocked_address`: the host (or a redirect hop) resolves to a private, loopback,
    link-local or metadata address and upstream refused it.
  - `other`: anything else, including robots.txt that could not be reached for a reason
    other than a timeout (DNS failure, connection refused), any other connection error, a
    body over upstream's 5 MB limit, too many redirects and rejected arguments.
- The outcome is read from what upstream raises (its error message and the httpx exception
  it was handling); upstream is not patched. Only the `fetch` tool is logged; the `fetch`
  prompt and other requests are not.
- Deliberately left out: the full URL, its path and its query string (they can carry
  tokens and personal data), page content, robots.txt content, error text and the caller's
  other arguments. The line has no timestamp of its own: the log store adds one.

### web-search

| Variable      | Needed for | Without it                                     |
| ------------- | ---------- | ---------------------------------------------- |
| `SEARXNG_URL` | everything | The server refuses to start and says why.      |

- **`search`** takes `query`, `category` (`general`, the default, `it`, `science` or
  `news`, sent to SearXNG as `categories`), `max_results` (1 to 20, default 8) and an
  optional `time_range` (`day`, `month` or `year`). It returns each result's title, URL,
  snippet (cut at 300 characters) and the engines that found it, then the engines SearXNG
  reported as unresponsive, so a thin answer can be told from a broken engine.
- Titles and snippets are untrusted web text: control and formatting characters are
  stripped and they are returned as data.
- A timeout, an HTTP error, a redirect or a body that is not SearXNG's JSON comes back as
  a short `error`, never a traceback.
- Network: only `SEARXNG_URL` (e.g. `http://searxng.selfhosted.svc.cluster.local:8080`). No
  parameter can change the host and redirects are refused, not followed. SearXNG's JSON
  output format must be enabled (`search.formats` includes `json`).

## Adding a server

1. Write `mcp_servers/<module>.py` with a module-level `server = MCPServer("<name>")` and its
   tools. Use `httpjson.get_json` for outbound calls and return `{"error": ...}` from a tool
   instead of raising, so the agent can report the source as unchecked.
2. Add the name, module and a one-line description to `SERVERS` in `mcp_servers/__main__.py`.
3. Add its tool names to `EXPECTED_TOOLS` in `tests/test_serving.py` and write
   `tests/test_<name>.py`. Tests never call a real API.
4. Add a row to the table above and a section for its variables.

## Developing

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests
MCP_AUTH_TOKEN=dev .venv/bin/python -m mcp_servers deals
```

CI builds the image and runs the same tests inside it; a push to `main` publishes the image
and prints the tag and digest to pin in the job summary.

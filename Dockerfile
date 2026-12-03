# Every server in this repository in one image; the container's argument picks which one
# runs (`args: [deals]`). The entrypoint is
#   python3 -m mcp_servers <name>
#
# Contract with the cluster (do not break):
#   - The argument is a server name from mcp_servers/__main__.py.
#   - Listens on 0.0.0.0:8000 (PORT overrides): MCP Streamable HTTP at /mcp, health at /healthz.
#   - MCP_AUTH_TOKEN is required; every /mcp request must send it as a bearer token.
#   - Runs as uid/gid 65534 with a read-only root filesystem. Only `web-browser` needs a
#     writable path: /tmp, for an emptyDir. Everything it writes is under it:
#       /tmp                        HOME and TMPDIR: Firefox's throwaway profile, ~/.camoufox
#       /tmp/camoufox/fontconfig    Camoufox's fontconfig file, written at each launch; the
#                                   server creates the directory before each launch
#     Nothing is written under /opt. The other servers need no writable path.
#   - web-browser's address guard is its own forward proxy on 127.0.0.1 (an ephemeral port,
#     one per call), which Firefox is forced through: ports 80/443 only, every resolved
#     address must be public, and it connects to the address it checked. The cluster's
#     network policy is the second layer.
#   - /bin/sh exists, for a debugging shell (`command: ["/bin/sh"]` replaces the entrypoint).
#
# To move to a new Python: change the tag and the digest together, then let CI run the
# tests inside the image.
FROM python:3.15-slim@sha256:65a65fc7b30b06cb6df4930fd4650697cb23f4c2698ab81fc87e4b031bc36928

LABEL org.opencontainers.image.source="https://github.com/dapperdivers/mcp-servers" \
      org.opencontainers.image.description="Custom MCP tool servers for a homelab's AI agents"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore \
        -r /tmp/requirements.txt \
 && rm -f /tmp/requirements.txt

# JPL's DE421 planetary ephemeris (16 MB, valid 1900-2053) for the night_sky tool, fetched
# once here so the server never downloads anything at run time. The checksum pins the file.
ENV SKYFIELD_DATA=/opt/skyfield
RUN python3 -c "from skyfield.api import Loader; Loader('/opt/skyfield', verbose=False)('de421.bsp')" \
 && echo "a20a7139da04cbc462454634918e9a9ca69127044e2cc9d4f9c16e238d2deedc  /opt/skyfield/de421.bsp" | sha256sum -c -

# web-browser: Camoufox (a Firefox build) and the system libraries Firefox needs. The
# camoufox package version pins the one browser build released with it (its
# camoufox_pin/browser-pin.json); `camoufox fetch` installs that build and fpgen's pinned
# model here, so nothing is downloaded at run time. One image rather than a second one: CI
# builds, tests and publishes this image, so the browser server is tested in the image it
# runs from. Camoufox 0.5.7 has no telemetry; the variables keep it off if a later version
# adds it (newer versions read CAMOUFOX_TELEMETRY).
ENV XDG_CACHE_HOME=/opt/cache \
    CAMOUFOX_TELEMETRY=0 \
    DO_NOT_TRACK=1
COPY requirements-browser.txt /tmp/requirements-browser.txt
RUN pip download --no-cache-dir --disable-pip-version-check --only-binary=:all: --no-deps -d /tmp/wheels orjson \
 && rm -rf /tmp/wheels
# Some of Camoufox's dependencies (greenlet, for Playwright) have no wheel for this Python
# yet: a C compiler builds them here and is removed in the same step.
RUN apt-get update \
 && apt-get install --yes --no-install-recommends gcc libc6-dev \
 && pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore \
        -r /tmp/requirements-browser.txt \
 && apt-get purge --yes --auto-remove gcc libc6-dev \
 && rm -rf /var/lib/apt/lists/* /tmp/requirements-browser.txt
RUN python3 -m playwright install-deps firefox \
 && rm -rf /var/lib/apt/lists/* \
 && camoufox fetch \
 && rm -rf /opt/cache/camoufox/fontconfig \
 && chmod -R a+rX /opt/cache
# Camoufox writes a fontconfig file at each launch; the server sends it to
# $TMPDIR/camoufox/fontconfig (see web_browser._writable_fontconfig), never into /opt.
ENV HOME=/tmp

WORKDIR /app
COPY mcp_servers/ /app/mcp_servers/

USER 65534:65534
EXPOSE 8000
ENTRYPOINT ["python3", "-m", "mcp_servers"]
CMD ["--help"]

"""HTTP for fetchers: one User-Agent, hard timeouts, conditional GETs, a total deadline and a size cap."""
import json
import os
import time
import urllib.error
import urllib.request

AGENT = "TerraCron/0.2"


def user_agent():
    """The one User-Agent for every outbound request. TERRACRON_CONTACT (an email address or a URL
    for whoever runs this install) is appended because api.weather.gov and similar services
    ask for a way to reach the operator; it is read per call so a service restart picks it up."""
    contact = os.environ.get("TERRACRON_CONTACT", "").strip()
    return f"{AGENT} (+{contact})" if contact else AGENT


class NotModified(Exception):
    pass


# The socket timeout only bounds each wait for the next bytes: a server that trickles a byte a minute holds a
# worker for hours, and a wrong URL can pull gigabytes into memory. Every body is read in chunks under both.
DEADLINE_S = 600                # total seconds for one download (request + body)
MAX_BYTES = 512 << 20           # most bytes one download may return
CHUNK = 1 << 16


class DownloadTooSlow(RuntimeError):
    pass


class DownloadTooBig(RuntimeError):
    pass


SMALL = 16 << 20                # caps for callers whose replies are obviously small: an index, a listing, a JSON
MEDIUM = 64 << 20               # summary (SMALL) or a feed / boundary file of a few MB (MEDIUM)


def _mb(n):
    return f"{n / (1 << 20):.4g} MB" if n >= 1 << 20 else f"{n} bytes"


def _read_body(r, url, end, deadline, max_bytes):
    """The body of response `r`, in chunks, stopping at the deadline (monotonic `end`) or the size cap."""
    length = (r.headers or {}).get("Content-Length")
    if length and str(length).isdigit() and int(length) > max_bytes:
        raise DownloadTooBig(f"download over the size cap of {_mb(max_bytes)} for {url} (Content-Length {_mb(int(length))})")
    read1 = getattr(r, "read1", None)
    if read1 is None:                       # a wrapper without partial reads: one read of at most cap + 1 bytes
        try:
            body = r.read(max_bytes + 1)
        except TypeError:                   # read() without a size (test doubles)
            body = r.read()
        if len(body) > max_bytes:
            raise DownloadTooBig(f"download over the size cap of {_mb(max_bytes)} for {url}")
        return body
    parts, got = [], 0
    while True:
        # read1 returns as soon as some bytes arrive (one socket read), so this check runs at least once per
        # socket timeout: the deadline overshoots by at most one timeout
        if time.monotonic() > end:
            raise DownloadTooSlow(f"download deadline of {deadline:g} s passed for {url} ({_mb(got)} read)")
        b = read1(CHUNK)
        if not b:
            return b"".join(parts)
        got += len(b)
        if got > max_bytes:
            raise DownloadTooBig(f"download over the size cap of {_mb(max_bytes)} for {url}")
        parts.append(b)


def get(url, timeout=60, headers=None, byte_range=None, validators=None, commit=True,
        deadline=DEADLINE_S, max_bytes=MAX_BYTES):
    """Fetch `url` and return bytes.

    byte_range=(first, last) sends a Range request (last may be None).
    validators: a dict carrying ETag / Last-Modified from a previous fetch; when
    given, the request is conditional and NotModified is raised on 304. The
    dict is updated in place with the new validators.
    commit=False holds the new validators back (validators["pending"]) until the
    caller has used the body and calls commit_validators(): a body that then fails
    to parse or render must not turn every later poll into a 304.
    deadline: total seconds for the whole download, max_bytes: the most it may return; going over either
    raises DownloadTooSlow / DownloadTooBig (RuntimeErrors, so callers' fallbacks run).
    """
    end = time.monotonic() + deadline
    if byte_range and byte_range[1] is not None:     # a server that ignores Range must not pull the whole file
        max_bytes = min(max_bytes, byte_range[1] - byte_range[0] + 1)
    h = {"User-Agent": user_agent()}
    if headers:
        h.update(headers)
    if byte_range:
        first, last = byte_range
        h["Range"] = f"bytes={first}-{'' if last is None else last}"
    if validators:
        if validators.get("etag"):
            h["If-None-Match"] = validators["etag"]
        if validators.get("last_modified"):
            h["If-Modified-Since"] = validators["last_modified"]
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=min(timeout, deadline)) as r:
            body = _read_body(r, url, end, deadline, max_bytes)
            if validators is not None:
                new = {"etag": r.headers.get("ETag"), "last_modified": r.headers.get("Last-Modified")}
                if commit:
                    validators.pop("pending", None)
                    validators.update(new)
                else:
                    validators["pending"] = new
            return body
    except urllib.error.HTTPError as e:
        if e.code == 304:
            raise NotModified(url) from None
        # Say what the server told us, so a bare "HTTP 403" does not read like a header or URL bug the engine
        # could fix. Only what the reply shows: a Cloudflare challenge announces itself with cf-mitigated.
        hdr = e.headers or {}
        why = ""
        if e.code in (403, 429, 503) and "challenge" in str(hdr.get("cf-mitigated") or "").lower():
            why = " (Cloudflare bot challenge, cf-mitigated: challenge; a different User-Agent or header does not get past it)"
        elif e.code == 403 and "cloudflare" in str(hdr.get("server") or hdr.get("Server") or "").lower():
            why = " (blocked by the site's Cloudflare protection; this reply carries no challenge header)"
        raise RuntimeError(f"HTTP {e.code} for {url}{why}") from None
    except (urllib.error.URLError, OSError) as e:        # timeouts, refused / reset connections, DNS
        raise RuntimeError(f"{type(e).__name__} for {url}: {e}") from None


def commit_validators(validators):
    """Make the validators of the last commit=False fetch the ones sent next time."""
    new = validators.pop("pending", None)
    if new:
        validators.update(new)


def get_json(url, timeout=60, deadline=DEADLINE_S, max_bytes=MAX_BYTES):
    return json.loads(get(url, timeout=timeout, deadline=deadline, max_bytes=max_bytes))


def exists(url, timeout=30, deadline=DEADLINE_S):
    """HEAD: no body is read, so there is no size to cap; the wait is bounded by the socket timeout."""
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": user_agent()})
    try:
        with urllib.request.urlopen(req, timeout=min(timeout, deadline)) as r:
            return r.status == 200
    except urllib.error.HTTPError:
        return False

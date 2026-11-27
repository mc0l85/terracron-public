"""What a layer module provides, and what one update returns.

See docs/LAYER-API.md for the full contract (asset kinds, sets, animations,
client-side and live layers) and the conventions every layer follows.
"""
import logging
import os
import zipfile
import re
import threading
import time
import tokenize
import zlib
from dataclasses import dataclass, field
from pathlib import Path

CACHE = Path(os.environ.get("TERRACRON_CACHE", "/var/lib/terracron/cache"))
log = logging.getLogger("terracron")


class Unchanged(Exception):
    """Upstream has nothing newer than what is already published. again: seconds until the next run,
    in place of the layer's check interval (a layer that is still missing one of its downloads)."""

    def __init__(self, *args, again=None):
        super().__init__(*args)
        self.again = again


class JSONAsset:
    """Wrap a list/dict to publish it as its own content-addressed JSON file
    (anywhere inside Update.extra / sets / anim) instead of inlining it."""
    def __init__(self, obj):
        self.obj = obj


@dataclass
class Update:
    data_time: float                       # when the data is valid / was observed (unix s)
    image: object = None                   # PIL RGBA image, map-grid sized (proj.W x proj.H)
    points: list = None                    # [{lat, lon, r, color, label?, text?, icon?, rot?, stroke?, t?}]
    shapes: list = None                    # [{type: line|poly, coords: [[lon, lat], ...], stroke?, fill?, width?, dash?, label?}]
    panel: dict = None                     # data for a DOM panel ({kind: table|list|html, ...})
    legend: dict = None                    # {kind: gradient|swatches, ...} — see colormap.legend
    sets: dict = None                      # SetOne/SetMany layers: {name: {label, image?, points?, shapes?, legend?}}
    anim: dict = None                      # {type: timelapse|flow|strikes, ...} — PIL images inside become URLs
    extra: dict = None                     # more manifest fields (PIL / JSONAsset values are published)
    files: dict = field(default_factory=dict)   # name -> (bytes, ext) extra assets
    note: str = None                       # shown on the status page
    again: int = None                      # seconds until the next run, in place of the layer's check interval
                                           # (set it with problems: a part that failed is fetched again sooner)
    problems: list = None                  # parts of this update that failed (one short line each, e.g. "wp9526: ...");
                                           # shown on the status page as PARTIAL, replaced on every update


@dataclass
class Layer:
    id: str                 # stable layer id: a lower-case slug like "precip-radar" (see layer_ids.py for the old numbers)
    name: str
    group: str              # menu section: Weather, Satellite, Wind, Oceans, Hazards, Air, Space & ham, Orbits, Infrastructure, Map
    cadence: int            # seconds between upstream updates; overdue after budget() (see there)
    credit: str
    order: int = 50         # draw order, low first
    z: str = "over"         # "under" = shaded by the night side like the base map
    opacity: float = 0.8    # default when switched on
    retry: int = 300        # seconds before retrying after a failure
    latency: int = 0        # normal publication delay upstream
    check: int = None       # seconds between checks for new data (default: cadence/4, >= 60)
    heavy: bool = False     # big-raster job: only one runs at a time (the LXC has 2 GB)
    run: object = None      # callable(state: dict) -> Update; None for client / live layers
    kind: str = "data"      # data (engine renders) | client (browser computes) | live (live bus)
    set_mode: str = None    # None | "one" (pick one set) | "many" (toggle each set)
    uses: tuple = ()        # other layer ids whose data this one needs (client/animation layers)
    config: dict = None     # static settings passed to the client (e.g. {"feature": "moon"})

    def check_every(self):
        return self.check or max(60, self.cadence // 4)

    def budget(self):
        """Seconds of data age after which the layer is overdue (late or stale). One update interval
        plus the source's normal publishing delay, plus a grace for jitter: a whole extra interval when
        updates come at least daily (the old "2 x cadence + latency"), but for slower feeds only 24 h
        plus one engine check interval, so a weekly report that never came is called overdue about a
        day after it was due and not a whole week later."""
        return self.cadence + self.latency + min(self.cadence, GRACE_CAP_S + self.check_every())


GRACE_CAP_S = 24 * 3600     # most grace a slow feed gets beyond its update interval + latency, besides one check interval
FAIL_RETRY_S = 6 * 3600     # after a failed refresh of a cached download, leave it alone this long


def _attempt_marker(path):
    return path.with_name(path.name + ".attempt")


def attempted_recently(path, seconds=FAIL_RETRY_S):
    """True when a refresh of the cached file `path` failed less than `seconds` ago. The file's own
    mtime is the data's age (what the status page shows), so a failure is recorded beside it."""
    try:
        return time.time() - _attempt_marker(path).stat().st_mtime < seconds
    except OSError:
        return False


def note_failed_attempt(path):
    _attempt_marker(path).touch()


def refresh_failed(path):
    """True when the last refresh of the cached file `path` failed (a failure was noted after the file
    was last downloaded or confirmed): the layer is serving a copy it could not renew. A download or a
    304 changes the file's mtime, which clears this."""
    try:
        return _attempt_marker(path).stat().st_mtime > path.stat().st_mtime
    except OSError:
        return False


def write_atomic(path, data=None, write=None, mode=None, fsync=True):
    """Write the file `path` whole or not at all: into a temp file in the same folder, then os.replace. A run
    killed or failing midway (a full disk, a bad body) leaves the old file as it was and no temp behind (the temp
    is removed on any error). data: bytes or str; or write(tmp) writes the temp itself (PIL save, np.save). The
    temp name is unique per process and thread and ends in .part, so a glob for the real extension (*.lerc) never
    picks it up; for write(tmp) it ends in .part + path's own extension, which np.save / PIL need.
    mode: chmod the file before it appears (published assets are 0644).
    fsync: flush the temp to disk before the rename, so a power cut cannot bring back a zero-length file under
    the final name for a cache the next start trusts. Off only for the published asset store (store.put_bytes:
    many multi-MB images a minute, content-addressed and re-rendered; a zero-length one is rewritten)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}-{threading.get_ident()}.part{path.suffix if write else ''}")
    try:
        if write is not None:
            write(tmp)
        elif isinstance(data, str):
            tmp.write_text(data)
        else:
            tmp.write_bytes(data)
        if mode is not None:
            os.chmod(tmp, mode)
        if fsync:
            fd = os.open(tmp, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _damaged(ex):
    """A format / decoding error from reading the file itself: an empty or cut-off file (EOFError), bad JSON /
    text / array header (ValueError, UnicodeDecodeError), a bad .npz (BadZipFile, or zlib.error for a corrupt
    deflate stream inside it), a .npy header that no longer tokenizes (tokenize.TokenError), or an OSError WITHOUT
    an errno, which is how h5py ("file signature not found") and PIL (UnidentifiedImageError) report a damaged file.
    An OSError with an errno (EMFILE, EIO, EACCES) is the system's, not the file's. A loader that checks the content
    itself raises ValueError for a copy that fails the check (static_maps wraps its checks so)."""
    if isinstance(ex, (EOFError, ValueError, zipfile.BadZipFile, zlib.error, tokenize.TokenError)):
        return True
    return isinstance(ex, OSError) and ex.errno is None


def load_cached(path, load, *also):
    """load(path) for a cache file the engine wrote and trusts on the next run, or None when it is missing or
    no longer loads (zero-length after a power cut, damaged): then it and `also` (its key / validators file)
    are deleted, so the caller fetches again instead of failing every run until its key or max age changes.
    Only a damaged FILE is dropped (_damaged): any other error (a code bug, an upstream format change the loader
    does not know, EMFILE / EIO, MemoryError) is logged and raised with the copy kept, or a good copy would be
    downloaded again on every run and fail the same way."""
    path = Path(path)
    if not path.exists():
        return None
    try:
        if path.stat().st_size == 0:
            raise ValueError("zero-length file")
        return load(path)
    except Exception as ex:
        if not _damaged(ex):
            log.warning("cache %s not loaded (%s: %s): kept", path, type(ex).__name__, ex)
            raise
        log.warning("cache %s unreadable (%s: %s): dropped, fetching it again", path, type(ex).__name__, ex)
        for q in (path, *also):
            Path(q).unlink(missing_ok=True)
        return None


LEFTOVER_S = 3600                                   # a .part younger than this may still be being written
_PART = re.compile(r"\.part(\.[A-Za-z0-9]+)?$")       # write_atomic temps (and the .part names before it)


def clean_leftovers(root=None, older=LEFTOVER_S, now=None):
    """Remove temp files a killed process left under the cache root (write_atomic removes its own temp on
    any error, but not after a SIGKILL). Only those older than `older`: another process (a `once` run) may be
    writing a young one. Returns how many were removed."""
    root, now, n = Path(root or CACHE), now or time.time(), 0
    for d, _, names in os.walk(root):
        for name in names:
            if _PART.search(name):
                p = Path(d) / name
                try:
                    if now - p.stat().st_mtime > older:
                        p.unlink()
                        n += 1
                except OSError:
                    pass
    return n


def cache_dir(name):
    d = CACHE / name
    d.mkdir(parents=True, exist_ok=True)
    return d

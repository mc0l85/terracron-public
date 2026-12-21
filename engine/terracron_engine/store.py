"""Publishing: content-addressed assets under <web>/layers and the manifest the
client polls. Asset names are sha256 prefixes, so a URL never changes content
and browsers can cache forever; the manifest is the only mutable file."""
import contextlib
import fcntl
import hashlib
import io
import json
import os
import time
from pathlib import Path

WEB_ROOT = Path(os.environ.get("TERRACRON_WEB_ROOT", "/srv/terracron/www"))
LAYERS = WEB_ROOT / "layers"
MANIFEST = LAYERS / "manifest.json"
KEEP_UNREFERENCED_S = 2 * 3600      # a client may still be loading an older asset


@contextlib.contextmanager
def _flock(name):
    """Exclusive lock held through a file in the layers folder. flock, so it also holds between the
    service and a `once` run, and between threads (each caller has its own open file description)."""
    LAYERS.mkdir(parents=True, exist_ok=True)
    with open(LAYERS / name, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _assets_lock():
    """"does the asset exist / touch it" against gc's "is it old / delete it"."""
    return _flock(".assets.lock")


def manifest_lock():
    """Held around read-merge-write of the manifest by every writer."""
    return _flock(".manifest.lock")


def _write_atomic(path, data, fsync=True):
    from .layer import write_atomic         # the one temp + rename writer (removes its temp on a failure)
    write_atomic(path, data, mode=0o644, fsync=fsync)


def put_bytes(data, ext, kind="img"):
    """Store bytes once; return the URL path relative to the web root."""
    name = hashlib.sha256(data).hexdigest()[:24] + "." + ext
    path = LAYERS / kind / name
    with _assets_lock():
        if not path.exists() or path.stat().st_size == 0:   # zero-length: a power cut before it reached the disk
            _write_atomic(path, data, fsync=False)          # many a minute, re-rendered: not worth an fsync each
        else:
            os.utime(path)
    return f"layers/{kind}/{name}"


def put_image(im, quality=82, lossless=False):
    buf = io.BytesIO()
    if lossless:
        im.save(buf, "WEBP", lossless=True, method=4)
    else:
        im.save(buf, "WEBP", quality=quality, method=4)
    return put_bytes(buf.getvalue(), "webp")


def put_json(obj):
    return put_bytes(json.dumps(obj, separators=(",", ":")).encode(), "json", kind="data")


# Images under these keys are data, not pictures (an anim "field" packs u/v/valid
# into RGB): lossy WebP would shift the values, so they are stored losslessly.
DATA_IMAGE_KEYS = {"field"}


def materialize(obj, lossless=False):
    """Publish every PIL image / JSONAsset inside `obj`; return a JSON-safe copy
    with those replaced by their URLs."""
    from PIL import Image
    from .layer import JSONAsset
    if isinstance(obj, Image.Image):
        return put_image(obj, lossless=lossless)
    if isinstance(obj, JSONAsset):
        return put_json(obj.obj)
    if isinstance(obj, dict):
        return {k: materialize(v, lossless or k in DATA_IMAGE_KEYS) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [materialize(v, lossless) for v in obj]
    return obj


def read_manifest():
    try:
        return json.loads(MANIFEST.read_text())
    except (OSError, ValueError):
        return {"layers": {}}


def write_manifest(man):
    man["generated"] = time.time()
    # No fsync: this runs under the engine lock and the manifest flock, from the watchdog-pinged main loop too,
    # and an fsync can wait on a slow card for all the unsynced asset data. Safe without it: the file is
    # rewritten every minute and after every job, read_manifest() falls back to an empty manifest if a power cut
    # left it empty, and every layer runs again at start and republishes (only the soak history would restart).
    _write_atomic(MANIFEST, json.dumps(man, indent=1).encode(), fsync=False)


def referenced(obj, refs=None):
    """The set of asset paths ("layers/img/<name>") named anywhere inside a manifest (or one layer entry)."""
    refs = set() if refs is None else refs
    if isinstance(obj, str):
        if obj.startswith("layers/"):
            refs.add(obj)
    elif isinstance(obj, dict):
        for x in obj.values():
            referenced(x, refs)
    elif isinstance(obj, list):
        for x in obj:
            referenced(x, refs)
    return refs


def assets_present(entry):
    """False when a file a layer's manifest entry points at is missing or zero-length: a layer that skips
    a render because its source did not change must render again then, or the page keeps a dead URL."""
    for ref in referenced(entry):
        try:
            if (WEB_ROOT / ref).stat().st_size == 0:
                return False
        except OSError:
            return False
    return True


UNREF = LAYERS / ".unref.json"      # {"img/<name>": when gc first saw it unreferenced}


def _read_unref():
    try:
        d = json.loads(UNREF.read_text())
        return {k: float(v) for k, v in d.items()}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}                                   # lost or unreadable: every clock starts now (keep when unsure)


def gc(man):
    """Delete assets no manifest entry references, once they have been unreferenced for KEEP_UNREFERENCED_S
    (a page may still hold the manifest that named them). The clock is the first gc pass that saw the file
    unreferenced (kept in UNREF, so it survives a restart; at most one entry per unreferenced file), or the
    file's mtime when put_bytes touched it later (a content hash that is published again)."""
    refs = referenced(man)
    now = time.time()
    seen = _read_unref()
    keep = {}
    removed = 0
    for kind in ("img", "data"):
        d = LAYERS / kind
        if not d.is_dir():
            continue
        for p in d.iterdir():
            if f"layers/{kind}/{p.name}" in refs:
                continue                           # referenced: no clock (a later unreferencing starts one)
            key = f"{kind}/{p.name}"
            first = min(seen.get(key, now), now)
            with _assets_lock():                       # re-check the age under the lock: put_bytes may have just touched it
                try:
                    if now - max(first, p.stat().st_mtime) >= KEEP_UNREFERENCED_S:
                        p.unlink()
                        removed += 1
                    else:
                        keep[key] = first
                except FileNotFoundError:
                    pass
    if keep != seen:
        with contextlib.suppress(OSError):
            _write_atomic(UNREF, json.dumps(keep).encode(), fsync=False)
    return removed

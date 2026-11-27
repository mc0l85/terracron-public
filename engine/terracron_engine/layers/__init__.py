"""Layer registry: every module in this package that defines LAYERS (and
optionally COMBOS / DROPPED) is picked up automatically, so a new layer family
is one new file."""
import importlib
import logging
import pkgutil

log = logging.getLogger("terracron")

ALL, COMBOS, DROPPED = [], [], {}
BROKEN = {}          # module -> import error (shown on the status page instead of crashing the engine)

for _m in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
    if _m.name.startswith("_"):
        continue
    try:
        _mod = importlib.import_module(f"{__name__}.{_m.name}")
    except Exception as ex:           # one broken module must not take the others down
        BROKEN[_m.name] = f"{type(ex).__name__}: {ex}"
        log.error("layer module %s failed to import: %s", _m.name, BROKEN[_m.name])
        continue
    ALL.extend(getattr(_mod, "LAYERS", []))
    COMBOS.extend(getattr(_mod, "COMBOS", []))
    DROPPED.update(getattr(_mod, "DROPPED", {}))

_seen = set()
for _l in ALL:
    if _l.id in _seen:
        raise RuntimeError(f"duplicate layer id {_l.id}")
    _seen.add(_l.id)

"""Where the Liberation fonts live on this machine (Debian/Ubuntu, Arch, Fedora...).
Used by open_basemap.py; no third-party imports so it can be tested anywhere."""
import os
from pathlib import Path

# Debian/Ubuntu: fonts-liberation; Arch: ttf-liberation; Fedora: liberation-fonts; TERRACRON_FONT_DIR first
SEARCH_DIRS = [
    "/usr/share/fonts/truetype/liberation",
    "/usr/share/fonts/truetype/liberation2",
    "/usr/share/fonts/liberation",
    "/usr/share/fonts/liberation-fonts",
    "/usr/share/fonts/liberation-sans",
    "/usr/share/fonts/TTF",
    "/usr/local/share/fonts/liberation",
]
FALLBACK_ROOTS = ["/usr/share/fonts", "/usr/local/share/fonts"]    # searched recursively by file name last


def find_font(filename, dirs=None, roots=None):
    """Full path of `filename` (e.g. LiberationSans-Regular.ttf), or FileNotFoundError naming where we looked."""
    env = os.environ.get("TERRACRON_FONT_DIR")
    tried = ([env] if env else []) + list(SEARCH_DIRS if dirs is None else dirs)
    for d in tried:
        p = Path(d) / filename
        if p.is_file():
            return str(p)
    for root in (FALLBACK_ROOTS if roots is None else roots):
        if Path(root).is_dir():
            for p in Path(root).rglob(filename):
                return str(p)
    raise FileNotFoundError(f"{filename} not found in {', '.join(tried)} or under {', '.join(FALLBACK_ROOTS if roots is None else roots)}"
                            " (install the Liberation fonts, or set TERRACRON_FONT_DIR)")

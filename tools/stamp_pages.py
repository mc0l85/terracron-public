#!/usr/bin/env python3
"""Stamp each page's scripts and stylesheets with a content hash (src="app.js?v=…").
Browsers keep unstamped JS/CSS from their cache, even across a reload, and run
stale code. Usage: stamp_pages.py <www-dir>"""
import hashlib
import pathlib
import re
import sys

www = pathlib.Path(sys.argv[1])


def stamp(m):
    f = www / m.group(2)
    if not f.is_file():
        return m.group(0)
    return f'{m.group(1)}="{m.group(2)}?v={hashlib.sha1(f.read_bytes()).hexdigest()[:10]}"'


for page in www.glob("*.html"):
    page.write_text(re.sub(r'\b(src|href)="([\w./-]+\.(?:js|css))"', stamp, page.read_text()))

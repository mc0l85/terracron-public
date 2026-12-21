#!/usr/bin/env python3
"""Wave 2 lane G checks (python3 tools/test_wave2_g.py [csp|release|unit ...]; no argument = all):

  csp      every construct the pages in web/ load (inline script/style, data:/blob:, eval, workers,
           fetch/EventSource targets, fonts, external origins, the ISS video embed) is covered by the
           Content-Security-Policy in deploy/nginx.conf, and install.sh sends the very same policy.
  release  deploy/make-release.sh on a temp git repo fixture: two runs give byte-identical
           archives, nothing world-writable, a planted private address fails the run.
  unit     deploy/terracron-engine.service carries the sandbox directives, and every path in its
           Environment= lines is writable through a ReadWritePaths= entry.

Each section prints ok/FAIL lines; the last line is PASS or FAIL."""
import re
import shlex
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WEB = REPO / "web"
FAILS = []


PLANT = ".".join(("192", "168", "1", "23"))     # built at run time: this file ships in the public copy, which the same gate scans

def check(name, ok, detail=""):
    print(("ok    " if ok else "FAIL  ") + name + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


# ---------------------------------------------------------------- csp
# Absolute URLs in web/ that the pages never load: (file, origin) -> why. A new origin that is
# neither here nor in the policy fails the check, so it must be looked at before it ships.
NOT_LOADED = {
    ("control.js", "http://clock.local"): "placeholder text in the Public URL field",
    ("menu.js", "http://localhost"): "a comment",
    ("qrcode.js", "http://www.w3.org"): "the SVG xmlns namespace name, never fetched",
    ("qrcode.js", "http://www.d-project.com"): "licence comment",
    ("qrcode.js", "http://www.opensource.org"): "licence comment",
    ("qrcode.js", "http://www.denso-wave.com"): "trademark comment",
    ("qrcode.js", "http://stackoverflow.com"): "code comment",
    ("satellite.min.js", "https://github.com"): "licence banner comment",
}
# constructs CSP does not govern, found in web/: (file, construct) -> why
UNGOVERNED = {
    ("control.js", "createObjectURL"): "the settings export is a download link (a navigation), not a loaded resource",
}


def policy_from(conf_text):
    """the Content-Security-Policy value(s) an nginx config (or install.sh) sends"""
    return set(re.findall(r"add_header\s+Content-Security-Policy\s+\"([^\"]+)\"", conf_text))


def parse_csp(text):
    out = {}
    for part in text.split(";"):
        w = part.split()
        if w:
            out[w[0]] = w[1:]
    return out


def src_of(csp, directive):
    """the source list that governs `directive` (CSP fallback rules: *-src falls back to default-src)"""
    if directive in csp:
        return csp[directive]
    if directive == "worker-src":
        return src_of(csp, "script-src")
    if directive == "frame-src":
        return src_of(csp, "child-src") if "child-src" in csp else csp.get("default-src", [])
    return csp.get("default-src", [])


def web_files(*suffixes):
    return sorted(p for p in WEB.rglob("*") if p.is_file() and p.suffix in suffixes)


def csp_main():
    install = (REPO / "deploy/install.sh").read_text()
    static = (REPO / "deploy/nginx.conf").read_text()
    m = re.search(r"^CSP=\"([^\"]+)\"", install, re.M)
    pol_install = {m.group(1)} if m else set()
    pol_static = policy_from(static)
    check("deploy/nginx.conf sends one Content-Security-Policy", len(pol_static) == 1, f"found {len(pol_static)}")
    check("install.sh defines CSP=\"...\" for its rendered block", bool(pol_install))
    check("install.sh and deploy/nginx.conf send the same policy", pol_static == pol_install and bool(pol_static))
    if not pol_static:
        return
    text = next(iter(pol_static))
    csp = parse_csp(text)
    print("      policy:", text)
    check("default-src 'self'", csp.get("default-src") == ["'self'"])
    check("frame-ancestors 'self' (with X-Frame-Options SAMEORIGIN for older browsers)", csp.get("frame-ancestors") == ["'self'"])
    check("object-src 'none'", csp.get("object-src") == ["'none'"])
    check("base-uri limited", "base-uri" in csp)
    script = src_of(csp, "script-src")
    check("script-src allows no inline script without a hash", "'unsafe-inline'" not in script)
    check("script-src allows no eval", "'unsafe-eval'" not in script)

    found = []                                   # (kind, file, detail, covered)
    # inline <script> and <style> in the pages
    for f in web_files(".html"):
        html = f.read_text()
        for sm in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html, re.S):
            if "src=" not in sm.group(1):
                import base64
                import hashlib
                h = "'sha256-" + base64.b64encode(hashlib.sha256(sm.group(2).encode()).digest()).decode() + "'"
                found.append(("inline <script>", f.name, h, h in script))
        for hm in re.finditer(r"\son[a-z]+\s*=|href=\"javascript:", html):
            found.append(("inline event handler / javascript: URL", f.name, hm.group(0).strip(), "'unsafe-inline'" in script))
        for _ in re.finditer(r"<style\b", html):
            found.append(("inline <style> block", f.name, "", "'unsafe-inline'" in src_of(csp, "style-src")))
        for _ in re.finditer(r"\sstyle=\"", html):
            found.append(("style= attribute", f.name, "", "'unsafe-inline'" in src_of(csp, "style-src")))
    for f in web_files(".js"):
        js = f.read_text(errors="replace")
        name = f.name
        if re.search(r"""setAttribute\(\s*["']style|<\w+[^>]*\sstyle=""", js):
            found.append(("style attribute set through markup", name, "", "'unsafe-inline'" in src_of(csp, "style-src")))
        if re.search(r"\.style\.cssText\s*=", js):
            found.append(("element.style.cssText (CSSOM: not governed by CSP)", name, "", True))
        if re.search(r"\beval\(|\bnew Function\b|setTimeout\(\s*[\"'`]|setInterval\(\s*[\"'`]", js):
            found.append(("eval / new Function / string timer", name, "", "'unsafe-eval'" in script))
        if re.search(r"\bnew (?:Shared)?Worker\(", js):
            found.append(("worker", name, "", bool(src_of(csp, "worker-src"))))
        if re.search(r"""["'`]data:image/""", js):
            found.append(("data: image URL", name, "", "data:" in src_of(csp, "img-src")))
        if "createObjectURL" in js:
            why = UNGOVERNED.get((name, "createObjectURL"))
            found.append(("blob: URL", name, why or "unexplained", bool(why) or "blob:" in src_of(csp, "img-src")))
        if "texImage2D" in js:
            # WebGL textures come from <img>/canvas sources: same-origin files (base maps, layers)
            found.append(("WebGL texture from images", name, "", "'self'" in src_of(csp, "img-src")))
        for fm in re.finditer(r"\b(fetch|EventSource)\(\s*([\"'`])([^\"'`]*)", js):
            tgt = fm.group(3)
            absolute = re.match(r"(?:https?|wss?)://[^/]+", tgt)
            ok = ("'self'" in src_of(csp, "connect-src")) if not absolute else absolute.group(0) in src_of(csp, "connect-src")
            found.append((f"{fm.group(1)} target", name, tgt or "(template)", ok))
        if re.search(r"\b(?:fetch|EventSource)\(\s*[A-Za-z_$]", js):
            # a variable target: every one in web/ is built from a relative path (api/, live/, layers/)
            found.append(("fetch target from a variable (relative paths)", name, "", "'self'" in src_of(csp, "connect-src")))
        if re.search(r"createElement\(\s*[\"']iframe", js):
            found.append(("cross-origin iframe (the ISS video)", name, "", bool(src_of(csp, "frame-src"))))
    for f in web_files(".css"):
        for um in re.finditer(r"url\(\s*[\"']?([^\"')]+)", f.read_text()):
            u = um.group(1)
            if u.startswith("data:"):
                ok = "data:" in src_of(csp, "font-src" if "@font-face" in f.read_text() else "img-src")
            else:
                ok = not re.match(r"[a-z]+://", u) and "'self'" in src_of(csp, "font-src")
            found.append(("css url()", f.name, u, ok))
    # every absolute origin in code
    allowed = {s for d in csp.values() for s in d}
    for f in web_files(".js", ".html", ".css"):
        for om in sorted(set(re.findall(r"(?:https?|wss?)://[A-Za-z0-9.-]+(?::\d+)?", f.read_text(errors="replace")))):
            why = NOT_LOADED.get((f.name, om))
            found.append(("external origin", f.name, om + (f" — {why}" if why else ""), bool(why) or om in allowed))
    # the ISS video embed: its URL comes from the engine (layers/client_layers.py)
    eng = (REPO / "engine/terracron_engine/layers/client_layers.py").read_text()
    embeds = sorted(set(re.findall(r"(https://[A-Za-z0-9.-]+)/embed", eng)))
    check("the engine's ISS embed origin was found", bool(embeds))
    for o in embeds:
        found.append(("ISS embed origin (frame-src)", "client_layers.py", o, o in src_of(csp, "frame-src")))
    for kind, fname, detail, ok in found:
        check(f"covered: {kind} in {fname}" + (f": {detail}" if detail else ""), ok)


# ---------------------------------------------------------------- release
# deploy/make-release.sh on a small temp git repo (never the real asset tree): the real release
# script and guards, a stub tools/build_assets.py that writes three tiny open-data files.
STUB_BUILD = '''import json, os, pathlib
out = pathlib.Path(os.environ["TERRACRON_ASSETS_OUT"])
(out / "basemaps/open").mkdir(parents=True, exist_ok=True)
(out / "basemaps/open/day.webp").write_bytes(b"RIFF\\x00\\x00\\x00\\x00WEBPVP8 fixture")
(out / "sets.json").write_text(json.dumps({"sets": {"open": {"day": "assets/basemaps/open/day.webp"}}}))
'''
RELEASE_FILES = {   # fixture path -> text (None = copy the repo's own file)
    "deploy/make-release.sh": None, "tools/check_release.py": None, "tools/check_public.py": None,
    "tools/stamp_pages.py": None, "tools/build_assets.py": STUB_BUILD,
    "web/index.html": '<!doctype html><link rel="stylesheet" href="style.css"><script src="app.js"></script>\n',
    "web/style.css": "body { margin: 0; }\n", "web/app.js": "\"use strict\";\n",
    "engine/terracron_engine/__main__.py": "print('engine')\n", "engine/requirements.txt": "requests\n",
    "engine/tests/test_x.py": "",
}
# Everything else the script copies (`cp SRC... DEST` lines) comes from make-release.sh itself, so the
# fixture cannot go stale when the script gains a file. A file the script names that is missing from the
# repo is simply absent from the fixture, and the release run then fails (cp: cannot stat).
# These must be in the archive whatever the script says: a release user installs them.
MUST_SHIP = ("deploy/isscam/install-isscam.sh", "deploy/isscam/terracron-isscam", "deploy/isscam/terracron-isscam.service",
             "deploy/install.sh", "deploy/stream/terracron-stream", "deploy/nginx.conf")


def script_copies(script_text):
    """repo files named as sources by the `cp` commands of make-release.sh (no variables, no options)"""
    out = []
    for seg in re.findall(r"(?:^|&&|;)[ \t]*cp[ \t]+([^&;|\n]+)", script_text, re.M):
        toks = shlex.split(seg)
        if toks and not toks[0].startswith("-"):
            out += [t for t in toks[:-1] if "$" not in t and (REPO / t).is_file()]
    return out


def release_fixture(root):
    import os
    import shutil
    import subprocess
    files = dict(RELEASE_FILES)
    for rel in script_copies((REPO / "deploy/make-release.sh").read_text()):
        files.setdefault(rel, None)
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            shutil.copy(REPO / rel, p)
        else:
            p.write_text(text)
    (root / "deploy/make-release.sh").chmod(0o755)
    env = dict(os.environ, GIT_AUTHOR_DATE="2026-01-02T03:04:05Z", GIT_COMMITTER_DATE="2026-01-02T03:04:05Z",
               GIT_AUTHOR_NAME="fixture", GIT_AUTHOR_EMAIL="fixture@example.org",
               GIT_COMMITTER_NAME="fixture", GIT_COMMITTER_EMAIL="fixture@example.org")
    for cmd in (["git", "init", "-q"], ["git", "add", "-A"], ["git", "commit", "-qm", "fixture"]):
        subprocess.run(cmd, cwd=root, env=env, check=True)
    return env


def run_release(root, env, umask=0o022):
    import subprocess
    env = {k: v for k, v in env.items() if k != "SOURCE_DATE_EPOCH"}
    return subprocess.run(["bash", "deploy/make-release.sh"], cwd=root, env=env, capture_output=True, text=True,
                          timeout=120, umask=umask)


def release_main():
    import hashlib
    import os
    import subprocess
    import tempfile
    import time
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "repo"
        root.mkdir()
        env = release_fixture(root)
        sums = []
        for i in range(2):
            r = run_release(root, env, 0o022 if i == 0 else 0o000)
            tars = sorted((root / "build/release").glob("terracron-*.tar.gz"))
            check(f"release run {i + 1} succeeds", r.returncode == 0 and len(tars) == 1, (r.stdout + r.stderr)[-600:])
            if r.returncode or len(tars) != 1:
                return
            sums.append(hashlib.sha256(tars[0].read_bytes()).hexdigest())
            if i == 0:                       # the second run sees other mtimes and another umask
                time.sleep(1.1)
                for p in root.rglob("*"):
                    if ".git" not in p.parts and p.is_file():
                        os.utime(p)
        check("two runs from one commit give byte-identical archives", sums[0] == sums[1], f"{sums}")
        listing = subprocess.run(["tar", "-tvzf", str(tars[0])], capture_output=True, text=True,
                                 env=dict(os.environ, TZ="UTC")).stdout.splitlines()
        check("archive entries owned by 0/0", bool(listing) and all(" 0/0 " in l for l in listing), listing[:2])
        check("archive entries carry the commit time (2026-01-02 03:04)", all("2026-01-02 03:04" in l for l in listing), listing[:2])
        names = {l.split()[-1].split("/", 1)[-1] for l in listing if not l.startswith("d")}
        for rel in MUST_SHIP:
            check(f"archive ships {rel}", rel in names, sorted(n for n in names if n.startswith("deploy"))[:12])
        check("no world-writable entry in the archive", not [l for l in listing if l[8] == "w"], listing[:2])
        ww = subprocess.run(["find", str(root / "build/release"), "-perm", "-o+w"], capture_output=True, text=True).stdout.strip()
        check("find build/release -perm -o+w is empty", ww == "", ww[:300])
        with open(tars[0], "rb") as fh:
            head = fh.read(10)
        check("gzip header has no timestamp (MTIME = 0)", head[4:8] == b"\0\0\0\0", head.hex())
        sha = (root / "build/release" / (tars[0].name + ".sha256")).read_text().split()[0]
        check(".sha256 matches the archive", sha == sums[1])
        # a planted private string must stop the release before any archive is written
        (root / "engine/terracron_engine/__main__.py").write_text("SERVER = '" + PLANT + "'\n")
        subprocess.run(["git", "commit", "-qam", "plant"], cwd=root, env=env, check=True)
        for t in (root / "build/release").glob("*"):
            subprocess.run(["rm", "-rf", str(t)])
        r = run_release(root, env)
        check("a private address in the release fails the run", r.returncode != 0, r.stdout[-300:])
        check("  and says why (check_public finding)", PLANT in r.stdout + r.stderr, (r.stdout + r.stderr)[-300:])
        check("  and writes no archive", not list((root / "build/release").glob("*.tar.gz")))


# ---------------------------------------------------------------- unit
UNIT_WANT = {   # directive -> exact value
    "Type": "simple", "ProtectSystem": "strict", "ProtectHome": "yes", "PrivateTmp": "yes",
    "NoNewPrivileges": "yes", "ProtectKernelTunables": "yes", "ProtectKernelModules": "yes",
    "ProtectControlGroups": "yes", "RestrictSUIDSGID": "yes", "RestrictRealtime": "yes",
    "LockPersonality": "yes", "RestrictAddressFamilies": "AF_INET AF_INET6 AF_UNIX",
    "CapabilityBoundingSet": "", "SystemCallArchitectures": "native", "UMask": "0022",
    "WatchdogSec": "180", "NotifyAccess": "main",
}


def unit_directives(text):
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith(("#", ";", "[")) and "=" in line:
            k, v = line.split("=", 1)
            out.setdefault(k.strip(), []).append(v.strip())
    return out


def under(path, roots):
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def unit_main():
    import os
    import shutil
    import subprocess
    import tempfile
    unit_file = REPO / "deploy/terracron-engine.service"
    d = unit_directives(unit_file.read_text())
    for k, v in UNIT_WANT.items():
        check(f"{k}={v}", d.get(k, [None])[-1] == v, f"has {d.get(k)}")
    check("no MemoryDenyWriteExecute (numeric wheels can need W+X pages)", "MemoryDenyWriteExecute" not in d)
    rw = [p.lstrip("-") for v in d.get("ReadWritePaths", []) for p in v.split()]
    env_paths = [kv.split("=", 1)[1] for v in d.get("Environment", []) for kv in shlex.split(v)
                 if "=" in kv and kv.split("=", 1)[1].startswith("/")]
    check("Environment= names the web root, cache and state", len(env_paths) >= 3, env_paths)
    for p in env_paths:
        check(f"Environment path {p} is under a ReadWritePaths entry", under(p, rw), rw)
    for p in rw:
        check(f"ReadWritePaths {p} is one of the Environment paths (exactly those)", p in env_paths, env_paths)
    # the deploy swaps /opt/terracron/engine by rename: no mount may pin that tree's old inode
    pinned = [p for k in ("ReadWritePaths", "ReadOnlyPaths", "InaccessiblePaths", "BindPaths", "BindReadOnlyPaths",
                          "TemporaryFileSystem") for v in d.get(k, []) for p in v.split()
              if p.lstrip("-+").split(":")[0].startswith("/opt")]
    check("nothing under /opt is a mount of its own (the engine swap is by rename)", not pinned, pinned)
    # every writable directory exists before the unit starts (a missing one fails the namespace setup)
    for script in ("deploy/install.sh",):
        made = set()
        for line in (REPO / script).read_text().splitlines():
            if re.match(r"\s*install -d\b", line):
                made.update(w for w in line.split() if w.startswith("/"))
        for p in rw:
            check(f"{script} creates {p}", p in made, sorted(made))
    if shutil.which("systemd-analyze"):
        with tempfile.TemporaryDirectory() as td:
            # verify a copy whose ExecStart points at an interpreter that exists here
            u = Path(td) / "terracron-engine.service"
            u.write_text(unit_file.read_text().replace("/opt/terracron/venv/bin/python", shutil.which("python3")))
            os.chmod(u, 0o644)
            r = subprocess.run(["systemd-analyze", "verify", str(u)], capture_output=True, text=True)
            ours = [l for l in (r.stdout + r.stderr).splitlines() if "terracron-engine" in l and "marked executable" not in l]
            check("systemd-analyze verify: no complaint about the unit", r.returncode == 0 and not ours, ours[:5])
    else:
        print("skip  systemd-analyze verify (not installed)")


# ---------------------------------------------------------------- main
SECTIONS = {"csp": csp_main, "release": release_main, "unit": unit_main}


def main(argv=()):
    del FAILS[:]
    for name in (argv or SECTIONS):
        print(f"== {name}")
        SECTIONS[name]()
    print("PASS" if not FAILS else f"FAIL ({len(FAILS)} checks)")
    return 0 if not FAILS else 1


def test_wave2_g():
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

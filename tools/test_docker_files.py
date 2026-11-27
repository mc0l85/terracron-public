#!/usr/bin/env python3
"""The Docker files are consistent with the release they are built from (no docker needed).

- Dockerfile: every COPY source is something deploy/make-release.sh puts in the release; nothing is
  downloaded with ADD or curl/wget (the image holds the release's open-data maps and no live data);
  the licence and notice files are copied in; Python libraries are installed as binary wheels only;
  the engine does not run as root.
- docker-compose.yml: parses, builds from this folder, publishes one port to nginx's 80, keeps the
  data in a volume, and carries the security note.
- entrypoint: parses (bash -n), drops to the terracron user, stops both processes together.
- .dockerignore does not hide anything the Dockerfile copies.
Usage: python3 tools/test_docker_files.py
"""
import fnmatch
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
bad = []


def need(ok, msg):
    if not ok:
        bad.append(msg)


df = (REPO / "Dockerfile").read_text()
rel = (REPO / "deploy/make-release.sh").read_text()
compose_text = (REPO / "docker-compose.yml").read_text()
entry = (REPO / "deploy/docker/entrypoint.sh").read_text()
ignore = [l.strip() for l in (REPO / ".dockerignore").read_text().splitlines() if l.strip() and not l.startswith("#")]

# what the release folder holds, from make-release.sh
in_release = {"www/", "engine/", "engine/requirements.txt", "LICENSE", "NOTICE.md", "README.md", "SECURITY.md"}
for name in ("deploy/nginx.conf", "deploy/docker/entrypoint.sh", "Dockerfile", "docker-compose.yml", ".dockerignore"):
    need(any(l.startswith("cp ") and name in l.split() for l in rel.splitlines()), f"make-release.sh does not ship {name}")
    in_release.add(name)

sources = []
for m in re.finditer(r"^COPY\s+(.+)$", df, re.M):
    parts = m.group(1).split()
    sources += [p for p in parts[:-1] if not p.startswith("--")]
need(sources, "Dockerfile has no COPY")
for src in sources:
    need(src in in_release, f"Dockerfile copies {src}, which the release does not contain")
    hidden = [pat for pat in ignore if fnmatch.fnmatch(src.rstrip("/"), pat) or src.rstrip("/").startswith(pat.rstrip("/") + "/")]
    need(not hidden or src in ("Dockerfile", ".dockerignore", "docker-compose.yml"), f".dockerignore hides {src} ({hidden})")
for f in ("LICENSE", "NOTICE.md", "SECURITY.md"):
    need(f in sources, f"Dockerfile does not copy {f} into the image")
need("www/" in sources, "Dockerfile does not copy www/ whole (the fonts keep their licence files there)")
need(not re.search(r"^ADD\s", df, re.M), "Dockerfile uses ADD (nothing may be downloaded into the image)")
need(not re.search(r"\b(curl|wget)\b", df), "Dockerfile downloads with curl/wget")
need("--only-binary=:all:" in df, "Dockerfile installs Python libraries without --only-binary=:all:")
need(re.search(r"^FROM\s+python:3\.1[1-9]", df, re.M), "Dockerfile base is not an official Python 3.11+ image")
need("HEALTHCHECK" in df and "EXPOSE 80" in df, "Dockerfile lacks HEALTHCHECK or EXPOSE 80")
need(re.search(r'VOLUME \["/var/lib/terracron"\]', df), "Dockerfile does not declare the data volume")
need("TERRACRON_WRITE_TOKEN" not in df, "Dockerfile must not carry a write token")

for name in ("fonts/OFL-googlesans.txt", "fonts/OFL-googlesanscode.txt", "fonts/OFL-googlesansflex.txt"):
    need((REPO / "web" / name).is_file(), f"web/{name} is missing (it ships inside www/)")

r = subprocess.run(["bash", "-n", str(REPO / "deploy/docker/entrypoint.sh")], capture_output=True, text=True)
need(r.returncode == 0, "entrypoint.sh does not parse: " + r.stderr.strip())
need("setpriv --reuid terracron --regid terracron" in entry, "entrypoint does not drop the engine to the terracron user")
need("wait -n" in entry and "trap stop TERM INT" in entry, "entrypoint does not stop both processes together")
need("daemon off;" in entry, "entrypoint does not keep nginx in the foreground")

try:
    import yaml
    c = yaml.safe_load(compose_text)
    svc = c["services"]["terracron"]
    need(svc.get("build") == ".", "compose does not build from this folder")
    need(len(svc.get("ports", [])) == 1 and str(svc["ports"][0]).endswith(":80"), "compose must publish exactly one port, to nginx's 80")
    need(any(str(v).endswith(":/var/lib/terracron") for v in svc.get("volumes", [])), "compose does not keep /var/lib/terracron in a volume")
    need(svc.get("restart") == "unless-stopped", "compose has no restart policy")
    need("8417" not in compose_text, "compose must never publish the live bus port 8417")
except ImportError:
    print("skip  compose structure (PyYAML is not installed here)")
need("SECURITY.md" in compose_text and "TERRACRON_BIND=127.0.0.1" in compose_text, "compose lacks the security note")
need("8417" not in re.sub(r"#.*", "", df), "Dockerfile must not expose the live bus port 8417")

if bad:
    print("FAIL: " + bad[0])
    for b in bad[1:]:
        print("      " + b)
    sys.exit(1)
print("PASS: Dockerfile, compose file, entrypoint and .dockerignore agree with the release layout")

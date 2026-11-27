# TerraCron in one container: nginx (the map, port 80) + the layer engine.
#
# Build it from an UNPACKED RELEASE (the folder that has www/, engine/ and deploy/ side by side;
# deploy/make-release.sh makes one), not from the source tree:
#   docker build -t terracron .
#   docker run -d --name terracron -p 8080:80 -v terracron-data:/var/lib/terracron terracron
# or simply: docker compose up -d      (docker-compose.yml, next to this file)
#
# The image holds the open-data base maps that the release ships and nothing fetched from a live
# data service: the engine downloads its layers after the container starts, as on any install.
# Builds for linux/amd64 and linux/arm64 (every Python library below has a ready-built package
# for both): docker buildx build --platform linux/amd64,linux/arm64 -t terracron .
FROM python:3.12-slim-bookworm

LABEL org.opencontainers.image.title="TerraCron" \
      org.opencontainers.image.description="A live world map and clock built from public data: nginx + the TerraCron layer engine" \
      org.opencontainers.image.licenses="PolyForm-Noncommercial-1.0.0"

RUN apt-get update \
 && apt-get install -y --no-install-recommends nginx ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && ln -sf /dev/stdout /var/log/nginx/access.log && ln -sf /dev/stderr /var/log/nginx/error.log \
 && useradd --system --home-dir /var/lib/terracron --shell /usr/sbin/nologin terracron

# the engine's Python libraries first (ready-built packages only, exactly as deploy/install.sh
# installs them), so a rebuild after a code change reuses this layer
COPY engine/requirements.txt /opt/terracron/requirements.txt
RUN pip install --no-cache-dir --disable-pip-version-check --only-binary=:all: -r /opt/terracron/requirements.txt

COPY engine/ /opt/terracron/engine/
COPY www/ /srv/terracron/www/
COPY deploy/nginx.conf /etc/nginx/nginx.conf
COPY deploy/docker/entrypoint.sh /usr/local/bin/terracron-entrypoint
# licences and notices travel with the image (the bundled fonts keep theirs in www/fonts/)
COPY LICENSE NOTICE.md SECURITY.md README.md /usr/share/doc/terracron/

RUN chmod 755 /usr/local/bin/terracron-entrypoint \
 && find /opt/terracron/engine -name __pycache__ -prune -exec rm -rf {} + \
 && chmod -R u=rwX,go=rX /opt/terracron /srv/terracron/www /usr/share/doc/terracron \
 && install -d -o terracron -g terracron -m 755 /var/lib/terracron /var/lib/terracron/cache /var/lib/terracron/state /srv/terracron/www/layers \
 && nginx -t

ENV TERRACRON_WEB_ROOT=/srv/terracron/www \
    TERRACRON_CACHE=/var/lib/terracron/cache \
    TERRACRON_STATE=/var/lib/terracron/state \
    TERRACRON_FT8_FEED=sample \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# settings, presets and the download cache live here: keep it in a volume
VOLUME ["/var/lib/terracron"]
EXPOSE 80
# the map page and the engine's live bus both answer (layers take a few minutes after the first start)
HEALTHCHECK --interval=60s --timeout=10s --start-period=120s --retries=3 \
  CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1/version.txt', timeout=5); u.urlopen('http://127.0.0.1/api/site', timeout=5)" || exit 1
STOPSIGNAL SIGTERM
ENTRYPOINT ["/usr/local/bin/terracron-entrypoint"]

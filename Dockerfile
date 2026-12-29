# A fixed version, named by the digest of its multi-architecture list (amd64 and
# arm64). A new Python patch release needs a new digest here.
FROM python:3.12-alpine@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc

# Homestead and its host helpers do not use SQLite. Remove both Python
# bindings and let apk drop the unused library. Keep the official image's
# other runtime dependencies, including ones specific to each architecture.
RUN set -eu; \
    deps="$(apk info --depends .python-rundeps | awk '/^so:/ && !/^so:libsqlite3[.]/ {print $1}')"; \
    test -n "$deps"; \
    apk add --no-network --virtual .homestead-python-rundeps $deps; \
    rm -r /usr/local/lib/python3.12/sqlite3 /usr/local/lib/python3.12/lib-dynload/_sqlite3.*.so; \
    apk del --no-network .python-rundeps

# Optional, read-only node allocation collector. Hash-locked binary wheels
# keep compilers and generation tools out of the runtime image.
COPY requirements-topology.txt /srv/requirements-topology.txt
RUN python -m pip install --no-cache-dir --only-binary=:all: --require-hashes -r /srv/requirements-topology.txt

ARG VERSION=dev
ARG REVISION=unknown
LABEL org.opencontainers.image.title="Homestead" \
      org.opencontainers.image.description="Hyperconvergence for home, made simple. Guided Kubernetes setup, apps, VMs, storage and networking." \
      org.opencontainers.image.source="https://github.com/homestead-lab/homestead" \
      org.opencontainers.image.version="$VERSION" \
      org.opencontainers.image.revision="$REVISION" \
      org.opencontainers.image.licenses="LicenseRef-Apache-2.0-Commons-Clause"

ENV PORT=8080 \
    WEBROOT=/web \
    DATA_DIR=/data \
    HOMESTEAD_VERSION=$VERSION \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# The base image can lag Alpine's security fixes by days (krb5-libs, November
# 2026): upgrade what it ships before adding to it.
RUN apk upgrade --no-cache \
    && apk add --no-cache smartmontools rsync tzdata \
    && addgroup -S -g 10001 homestead && adduser -S -D -H -u 10001 -G homestead homestead \
    && mkdir -p /srv /web /data \
    && chown -R homestead:homestead /data

COPY --chown=homestead:homestead server/*.py /srv/
# Compiled once here, so a start does not compile every module again: the image
# writes none at runtime (PYTHONDONTWRITEBYTECODE). About 1.9 s down to 0.5 s per
# start on two cores (#1749). Only /srv's own modules (-l): the probe and console
# scripts are read as text and sent elsewhere.
RUN python -m compileall -q -l /srv
# Check both architectures at build time, including the native helper wheels.
RUN if apk info --installed sqlite-libs; then exit 1; fi \
    && python -c "import bz2, ctypes, grpc, lzma, ssl, zlib, google.protobuf, importlib.util; assert importlib.util.find_spec('sqlite3') is None"
COPY --chown=homestead:homestead scripts/host-console.py scripts/install-console.sh /srv/host-console/
# The licence and the notices for what the image carries travel with it.
COPY --chown=homestead:homestead LICENSE THIRD_PARTY_NOTICES.md /srv/
COPY --chown=homestead:homestead licenses /srv/licenses/
# The node probe's scripts travel with the release that reads them, so an
# upgrade can bring the probe with it instead of asking for a kubectl command.
COPY --chown=homestead:homestead server/probe/*.py /srv/probe/
# So do Homestead's own permissions: it brings its ClusterRole up to the one
# this release's manifest describes.
COPY --chown=homestead:homestead deploy/deploy.yaml /srv/deploy.yaml
COPY --chown=homestead:homestead web/index.html web/style.css /web/
COPY --chown=homestead:homestead web/js/*.js /web/js/
COPY --chown=homestead:homestead web/assets/*.svg /web/assets/
# The installable app: its worker, manifest and icons.
COPY --chown=homestead:homestead web/sw.js web/manifest.webmanifest /web/
COPY --chown=homestead:homestead web/icons/*.png /web/icons/
# Vendored libraries keep their own directory layout: Monaco loads its pieces
# by relative path at runtime.
COPY --chown=homestead:homestead web/vendor /web/vendor

USER 10001:10001
EXPOSE 8080
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD wget -q -O /dev/null http://127.0.0.1:8080/healthz || exit 1
CMD ["python3", "/srv/server.py"]

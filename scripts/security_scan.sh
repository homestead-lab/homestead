#!/bin/sh
# Scan the candidate built from this source before publication. No registry push.
# With SCAN_IMAGE (an image named by its digest, as the release pushes it before
# tagging), that image is scanned from the registry instead: what the release
# tags is then the image that was scanned, not a second build of the source.
# The registry is read without credentials; the release's package is public.
set -eu
SCANNER='aquasec/trivy@sha256:af6acf9a6b85dfe389a1941505c0ce9efef52a4719635e1a962f022a3d855daa' # 0.75.0
PLATFORMS=${SECURITY_PLATFORMS:-'amd64 arm64'}
VERSION=${VERSION:-security-check}
REVISION=${REVISION:-$(git rev-parse HEAD)}
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' 0
trap 'exit 130' INT
trap 'exit 143' HUP TERM
mkdir -p release-assets/security
reports=$(cd release-assets/security && pwd)
status=0
image=${SCAN_IMAGE:-}
case "$image" in
  '') ;;
  *@sha256:*) ;;
  *) echo 'SCAN_IMAGE must name the image by its digest' >&2; exit 2 ;;
esac
for arch in $PLATFORMS; do
  case "$arch" in amd64|arm64) ;; *) echo 'Unsupported architecture' >&2; exit 2 ;; esac
  if [ -n "$image" ]; then
    docker run --rm --mount "type=bind,source=$reports,target=/reports" \
      --mount 'type=volume,source=homestead-trivy-cache,target=/root/.cache/trivy' \
      "$SCANNER" image --image-src remote --platform "linux/$arch" --scanners vuln --severity HIGH,CRITICAL \
      --exit-code 1 --format json --output "/reports/$arch.json" "$image" || status=1
    continue
  fi
  docker buildx build --pull --platform "linux/$arch" --build-arg "VERSION=$VERSION" \
    --build-arg "REVISION=$REVISION" --output "type=docker,dest=$stage/$arch.tar" .
  docker run --rm --mount "type=bind,source=$stage,target=/input,readonly" \
    --mount "type=bind,source=$reports,target=/reports" \
    --mount 'type=volume,source=homestead-trivy-cache,target=/root/.cache/trivy' \
    "$SCANNER" image --input "/input/$arch.tar" --scanners vuln --severity HIGH,CRITICAL \
    --exit-code 1 --format json --output "/reports/$arch.json" || status=1
done
# The node probe, the helper pods and the init containers Homestead adds to
# pods all run this image, so it is the only one Homestead pulls to run code
# as itself or on a host.
exit "$status"

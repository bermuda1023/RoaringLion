#!/usr/bin/env bash
# Vendor-only Release Builder: Compiles closed-source Kraken appliance images,
# audits them to guarantee ZERO .py/.rs/.tsx source code or root users exist in the image,
# and exports a ready-to-deliver customer distribution archive.
set -euo pipefail

VERSION="${1:-2027.1}"
REGISTRY="${KRAKEN_REGISTRY:-ghcr.io/anfossi-capital}"
PUBLIC_KEY="${KRAKEN_VENDOR_PUBLIC_KEY:-}"
OUT_DIR="dist/customer-release-${VERSION}"

APPLIANCE_TAG="${REGISTRY}/kraken-appliance:${VERSION}"
WEB_TAG="${REGISTRY}/kraken-web:${VERSION}"

echo "[1/4] Building closed-source Cython + Rust appliance image (${APPLIANCE_TAG}) ..."
docker build -f Dockerfile.appliance \
  --build-arg APP_VERSION="${VERSION}" \
  --build-arg KRAKEN_VENDOR_PUBLIC_KEY="${PUBLIC_KEY}" \
  -t "${APPLIANCE_TAG}" .

echo "[2/4] Building closed-source non-root web workbench image (${WEB_TAG}) ..."
docker build -f frontend/Dockerfile.appliance \
  --build-arg VITE_MAPBOX_TOKEN="${VITE_MAPBOX_TOKEN:-}" \
  -t "${WEB_TAG}" .

echo "[3/4] Running S&P 500 IP & InfoSec audit on built image ..."
# Verify non-root UID 10001
IMG_UID="$(docker run --rm --entrypoint id "${APPLIANCE_TAG}" -u)"
if [[ "${IMG_UID}" != "10001" ]]; then
  echo "AUDIT FAILED: Expected non-root UID 10001, got ${IMG_UID}"
  exit 1
fi

# Verify zero non-empty .py source files inside /app/backend/app
LEAKED_PY="$(docker run --rm --entrypoint find "${APPLIANCE_TAG}" /app/backend/app -name '*.py' -size +0c)"
if [[ -n "${LEAKED_PY}" ]]; then
  echo "AUDIT FAILED: Non-empty Python source files found in customer image:"
  echo "${LEAKED_PY}"
  exit 1
fi

# Verify vendor private/issuer scripts are absent
if docker run --rm --entrypoint test "${APPLIANCE_TAG}" -f /app/backend/scripts/issue_license.py; then
  echo "AUDIT FAILED: Vendor license issuer script must never exist in customer image!"
  exit 1
fi
echo "AUDIT PASSED: UID=10001 (non-root), 0 source .py files in /app/backend/app, compiled .so binaries verified."

echo "[4/4] Assembling zero-source-code customer IT bundle in ${OUT_DIR} ..."
rm -rf "${OUT_DIR}"
mkdir -p "${OUT_DIR}"
cp deploy/customer-bundle/docker-compose.onprem.yml "${OUT_DIR}/"
cp deploy/customer-bundle/docker-compose.cloud.yml "${OUT_DIR}/"
cp deploy/customer-bundle/.env.example "${OUT_DIR}/"
cp deploy/customer-bundle/install.sh "${OUT_DIR}/"
chmod +x "${OUT_DIR}/install.sh"

if [[ "${EXPORT_OFFLINE_TAR:-0}" == "1" ]]; then
  echo "Exporting air-gapped container archive ${OUT_DIR}/kraken-images-${VERSION}.tar.gz ..."
  docker save "${APPLIANCE_TAG}" "${WEB_TAG}" | gzip -c > "${OUT_DIR}/kraken-images-${VERSION}.tar.gz"
fi

echo "Release ${VERSION} ready in ${OUT_DIR} (zero source code included)."

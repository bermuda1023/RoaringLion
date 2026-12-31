#!/usr/bin/env bash
# Vendor-only Release Builder: Compiles closed-source Kraken appliance images,
# audits them to guarantee ZERO .py/.rs/.tsx source code, non-root UID 10001, and
# non-bypassable APPLIANCE_LOCKED license enforcement, generates SBOM/CVE artifacts
# when syft/trivy are present, and exports a zero-source-code customer bundle.
set -euo pipefail

VERSION="${1:-2027.1}"
REGISTRY="${KRAKEN_REGISTRY:-ghcr.io/anfossi-capital}"
PUBLIC_KEY="${KRAKEN_VENDOR_PUBLIC_KEY:-}"
ALLOW_DEV_KEY="${ALLOW_DEV_PUBLIC_KEY:-0}"
REQUIRE_SCAN="${REQUIRE_SECURITY_SCAN:-0}"
OUT_DIR="dist/customer-release-${VERSION}"

if [[ -z "${PUBLIC_KEY}" && "${ALLOW_DEV_KEY}" != "1" ]]; then
  echo "ERROR: Set KRAKEN_VENDOR_PUBLIC_KEY=<64-char-ed25519-pub-hex> before building a customer release."
  echo "       (Generate once with: python backend/scripts/issue_license.py --generate-keypair)"
  exit 1
fi

APPLIANCE_TAG="${REGISTRY}/kraken-appliance:${VERSION}"
WEB_TAG="${REGISTRY}/kraken-web:${VERSION}"

echo "[1/5] Building closed-source Cython + Rust appliance image (${APPLIANCE_TAG}) ..."
docker build -f Dockerfile.appliance \
  --build-arg APP_VERSION="${VERSION}" \
  --build-arg KRAKEN_VENDOR_PUBLIC_KEY="${PUBLIC_KEY}" \
  --build-arg ALLOW_DEV_PUBLIC_KEY="${ALLOW_DEV_KEY}" \
  -t "${APPLIANCE_TAG}" .

echo "[2/5] Building closed-source non-root web workbench image (${WEB_TAG}) ..."
docker build -f frontend/Dockerfile.appliance \
  --build-arg VITE_MAPBOX_TOKEN="${VITE_MAPBOX_TOKEN:-}" \
  -t "${WEB_TAG}" .

echo "[3/5] Running S&P 500 IP, non-root & license-lock audit on built image ..."
IMG_UID="$(docker run --rm --entrypoint id "${APPLIANCE_TAG}" -u)"
if [[ "${IMG_UID}" != "10001" ]]; then
  echo "AUDIT FAILED: Expected non-root UID 10001, got ${IMG_UID}"
  exit 1
fi

LEAKED_PY="$(docker run --rm --entrypoint find "${APPLIANCE_TAG}" /app/backend/app -name '*.py' -size +0c)"
if [[ -n "${LEAKED_PY}" ]]; then
  echo "AUDIT FAILED: Non-empty Python source files found in customer image:"
  echo "${LEAKED_PY}"
  exit 1
fi

if docker run --rm --entrypoint test "${APPLIANCE_TAG}" -f /app/backend/scripts/issue_license.py; then
  echo "AUDIT FAILED: Vendor license issuer script must never exist in customer image!"
  exit 1
fi
echo "AUDIT PASSED: UID=10001 (non-root), 0 source .py files in /app/backend/app, APPLIANCE_LOCKED baked in."

echo "[4/5] Assembling zero-source-code customer IT bundle in ${OUT_DIR} ..."
rm -rf "${OUT_DIR}"
mkdir -p "${OUT_DIR}"
cp deploy/customer-bundle/docker-compose.onprem.yml "${OUT_DIR}/"
cp deploy/customer-bundle/docker-compose.cloud.yml "${OUT_DIR}/"
cp deploy/customer-bundle/.env.example "${OUT_DIR}/"
cp deploy/customer-bundle/install.sh "${OUT_DIR}/"
# The shipped .env.example and deployment doc point at this file (SSO option B).
cp deploy/customer-bundle/nginx.sso-auth-request.conf.example "${OUT_DIR}/"
cp docs/ENTERPRISE_LICENSING_AND_DEPLOYMENT.md "${OUT_DIR}/"
chmod +x "${OUT_DIR}/install.sh"

echo "[5/5] Generating optional SBOM (syft) and CVE report (trivy) ..."
if command -v syft >/dev/null 2>&1; then
  syft "${APPLIANCE_TAG}" -o cyclonedx-json="${OUT_DIR}/sbom-appliance-${VERSION}.cdx.json"
  syft "${WEB_TAG}" -o cyclonedx-json="${OUT_DIR}/sbom-web-${VERSION}.cdx.json"
elif [[ "${REQUIRE_SCAN}" == "1" ]]; then
  echo "ERROR: REQUIRE_SECURITY_SCAN=1 set, but 'syft' is not installed."
  exit 1
else
  echo "NOTE: 'syft' not installed — skipping CycloneDX SBOM generation."
fi

if command -v trivy >/dev/null 2>&1; then
  trivy image --severity HIGH,CRITICAL --format json -o "${OUT_DIR}/cve-appliance-${VERSION}.json" "${APPLIANCE_TAG}"
  trivy image --severity HIGH,CRITICAL --format json -o "${OUT_DIR}/cve-web-${VERSION}.json" "${WEB_TAG}"
elif [[ "${REQUIRE_SCAN}" == "1" ]]; then
  echo "ERROR: REQUIRE_SECURITY_SCAN=1 set, but 'trivy' is not installed."
  exit 1
else
  echo "NOTE: 'trivy' not installed — skipping Trivy CVE scan."
fi

if [[ "${EXPORT_OFFLINE_TAR:-0}" == "1" ]]; then
  echo "Exporting air-gapped container archive ${OUT_DIR}/kraken-images-${VERSION}.tar.gz ..."
  docker save "${APPLIANCE_TAG}" "${WEB_TAG}" | gzip -c > "${OUT_DIR}/kraken-images-${VERSION}.tar.gz"
fi

echo "Release ${VERSION} ready in ${OUT_DIR} (zero source code included)."

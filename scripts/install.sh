#!/usr/bin/env bash
set -euo pipefail

REPO="${HAM_REPO:-execsumo/harness-asset-manager}"
INSTALL_DIR="${HAM_INSTALL_DIR:-${HOME}/.local/lib/harness-asset-manager}"
BIN_DIR="${HAM_BIN_DIR:-${HOME}/.local/bin}"
VERSION_INPUT="${HAM_VERSION:-}"
STORE_LOCATION="${HAM_STORE:-}"

usage() {
  cat <<'EOF'
Install Harness Asset Manager (`ham`) standalone release binaries.

Usage:
  install.sh [--version <version>] [--install-dir <dir>] [--bin-dir <dir>] [--store <dir>]

Options:
  --version <ver>       Release version to install (e.g. 0.6.0 or v0.6.0). Defaults to latest.
  --install-dir <dir>   Target root for versioned bundles (default: ~/.local/lib/harness-asset-manager).
  --bin-dir <dir>       Directory for ham / harnessam symlinks (default: ~/.local/bin).
  --store <dir>         Keep assets in <dir> instead of ~/.harnessam (also $HAM_STORE).
  -h, --help            Show this help message.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --version)
      [[ $# -ge 2 ]] || { echo "error: --version requires a value" >&2; exit 1; }
      VERSION_INPUT="$2"
      shift 2
      ;;
    --install-dir)
      [[ $# -ge 2 ]] || { echo "error: --install-dir requires a value" >&2; exit 1; }
      INSTALL_DIR="$2"
      shift 2
      ;;
    --bin-dir)
      [[ $# -ge 2 ]] || { echo "error: --bin-dir requires a value" >&2; exit 1; }
      BIN_DIR="$2"
      shift 2
      ;;
    --store)
      [[ $# -ge 2 ]] || { echo "error: --store requires a value" >&2; exit 1; }
      STORE_LOCATION="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "error: unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

command -v curl >/dev/null 2>&1 || { echo "error: curl is required" >&2; exit 1; }
command -v tar >/dev/null 2>&1 || { echo "error: tar is required" >&2; exit 1; }

resolve_target() {
  local os arch
  os="$(uname -s | tr '[:upper:]' '[:lower:]')"
  arch="$(uname -m | tr '[:upper:]' '[:lower:]')"
  case "${os}:${arch}" in
    darwin:arm64|darwin:aarch64) printf 'darwin-arm64\n' ;;
    darwin:x86_64|darwin:amd64)  printf 'darwin-x64\n' ;;
    linux:x86_64|linux:amd64)    printf 'linux-x64\n' ;;
    linux:arm64|linux:aarch64)   printf 'linux-arm64\n' ;;
    *)
      echo "error: unsupported platform/architecture: ${os}/${arch}" >&2
      return 1
      ;;
  esac
}

sha256_file() {
  local file="$1"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$file" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$file" | awk '{print $1}'
  elif command -v openssl >/dev/null 2>&1; then
    openssl dgst -sha256 "$file" | awk '{print $NF}'
  else
    echo "error: sha256sum, shasum, or openssl is required to verify checksums" >&2
    return 1
  fi
}

fetch_latest_tag() {
  local api_url="${HAM_UPDATE_API_URL:-https://api.github.com/repos/${REPO}/releases/latest}"
  local json_payload
  if [[ -n "${GITHUB_TOKEN:-}" ]]; then
    json_payload="$(curl -fsSL -H "Accept: application/vnd.github+json" -H "Authorization: Bearer ${GITHUB_TOKEN}" "$api_url")"
  else
    json_payload="$(curl -fsSL -H "Accept: application/vnd.github+json" "$api_url")"
  fi
  if command -v python3 >/dev/null 2>&1; then
    printf '%s' "$json_payload" | python3 -c 'import json, sys; data = json.load(sys.stdin); print(data["tag_name"])'
  else
    printf '%s' "$json_payload" | tr -d '\r\n' | sed -nE 's/.*"tag_name"[[:space:]]*:[[:space:]]*"([^"]+)".*/\1/p'
  fi
}

TARGET="$(resolve_target)"

if [[ -z "$VERSION_INPUT" ]]; then
  RAW_VERSION="$(fetch_latest_tag)"
  [[ -n "$RAW_VERSION" ]] || { echo "error: failed to resolve latest release tag" >&2; exit 1; }
else
  RAW_VERSION="$VERSION_INPUT"
fi

if [[ ! "$RAW_VERSION" =~ ^[vV]?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?$ ]]; then
  echo "error: invalid version string: ${RAW_VERSION}" >&2
  exit 1
fi

VERSION="${RAW_VERSION#[vV]}"
TAG="v${VERSION}"
ARTIFACT="harness-asset-manager-${TAG}-${TARGET}.tar.gz"
BASE_URL="${HAM_RELEASE_BASE_URL:-https://github.com/${REPO}/releases/download/${TAG}}"
BASE_URL="${BASE_URL%/}"
ARTIFACT_URL="${BASE_URL}/${ARTIFACT}"
CHECKSUM_URL="${ARTIFACT_URL}.sha256"

mkdir -p "$INSTALL_DIR" "$BIN_DIR"
TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/ham-install.XXXXXX")"
STAGING_DIR="$(mktemp -d "${INSTALL_DIR}/.staging-${TAG}.XXXXXX")"
BACKUP_DIR=""

cleanup() {
  rm -rf "$TMP_DIR" "$STAGING_DIR"
  if [[ -n "$BACKUP_DIR" && -d "$BACKUP_DIR" && -d "${INSTALL_DIR}/${TAG}" ]]; then
    rm -rf "$BACKUP_DIR"
  fi
}
trap cleanup EXIT

TARBALL_PATH="${TMP_DIR}/${ARTIFACT}"
CHECKSUM_PATH="${TARBALL_PATH}.sha256"

echo "Downloading ${ARTIFACT_URL}..."
curl -fsSL "$ARTIFACT_URL" -o "$TARBALL_PATH"
curl -fsSL "$CHECKSUM_URL" -o "$CHECKSUM_PATH"

EXPECTED_SHA="$(awk '{print tolower($1); exit}' "$CHECKSUM_PATH")"
if [[ ! "$EXPECTED_SHA" =~ ^[0-9a-f]{64}$ ]]; then
  echo "error: malformed SHA-256 digest in ${CHECKSUM_URL}" >&2
  exit 1
fi
ACTUAL_SHA="$(sha256_file "$TARBALL_PATH" | tr '[:upper:]' '[:lower:]')"
if [[ "$ACTUAL_SHA" != "$EXPECTED_SHA" ]]; then
  echo "error: checksum mismatch for ${ARTIFACT} (expected ${EXPECTED_SHA}, got ${ACTUAL_SHA})" >&2
  exit 1
fi

EXTRACT_ROOT="${STAGING_DIR}/extract"
mkdir -p "$EXTRACT_ROOT"
tar -xzf "$TARBALL_PATH" -C "$EXTRACT_ROOT"

if [[ -d "${EXTRACT_ROOT}/harness-asset-manager" ]]; then
  STAGED_BUNDLE="${EXTRACT_ROOT}/harness-asset-manager"
else
  STAGED_BUNDLE="${EXTRACT_ROOT}"
fi

STAGED_BIN="${STAGED_BUNDLE}/harness-asset-manager"
[[ -f "$STAGED_BIN" ]] || { echo "error: extracted archive missing harness-asset-manager binary" >&2; exit 1; }
chmod +x "$STAGED_BIN"

SMOKE_OUT="$("$STAGED_BIN" --version)"
EXPECTED_OUT="harness-asset-manager ${VERSION}"
if [[ "$SMOKE_OUT" != "$EXPECTED_OUT" ]]; then
  echo "error: binary verification failed (expected '${EXPECTED_OUT}', got '${SMOKE_OUT}')" >&2
  exit 1
fi

FINAL_DIR="${INSTALL_DIR}/${TAG}"
if [[ -e "$FINAL_DIR" || -L "$FINAL_DIR" ]]; then
  BACKUP_DIR="${INSTALL_DIR}/.backup-${TAG}.$$"
  rm -rf "$BACKUP_DIR"
  mv "$FINAL_DIR" "$BACKUP_DIR"
fi

if ! mv "$STAGED_BUNDLE" "$FINAL_DIR"; then
  if [[ -n "$BACKUP_DIR" && -e "$BACKUP_DIR" ]]; then
    mv "$BACKUP_DIR" "$FINAL_DIR" || true
  fi
  echo "error: failed to install bundle to ${FINAL_DIR}" >&2
  exit 1
fi

FINAL_BIN="${FINAL_DIR}/harness-asset-manager"
for name in ham harnessam harness-asset-manager; do
  TMP_LINK="${BIN_DIR}/.${name}.install.$$"
  rm -f "$TMP_LINK"
  ln -s "$FINAL_BIN" "$TMP_LINK"
  mv -f "$TMP_LINK" "${BIN_DIR}/${name}"
done

echo "Installed harness-asset-manager ${VERSION} to ${FINAL_DIR}"
echo "Linked commands in ${BIN_DIR}: ham, harnessam, harness-asset-manager"

if [[ -n "$STORE_LOCATION" ]]; then
  "$FINAL_BIN" store setup "$STORE_LOCATION"
else
  echo "Assets are kept in ~/.harnessam by default. To use another folder: ham store setup <dir>"
fi

case ":${PATH:-}:" in
  *":${BIN_DIR}:"*) ;;
  *)
    echo "note: add ${BIN_DIR} to your PATH to run 'ham' directly:"
    echo "  export PATH=\"${BIN_DIR}:\$PATH\""
    ;;
esac

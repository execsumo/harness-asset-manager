#!/usr/bin/env bash
set -euo pipefail

ARTIFACT_PATH="${1:-}"
if [[ -z "$ARTIFACT_PATH" ]]; then
  echo "Usage: $0 <artifact-path>" >&2
  exit 1
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ARTIFACT_PATH="$(cd "$(dirname "$ARTIFACT_PATH")" && pwd)/$(basename "$ARTIFACT_PATH")"
TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/harness-asset-manager-npm-XXXXXX")"
FIXTURE_MANIFEST="$TMP_DIR/marketplace-fixture.json"
FIXTURE_LOG="$TMP_DIR/marketplace-fixture.log"
FIXTURE_PID=""
export HOME="$TMP_DIR/home"
export XDG_CONFIG_HOME="$TMP_DIR/xdg-config"
export XDG_DATA_HOME="$TMP_DIR/xdg-data"
export XDG_STATE_HOME="$TMP_DIR/xdg-state"
mkdir -p "$HOME" "$XDG_CONFIG_HOME" "$XDG_DATA_HOME" "$XDG_STATE_HOME"

resolve_python_bin() {
  if [[ -n "${PYTHON_BIN:-}" ]]; then
    printf '%s\n' "$PYTHON_BIN"
    return 0
  fi

  if [[ -x "$REPO_ROOT/.venv/bin/python" ]]; then
    printf '%s\n' "$REPO_ROOT/.venv/bin/python"
    return 0
  fi

  if [[ -n "${VIRTUAL_ENV:-}" && -x "$VIRTUAL_ENV/bin/python" ]]; then
    printf '%s\n' "$VIRTUAL_ENV/bin/python"
    return 0
  fi

  command -v python3
}

PYTHON_BIN="$(resolve_python_bin)"
if [[ -z "$PYTHON_BIN" ]]; then
  echo "Python is required to validate the npm wrapper." >&2
  exit 1
fi

cleanup() {
  if [[ -x "$TMP_DIR/node_modules/.bin/ham" ]]; then
    "$TMP_DIR/node_modules/.bin/ham" stop --state-dir "$TMP_DIR/runtime" >/dev/null 2>&1 || true
  fi
  if [[ -n "$FIXTURE_PID" ]]; then
    kill "$FIXTURE_PID" >/dev/null 2>&1 || true
    wait "$FIXTURE_PID" >/dev/null 2>&1 || true
  fi
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

cd "$TMP_DIR"
npm init -y >/dev/null 2>&1

PACK_OUTPUT="$(npm pack --json "$REPO_ROOT/packaging/npm")"
PACK_FILE="$(printf '%s' "$PACK_OUTPUT" | "$PYTHON_BIN" -c 'import json, sys; payload = json.load(sys.stdin); package = payload[0] if isinstance(payload, list) else next(iter(payload.values())); print(package["filename"])')"
if [[ ! -f "$PACK_FILE" ]]; then
  echo "npm pack did not produce an archive: $PACK_OUTPUT" >&2
  exit 1
fi
TAR_LISTING="$TMP_DIR/pack-listing.txt"
tar -tzf "$PACK_FILE" >"$TAR_LISTING"
grep -q '^package/LICENSE$' "$TAR_LISTING"
tar -xOf "$PACK_FILE" package/LICENSE | cmp -s - "$REPO_ROOT/LICENSE"

"$PYTHON_BIN" "$REPO_ROOT/scripts/serve_marketplace_fixture.py" --manifest "$FIXTURE_MANIFEST" >"$FIXTURE_LOG" 2>&1 &
FIXTURE_PID=$!
for _ in {1..600}; do
  [[ -f "$FIXTURE_MANIFEST" ]] && break
  if ! kill -0 "$FIXTURE_PID" >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
if [[ ! -f "$FIXTURE_MANIFEST" ]]; then
  if ! kill -0 "$FIXTURE_PID" >/dev/null 2>&1; then
    set +e
    wait "$FIXTURE_PID"
    FIXTURE_EXIT_CODE=$?
    set -e
    echo "Marketplace fixture exited before writing its manifest (exit code $FIXTURE_EXIT_CODE)." >&2
  else
    echo "Marketplace fixture did not start within 120 seconds." >&2
  fi
  if [[ -s "$FIXTURE_LOG" ]]; then
    echo "Fixture log:" >&2
    cat "$FIXTURE_LOG" >&2
  fi
  exit 1
fi

export HARNESS_ASSET_MANAGER_MARKETPLACE_BASE_URL
HARNESS_ASSET_MANAGER_MARKETPLACE_BASE_URL="$("$PYTHON_BIN" -c 'import json, sys; print(json.load(open(sys.argv[1]))["baseUrl"])' "$FIXTURE_MANIFEST")"
export SSL_CERT_FILE
SSL_CERT_FILE="$("$PYTHON_BIN" -c 'import json, sys; print(json.load(open(sys.argv[1]))["caCertPath"])' "$FIXTURE_MANIFEST")"
export HARNESS_ASSET_MANAGER_LOCAL_ARTIFACT_PATH="$ARTIFACT_PATH"
npm install --no-package-lock "./$PACK_FILE" >/dev/null

VERSION_OUTPUT="$("$TMP_DIR/node_modules/.bin/ham" --version)"
if [[ ! "$VERSION_OUTPUT" =~ ^harness-asset-manager[[:space:]][0-9]+\.[0-9]+\.[0-9]+ ]]; then
  echo "Unexpected npm wrapper version output: $VERSION_OUTPUT" >&2
  exit 1
fi
ALIAS_VERSION_OUTPUT="$("$TMP_DIR/node_modules/.bin/harnessam" --version)"
if [[ "$ALIAS_VERSION_OUTPUT" != "$VERSION_OUTPUT" ]]; then
  echo "Unexpected npm alias wrapper version output: $ALIAS_VERSION_OUTPUT" >&2
  exit 1
fi

mkdir -p "$TMP_DIR/runtime"
START_OUTPUT="$("$TMP_DIR/node_modules/.bin/ham" start --state-dir "$TMP_DIR/runtime" --no-open-browser --port 0)"
if [[ "$START_OUTPUT" != *"harness-asset-manager started at http://127.0.0.1:"* ]]; then
  echo "Unexpected npm wrapper start output: $START_OUTPUT" >&2
  exit 1
fi

STATUS_OUTPUT="$("$TMP_DIR/node_modules/.bin/ham" status --state-dir "$TMP_DIR/runtime")"
if [[ "$STATUS_OUTPUT" != *"harness-asset-manager is running at http://127.0.0.1:"* ]]; then
  echo "Unexpected npm wrapper status output: $STATUS_OUTPUT" >&2
  exit 1
fi

BASE_URL="$(printf '%s' "$STATUS_OUTPUT" | "$PYTHON_BIN" -c 'import re, sys; match = re.search(r"(http://127\.0\.0\.1:\d+)", sys.stdin.read()); print(match.group(1) if match else "")')"
if [[ -z "$BASE_URL" ]]; then
  echo "Unable to parse runtime URL from status output: $STATUS_OUTPUT" >&2
  exit 1
fi

"$PYTHON_BIN" - "$BASE_URL" <<'PY'
import json
import sys
from urllib.parse import quote
from urllib.request import urlopen

base_url = sys.argv[1]
with urlopen(f"{base_url}/api/marketplace/popular?limit=3", timeout=30) as response:
    payload = json.loads(response.read().decode("utf-8"))
items = payload.get("items")
if not isinstance(items, list) or not items:
    raise SystemExit(f"marketplace popular response was empty: {payload!r}")
item_id = items[0].get("id")
if not isinstance(item_id, str) or not item_id:
    raise SystemExit(f"marketplace item was missing id: {items[0]!r}")
encoded_id = quote(item_id, safe="")
with urlopen(f"{base_url}/api/marketplace/items/{encoded_id}", timeout=30) as response:
    detail = json.loads(response.read().decode("utf-8"))
if detail.get("id") != item_id:
    raise SystemExit(f"marketplace detail response did not match item id: {detail!r}")
with urlopen(f"{base_url}/api/marketplace/items/{encoded_id}/document", timeout=30) as response:
    document = json.loads(response.read().decode("utf-8"))
if document.get("status") not in {"ready", "unavailable"}:
    raise SystemExit(f"marketplace document response was malformed: {document!r}")
PY

if [[ "$(uname -s)" == "Darwin" || "$(uname -s)" == "Linux" ]]; then
  if [[ "$(uname -s)" == "Darwin" ]]; then
    FAKE_BREW_PREFIX="/opt/homebrew"
  else
    FAKE_BREW_PREFIX="/home/linuxbrew/.linuxbrew"
  fi
  FAKE_BIN_DIR="$TMP_DIR/fake-bin"
  mkdir -p "$FAKE_BIN_DIR"
  cat >"$FAKE_BIN_DIR/brew" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" == "--prefix" && $# -eq 1 ]]; then
  printf '%s\n' "${HOMEBREW_PREFIX:?HOMEBREW_PREFIX must be set for the fake brew}"
  exit 0
fi
if [[ "${1:-}" == "--prefix" && "${2:-}" == "harness-asset-manager" ]]; then
  printf '%s\n' "${HOMEBREW_PREFIX:?}/opt/harness-asset-manager"
  exit 0
fi
if [[ "${1:-}" == "list" && "${2:-}" == "--versions" && "${3:-}" == "harness-asset-manager" ]]; then
  printf 'harness-asset-manager 0.1.0\n'
  exit 0
fi
exit 1
EOF
  chmod +x "$FAKE_BIN_DIR/brew"

  CONFLICT_OUTPUT="$(
    PATH="$FAKE_BIN_DIR:$PATH" \
    HOMEBREW_PREFIX="$FAKE_BREW_PREFIX" \
    npm install --global --prefix "$TMP_DIR/global-prefix" "./$PACK_FILE" 2>&1 || true
  )"
  if [[ "$CONFLICT_OUTPUT" != *"harness-asset-manager is already installed via Homebrew. Run 'brew uninstall harness-asset-manager' before 'npm install -g @execsumo/harness-asset-manager', or keep using the Homebrew installation."* ]]; then
    echo "Global npm conflict check did not emit the expected remediation message." >&2
    echo "$CONFLICT_OUTPUT" >&2
    exit 1
  fi

  ln -sf "$TMP_DIR/node_modules/@execsumo/harness-asset-manager/bin/harness-asset-manager.js" "$TMP_DIR/global-harness-asset-manager"
  RUNTIME_CONFLICT_OUTPUT="$(
    PATH="$FAKE_BIN_DIR:$PATH" \
    HOMEBREW_PREFIX="$FAKE_BREW_PREFIX" \
    "$TMP_DIR/global-harness-asset-manager" --version 2>&1 || true
  )"
  if [[ "$RUNTIME_CONFLICT_OUTPUT" != *"harness-asset-manager is already installed via Homebrew. Run 'brew uninstall harness-asset-manager' before 'npm install -g @execsumo/harness-asset-manager', or keep using the Homebrew installation."* ]]; then
    echo "Runtime conflict check did not emit the expected remediation message." >&2
    echo "$RUNTIME_CONFLICT_OUTPUT" >&2
    exit 1
  fi

  TAPPED_BREW_ROOT="$TMP_DIR/tapped-homebrew"
  TAPPED_BIN_DIR="$TMP_DIR/tapped-bin"
  mkdir -p "$TAPPED_BREW_ROOT" "$TAPPED_BIN_DIR"
  cat >"$TAPPED_BIN_DIR/brew" <<EOF
#!/usr/bin/env bash
set -euo pipefail
if [[ "\${1:-}" == "--prefix" && \$# -eq 1 ]]; then
  printf '%s\n' "$TAPPED_BREW_ROOT"
  exit 0
fi
if [[ "\${1:-}" == "--prefix" && "\${2:-}" == "harness-asset-manager" ]]; then
  printf '%s\n' "$TAPPED_BREW_ROOT/opt/harness-asset-manager"
  exit 0
fi
if [[ "\${1:-}" == "list" && "\${2:-}" == "--versions" && "\${3:-}" == "harness-asset-manager" ]]; then
  exit 1
fi
exit 1
EOF
  chmod +x "$TAPPED_BIN_DIR/brew"

  PATH="$TAPPED_BIN_DIR:$PATH" \
    HOMEBREW_PREFIX="$TAPPED_BREW_ROOT" \
    npm install --global --prefix "$TMP_DIR/tapped-global-prefix" "./$PACK_FILE" >/dev/null

  TAPPED_VERSION_OUTPUT="$(
    PATH="$TAPPED_BIN_DIR:$PATH" \
    HOMEBREW_PREFIX="$TAPPED_BREW_ROOT" \
    "$TMP_DIR/tapped-global-prefix/bin/ham" --version
  )"
  if [[ ! "$TAPPED_VERSION_OUTPUT" =~ ^harness-asset-manager[[:space:]][0-9]+\.[0-9]+\.[0-9]+ ]]; then
    echo "Tapped-but-uninstalled Homebrew case unexpectedly blocked npm wrapper: $TAPPED_VERSION_OUTPUT" >&2
    exit 1
  fi

  # No brew on PATH at all: the wrapper must still run. A real Homebrew
  # installation of harness-asset-manager in the platform default prefix would
  # legitimately block, so only build that expectation when one exists.
  NO_BREW_PATH=""
  while IFS= read -r entry; do
    if [[ -n "$entry" && ! -x "$entry/brew" ]]; then
      NO_BREW_PATH="${NO_BREW_PATH:+$NO_BREW_PATH:}$entry"
    fi
  done < <(printf '%s\n' "$PATH" | tr ':' '\n')
  # When node and brew share a bin directory (Homebrew-installed Node), dropping
  # every brew directory also drops node. Keep node reachable through a shim
  # directory that contains no brew, so the no-brew case still exercises the
  # wrapper's Homebrew conflict check instead of failing on a missing node.
  NODE_BIN="$(command -v node || true)"
  if [[ -z "$NODE_BIN" ]]; then
    echo "Node.js is required to validate the npm wrapper." >&2
    exit 1
  fi
  NO_BREW_NODE_BIN_DIR="$TMP_DIR/no-brew-node-bin"
  mkdir -p "$NO_BREW_NODE_BIN_DIR"
  ln -sf "$NODE_BIN" "$NO_BREW_NODE_BIN_DIR/node"
  NO_BREW_PATH="$NO_BREW_NODE_BIN_DIR${NO_BREW_PATH:+:$NO_BREW_PATH}"
  if PATH="$NO_BREW_PATH" command -v brew >/dev/null 2>&1; then
    echo "Unable to construct a PATH without brew for the no-Homebrew case." >&2
    exit 1
  fi

  NO_BREW_PREFIXES=()
  if [[ "$(uname -s)" == "Darwin" ]]; then
    NO_BREW_PREFIXES=(/opt/homebrew /usr/local)
  else
    NO_BREW_PREFIXES=(/home/linuxbrew/.linuxbrew)
  fi
  NO_BREW_EXPECT_CONFLICT=0
  for prefix in "${NO_BREW_PREFIXES[@]}"; do
    if [[ -e "$prefix/opt/harness-asset-manager" ]] || [[ -n "$(ls -A "$prefix/Cellar/harness-asset-manager" 2>/dev/null)" ]]; then
      NO_BREW_EXPECT_CONFLICT=1
    fi
  done

  NO_BREW_OUTPUT="$(
    PATH="$NO_BREW_PATH" \
    HOMEBREW_PREFIX="$TMP_DIR/no-brew-homebrew" \
    "$TMP_DIR/tapped-global-prefix/bin/ham" --version 2>&1 || true
  )"
  if [[ "$NO_BREW_EXPECT_CONFLICT" == "1" ]]; then
    if [[ "$NO_BREW_OUTPUT" != *"harness-asset-manager is already installed via Homebrew"* ]]; then
      echo "No-brew case did not report the existing Homebrew installation: $NO_BREW_OUTPUT" >&2
      exit 1
    fi
  elif [[ ! "$NO_BREW_OUTPUT" =~ ^harness-asset-manager[[:space:]][0-9]+\.[0-9]+\.[0-9]+ ]]; then
    echo "No-brew-on-PATH case broke the npm wrapper: $NO_BREW_OUTPUT" >&2
    exit 1
  fi
fi

"$TMP_DIR/node_modules/.bin/ham" stop --state-dir "$TMP_DIR/runtime" >/dev/null

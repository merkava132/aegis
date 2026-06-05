#!/usr/bin/env bash
# install_manta.sh - one-shot installer for the Aegis .dem parser.
#
# What it does:
#   1. Verifies a Go toolchain (>=1.21) is reachable. If not, it tries
#      common install locations (/usr/local/go/bin) before bailing with
#      a manual-install hint.
#   2. Initializes a module-local GOPATH/GOMODCACHE inside the project so
#      we don't pollute ~/go.
#   3. Builds ${AEGIS_ROOT}/tools/dem-parser/dem-parser from the
#      Go source in that directory (manta is fetched on first build).
#
# One-time prerequisites:
#   - Go >=1.21. On Ubuntu: `sudo apt install golang-go` or unpack the
#     official tarball into /usr/local/go.
#   - Network access to proxy.golang.org for the first build.
#
# Rebuild safely; this script is idempotent.

set -euo pipefail

PROJECT_ROOT="${AEGIS_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)}"
TOOLS_DIR="$PROJECT_ROOT/tools"
PARSER_DIR="$TOOLS_DIR/dem-parser"
BINARY="$PARSER_DIR/dem-parser"

# Resolve Go.
if ! command -v go >/dev/null 2>&1; then
    if [ -x /usr/local/go/bin/go ]; then
        export PATH="/usr/local/go/bin:$PATH"
    else
        echo "install_manta: Go toolchain not found." >&2
        echo "  Install via: sudo apt install golang-go" >&2
        echo "  or download from https://go.dev/dl and unpack to /usr/local/go" >&2
        exit 1
    fi
fi

GO_VERSION="$(go version | awk '{print $3}')"
echo "install_manta: using $GO_VERSION"

# Module-local caches so we don't touch ~/go.
export GOPATH="$TOOLS_DIR/.gopath"
export GOMODCACHE="$TOOLS_DIR/.gomodcache"
mkdir -p "$GOPATH" "$GOMODCACHE"

if [ ! -f "$PARSER_DIR/go.mod" ]; then
    echo "install_manta: $PARSER_DIR/go.mod missing — repo is incomplete" >&2
    exit 1
fi

cd "$PARSER_DIR"

# Pull deps + build.
echo "install_manta: fetching manta..."
go mod tidy
echo "install_manta: building $BINARY"
go build -o "$BINARY" .

if [ ! -x "$BINARY" ]; then
    echo "install_manta: build produced no binary" >&2
    exit 1
fi

echo "install_manta: ok"
"$BINARY" --help || true

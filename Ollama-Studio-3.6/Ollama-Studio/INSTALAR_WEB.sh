#!/usr/bin/env bash
set +x
set -euo pipefail
STUDIO_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
exec bash "$STUDIO_DIR/portable_bootstrap.sh" "$@"

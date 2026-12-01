#!/usr/bin/env bash
set +x
set -euo pipefail
STUDIO_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
[[ $# -eq 0 ]] || { printf '%s\n' 'Uso: bash DETENER.sh'; exit 2; }
STUDIO_PYTHON="$STUDIO_DIR/.portable/env/bin/python"
if [[ ! -x $STUDIO_PYTHON ]] || ! env -u PYTHONHOME -u PYTHONPATH -u LD_PRELOAD -u LD_LIBRARY_PATH \
    "$STUDIO_PYTHON" -I -B -c 'import pathlib, json, fcntl' >/dev/null 2>&1; then
  exec bash "$STUDIO_DIR/portable_fallback.sh" --stop
fi
exec env -u PYTHONHOME -u PYTHONPATH -u LD_PRELOAD -u LD_LIBRARY_PATH \
  PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
  "$STUDIO_PYTHON" -s -B "$STUDIO_DIR/portable_runtime.py" --stop

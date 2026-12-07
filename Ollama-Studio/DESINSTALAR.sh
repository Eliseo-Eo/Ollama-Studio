#!/usr/bin/env bash
set +x
set -euo pipefail
STUDIO_SOURCE_DIR="$(dirname -- "${BASH_SOURCE[0]}")"
[[ ! -L "$STUDIO_SOURCE_DIR" ]] || { printf '%s\n' 'No se desinstala a través de una carpeta enlazada.' >&2; exit 2; }
STUDIO_DIR="$(CDPATH= cd -- "$STUDIO_SOURCE_DIR" && pwd -P)"
[[ ${EUID} -ne 0 ]] || { printf '%s\n' 'Desinstala con tu usuario normal, sin sudo.' >&2; exit 2; }
STUDIO_PYTHON="$STUDIO_DIR/.portable/env/bin/python"
if [[ -x "$STUDIO_PYTHON" ]] && env -u PYTHONHOME -u PYTHONPATH -u LD_PRELOAD -u LD_LIBRARY_PATH \
    "$STUDIO_PYTHON" -I -B -c 'import pathlib, json, shutil, fcntl' >/dev/null 2>&1; then
  exec env -u PYTHONHOME -u PYTHONPATH -u LD_PRELOAD -u LD_LIBRARY_PATH \
    PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
    "$STUDIO_PYTHON" -s -B "$STUDIO_DIR/portable_uninstall.py" "$@"
fi
# No download and no need for a system Python when the private environment is
# absent, broken or moved. The shell implementation has the same bounded scope.
exec bash "$STUDIO_DIR/portable_fallback.sh" --uninstall "$@"

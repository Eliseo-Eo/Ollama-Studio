#!/usr/bin/env bash
set +x
set -euo pipefail
STUDIO_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
STUDIO_PYTHON="$STUDIO_DIR/.portable/env/bin/python"
if [[ ! -x "$STUDIO_PYTHON" ]]; then
  printf '%s\n' 'Falta el Python privado. Primero prepara esta copia con bash INSTALAR.sh.' >&2
  exit 2
fi
cd "$STUDIO_DIR"
[[ ! -L "$STUDIO_DIR/projects" ]] || { printf '%s\n' 'projects/ es un enlace; no se crearán pruebas allí.' >&2; exit 2; }
mkdir -p "$STUDIO_DIR/projects"
exec {STUDIO_VALIDATION_LOCK}<"$STUDIO_DIR/PORTABLE"
"$STUDIO_DIR/.portable/env/bin/flock" -n "$STUDIO_VALIDATION_LOCK" || { printf '%s\n' 'Esta copia está en uso. Detén Studio antes de validar.' >&2; exit 2; }
# HTTP fixtures open temporary projects. The production guard correctly refuses
# .portable internals, so fixtures belong in a fresh managed project subtree.
STUDIO_VALIDATION_TMP=$(mktemp -d "$STUDIO_DIR/projects/.studio-validation-XXXXXX")
cleanup_validation() {
  rm -rf --one-file-system --preserve-root=all -- "$STUDIO_VALIDATION_TMP"
}
trap cleanup_validation EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
printf '%s\n' 'Comprobando sintaxis de iniciadores e interfaz…'
for script in ./*.sh; do bash -n "$script"; done
"$STUDIO_DIR/.portable/env/bin/node" --check web/app.js
"$STUDIO_DIR/.portable/env/bin/node" --check web/compute.js
"$STUDIO_DIR/.portable/env/bin/node" --check web/setup.js
printf '%s\n' 'Ejecutando regresiones con archivos temporales y modelos controlados. No se descargan modelos.'
env -u PYTHONHOME -u PYTHONPATH -u LD_PRELOAD -u LD_LIBRARY_PATH \
  PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
  STUDIO_PORTABLE_ROOT="$STUDIO_DIR" STUDIO_USER_HOME="${STUDIO_USER_HOME:-$HOME}" \
  HOME="$STUDIO_DIR/.portable/home" XDG_CACHE_HOME="$STUDIO_DIR/.portable/cache" \
  XDG_CONFIG_HOME="$STUDIO_DIR/.portable/config" XDG_DATA_HOME="$STUDIO_DIR/.portable/data/xdg" \
  TMPDIR="$STUDIO_VALIDATION_TMP" TMP="$STUDIO_VALIDATION_TMP" TEMP="$STUDIO_VALIDATION_TMP" \
  PATH="$STUDIO_DIR/.portable/env/bin:/usr/bin:/bin" \
  "$STUDIO_PYTHON" -s -B -m unittest discover -s tests -v

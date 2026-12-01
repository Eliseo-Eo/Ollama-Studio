#!/usr/bin/env bash
set +x
set -euo pipefail
STUDIO_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
[[ $# -eq 0 ]] || { printf '%s\n' 'Uso: bash DIAGNOSTICO.sh (sin opciones)'; exit 2; }
CHECK_STATUS=0
bash "$STUDIO_DIR/portable_bootstrap.sh" --check || CHECK_STATUS=$?
if [[ -x "$STUDIO_DIR/.portable/env/bin/python" ]]; then
  env -u PYTHONHOME -u PYTHONPATH -u LD_PRELOAD -u LD_LIBRARY_PATH \
    PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
    "$STUDIO_DIR/.portable/env/bin/python" -s -B "$STUDIO_DIR/portable_runtime.py" --check || CHECK_STATUS=$?
else
  printf '%s\n' 'El Python privado todavía no está instalado. Ejecuta bash INICIAR.sh con Internet.'
fi
exit "$CHECK_STATUS"

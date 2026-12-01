#!/usr/bin/env bash
set +x
set -euo pipefail
STUDIO_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
MODE=repair
while (($#)); do
  case "$1" in
    --repair) MODE=repair ;;
    --offline) MODE=offline ;;
    --check) exec bash "$STUDIO_DIR/DIAGNOSTICO.sh" ;;
    --help|-h) printf '%s\n' 'bash INSTALAR.sh [--repair|--offline|--check]' 'Instala Python, herramientas y Ollama dentro de esta carpeta. No descarga modelos ni abre servidores.' 'Para instalar y abrir: bash INICIAR.sh'; exit 0 ;;
    *) printf 'Opción desconocida: %s\n' "$1" >&2; exit 2 ;;
  esac
  shift
done
bash "$STUDIO_DIR/portable_bootstrap.sh" "--$MODE"
ARGS=(--install-only)
[[ $MODE != offline ]] || ARGS+=(--offline)
[[ $MODE != repair ]] || ARGS+=(--repair)
exec env -u PYTHONHOME -u PYTHONPATH -u LD_PRELOAD -u LD_LIBRARY_PATH \
  PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
  STUDIO_USER_HOME="${STUDIO_USER_HOME:-$HOME}" HOME="$STUDIO_DIR/.portable/home" \
  XDG_CACHE_HOME="$STUDIO_DIR/.portable/cache" XDG_CONFIG_HOME="$STUDIO_DIR/.portable/config" \
  XDG_DATA_HOME="$STUDIO_DIR/.portable/data/xdg" XDG_STATE_HOME="$STUDIO_DIR/.portable/data/xdg-state" \
  TMPDIR="$STUDIO_DIR/.portable/tmp" TMP="$STUDIO_DIR/.portable/tmp" TEMP="$STUDIO_DIR/.portable/tmp" \
  "$STUDIO_DIR/.portable/env/bin/python" -s -B "$STUDIO_DIR/portable_runtime.py" "${ARGS[@]}"

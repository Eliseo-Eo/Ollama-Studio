#!/usr/bin/env bash
set +x
set -euo pipefail
STUDIO_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
if [[ ${1:-} == --destino ]]; then
  for python in /usr/bin/python3 /usr/local/bin/python3 "$STUDIO_DIR/.portable/env/bin/python"; do
    if [[ -x "$python" ]] && "$python" -I -B -c 'import sys; assert sys.version_info >= (3, 10)' >/dev/null 2>&1; then
      exec "$python" -I -B "$STUDIO_DIR/tools/setup_cli.py" "$@"
    fi
  done
  printf '%s\n' 'Sin Python compatible del sistema, usa ABRIR_INSTALADOR.sh para preparar el intérprete de instalación.' >&2
  exit 2
fi
MODE=repair
BOOTSTRAP_ARGS=()
while (($#)); do
  case "$1" in
    --repair) MODE=repair ;;
    --offline) MODE=offline ;;
    --extra-tools|--ocr|--developer-tools) BOOTSTRAP_ARGS+=("$1") ;;
    --check) exec bash "$STUDIO_DIR/DIAGNOSTICO.sh" ;;
    --help|-h) printf '%s\n' 'bash INSTALAR.sh --destino RUTA_PADRE [--sin-motor] [--ocr] [--developer-tools]' 'Dentro de una copia: bash INSTALAR.sh [--repair|--offline|--check]' 'El perfil base instala Python, herramientas PDF, búsqueda web, JavaScript y aislamiento. --ocr añade reconocimiento de escaneos. --developer-tools instala Git, PHP y COBOL en x86_64.' 'Instala Python, herramientas y Ollama dentro de esta carpeta. No descarga modelos ni abre servidores.' 'Para instalar y abrir: bash INICIAR.sh'; exit 0 ;;
    *) printf 'Opción desconocida: %s\n' "$1" >&2; exit 2 ;;
  esac
  shift
done
bash "$STUDIO_DIR/portable_bootstrap.sh" "--$MODE" "${BOOTSTRAP_ARGS[@]}"
ARGS=(--install-only)
[[ $MODE != offline ]] || ARGS+=(--offline)
[[ $MODE != repair ]] || ARGS+=(--repair)
exec env -u PYTHONHOME -u PYTHONPATH -u LD_PRELOAD -u LD_LIBRARY_PATH \
  PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
  STUDIO_USER_HOME="${STUDIO_USER_HOME:-$HOME}" HOME="$STUDIO_DIR/.portable/home" \
  XDG_CACHE_HOME="$STUDIO_DIR/.portable/cache" XDG_CONFIG_HOME="$STUDIO_DIR/.portable/config" \
  XDG_DATA_HOME="$STUDIO_DIR/.portable/data/xdg" XDG_STATE_HOME="$STUDIO_DIR/.portable/data/xdg-state" \
  XDG_RUNTIME_DIR="$STUDIO_DIR/.portable/xdg-runtime" \
  TMPDIR="$STUDIO_DIR/.portable/tmp" TMP="$STUDIO_DIR/.portable/tmp" TEMP="$STUDIO_DIR/.portable/tmp" \
  "$STUDIO_DIR/.portable/env/bin/python" -s -B "$STUDIO_DIR/portable_runtime.py" "${ARGS[@]}"

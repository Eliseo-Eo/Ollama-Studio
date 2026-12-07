#!/usr/bin/env bash
set +x
set -euo pipefail
STUDIO_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$STUDIO_DIR"
MODE=repair
RUNTIME_ARGS=()
while (($#)); do
  case "$1" in
    --help|-h)
      CHANNEL=''
      [[ ! -f RELEASE_CHANNEL.txt ]] || read -r CHANNEL < RELEASE_CHANNEL.txt
      printf '%s\n' \
        "Ollama Studio $(<VERSION)${CHANNEL:+ $CHANNEL} · instalación aislada" \
        'Uso: bash INICIAR.sh [opciones]' \
        '  Sin opciones: prepara lo faltante, inicia Ollama privado y ofrece modelos.' \
        '  --offline       Inicia sin instalar ni descargar nada.' \
        '  --model MODELO  Descarga un nombre o número del catálogo (repetible).' \
        '  --models        Abre el selector de modelos.' \
        '  --no-model      Abre la aplicación sin ofrecer modelos en la terminal.' \
        '  --no-open       No abre navegador; útil en un servidor por SSH.' \
        '  --port NUMERO   Primer puerto de interfaz (8765 por omisión).' \
        '  --ollama-port N Primer puerto del Ollama privado (11435 por omisión).' \
        '  --workdir RUTA  Abre un proyecto externo elegido explícitamente.' \
        '  --check         Diagnóstico local sin descargar ni iniciar servidores.' \
        '  --repair        Repara dependencias y motor; conserva modelos y datos.' \
        'Para cerrar esta copia: Ctrl+C o bash DETENER.sh. No uses sudo.'
      exit 0 ;;
    --offline|--skip-setup) MODE=offline; RUNTIME_ARGS+=(--offline) ;;
    --repair) MODE=repair ;;
    --check|--diagnose) exec bash "$STUDIO_DIR/DIAGNOSTICO.sh" ;;
    --models|--no-model|--no-open|--no-browser) RUNTIME_ARGS+=("$1") ;;
    --port|--ollama-port|--workdir|--model)
      [[ $# -ge 2 && -n $2 ]] || { printf 'Falta valor para %s.\n' "$1" >&2; exit 2; }
      RUNTIME_ARGS+=("$1" "$2"); shift ;;
    *) printf 'Opción desconocida: %s. Usa bash INICIAR.sh --help.\n' "$1" >&2; exit 2 ;;
  esac
  shift
done
bash "$STUDIO_DIR/portable_bootstrap.sh" "--$MODE"
[[ $MODE != repair ]] || RUNTIME_ARGS+=(--repair)
exec env -u PYTHONHOME -u PYTHONPATH -u LD_PRELOAD -u LD_LIBRARY_PATH \
  PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
  STUDIO_USER_HOME="${STUDIO_USER_HOME:-$HOME}" HOME="$STUDIO_DIR/.portable/home" \
  XDG_CACHE_HOME="$STUDIO_DIR/.portable/cache" XDG_CONFIG_HOME="$STUDIO_DIR/.portable/config" \
  XDG_DATA_HOME="$STUDIO_DIR/.portable/data/xdg" XDG_STATE_HOME="$STUDIO_DIR/.portable/data/xdg-state" \
  XDG_RUNTIME_DIR="$STUDIO_DIR/.portable/xdg-runtime" \
  TMPDIR="$STUDIO_DIR/.portable/tmp" TMP="$STUDIO_DIR/.portable/tmp" TEMP="$STUDIO_DIR/.portable/tmp" \
  "$STUDIO_DIR/.portable/env/bin/python" -s -B "$STUDIO_DIR/portable_runtime.py" "${RUNTIME_ARGS[@]}"

#!/usr/bin/env bash
set -euo pipefail
umask 077
STUDIO_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
CHECK=false
FORCE_BOOTSTRAP=false
for argument in "$@"; do
  case "$argument" in
    --check) CHECK=true ;;
    --bootstrap-python) FORCE_BOOTSTRAP=true ;;
    *) printf 'Opción desconocida: %s\n' "$argument" >&2; exit 2 ;;
  esac
done
if [[ $EUID -eq 0 ]]; then
  printf '%s\n' 'Abre el instalador con tu usuario normal.' >&2
  exit 1
fi
if [[ $FORCE_BOOTSTRAP == false ]]; then
  for python in "$STUDIO_DIR/.portable/env/bin/python" /usr/bin/python3 /usr/local/bin/python3; do
    if [[ -x "$python" ]] && "$python" -I -B -c 'import sys; assert sys.version_info >= (3, 10)' >/dev/null 2>&1; then
      [[ $CHECK == false ]] || { printf '%s\n' 'Intérprete disponible para el instalador.'; exit 0; }
      exec "$python" -I -B "$STUDIO_DIR/tools/setup_server.py"
    fi
  done
fi

case "$(uname -m)" in
  x86_64) asset=micromamba-linux-64; expected=701f39c06f8e6a670a0e186c8479b9e5c0502a2f0cda6cef65d83bdd2875e8bd ;;
  aarch64|arm64) asset=micromamba-linux-aarch64; expected=3bb56786e21b9b24024f599fe9185b4a59dc3f9f59937a42311ee583adbbb23c ;;
  *) printf '%s\n' 'Usa una edición compatible con la arquitectura de este equipo.' >&2; exit 2 ;;
esac
manager="$STUDIO_DIR/bootstrap/$asset"
[[ -x $manager && ! -L $manager && ! -L "$STUDIO_DIR/bootstrap" ]] || exit 2
hash=$(sha256sum -- "$manager")
[[ ${hash%% *} == "$expected" ]] || { printf '%s\n' 'Falló la huella del gestor de instalación.' >&2; exit 2; }
scratch=$(mktemp -d "$STUDIO_DIR/.instalador-web-XXXXXX")
cleanup() { rm -rf -- "$scratch"; }
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir -p -- "$scratch/home" "$scratch/tmp"
printf '%s\n' 'Preparando temporalmente el intérprete del instalador web. El destino se elegirá en el navegador.'
env -u PYTHONHOME -u PYTHONPATH -u LD_LIBRARY_PATH -u LD_PRELOAD \
  HOME="$scratch/home" XDG_CACHE_HOME="$scratch/cache" XDG_CONFIG_HOME="$scratch/config" \
  XDG_DATA_HOME="$scratch/data" XDG_STATE_HOME="$scratch/state" TMPDIR="$scratch/tmp" \
  "$manager" --no-rc create --yes --no-shortcuts --root-prefix "$scratch/mamba" \
  --prefix "$scratch/python" --override-channels --channel https://conda.anaconda.org/conda-forge \
  --strict-channel-priority python=3.12
if [[ $CHECK == true ]]; then
  "$scratch/python/bin/python" -I -B -c 'import http.server; print("Intérprete temporal comprobado.")'
else
  "$scratch/python/bin/python" -I -B "$STUDIO_DIR/tools/setup_server.py"
fi

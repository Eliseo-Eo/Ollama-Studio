#!/usr/bin/env bash
set -euo pipefail
umask 077
STUDIO_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
CODE_DIR=$STUDIO_DIR
if [[ ${CODE_DIR##*/} =~ ^gen-[0-9a-f]{32}$ && $CODE_DIR == */.portable/generations/* ]]; then
  STUDIO_DIR=${CODE_DIR%/.portable/generations/*}
fi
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
if [[ $CHECK == false || $FORCE_BOOTSTRAP == true ]]; then
  scratch=$(mktemp -d /tmp/ollama-studio-setup.XXXXXXXX)
  cleanup() { rm -rf --one-file-system -- "$scratch"; }
  trap cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  mkdir -m 700 -- "$scratch/home" "$scratch/tmp" "$scratch/runtime"
fi
run_setup() {
  # Replace the shell that reads this file. The successor runs from an in-memory
  # command, so it holds no installation script open while Python removes it.
  exec env -u BASH_ENV -u ENV -u LD_PRELOAD -u LD_LIBRARY_PATH /bin/bash -c '
    set -euo pipefail
    scratch=$1
    cd -- "$scratch"
    cleanup() { rm -rf --one-file-system -- "$scratch"; }
    trap cleanup EXIT
    worker=""
    stop_worker() {
      trap "" INT TERM
      if [[ -n $worker ]]; then
        kill -TERM "$worker" 2>/dev/null || true
        wait "$worker" || true
      fi
      exit "$1"
    }
    trap "stop_worker 130" INT
    trap "stop_worker 143" TERM
    env -u PYTHONHOME -u PYTHONPATH \
      "STUDIO_USER_HOME=$4" "STUDIO_DESKTOP_RUNTIME=$5" \
      HOME="$scratch/home" TMPDIR="$scratch/tmp" TMP="$scratch/tmp" TEMP="$scratch/tmp" \
      XDG_CACHE_HOME="$scratch/cache" XDG_CONFIG_HOME="$scratch/config" \
      XDG_DATA_HOME="$scratch/data" XDG_STATE_HOME="$scratch/state" XDG_RUNTIME_DIR="$scratch/runtime" \
      "$2" -I -B "$3" &
    worker=$!
    wait "$worker"
  ' studio-setup "$scratch" "$1" "$CODE_DIR/tools/setup_server.py" "${STUDIO_USER_HOME:-$HOME}" "${XDG_RUNTIME_DIR:-}"
}
if [[ $FORCE_BOOTSTRAP == false ]]; then
  for python in "$STUDIO_DIR/.portable/env/bin/python" /usr/bin/python3 /usr/local/bin/python3; do
    if [[ -x "$python" ]] && "$python" -I -B -c 'import sys; assert sys.version_info >= (3, 10)' >/dev/null 2>&1; then
      [[ $CHECK == false ]] || { printf '%s\n' 'Intérprete disponible para el instalador.'; exit 0; }
      run_setup "$python"
      exit $?
    fi
  done
fi

case "$(uname -m)" in
  x86_64) platform=linux-64; asset=micromamba-linux-64; expected=701f39c06f8e6a670a0e186c8479b9e5c0502a2f0cda6cef65d83bdd2875e8bd ;;
  aarch64|arm64) platform=linux-aarch64; asset=micromamba-linux-aarch64; expected=3bb56786e21b9b24024f599fe9185b4a59dc3f9f59937a42311ee583adbbb23c ;;
  *) printf '%s\n' 'Usa una edición compatible con la arquitectura de este equipo.' >&2; exit 2 ;;
esac
manager="$CODE_DIR/bootstrap/$asset"
[[ -x $manager && ! -L $manager && ! -L "$CODE_DIR/bootstrap" ]] || exit 2
hash=$(sha256sum -- "$manager")
[[ ${hash%% *} == "$expected" ]] || { printf '%s\n' 'Falló la huella del gestor de instalación.' >&2; exit 2; }
if [[ -z ${scratch:-} ]]; then
  scratch=$(mktemp -d /tmp/ollama-studio-setup.XXXXXXXX)
  trap 'rm -rf --one-file-system -- "$scratch"' EXIT
  mkdir -m 700 -- "$scratch/home" "$scratch/tmp" "$scratch/runtime"
fi
printf '%s\n' 'Preparando temporalmente el intérprete del instalador web. El destino se elegirá en el navegador.'
lock="$CODE_DIR/bootstrap/locks/$platform-launcher-lock.yml"
packages=(--override-channels --channel https://conda.anaconda.org/conda-forge --strict-channel-priority python=3.12)
if [[ -f $lock && ! -L $lock && ! -L "$CODE_DIR/bootstrap/locks" ]]; then
  packages=(--file "$lock")
elif [[ -f "$CODE_DIR/RELEASE_CHANNEL.txt" ]]; then
  printf '%s\n' 'Falta el candado del intérprete del instalador.' >&2
  exit 2
fi
env -u PYTHONHOME -u PYTHONPATH -u LD_LIBRARY_PATH -u LD_PRELOAD \
  -u SSLKEYLOGFILE -u CONDA_SSL_VERIFY -u MAMBA_SSL_VERIFY -u PYTHONPYCACHEPREFIX -u CONDARC -u MAMBARC \
  HOME="$scratch/home" XDG_CACHE_HOME="$scratch/cache" XDG_CONFIG_HOME="$scratch/config" \
  XDG_DATA_HOME="$scratch/data" XDG_STATE_HOME="$scratch/state" XDG_RUNTIME_DIR="$scratch/runtime" TMPDIR="$scratch/tmp" \
  "$manager" --no-rc create --yes --no-shortcuts --root-prefix "$scratch/mamba" \
  --prefix "$scratch/python" "${packages[@]}"

if [[ $CHECK == true ]]; then
  "$scratch/python/bin/python" -I -B -c 'import http.server; print("Intérprete temporal comprobado.")'
else
  run_setup "$scratch/python/bin/python"
fi

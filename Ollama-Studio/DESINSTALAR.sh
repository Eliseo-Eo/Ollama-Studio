#!/usr/bin/env bash
set +x
set -euo pipefail
STUDIO_SOURCE_DIR="$(dirname -- "${BASH_SOURCE[0]}")"
[[ ! -L "$STUDIO_SOURCE_DIR" ]] || { printf '%s\n' 'No se desinstala a través de una carpeta enlazada.' >&2; exit 2; }
STUDIO_DIR="$(CDPATH= cd -- "$STUDIO_SOURCE_DIR" && pwd -P)"
[[ ${EUID} -ne 0 ]] || { printf '%s\n' 'Desinstala con tu usuario normal, sin sudo.' >&2; exit 2; }
# El Python del sistema, cuando existe, sólo ejecuta el mismo validador de
# identidad. No instala dependencias ni utiliza el borrado histórico por nombres.
for python in "$STUDIO_DIR/.portable/env/bin/python" /usr/bin/python3 /usr/local/bin/python3; do
  if [[ -x $python ]] && env -u PYTHONHOME -u PYTHONPATH -u LD_PRELOAD -u LD_LIBRARY_PATH \
      "$python" -I -B -c 'import pathlib,json,shutil,fcntl,sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; then
    exec env -u PYTHONHOME -u PYTHONPATH -u LD_PRELOAD -u LD_LIBRARY_PATH PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
      "$python" -I -B -c 'import os,runpy,sys; script=sys.argv.pop(1); sys.path.insert(0,os.path.dirname(script)); runpy.run_path(script,run_name="__main__")' \
      "$STUDIO_DIR/portable_uninstall.py" "$@"
  fi
done
printf '%s\n' 'Hace falta Python 3.10 o posterior para verificar la identidad y desinstalar. Abre el asistente desde un paquete verificado.' >&2
exit 2

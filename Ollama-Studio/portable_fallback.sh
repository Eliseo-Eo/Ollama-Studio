#!/usr/bin/env bash
# Minimal lifecycle recovery when this copy's Python cannot be executed.
set +x
set -euo pipefail
umask 077
STUDIO_SOURCE_DIR="$(dirname -- "${BASH_SOURCE[0]}")"
[[ ! -L "$STUDIO_SOURCE_DIR" ]] || { printf '%s\n' 'La carpeta es un enlace; no se modifica.' >&2; exit 2; }
STUDIO_DIR="$(CDPATH= cd -- "$STUDIO_SOURCE_DIR" && pwd -P)"
fail() { printf '%s\n' "$1" >&2; exit 2; }
[[ ${EUID} -ne 0 ]] || fail 'Ejecuta este programa con tu usuario normal, sin sudo.'
[[ ${1:-} == --stop || ${1:-} == --uninstall ]] || fail 'Usa DETENER.sh o DESINSTALAR.sh.'
if [[ $1 == --uninstall ]]; then
  shift
  exec /bin/bash "$STUDIO_DIR/DESINSTALAR.sh" "$@"
fi
[[ $# -eq 1 ]] || fail 'Usa DETENER.sh sin opciones.'
for marker in PORTABLE INICIAR.sh portable_runtime.py; do
  [[ -f "$STUDIO_DIR/$marker" && ! -L "$STUDIO_DIR/$marker" ]] || fail 'No se reconoce una copia completa de Ollama Studio.'
done
case "$STUDIO_DIR" in
  /|/home|/tmp|/var|/usr|/opt|/srv|/etc|/workspace|/mnt|/media) fail 'No se permite desinstalar en esta ubicación.' ;;
esac
[[ $STUDIO_DIR != "${HOME:-}" && $STUDIO_DIR != "${STUDIO_USER_HOME:-}" ]] || fail 'La carpeta personal no se puede eliminar.'
[[ ! -L "$STUDIO_DIR/.portable" ]] || fail '.portable es un enlace; no se sigue ni se elimina su destino.'

PROCESS_IDS=(); PROCESS_STARTS=(); PROCESS_ROLES=()
python_executable() {
  local pid=$1 candidate
  for candidate in "$STUDIO_DIR/.portable/env/bin/python" /usr/bin/python3 /usr/bin/python /usr/local/bin/python3; do
    [[ -e $candidate && "/proc/$pid/exe" -ef $candidate ]] && return 0
  done
  return 1
}
process_start() {
  local pid=$1 statline remainder
  [[ -O "/proc/$pid" && -r "/proc/$pid/stat" ]] || return 1
  IFS= read -r statline < "/proc/$pid/stat" || return 1
  remainder=${statline##*) }
  local fields=(); read -r -a fields <<< "$remainder"
  [[ ${fields[0]:-Z} != Z && ${fields[19]:-} =~ ^[0-9]+$ ]] || return 1
  if [[ $# -eq 2 ]]; then
    printf -v "$2" '%s' "${fields[19]}"
  else
    printf '%s' "${fields[19]}"
  fi
}
scan_processes() {
  PROCESS_IDS=(); PROCESS_STARTS=(); PROCESS_ROLES=()
  local proc pid item has_root has_token role start confirmed arg script_index
  local arguments=()
  for proc in /proc/[0-9]*; do
    pid=${proc##*/}
    [[ $pid != "$$" && -O $proc ]] || continue
    process_start "$pid" start || continue
    has_root=false; has_token=false; role=''; arguments=()
    if [[ -r "$proc/environ" ]]; then
      while IFS= read -r -d '' item; do
        [[ $item != "STUDIO_PORTABLE_ROOT=$STUDIO_DIR" ]] || has_root=true
        [[ ! $item =~ ^STUDIO_INSTANCE_TOKEN=[0-9a-f]{64}$ ]] || has_token=true
      done < "$proc/environ" 2>/dev/null || true
    fi
    if [[ $has_root == true && $has_token == true ]]; then
      role=worker
    fi
    if [[ -r "$proc/cmdline" ]]; then
      while IFS= read -r -d '' item; do arguments+=("$item"); done < "$proc/cmdline" 2>/dev/null || true
      if [[ ${arguments[0]:-} == "$STUDIO_DIR/.portable/ollama/bin/ollama" && ${arguments[1]:-} == serve && "$proc/exe" -ef "$STUDIO_DIR/.portable/ollama/bin/ollama" ]]; then
        role=ollama
      elif python_executable "$pid"; then
        # Python's first non-option argument must be the actual script. A -c
        # string merely mentioning our filename is never treated as ownership.
        script_index=1
        while [[ ${arguments[$script_index]:-} == -B || ${arguments[$script_index]:-} == -s || ${arguments[$script_index]:-} == -I ]]; do
          ((script_index+=1))
        done
        arg=${arguments[$script_index]:-}
        [[ $arg != "$STUDIO_DIR/portable_runtime.py" ]] || role=supervisor
        [[ $arg != "$STUDIO_DIR/ollama_studio.py" ]] || role=studio
      fi
    fi
    if [[ -n $role ]] && process_start "$pid" confirmed && [[ $start == "$confirmed" ]]; then
      PROCESS_IDS+=("$pid"); PROCESS_STARTS+=("$start"); PROCESS_ROLES+=("$role")
    fi
  done
}
signal_owned() {
  local requested=$1 index pid current signum
  for index in "${!PROCESS_IDS[@]}"; do
    pid=${PROCESS_IDS[$index]}
    process_start "$pid" current || continue
    [[ $current == "${PROCESS_STARTS[$index]}" ]] || continue
    signum=$requested
    [[ $requested != TERM || ${PROCESS_ROLES[$index]} != studio ]] || signum=INT
    kill -s "$signum" "$pid" 2>/dev/null || true
  done
}
stop_owned() {
  local iteration
  scan_processes
  for ((iteration=0; iteration<100; iteration++)); do
    ((${#PROCESS_IDS[@]})) || { printf '%s\n' 'No quedan procesos propios activos.'; return 0; }
    signal_owned TERM
    sleep .1
    scan_processes
  done
  for ((iteration=0; iteration<30; iteration++)); do
    ((${#PROCESS_IDS[@]})) || return 0
    signal_owned KILL
    sleep .1
    scan_processes
  done
  ((${#PROCESS_IDS[@]} == 0)) || fail 'Quedan procesos propios. No se eliminó la instalación.'
}
stop_owned

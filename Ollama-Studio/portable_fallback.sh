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
ACTION=$1; shift
KEEP=false; ALL=false; PREVIEW=false; YES=false; CONFIRMED_ROOT=''
while (($#)); do
  case "$1" in
    --preview) PREVIEW=true ;;
    --keep-projects) KEEP=true ;;
    --all) ALL=true ;;
    --yes) YES=true ;;
    --confirm-root) [[ $# -ge 2 ]] || fail 'Falta --confirm-root.'; CONFIRMED_ROOT=$2; shift ;;
    --help|-h) printf '%s\n' 'bash DESINSTALAR.sh [--preview] [--all | --keep-projects]' 'Sin opciones: muestra el alcance y pide confirmación.' '--all: borra toda esta carpeta, incluidos proyectos internos.' '--keep-projects: borra únicamente .portable y conserva código/projects.' 'No instala dependencias, no necesita Python y no modifica el sistema.'; exit 0 ;;
    *) fail "Opción desconocida: $1" ;;
  esac
  shift
done
[[ $KEEP != true || $ALL != true ]] || fail 'Elige --all o --keep-projects.'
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
if [[ $ACTION == --stop ]]; then
  stop_owned
  exit 0
fi

check_mounts() {
  local id parent dev fsroot point tail decoded
  [[ -r /proc/self/mountinfo ]] || fail 'No se pudieron comprobar los puntos de montaje.'
  while read -r id parent dev fsroot point tail; do
    printf -v decoded '%b' "$point"
    [[ $decoded != "$STUDIO_DIR" && $decoded != "$STUDIO_DIR/"* ]] || fail "Desmonta antes este punto de montaje: $decoded"
  done < /proc/self/mountinfo
}
check_mounts
print_plan() {
  printf '\nOllama Studio · desinstalador sin descargas\nCarpeta: %s\n' "$STUDIO_DIR"
  if [[ $KEEP == true ]]; then
    printf 'Se eliminará: %s/.portable\nSe conservarán el código y projects/.\n' "$STUDIO_DIR"
  else
    printf '%s\n' 'Modo completo: se eliminará esta carpeta, con modelos, dependencias, historial y proyectos internos.'
  fi
  printf '%s\n' 'Se conservan proyectos externos, Ollama del sistema, sus modelos y los controladores GPU.'
}
print_plan
[[ $PREVIEW != true ]] || exit 0
if [[ $YES == true ]]; then
  [[ $CONFIRMED_ROOT == "$STUDIO_DIR" && ( $KEEP == true || $ALL == true ) ]] || fail '--yes exige --all o --keep-projects y --confirm-root con la ruta absoluta exacta.'
else
  [[ -t 0 ]] || fail 'No se eliminó nada. Ejecuta en una terminal o usa --preview.'
  if [[ $KEEP != true && $ALL != true ]]; then
    read -r -p '1: conservar proyectos/código; 2: borrar toda la carpeta; 0: cancelar: ' answer
    case "$answer" in 1) KEEP=true ;; 2) ALL=true ;; *) printf '%s\n' 'Cancelado.'; exit 0 ;; esac
    print_plan
  fi
  read -r -p "Confirma escribiendo ${STUDIO_DIR##*/}: " answer
  [[ $answer == "${STUDIO_DIR##*/}" ]] || { printf '%s\n' 'Cancelado.'; exit 0; }
fi
if [[ -d "$STUDIO_DIR/.portable/setup.lock" ]]; then
  [[ ! -L "$STUDIO_DIR/.portable/setup.lock" && ! -L "$STUDIO_DIR/.portable/setup.lock/pid" ]] || fail 'Bloqueo de instalación no válido.'
  setup_pid=''; read -r setup_pid < "$STUDIO_DIR/.portable/setup.lock/pid" || true
  [[ ! $setup_pid =~ ^[0-9]+$ ]] || ! kill -0 "$setup_pid" 2>/dev/null || fail 'Una instalación está activa. Espera antes de desinstalar.'
fi
command -v flock >/dev/null 2>&1 || fail 'Falta flock, una utilidad básica de Linux. No se puede asegurar la exclusión de otros inicios; no se eliminó nada.'
exec {APP_LOCK_FD}<"$STUDIO_DIR/PORTABLE"
[[ ! -L "$STUDIO_DIR/.studio-uninstalling" ]] || fail 'El marcador de desinstalación es un enlace inesperado.'
if [[ -e "$STUDIO_DIR/.studio-uninstalling" ]]; then
  guard_pid=''; guard_start=''; read -r guard_pid guard_start < "$STUDIO_DIR/.studio-uninstalling" || true
  [[ $guard_pid =~ ^[0-9]+$ && $guard_start =~ ^[0-9]+$ ]] || fail 'El marcador pendiente no se pudo identificar; se conserva.'
  current_start=$(process_start "$guard_pid") || current_start=''
  [[ $current_start != "$guard_start" ]] || fail 'Otra desinstalación está activa.'
  rm -f -- "$STUDIO_DIR/.studio-uninstalling"
fi
own_start=$(process_start "$$") || fail 'No se pudo identificar el desinstalador.'
(set -o noclobber; printf '%s %s\n' "$$" "$own_start" > "$STUDIO_DIR/.studio-uninstalling") || fail 'Otra desinstalación se inició al mismo tiempo.'
trap 'rm -f -- "$STUDIO_DIR/.studio-uninstalling"' EXIT
stop_owned
flock -n "$APP_LOCK_FD" || fail 'Esta carpeta sigue en ejecución, instalación o desinstalación; no se eliminó.'
[[ "$STUDIO_DIR/PORTABLE" -ef "/proc/$$/fd/$APP_LOCK_FD" ]] || fail 'La carpeta cambió antes de eliminar; se conserva.'
if [[ -e "$STUDIO_DIR/.portable/run/studio.lock" ]]; then
  [[ ! -L "$STUDIO_DIR/.portable/run" && ! -L "$STUDIO_DIR/.portable/run/studio.lock" ]] || fail 'El bloqueo de ejecución es un enlace inesperado.'
  exec {RUNTIME_LOCK_FD}<>"$STUDIO_DIR/.portable/run/studio.lock"
  flock -n "$RUNTIME_LOCK_FD" || fail 'Un proceso mantiene ocupado el entorno privado; se conserva.'
fi
scan_processes
((${#PROCESS_IDS[@]} == 0)) || fail 'Se detectó un proceso nuevo; no se eliminó la instalación.'
check_mounts
target=$STUDIO_DIR
[[ $KEEP != true ]] || target="$STUDIO_DIR/.portable"
[[ ! -L $target ]] || fail 'El destino cambió a un enlace. Se conserva.'
cd -- / 
rm -rf --one-file-system --preserve-root=all -- "$target"
printf '\nDesinstalación completada: %s\n' "$target"
if [[ $KEEP == true ]]; then printf '%s\n' 'Código y projects/ conservados.'; fi

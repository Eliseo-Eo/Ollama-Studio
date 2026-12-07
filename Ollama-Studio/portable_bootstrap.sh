#!/usr/bin/env bash
# Prepare this copy's Python and document tools. No system package manager.
set +x
set -euo pipefail
umask 077
STUDIO_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
if [[ $STUDIO_DIR == *$'\n'* || $STUDIO_DIR == *$'\r'* || $STUDIO_DIR == *$'\t'* ]]; then
  printf '%s\n' 'Usa una ruta de instalación sin tabuladores ni saltos de línea.' >&2
  exit 1
fi
PORTABLE_ROOT="$STUDIO_DIR/.portable"
STUDIO_ENV="$PORTABLE_ROOT/env"
STUDIO_MAMBA="$PORTABLE_ROOT/bin/micromamba"
MODE=repair
LOCK_OWNED=false
LOG=''
FINALIZED=false
FAILURE='La preparación no terminó; puedes volver a ejecutar INICIAR.sh.'
MICROMAMBA_VERSION='2.10.0-0'
DDGS_VERSION='9.16.1'
RELOCATED=false
RELOCATION_BACKUP=''
ENV_SPEC_SHA256=''
EXTRA_PACKAGES=()
INSTALL_OCR=false
INSTALL_DEV=false
PROFILE_FILE="$PORTABLE_ROOT/logs/install.profile"
STAGED_SPEC=''
RECONFIGURE=false
PROFILE_BEFORE=''
PROFILE_OVERRIDE=''

usage() {
  printf '%s\n' \
    'Ollama Studio · Python y herramientas dentro de esta carpeta' \
    'Uso: bash portable_bootstrap.sh [--repair | --check | --offline]' \
    '  --repair  Prepara lo faltante; si moviste la carpeta, regenera su entorno.' \
    '  --check   Comprueba sin descargar, instalar ni crear archivos.' \
    '  --offline Comprueba lo previamente instalado sin acceder a Internet.' \
    '  --ocr Añade reconocimiento de imágenes y escaneos.' \
    '  --developer-tools Añade Git, PHP y, en x86_64, GnuCOBOL/GCC.' \
    '  --extra-tools Activa ambos grupos.' \
    'Primera instalación: Linux con glibc, Bash, utilidades básicas y curl o wget.' \
    'No se necesita Python, Ollama, sudo, Docker ni Conda preinstalados.'
}
while (($#)); do
  case "$1" in
    --repair) MODE=repair ;;
    --check) MODE=check ;;
    --offline) MODE=offline ;;
    --extra-tools) INSTALL_OCR=true; INSTALL_DEV=true ;;
    --ocr) INSTALL_OCR=true ;;
    --developer-tools) INSTALL_DEV=true ;;
    --profile)
      [[ $# -ge 2 && $2 =~ ^(base|ocr|developer|extended)$ ]] || { printf '%s\n' 'Perfil inválido.' >&2; exit 2; }
      PROFILE_OVERRIDE=$2; shift ;;
    --help|-h) usage; exit 0 ;;
    *) printf 'Opción desconocida: %s\n' "$1" >&2; exit 2 ;;
  esac
  shift
done
if [[ ${EUID} -eq 0 ]]; then
  printf '%s\n' 'Ejecuta Studio Portable como usuario normal, sin sudo.' >&2
  exit 1
fi
fail() { FAILURE=$1; printf '\n%s\n' "$FAILURE" >&2; [[ -z $LOG ]] || printf 'Registro: %s\n' "$LOG" >&2; exit 1; }
[[ ! -e "$STUDIO_DIR/.studio-uninstalling" && ! -L "$STUDIO_DIR/.studio-uninstalling" ]] || fail 'Hay una desinstalación en curso o pendiente. No se prepararán nuevos archivos.'
for command_name in uname dirname mkdir mv rm rmdir chmod mktemp sha256sum date tee env getconf cat flock; do
  command -v "$command_name" >/dev/null 2>&1 || fail "Falta una utilidad básica de Linux: $command_name. El instalador no modifica paquetes del sistema."
done
[[ $(uname -s) == Linux ]] || fail 'Esta edición es para Linux. No instala componentes de Windows o macOS.'
getconf GNU_LIBC_VERSION >/dev/null 2>&1 || fail 'Se requiere Linux con glibc, como Ubuntu o Debian; Alpine/musl no es compatible con este paquete.'
ARCH=$(uname -m)
case "$ARCH" in
  x86_64) LOCK_PLATFORM=linux-64; MAMBA_ASSET=micromamba-linux-64; MAMBA_SHA256=701f39c06f8e6a670a0e186c8479b9e5c0502a2f0cda6cef65d83bdd2875e8bd ;;
  aarch64|arm64) LOCK_PLATFORM=linux-aarch64; MAMBA_ASSET=micromamba-linux-aarch64; MAMBA_SHA256=3bb56786e21b9b24024f599fe9185b4a59dc3f9f59937a42311ee583adbbb23c ;;
  *) fail "Arquitectura no admitida: $ARCH. Se admite Linux x86_64 y ARM64." ;;
esac
if [[ $ARCH == x86_64 ]]; then
  # conda-forge currently publishes GnuCOBOL only for linux-64. Its dependency
  # brings the private GCC compiler; ARM64 remains installable without it.
  EXTRA_PACKAGES=('gnucobol=3.2')
fi

safe_paths() {
  local relative part path
  for relative in '' bin env downloads home home/.conda cache cache/pip cache/conda config data tmp logs run xdg-runtime mamba mamba/envs setup.lock; do
    path=$PORTABLE_ROOT
    [[ ! -L $path ]] || { printf 'La ruta portable es un enlace: %s\n' "$path" >&2; return 1; }
    IFS=/ read -r -a parts <<< "$relative"
    for part in "${parts[@]}"; do
      [[ -n $part ]] || continue
      path="$path/$part"
      [[ ! -L $path ]] || { printf 'No se escribirá a través del enlace: %s\n' "$path" >&2; return 1; }
      [[ ! -e $path || -d $path ]] || { printf 'Se esperaba una carpeta: %s\n' "$path" >&2; return 1; }
    done
  done
  for path in "$STUDIO_MAMBA" "$PORTABLE_ROOT/logs/environment.json" "$PORTABLE_ROOT/logs/environment.prefix" "$PORTABLE_ROOT/logs/environment.spec.sha256" "$PORTABLE_ROOT/logs/environment.lock.sha256" "$PORTABLE_ROOT/install-manifest.json" "$PORTABLE_ROOT/logs/setup.json" "$PORTABLE_ROOT/run/studio.lock" "$PROFILE_FILE"; do
    [[ ! -L $path ]] || { printf 'No se utilizará el enlace: %s\n' "$path" >&2; return 1; }
  done
}
safe_paths || exit 1
[[ -f "$STUDIO_DIR/portable-environment.txt" && ! -L "$STUDIO_DIR/portable-environment.txt" ]] || fail 'Falta portable-environment.txt; extrae el paquete completo.'
SPEC="$STUDIO_DIR/portable-environment.txt"
FULL_HASH=$({ cat -- "$SPEC"; printf '\n%s\n' "${EXTRA_PACKAGES[*]}"; } | sha256sum)
FULL_HASH=${FULL_HASH%% *}
previous_profile=''
previous_hash=''
if [[ -f "$PROFILE_FILE" ]]; then
  IFS= read -r previous_profile < "$PROFILE_FILE" || true
elif [[ -f "$PORTABLE_ROOT/logs/environment.spec.sha256" ]]; then
  IFS= read -r previous_hash < "$PORTABLE_ROOT/logs/environment.spec.sha256" || true
fi
if [[ $previous_profile == extended || $previous_hash == "$FULL_HASH" ]]; then
  INSTALL_OCR=true
  INSTALL_DEV=true
elif [[ $previous_profile == ocr ]]; then
  INSTALL_OCR=true
elif [[ $previous_profile == developer ]]; then
  INSTALL_DEV=true
fi
if [[ $INSTALL_OCR == true ]]; then PROFILE_BEFORE=ocr; fi
if [[ $INSTALL_DEV == true ]]; then
  PROFILE_BEFORE=developer
  if [[ $INSTALL_OCR == true ]]; then PROFILE_BEFORE=extended; fi
fi
PROFILE_BEFORE=${PROFILE_BEFORE:-base}
if [[ -n $PROFILE_OVERRIDE && $PROFILE_OVERRIDE != "$PROFILE_BEFORE" ]]; then
  RECONFIGURE=true
  INSTALL_OCR=false; INSTALL_DEV=false
  case "$PROFILE_OVERRIDE" in
    ocr) INSTALL_OCR=true ;;
    developer) INSTALL_DEV=true ;;
    extended) INSTALL_OCR=true; INSTALL_DEV=true ;;
  esac
fi
selected_spec() {
  local line
  while IFS= read -r line || [[ -n $line ]]; do
    case "$line" in
      tesseract=*) [[ $INSTALL_OCR == true ]] || continue ;;
      git=*|php=*) [[ $INSTALL_DEV == true ]] || continue ;;
    esac
    printf '%s\n' "$line"
  done < "$SPEC"
}
PROFILE=base
if [[ $INSTALL_OCR == true ]]; then PROFILE=ocr; fi
if [[ $INSTALL_DEV == true ]]; then
  PROFILE=developer
  if [[ $INSTALL_OCR == true ]]; then PROFILE=extended; fi
else
  EXTRA_PACKAGES=()
fi
case "$PROFILE" in
  extended) ENV_SPEC_SHA256=$FULL_HASH ;;
  base) ENV_SPEC_SHA256=$(selected_spec | sha256sum) ;;
  *) ENV_SPEC_SHA256=$({ selected_spec; printf '\n%s\n' "${EXTRA_PACKAGES[*]}"; } | sha256sum) ;;
esac
ENV_SPEC_SHA256=${ENV_SPEC_SHA256%% *}
CONDA_LOCK="$STUDIO_DIR/bootstrap/locks/$LOCK_PLATFORM-$PROFILE-lock.yml"
WEB_LOCK="$STUDIO_DIR/bootstrap/locks/$LOCK_PLATFORM-web.txt"
LOCK_DIGEST=''
if [[ -f $CONDA_LOCK && -f $WEB_LOCK && ! -L $CONDA_LOCK && ! -L $WEB_LOCK && ! -L "$STUDIO_DIR/bootstrap/locks" && ! -L "$STUDIO_DIR/bootstrap" ]]; then
  LOCK_DIGEST=$({ cat -- "$CONDA_LOCK" "$WEB_LOCK"; } | sha256sum)
  LOCK_DIGEST=${LOCK_DIGEST%% *}
elif [[ -f "$STUDIO_DIR/RELEASE_CHANNEL.txt" ]]; then
  fail 'La distribución está incompleta. No se instalarán dependencias sin candado por plataforma.'
fi
lock_ready() {
  local locked=''
  [[ -n $LOCK_DIGEST ]] || return 0
  [[ -f "$PORTABLE_ROOT/logs/environment.lock.sha256" ]] || return 1
  IFS= read -r locked < "$PORTABLE_ROOT/logs/environment.lock.sha256" || true
  [[ $locked == "$LOCK_DIGEST" ]]
}

spec_ready() {
  local recorded_spec=''
  [[ -f "$PORTABLE_ROOT/logs/environment.spec.sha256" && ! -L "$PORTABLE_ROOT/logs/environment.spec.sha256" ]] || return 1
  IFS= read -r recorded_spec < "$PORTABLE_ROOT/logs/environment.spec.sha256" || true
  [[ $recorded_spec == "$ENV_SPEC_SHA256" ]]
}

# Conda prefixes embed their original absolute location. A shell-readable marker
# detects moves even if the old embedded loader path breaks Python completely.
if [[ -f "$PORTABLE_ROOT/logs/environment.prefix" ]]; then
  recorded_prefix=''
  IFS= read -r recorded_prefix < "$PORTABLE_ROOT/logs/environment.prefix" || true
  if [[ $recorded_prefix != "$STUDIO_ENV" ]]; then
    RELOCATED=true
    if [[ $MODE != repair ]]; then
      printf '%s\n' \
        'Esta carpeta se movió después de instalar sus dependencias.' \
        'Ejecuta bash INICIAR.sh --repair con Internet para regenerar el entorno aquí; se conservan modelos, datos, proyectos y un respaldo del entorno anterior.' >&2
      exit 2
    fi
  fi
fi

# Private HOME applies only to child processes; the user's shell is untouched.
# micromamba otherwise registers environments in ~/.conda/environments.txt.
private_run() {
  env -u PYTHONHOME -u PYTHONPATH -u CONDA_PREFIX -u CONDA_DEFAULT_ENV -u CONDA_ENVS_PATH \
    -u LD_LIBRARY_PATH -u LD_PRELOAD \
    -u MAMBA_EXE -u MAMBA_TARGET_PREFIX -u MAMBA_PLATFORM -u CONDA_SUBDIR \
    -u SSLKEYLOGFILE -u CONDA_SSL_VERIFY -u MAMBA_SSL_VERIFY -u PYTHONPYCACHEPREFIX -u CONDARC -u MAMBARC \
    HOME="$PORTABLE_ROOT/home" \
    MAMBA_ROOT_PREFIX="$PORTABLE_ROOT/mamba" \
    CONDA_PKGS_DIRS="$PORTABLE_ROOT/cache/conda" \
    CONDA_ENVS_DIRS="$PORTABLE_ROOT/mamba/envs" \
    XDG_CACHE_HOME="$PORTABLE_ROOT/cache" XDG_CONFIG_HOME="$PORTABLE_ROOT/config" \
    XDG_DATA_HOME="$PORTABLE_ROOT/data/xdg" XDG_STATE_HOME="$PORTABLE_ROOT/data/xdg-state" \
    XDG_RUNTIME_DIR="$PORTABLE_ROOT/xdg-runtime" \
    TMPDIR="$PORTABLE_ROOT/tmp" TMP="$PORTABLE_ROOT/tmp" TEMP="$PORTABLE_ROOT/tmp" \
    PIP_CONFIG_FILE=/dev/null PIP_CACHE_DIR="$PORTABLE_ROOT/cache/pip" \
    PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
    TESSDATA_PREFIX="$STUDIO_ENV/share/tessdata" \
    "$@"
}

python_ready() {
  [[ -x "$STUDIO_ENV/bin/python" && ! -L "$STUDIO_ENV/bin" ]] || return 1
  private_run "$STUDIO_ENV/bin/python" -I -B -c '
import pathlib, ssl, sys
from zoneinfo import ZoneInfo
root=pathlib.Path(sys.argv[1]).resolve()
assert pathlib.Path(sys.prefix).resolve() == root
assert pathlib.Path(sys.executable).resolve().is_relative_to(root)
assert sys.version_info[:2] == (3,12)
assert ssl.create_default_context().get_ca_certs()
ZoneInfo("America/Mexico_City")
' "$STUDIO_ENV" >/dev/null 2>&1
}
tools_ready() {
  local tool
  local -a required=(pdftotext pdfinfo pdftoppm node zstd bwrap prlimit)
  if [[ $INSTALL_OCR == true ]]; then required+=(tesseract); fi
  if [[ $INSTALL_DEV == true ]]; then
    required+=(git php)
    if [[ $ARCH == x86_64 ]]; then required+=(cobc); fi
  fi
  for tool in "${required[@]}"; do
    [[ -x "$STUDIO_ENV/bin/$tool" ]] || return 1
  done
  private_run "$STUDIO_ENV/bin/pdftotext" -v >/dev/null 2>&1 || return 1
  private_run "$STUDIO_ENV/bin/pdfinfo" -v >/dev/null 2>&1 || return 1
  private_run "$STUDIO_ENV/bin/pdftoppm" -v >/dev/null 2>&1 || return 1
  private_run "$STUDIO_ENV/bin/node" --version >/dev/null 2>&1 || return 1
  private_run "$STUDIO_ENV/bin/zstd" --version >/dev/null 2>&1 || return 1
  private_run "$STUDIO_ENV/bin/bwrap" --version >/dev/null 2>&1 || return 1
  private_run "$STUDIO_ENV/bin/prlimit" --version >/dev/null 2>&1 || return 1
  if [[ $INSTALL_DEV == true ]]; then
    private_run "$STUDIO_ENV/bin/git" --version >/dev/null 2>&1 || return 1
    private_run "$STUDIO_ENV/bin/php" -n --version >/dev/null 2>&1 || return 1
    if [[ $ARCH == x86_64 ]]; then
      private_run "$STUDIO_ENV/bin/cobc" -V >/dev/null 2>&1 || return 1
    fi
  fi
  [[ $INSTALL_OCR == true ]] || return 0
  private_run "$STUDIO_ENV/bin/tesseract" --version >/dev/null 2>&1 || return 1
  local languages
  languages=$(private_run "$STUDIO_ENV/bin/tesseract" --list-langs 2>/dev/null) || return 1
  [[ $'\n'"$languages"$'\n' == *$'\nspa\n'* && $'\n'"$languages"$'\n' == *$'\neng\n'* ]]
}
web_ready() {
  private_run "$STUDIO_ENV/bin/python" -I -B -c \
    "from importlib.metadata import version; assert version('ddgs') == '$DDGS_VERSION'; from ddgs import DDGS" >/dev/null 2>&1
}
location_ready() {
  [[ -f "$PORTABLE_ROOT/logs/environment.json" ]] || return 0
  private_run "$STUDIO_ENV/bin/python" -I -B -c '
import json,pathlib,sys
data=json.loads(pathlib.Path(sys.argv[1]).read_text())
assert data.get("prefix")==str(pathlib.Path(sys.argv[2]).resolve())
' "$PORTABLE_ROOT/logs/environment.json" "$STUDIO_ENV" >/dev/null 2>&1
}
if [[ $RELOCATED == false ]] && python_ready && tools_ready && web_ready && location_ready && spec_ready && lock_ready; then
  printf 'Entorno privado listo. Perfil: %s.\n' "$PROFILE"
  exit 0
fi
if [[ $MODE != repair ]]; then
  printf '%s\n' 'El entorno portable todavía está incompleto o cambió de ubicación.' \
    'Para prepararlo con Internet: bash INICIAR.sh (o bash portable_bootstrap.sh --repair).' >&2
  exit 2
fi

[[ -f "$STUDIO_DIR/PORTABLE" && ! -L "$STUDIO_DIR/PORTABLE" ]] || fail 'Falta el marcador PORTABLE de esta distribución.'
exec {APP_LOCK_FD}<"$STUDIO_DIR/PORTABLE"
flock -n "$APP_LOCK_FD" || fail 'Esta copia está en ejecución, preparación o desinstalación.'
[[ "$STUDIO_DIR/PORTABLE" -ef "/proc/$$/fd/$APP_LOCK_FD" ]] || fail 'La carpeta cambió durante la preparación.'
[[ ! -e "$STUDIO_DIR/.studio-uninstalling" && ! -L "$STUDIO_DIR/.studio-uninstalling" ]] || fail 'Hay una desinstalación en curso. No se crearán archivos.'

mkdir -p -- "$PORTABLE_ROOT"
if ! mkdir -- "$PORTABLE_ROOT/setup.lock" 2>/dev/null; then
  lock_pid=''
  [[ ! -L "$PORTABLE_ROOT/setup.lock/pid" ]] || fail 'El bloqueo del instalador contiene un enlace no permitido.'
  [[ ! -f "$PORTABLE_ROOT/setup.lock/pid" ]] || read -r lock_pid < "$PORTABLE_ROOT/setup.lock/pid" || true
  if [[ ! $lock_pid =~ ^[0-9]+$ ]] || kill -0 "$lock_pid" 2>/dev/null; then
    fail 'Ya existe un instalador activo o un bloqueo sin identificar. Espera a que termine; no se ejecutará otro a la vez.'
  fi
  rm -f -- "$PORTABLE_ROOT/setup.lock/pid"
  rmdir -- "$PORTABLE_ROOT/setup.lock" || fail 'No se pudo limpiar un bloqueo antiguo; se conserva para revisarlo.'
  mkdir -- "$PORTABLE_ROOT/setup.lock" || fail 'Otro instalador se inició al mismo tiempo.'
fi
LOCK_OWNED=true
printf '%s\n' "$$" > "$PORTABLE_ROOT/setup.lock/pid"

json_string() {
  local value=$1
  value=${value//\\/\\\\}; value=${value//\"/\\\"}
  value=${value//$'\n'/\\n}; value=${value//$'\r'/\\r}; value=${value//$'\t'/\\t}
  printf '"%s"' "$value"
}
write_status() {
  [[ -n $LOG ]] || return 0
  local status=$1 message=$2 report
  report=$(mktemp "$PORTABLE_ROOT/logs/setup.XXXXXX")
  { printf '{"format":"ollama-studio-portable-setup","version":1,"status":'; json_string "$status"
    printf ',"message":'; json_string "$message"
    printf ',"timestamp":'; json_string "$(date -u +'%Y-%m-%dT%H:%M:%SZ')"
    printf ',"prefix":'; json_string "$STUDIO_ENV"
    printf ',"log":'; json_string "$LOG"
    printf ',"global_changes":false,"relocation_backup":'; json_string "$RELOCATION_BACKUP"
    printf '}\n'
  } > "$report"
  mv -f -- "$report" "$PORTABLE_ROOT/logs/setup.json"
}
cleanup() {
  local code=$?
  trap - EXIT
  [[ -z $STAGED_SPEC ]] || rm -f -- "$STAGED_SPEC"
  if [[ $FINALIZED != true && -n $LOG ]]; then
    if [[ $RECONFIGURE == true && -n $RELOCATION_BACKUP && -d "$RELOCATION_BACKUP/runtime" ]]; then
      if [[ -d $STUDIO_ENV && ! -L $STUDIO_ENV ]]; then
        mv -- "$STUDIO_ENV" "$RELOCATION_BACKUP/incomplete" || true
      fi
      if [[ ! -e $STUDIO_ENV ]]; then
        mv -- "$RELOCATION_BACKUP/runtime" "$STUDIO_ENV" || true
        for record in environment.json environment.prefix environment.spec.sha256 environment.lock.sha256 install.profile; do
          if [[ -f "$RELOCATION_BACKUP/$record.bak" ]]; then
            cat -- "$RELOCATION_BACKUP/$record.bak" > "$PORTABLE_ROOT/logs/$record"
          else
            rm -f -- "$PORTABLE_ROOT/logs/$record"
          fi
        done
      fi
    fi
    printf '\nINCOMPLETO: %s\n' "$FAILURE" >> "$LOG"
    write_status failed "$FAILURE" || true
  fi
  if [[ $LOCK_OWNED == true ]]; then
    rm -f -- "$PORTABLE_ROOT/setup.lock/pid"
    rmdir -- "$PORTABLE_ROOT/setup.lock" 2>/dev/null || true
  fi
  exit "$code"
}
trap cleanup EXIT
trap 'FAILURE="Preparación interrumpida; no se declaró completa."; exit 130' INT
trap 'FAILURE="Preparación interrumpida; no se declaró completa."; exit 143' TERM
for relative in bin downloads home cache/pip cache/conda config data tmp logs run xdg-runtime mamba/envs; do
  mkdir -p -- "$PORTABLE_ROOT/$relative"
done
chmod 700 -- "$PORTABLE_ROOT/xdg-runtime"
LOG=$(mktemp "$PORTABLE_ROOT/logs/setup-$(date -u +'%Y%m%dT%H%M%SZ')-XXXXXX.log")
log() { printf '%s\n' "$1" | tee -a "$LOG"; }
run_logged() { "$@" 2>&1 | tee -a "$LOG"; }
write_status preparing 'Preparando dependencias privadas dentro de la carpeta.'
log 'Ollama Studio: instalación contenida, sin sudo ni cambios en paquetes del sistema.'
log "Destino: $PORTABLE_ROOT"

# Do not alter a runtime that is in use. The supervisor checks setup.lock too.
if command -v flock >/dev/null 2>&1; then
  exec {RUNTIME_LOCK_FD}>"$PORTABLE_ROOT/run/studio.lock"
  flock -n "$RUNTIME_LOCK_FD" || fail 'Esta copia de Studio está en ejecución. Ciérrala antes de reparar sus dependencias.'
elif [[ -s "$PORTABLE_ROOT/run/instance.json" ]]; then
  fail 'Existe información de una instancia activa. Ejecuta DETENER.sh antes de reparar el entorno.'
fi

backup_moved_environment() {
  # Only this copy's env directory is moved. The old prefix marker is untrusted
  # descriptive data: it is never used as a filesystem or package-manager path.
  RELOCATION_BACKUP=$(mktemp -d "$PORTABLE_ROOT/env-before-move-$(date -u +'%Y%m%dT%H%M%SZ')-XXXXXX")
  if [[ -d "$STUDIO_ENV" ]]; then
    mv -- "$STUDIO_ENV" "$RELOCATION_BACKUP/runtime" || fail 'No se pudo respaldar el entorno anterior; no se eliminaron sus archivos.'
  fi
  for record in environment.json environment.prefix; do
    [[ ! -f "$PORTABLE_ROOT/logs/$record" ]] || cat -- "$PORTABLE_ROOT/logs/$record" > "$RELOCATION_BACKUP/$record"
  done
  # Record the new location before any new install, so a failed retry repairs
  # the new prefix and never creates repeated backups of the old environment.
  printf '%s\n' "$STUDIO_ENV" > "$PORTABLE_ROOT/logs/environment.prefix"
  { printf '{"status":"rebuilding","prefix":'; json_string "$STUDIO_ENV"; printf '}\n'; } > "$PORTABLE_ROOT/logs/environment.json"
  log 'La carpeta cambió de ubicación: se regenerará Python y sus herramientas en la ruta actual.'
  log "Respaldo conservado dentro de la aplicación: $RELOCATION_BACKUP"
  log 'Los modelos, el historial y los proyectos se conservan. El respaldo ocupa espacio adicional y no se borra automáticamente.'
}
if [[ $RELOCATED == false && -n $LOCK_DIGEST ]] && ! lock_ready && [[ -f "$STUDIO_ENV/conda-meta/history" ]] && web_ready; then
  RECONFIGURE=true
fi
if [[ $RECONFIGURE == true && -d $STUDIO_ENV ]]; then
  RELOCATION_BACKUP=$(mktemp -d "$PORTABLE_ROOT/env-before-profile-XXXXXX")
  for record in environment.json environment.prefix environment.spec.sha256 environment.lock.sha256 install.profile; do
    [[ ! -f "$PORTABLE_ROOT/logs/$record" ]] || cat -- "$PORTABLE_ROOT/logs/$record" > "$RELOCATION_BACKUP/$record.bak"
  done
  mv -- "$STUDIO_ENV" "$RELOCATION_BACKUP/runtime" || fail 'No se pudo respaldar el entorno anterior.'
  log "El entorno anterior se conservó en $RELOCATION_BACKUP."
elif [[ $RELOCATED == true ]]; then
  backup_moved_environment
elif python_ready && ! location_ready; then
  # Compatibility with a copy made before environment.prefix was introduced.
  RELOCATED=true
  backup_moved_environment
fi

download() {
  local url=$1 target=$2
  if command -v curl >/dev/null 2>&1; then
    curl -q --fail --show-error --location --progress-bar --proto '=https' --proto-redir '=https' \
      --connect-timeout 20 --max-time 900 --max-filesize 41943040 --output "$target" "$url"
  elif command -v wget >/dev/null 2>&1; then
    wget --no-config --https-only --timeout=30 --tries=2 --max-redirect=8 --output-document="$target" "$url"
  else
    fail 'Falta curl o wget para obtener el gestor portable. Instala una de esas utilidades básicas con el administrador o copia el ejecutable oficial en bootstrap/; no se necesita Python del sistema.'
  fi
}
valid_mamba() {
  [[ -f $STUDIO_MAMBA && ! -L $STUDIO_MAMBA ]] || return 1
  local actual
  actual=$(sha256sum -- "$STUDIO_MAMBA"); actual=${actual%% *}
  [[ $actual == "$MAMBA_SHA256" ]]
}
if ! valid_mamba; then
  stage=$(mktemp "$PORTABLE_ROOT/downloads/micromamba.XXXXXX")
  if [[ -f "$STUDIO_DIR/bootstrap/$MAMBA_ASSET" && ! -L "$STUDIO_DIR/bootstrap/$MAMBA_ASSET" && ! -L "$STUDIO_DIR/bootstrap" ]]; then
    # A distribution may include the exact verified bootstrap binary.
    cat -- "$STUDIO_DIR/bootstrap/$MAMBA_ASSET" > "$stage"
  else
    log "Descargando micromamba $MICROMAMBA_VERSION desde su publicación oficial…"
    download "https://github.com/mamba-org/micromamba-releases/releases/download/$MICROMAMBA_VERSION/$MAMBA_ASSET" "$stage" || fail 'No se pudo descargar micromamba. No se modificaron instalaciones del sistema.'
  fi
  downloaded_sha=$(sha256sum -- "$stage"); downloaded_sha=${downloaded_sha%% *}
  if [[ $downloaded_sha != "$MAMBA_SHA256" ]]; then
    rm -f -- "$stage"
    fail 'La comprobación SHA256 de micromamba falló. El archivo no se ejecutó.'
  fi
  chmod 700 -- "$stage"
  private_run "$stage" --version >/dev/null || fail 'El gestor descargado no puede ejecutarse en este Linux.'
  mv -f -- "$stage" "$STUDIO_MAMBA"
  log "micromamba $MICROMAMBA_VERSION verificado por SHA256."
fi

if ! python_ready || ! tools_ready || ! location_ready || ! spec_ready || ! lock_ready; then
  [[ -f "$STUDIO_DIR/portable-environment.txt" && ! -L "$STUDIO_DIR/portable-environment.txt" ]] || fail 'Falta portable-environment.txt; extrae el paquete completo.'
  log "Preparando dependencias del perfil $PROFILE dentro de la carpeta…"
  printf '%s\n' "$PROFILE" > "$PROFILE_FILE"
  install_spec=$SPEC
  if [[ $PROFILE != extended ]]; then
    STAGED_SPEC=$(mktemp "$PORTABLE_ROOT/tmp/dependencies.XXXXXX")
    selected_spec > "$STAGED_SPEC"
    install_spec=$STAGED_SPEC
  fi
  # Repair a conda transaction in place. No global .condarc is consulted.
  mamba_action=create
  [[ ! -d "$STUDIO_ENV/conda-meta" ]] || mamba_action=install
  # Write before the transaction, so an interrupted install can also be checked
  # safely if its folder is later moved. No marker is written by --check/offline.
  printf '%s\n' "$STUDIO_ENV" > "$PORTABLE_ROOT/logs/environment.prefix"
  if [[ -n $LOCK_DIGEST ]]; then
    # The conda-lock reader verifies every archive SHA-256 before extracting it.
    # Use create for an exact profile, and rebuild an unlocked environment with a backup.
    force_reinstall=()
    [[ $mamba_action != install ]] || force_reinstall=(--force-reinstall)
    run_logged private_run "$STUDIO_MAMBA" --no-rc "$mamba_action" --yes \
      --root-prefix "$PORTABLE_ROOT/mamba" --prefix "$STUDIO_ENV" \
      --safety-checks enabled --extra-safety-checks --allow-downgrade --no-shortcuts \
      "${force_reinstall[@]}" --file "$CONDA_LOCK" \
      || fail 'No se pudieron preparar los paquetes fijados. Revisa el registro de integridad, Internet y el espacio disponible.'
  else
    run_logged private_run "$STUDIO_MAMBA" --no-rc "$mamba_action" --yes \
      --root-prefix "$PORTABLE_ROOT/mamba" --prefix "$STUDIO_ENV" \
      --override-channels --channel https://conda.anaconda.org/conda-forge \
      --strict-channel-priority --allow-downgrade --no-shortcuts --file "$install_spec" "${EXTRA_PACKAGES[@]}" \
      || fail 'No se pudieron preparar los paquetes privados. Revisa Internet y el espacio libre; vuelve a ejecutar INICIAR.sh para reanudar.'
  fi
fi
python_ready || fail 'El Python privado no pasó la comprobación de versión, ruta, HTTPS y zonas horarias.'

# The conda-forge package normally contains these languages. Keep a verified
# fallback so a packaging change cannot silently disable OCR in Spanish.
if [[ $INSTALL_OCR == true ]]; then
for ocr_language in eng spa; do
  if [[ ! -s "$STUDIO_ENV/share/tessdata/$ocr_language.traineddata" ]]; then
    [[ ! -L "$STUDIO_ENV/share" && ! -L "$STUDIO_ENV/share/tessdata" ]] || fail 'La carpeta de idiomas OCR es un enlace inesperado.'
    mkdir -p -- "$STUDIO_ENV/share/tessdata"
    case "$ocr_language" in
      eng) ocr_sha=7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2 ;;
      spa) ocr_sha=6f2e04d02774a18f01bed44b1111f2cd7f3ba7ac9dc4373cd3f898a40ea6b464 ;;
    esac
    stage=$(mktemp "$PORTABLE_ROOT/downloads/ocr.XXXXXX")
    log "Preparando idioma OCR: $ocr_language…"
    download "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/$ocr_language.traineddata" "$stage" || fail 'No se pudo descargar el idioma OCR faltante.'
    downloaded_sha=$(sha256sum -- "$stage"); downloaded_sha=${downloaded_sha%% *}
    [[ $downloaded_sha == "$ocr_sha" ]] || { rm -f -- "$stage"; fail 'La comprobación SHA256 del idioma OCR falló.'; }
    mv -f -- "$stage" "$STUDIO_ENV/share/tessdata/$ocr_language.traineddata"
  fi
done
fi
tools_ready || fail 'Las herramientas del perfil no están completas. Consulta el registro.' 
# The conda transaction has completed. A later PyPI outage must retry only the
# web dependency instead of reinstalling this already verified environment.
printf '%s\n' "$ENV_SPEC_SHA256" > "$PORTABLE_ROOT/logs/environment.spec.sha256"
if ! web_ready || ! lock_ready; then
  log 'Instalando el buscador de Internet en el Python privado…'
  pip_packages=("ddgs==$DDGS_VERSION")
  if [[ -n $LOCK_DIGEST ]]; then
    pip_packages=(--require-hashes --only-binary=:all: --requirement "$WEB_LOCK")
  fi
  run_logged private_run "$STUDIO_ENV/bin/python" -I -B -m pip --isolated install \
    --disable-pip-version-check --no-user --cache-dir "$PORTABLE_ROOT/cache/pip" \
    --index-url https://pypi.org/simple "${pip_packages[@]}" \
    || fail 'No se completó la instalación del buscador privado. Comprueba el registro del paquete y vuelve a intentarlo.'
  if [[ -n $LOCK_DIGEST ]]; then
    private_run "$STUDIO_ENV/bin/python" -I -B -m pip --isolated check >/dev/null \
      || fail 'Faltan dependencias transitivas del Python privado.'
  fi
fi
web_ready || fail 'El buscador se instaló pero no pudo importarse en el Python privado.'

private_run "$STUDIO_ENV/bin/python" -I -B - "$STUDIO_ENV" "$PORTABLE_ROOT/logs/environment.json" "$MICROMAMBA_VERSION" <<'PY'
import importlib.metadata, json, pathlib, platform, sys, time
prefix=pathlib.Path(sys.argv[1]).resolve()
packages=[]
for path in sorted((prefix/'conda-meta').glob('*.json')):
    data=json.loads(path.read_text())
    packages.append({key:data.get(key) for key in ('name','version','build','channel','sha256')})
document={'format':'ollama-studio-portable-environment','version':1,'status':'ready',
          'prefix':str(prefix),'python':platform.python_version(),'micromamba':sys.argv[3],
          'installed_at':time.time(),'packages':packages,
          'python_packages':sorted([{'name':d.metadata['Name'],'version':d.version}
                                    for d in importlib.metadata.distributions()],key=lambda x:x['name'].lower())}
target=pathlib.Path(sys.argv[2]); temporary=target.with_suffix('.tmp')
temporary.write_text(json.dumps(document,ensure_ascii=False,indent=2)+'\n')
temporary.replace(target)
PY
printf '%s\n' "$STUDIO_ENV" > "$PORTABLE_ROOT/logs/environment.prefix"
printf '%s\n' "$ENV_SPEC_SHA256" > "$PORTABLE_ROOT/logs/environment.spec.sha256"
if [[ -n $LOCK_DIGEST ]]; then
  run_logged private_run "$STUDIO_ENV/bin/python" -I -B "$STUDIO_DIR/tools/verify_dependencies.py" "$CONDA_LOCK" "$WEB_LOCK" \
    || fail 'El inventario final difiere de las dependencias fijadas.'
  printf '%s\n' "$LOCK_DIGEST" > "$PORTABLE_ROOT/logs/environment.lock.sha256"
fi
write_status ready 'Python y todas las herramientas portables se comprobaron correctamente.'
FINALIZED=true
log "Entorno privado listo: perfil $PROFILE."
if [[ $PROFILE != extended ]]; then
  log 'Opcionales: bash INSTALAR.sh --ocr o bash INSTALAR.sh --developer-tools.'
fi
log "Inventario instalado: $PORTABLE_ROOT/logs/environment.json"

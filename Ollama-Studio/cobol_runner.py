"""Small, fail-closed GnuCOBOL runner for console programs on Linux.

Only trusted commands are constructed here. Even a syntax check goes through
Bubblewrap because COPY directives cause the compiler to read other files.
The original project is never mounted: Workspace supplies validated snapshots.
No model-controlled flags, shell command, environment or binary are accepted.
"""
from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import errno
import hashlib
import os
from pathlib import Path, PurePosixPath
import platform
import re
import selectors
import shutil
import signal
import shlex
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid


MAX_INPUT = 16000
MAX_OUTPUT = 65536
MAX_BINARY = 8 * 1024 * 1024
MAX_SNAPSHOT = 4 * 1024 * 1024
COMPILE_TIMEOUT = 20
EXECUTION_TIMEOUT = 6
_RUN_LOCK = threading.Lock()
_SYSTEM_PATH = '/usr/bin:/bin'
from release_activation import installation_root

_APP_ROOT = installation_root(Path(__file__).resolve().parent)


def _portable_prefix():
    """Only the private environment belonging to this application is trusted.

    Never use a project-provided PATH, CONDA_PREFIX or arbitrary shared env.
    Package-internal executable/library links are allowed only within prefix.
    """
    marker = os.environ.get('STUDIO_PORTABLE_ROOT')
    if not marker or Path(marker).resolve() != _APP_ROOT:
        return None
    base, prefix = _APP_ROOT / '.portable', _APP_ROOT / '.portable/env'
    if base.is_symlink() or prefix.is_symlink() or not prefix.is_dir():
        return None
    if not prefix.resolve().is_relative_to(_APP_ROOT):
        return None
    return prefix.resolve()


def _trusted_path():
    prefix = _portable_prefix()
    return str(prefix / 'bin') + os.pathsep + _SYSTEM_PATH if prefix else _SYSTEM_PATH


def _program(name):
    # Do not accept a project-local executable or a model-provided PATH.
    prefix = _portable_prefix()
    if prefix:
        names = [name]
        if name == 'gcc':
            arch = {'x86_64': 'x86_64', 'amd64': 'x86_64', 'aarch64': 'aarch64', 'arm64': 'aarch64'}.get(platform.machine().lower())
            if arch:
                # conda-forge's gcc_linux-64 installs prefixed compiler drivers.
                names = [f'{arch}-conda-linux-gnu-cc', f'{arch}-conda-linux-gnu-gcc', name]
        for candidate in names:
            value = shutil.which(candidate, path=str(prefix / 'bin'))
            if value and Path(value).resolve().is_relative_to(prefix):
                return value
    return shutil.which(name, path=_SYSTEM_PATH)


def _seccomp_library():
    if not sys.platform.startswith('linux'):
        return None
    prefix = _portable_prefix()
    if prefix:
        for name in ('libseccomp.so.2', 'libseccomp.so'):
            candidate = prefix / 'lib' / name
            if candidate.is_file() and candidate.resolve().is_relative_to(prefix):
                return str(candidate)
    return ctypes.util.find_library('seccomp')


def availability():
    programs = {name: _program(name) for name in ('cobc', 'bwrap', 'gcc', 'prlimit', 'sh')}
    seccomp = _seccomp_library()
    missing = [name for name, path in programs.items() if not path]
    if not seccomp:
        missing.append('libseccomp2')
    if not sys.platform.startswith('linux'):
        missing.append('Linux')
    return {'available': not missing and os.geteuid() != 0, 'missing': missing,
            'compiler': programs['cobc'], 'sandbox': programs['bwrap'],
            'c_compiler': programs['gcc'], 'seccomp_library': seccomp,
            'private_environment': str(_portable_prefix()) if _portable_prefix() else None,
            'requires_unprivileged_user': os.geteuid() == 0,
            'languages': ['cobol'], 'scope': 'single_console_program',
            'execution_tested': False}


def source_format(content, requested='auto'):
    if requested not in {'auto', 'free', 'fixed'}:
        raise ValueError('source_format debe ser auto, free o fixed.')
    if requested != 'auto':
        return requested
    directive = re.search(r'(?im)^\s*(?:\d{6})?\s*>>\s*SOURCE(?:\s+FORMAT)?(?:\s+IS)?\s+(FREE|FIXED)\b', content)
    if directive:
        return directive.group(1).lower()
    lines = [line for line in content.splitlines() if line.strip()]
    # The common fixed-format layout has six sequence columns and an indicator.
    if lines and all(re.match(r'^[ 0-9]{6}[ */Dd-]', line) for line in lines):
        return 'fixed'
    return 'free'


def _phase(**values):
    return {'attempted': False, 'ok': False, 'exit_code': None, 'stdout': '', 'stderr': '',
            'output': '', 'elapsed': 0.0, 'timed_out': False, 'cancelled': False,
            'output_truncated': False, 'sandbox_started': False, **values}


def _requirements():
    state = availability()
    if state['requires_unprivileged_user']:
        raise ValueError('Las pruebas aisladas no se ejecutan con sudo/root. Abre Studio con tu usuario normal.')
    if not state['available']:
        hint = ('Usa INICIAR.sh --repair para revisar las dependencias privadas. COBOL está incluido en Linux x86_64; en ARM64 puede faltar el compilador. La edición de archivos sigue disponible.'
                if (Path(__file__).resolve().parent / 'PORTABLE').is_file() else
                'Instala las dependencias de pruebas desde el instalador.')
        raise ValueError('No se puede probar COBOL: faltan ' + ', '.join(state['missing']) + '. ' + hint + ' No se ejecutó el programa.')
    return {name: _program(name) for name in ('cobc', 'bwrap', 'gcc', 'prlimit', 'sh')}


@contextlib.contextmanager
def _seccomp_filter(*, can_fork):
    """Export a native-architecture BPF filter; never install it in the server."""
    library = _seccomp_library()
    if not library:
        raise ValueError('Falta libseccomp2; no se puede aplicar el aislamiento requerido.')
    lib = ctypes.CDLL(library, use_errno=True)
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_syscall_resolve_name.restype = ctypes.c_int
    lib.seccomp_rule_add_array.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p]
    lib.seccomp_rule_add_array.restype = ctypes.c_int
    lib.seccomp_export_bpf.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.seccomp_export_bpf.restype = ctypes.c_int
    ctx = lib.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW; libseccomp rejects foreign architectures.
    if not ctx:
        raise ValueError('No se pudo preparar el filtro de seguridad de las pruebas.')
    blocked = {
        'socket', 'socketpair', 'connect', 'bind', 'listen', 'accept', 'accept4',
        'mount', 'umount2', 'pivot_root', 'chroot', 'fsopen', 'fsmount', 'fsconfig',
        'move_mount', 'open_tree', 'mount_setattr', 'unshare', 'setns',
        'ptrace', 'process_vm_readv', 'process_vm_writev', 'bpf', 'userfaultfd',
        'keyctl', 'add_key', 'request_key', 'kexec_load', 'kexec_file_load',
        'init_module', 'finit_module', 'delete_module', 'reboot', 'swapon', 'swapoff',
        'setuid', 'setgid', 'setreuid', 'setregid', 'setresuid', 'setresgid', 'setgroups',
        'setsid', 'setpgid', 'io_uring_setup', 'open_by_handle_at', 'name_to_handle_at',
    }
    if not can_fork:
        blocked.update({'fork', 'vfork', 'clone', 'clone3'})
    try:
        for name in sorted(blocked):
            number = lib.seccomp_syscall_resolve_name(name.encode('ascii'))
            if number >= 0 and lib.seccomp_rule_add_array(ctx, 0x00050000 | errno.EPERM, number, 0, None) != 0:
                raise ValueError('No se pudo limitar la llamada del sistema ' + name + '.')
        with tempfile.TemporaryFile() as file:
            if lib.seccomp_export_bpf(ctx, file.fileno()) != 0:
                raise ValueError('No se pudo generar el filtro de seguridad.')
            file.seek(0)
            yield file.fileno()
    finally:
        lib.seccomp_release(ctx)


def _uid_tasks():
    """Linux NPROC counts threads of the host uid, not just this job."""
    uid = os.getuid()
    count = 0
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        try:
            status = (entry / 'status').read_text()
            owner = re.search(r'^Uid:\s+(\d+)', status, re.M)
            threads = re.search(r'^Threads:\s+(\d+)', status, re.M)
            if owner and int(owner.group(1)) == uid:
                count += int(threads.group(1)) if threads else 1
        except (OSError, ValueError):
            pass
    if count < 1:
        raise ValueError('No se pudo medir el límite de procesos del usuario; no se ejecutó la prueba.')
    return count


def _limit_command(prlimit, command, *, compiling):
    cpu = 10 if compiling else 3
    memory = (512 if compiling else 256) * 1024 * 1024
    tasks = max(1024, _uid_tasks() + 24)
    # Hard limits are inherited. No preexec_fn is used in the threaded server.
    return [prlimit, f'--cpu={cpu}:{cpu + 1}', f'--as={memory}:{memory}',
            f'--nproc={tasks}:{tasks}', '--nofile=64:64', '--core=0:0',
            f'--fsize={MAX_BINARY}:{MAX_BINARY}', '--', *command]


def _sandbox_command(programs, *, sources, output, source_path, seccomp_fd, info_fd, compiling, syntax_only=False):
    cmd = [programs['bwrap'], '--unshare-all', '--unshare-user', '--disable-userns',
           '--die-with-parent', '--new-session', '--as-pid-1', '--cap-drop', 'ALL', '--clearenv',
           '--setenv', 'PATH', _trusted_path() if compiling else '/nonexistent',
           '--setenv', 'HOME', '/tmp', '--setenv', 'TMPDIR', '/tmp', '--setenv', 'LANG', 'C.UTF-8',
           '--setenv', 'COB_RUNTIME_CONFIG', '/config/runtime.cfg',
           '--setenv', 'COB_LIBRARY_PATH', '/nonexistent', '--dir', '/config']
    prefix = _portable_prefix()
    if prefix:
        # The compiler, GCC sysroot/libexec and libcob retain their installed
        # prefix. No models, conversations, user HOME or real project is bound.
        cmd += ['--ro-bind', str(prefix), str(prefix)]
        # Conda shared objects are loaded from the installed environment only.
        cmd += ['--setenv', 'LD_LIBRARY_PATH', str(prefix / 'lib')]
    for path in ['/usr/lib', '/usr/lib64', '/lib', '/lib64']:
        if Path(path).exists():
            cmd += ['--ro-bind', path, path]
    if compiling:
        for path in ['/usr/bin', '/bin', '/usr/include', '/usr/libexec',
                     '/usr/share/gnucobol', '/usr/share/gnucobol3', '/etc/gnucobol', '/etc/gnucobol3']:
            if Path(path).exists():
                cmd += ['--ro-bind', path, path]
        compiler = programs['gcc']
        if prefix and Path(compiler).is_relative_to(prefix):
            compiler = str(Path('/studio-toolchain') / Path(compiler).relative_to(prefix))
        cmd += ['--setenv', 'COB_CC', shlex.quote(compiler), '--proc', '/proc']
        if prefix:
            # Conda substitutes its installation prefix into compiler flags.
            # Reconstruct the trusted paths as separate, quoted shell arguments.
            cmd += ['--ro-bind', str(prefix), '/studio-toolchain']
            # Conda GCC's private specs may include an unescaped installation prefix.
            # Overlay that trusted package file inside the sandbox; leave the original intact.
            if any(char.isspace() for char in str(prefix)):
                for specs in sorted((prefix/'lib/gcc').glob('*/*/specs')):
                    if not specs.is_file() or specs.resolve() != specs or specs.stat().st_size > 256 * 1024:
                        raise ValueError('No se puede comprobar la configuración privada del compilador C.')
                    local_copy = output / ('compiler-' + str(len(cmd)) + '.specs')
                    local_copy.write_bytes(specs.read_bytes().replace(os.fsencode(prefix), b'/studio-toolchain'))
                    alias = Path('/studio-toolchain') / specs.relative_to(prefix)
                    cmd += ['--ro-bind', str(local_copy), str(specs), '--ro-bind', str(local_copy), str(alias)]
            compile_flags = '-std=gnu17 -O2 -fPIC -fstack-protector-strong -D_FORTIFY_SOURCE=2 -I/studio-toolchain/include'
            linker_flags = '-Wl,-z,relro -Wl,-z,now -L/studio-toolchain/lib'
            cmd += ['--setenv', 'COB_CFLAGS', compile_flags,
                    '--setenv', 'COB_LDFLAGS', linker_flags, '--setenv', 'COB_LIBS', '-lcob']
            for variable, directory in [('COB_CONFIG_DIR', prefix / 'share/gnucobol/config'),
                                        ('COB_COPY_DIR', prefix / 'share/gnucobol/copy')]:
                if directory.is_dir():
                    cmd += ['--setenv', variable, str(directory)]
        cmd += ['--ro-bind', str(sources / source_path), '/source/main.cob']
    if Path('/etc/ld.so.cache').is_file():
        cmd += ['--ro-bind', '/etc/ld.so.cache', '/etc/ld.so.cache']
    # Only explicit source/COPY snapshots are visible; neither HOME nor the real project is mounted.
    cmd += ['--ro-bind', str(sources), '/project', '--ro-bind', str(output / 'runtime.cfg'), '/config/runtime.cfg',
            '--ro-bind', '/dev/null', '/dev/null', '--ro-bind', '/dev/zero', '/dev/zero',
            '--ro-bind', '/dev/urandom', '/dev/urandom',
            '--size', str(32 * 1024 * 1024), '--tmpfs', '/tmp']
    if compiling and not syntax_only:
        cmd += ['--bind', str(output), '/work']
    elif not compiling:
        cmd += ['--ro-bind', str(output / 'program'), '/runner/program']
    cmd += ['--ro-bind', programs['sh'], '/runner/launcher']
    cmd += ['--chdir', str(PurePosixPath('/project') / PurePosixPath(source_path).parent),
            '--remount-ro', '/', '--seccomp', str(seccomp_fd), '--info-fd', str(info_fd), '--']
    return cmd


def _kill_process(proc):
    # --die-with-parent kills the namespace PID 1 as well; its children cannot outlive it.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _bounded(command, *, stdin_text, pass_fds=(), info_read=None, close_after_start=(), started_marker=None, stop=None, timeout, artifact_dir=None):
    if stop is not None and stop.is_set():
        return _phase(cancelled=True, limit_reason='cancelled')
    started = time.monotonic()
    result = _phase()
    collected = {'stdout': bytearray(), 'stderr': bytearray(), 'info': bytearray()}
    ordered = bytearray()
    selector = selectors.DefaultSelector()
    proc = None
    with tempfile.TemporaryFile() as input_file:
        input_file.write(stdin_text.encode('utf-8'))
        input_file.seek(0)
        try:
            environment = {'PATH': _trusted_path(), 'LANG': 'C.UTF-8'}
            prefix = _portable_prefix()
            if prefix:
                base = prefix.parent
                environment.update(HOME=str(base / 'home'), TMPDIR=str(base / 'tmp'),
                                   XDG_CACHE_HOME=str(base / 'cache'), XDG_CONFIG_HOME=str(base / 'config'))
            proc = subprocess.Popen(command, cwd='/', env=environment,
                                    stdin=input_file, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    start_new_session=True, pass_fds=pass_fds, close_fds=True)
            for file in close_after_start:
                file.close()
            for stream, name in [(proc.stdout, 'stdout'), (proc.stderr, 'stderr')]:
                selector.register(stream, selectors.EVENT_READ, name)
            if info_read is not None:
                selector.register(info_read, selectors.EVENT_READ, 'info')
            while selector.get_map() or proc.poll() is None:
                if stop is not None and stop.is_set():
                    result.update(cancelled=True, limit_reason='cancelled')
                    break
                if time.monotonic() - started > timeout:
                    result.update(timed_out=True, limit_reason='wall_time')
                    break
                if artifact_dir is not None:
                    files = list(artifact_dir.iterdir())
                    size = 0
                    for item in files:
                        with contextlib.suppress(FileNotFoundError):
                            size += item.lstat().st_size
                    if len(files) > 32 or size > 2 * MAX_BINARY:
                        result['limit_reason'] = 'artifact_size'
                        break
                for key, _ in selector.select(0.05):
                    chunk = os.read(key.fd, 4096)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    name = key.data
                    if name == 'info':
                        collected[name].extend(chunk[:4096 - len(collected[name])])
                        # Keep draining only; Bubblewrap emits a small, trusted JSON object.
                        continue
                    room = MAX_OUTPUT - len(ordered)
                    collected[name].extend(chunk[:room])
                    ordered.extend(chunk[:room])
                    if len(chunk) > room:
                        result.update(output_truncated=True, limit_reason='output')
                        break
                if result.get('limit_reason'):
                    break
            if result.get('limit_reason'):
                _kill_process(proc)
            result['exit_code'] = proc.wait(timeout=3)
        finally:
            selector.close()
            if proc is not None:
                _kill_process(proc)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=3)
                proc.stdout.close()
                proc.stderr.close()
    # Bubblewrap's info-fd is emitted before all namespace setup is finished.
    # Only the fixed in-sandbox launcher may attest that the payload was reached.
    marker = (started_marker + '\n').encode('ascii') if started_marker else None
    if marker and marker in collected['stderr']:
        result['sandbox_started'] = True
        collected['stderr'] = collected['stderr'].replace(marker, b'', 1)
        ordered = ordered.replace(marker, b'', 1)
    result['stdout'] = collected['stdout'].decode('utf-8', 'replace')
    result['stderr'] = collected['stderr'].decode('utf-8', 'replace')
    result['output'] = ordered.decode('utf-8', 'replace')
    result['elapsed'] = round(time.monotonic() - started, 3)
    result['attempted'] = result['sandbox_started']
    result['ok'] = result['attempted'] and result['exit_code'] == 0 and not result.get('limit_reason')
    return result


def _launch(programs, argv, *, sources, output, path, compiling, syntax_only=False, stdin_text='', stop=None):
    with _seccomp_filter(can_fork=compiling and not syntax_only) as filter_fd:
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, 'rb', buffering=0) as reader, os.fdopen(write_fd, 'wb', buffering=0) as writer:
            marker = 'STUDIO_PROCESS_STARTED:' + uuid.uuid4().hex
            # This shell text is constant except for a server-generated hex nonce.
            # All commands/paths are separate argv entries forwarded with "$@";
            # source text, stdin and model strings are NEVER evaluated by a shell.
            launcher = ['/runner/launcher', '-c', f'printf "{marker}\\n" >&2; exec "$@"', 'studio-runner', *argv]
            command = _sandbox_command(programs, sources=sources, output=output, source_path=path,
                                       seccomp_fd=filter_fd, info_fd=write_fd, compiling=compiling, syntax_only=syntax_only) + launcher
            command = _limit_command(programs['prlimit'], command, compiling=compiling)
            return _bounded(command, stdin_text=stdin_text, pass_fds=(filter_fd, write_fd), info_read=read_fd,
                            close_after_start=(writer,), started_marker=marker,
                            stop=stop, timeout=COMPILE_TIMEOUT if compiling else EXECUTION_TIMEOUT,
                            artifact_dir=output if compiling and not syntax_only else None)


def _normal_output(value):
    # Match exact content; normalize only the platform's newline representation.
    return value.replace('\r\n', '\n').replace('\r', '\n')


def run_cobol(*, path, content, snapshots=None, source_format_request='auto', stdin='', expected_output=None, syntax_only=False, stop=None):
    if Path(path).suffix.lower() not in {'.cob', '.cbl'}:
        raise ValueError('La prueba interna admite programas de consola COBOL .cob o .cbl.')
    if not isinstance(stdin, str) or len(stdin) > MAX_INPUT or '\x00' in stdin:
        raise ValueError('stdin debe ser texto sin NUL de hasta 16000 caracteres.')
    if expected_output is not None and (not isinstance(expected_output, str) or len(expected_output) > MAX_INPUT or '\x00' in expected_output):
        raise ValueError('expected_output debe ser texto sin NUL de hasta 16000 caracteres.')
    fmt = source_format(content, source_format_request)
    data = content.encode('utf-8')
    files = {**(snapshots or {}), path: data}
    if len(files) > 201 or sum(len(raw) for raw in files.values()) > MAX_SNAPSHOT:
        raise ValueError('Las fuentes y COPY superan el límite de la prueba interna (201 archivos / 4 MiB).')
    for name, raw in files.items():
        parts = PurePosixPath(name)
        if parts.is_absolute() or '..' in parts.parts or '\\' in name or not parts.parts or not isinstance(raw, bytes):
            raise ValueError('Ruta o contenido de fuente no permitido para la prueba.')
    result = {'ok': False, 'verified': False, 'changed': False, 'path': path, 'language': 'cobol',
              'source_format': fmt, 'source_sha256': hashlib.sha256(data).hexdigest(),
              'inputs': [{'path': name, 'sha256': hashlib.sha256(raw).hexdigest()} for name, raw in sorted(files.items())],
              'compilation': _phase(kind='syntax' if syntax_only else 'compile'), 'execution': _phase(),
              'expectation': {'provided': expected_output is not None, 'matched': None, 'comparison': 'exact_normalized_newlines'},
              'isolated': False, 'message': '', 'limits': {'compile_seconds': COMPILE_TIMEOUT, 'execution_seconds': EXECUTION_TIMEOUT,
              'compile_memory_mib': 512, 'execution_memory_mib': 256, 'output_bytes': MAX_OUTPUT, 'runtime_processes': 1}}
    if expected_output is not None:
        result['expectation']['expected'] = expected_output
    try:
        programs = _requirements()
    except ValueError as exc:
        result.update(message=str(exc), error=str(exc), failure_kind='dependencies', output='', exit_code=None)
        return result
    while not _RUN_LOCK.acquire(timeout=0.1):
        if stop is not None and stop.is_set():
            raise InterruptedError('Prueba COBOL detenida antes de comenzar.')
    try:
        with tempfile.TemporaryDirectory(prefix='studio-cobol-') as temp:
            base = Path(temp)
            sources, output = base / 'sources', base / 'artifacts'
            sources.mkdir()
            output.mkdir()
            (output / 'runtime.cfg').write_text('# Runtime aislado de Ollama Studio.\n', encoding='utf-8')
            for name, raw in files.items():
                target = sources / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)
                target.chmod(0o444)
            argv = [programs['cobc'], '-free' if fmt == 'free' else '-fixed', '-Wall', '-fmax-errors=12',
                    '-I', '/project', '-fsyntax-only' if syntax_only else '-x']
            if not syntax_only:
                argv += ['--debug', '-o', '/work/program']
            # cobc itself invokes a C compiler. Keep its input filename fixed,
            # too, rather than relying on an internal shell's filename quoting.
            argv += ['/source/main.cob']
            compilation = _launch(programs, argv, sources=sources, output=output, path=path,
                                  compiling=True, syntax_only=syntax_only, stop=stop)
            result['compilation'].update(compilation)
            result['isolated'] = bool(compilation['sandbox_started'])
            result['output'] = compilation['output']
            result['exit_code'] = compilation['exit_code']
            if not compilation['ok']:
                reason = 'cancelled' if compilation['cancelled'] else compilation.get('limit_reason')
                if not compilation['sandbox_started'] and not reason:
                    result['message'] = 'No se pudo iniciar el aislamiento de Bubblewrap. El programa no se ejecutó. Revisa las dependencias y el soporte de espacios de nombres del sistema.'
                elif reason:
                    result['message'] = 'La comprobación COBOL se detuvo por ' + {'cancelled':'cancelación', 'wall_time':'límite de tiempo', 'output':'exceso de salida', 'artifact_size':'exceso de archivos temporales'}.get(reason, reason) + '. No se ejecutó el programa.'
                else:
                    result['message'] = 'El compilador detectó errores. No se ejecutó el programa.'
                return result
            if syntax_only:
                result.update(ok=True, verified=True, message='Sintaxis COBOL comprobada en aislamiento. El programa no se ejecutó.')
                return result
            binary = output / 'program'
            try:
                metadata = binary.lstat()
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1 or metadata.st_size > MAX_BINARY:
                    raise ValueError('El compilador no produjo un ejecutable regular dentro de los límites.')
                with binary.open('rb') as file:
                    if file.read(4) != b'\x7fELF':
                        raise ValueError('El compilador no produjo un ejecutable ELF válido.')
            except (OSError, ValueError) as exc:
                result['message'] = str(exc)
                return result
            binary.chmod(0o500)
            execution = _launch(programs, ['/runner/program'], sources=sources, output=output, path=path,
                                compiling=False, stdin_text=stdin, stop=stop)
            result['execution'].update(execution)
            result['isolated'] = result['isolated'] and bool(execution['sandbox_started'])
            result['exit_code'] = execution['exit_code']
            result['output'] = execution['output']
            if expected_output is not None and execution['attempted']:
                result['expectation'].update(actual=execution['stdout'], matched=execution['ok'] and _normal_output(execution['stdout']) == _normal_output(expected_output))
            result['ok'] = result['verified'] = execution['ok'] and result['expectation']['matched'] is not False
            if execution['cancelled']:
                result['message'] = 'Compilación correcta; ejecución cancelada. No se validó su resultado.'
            elif execution.get('limit_reason'):
                result['message'] = 'Compilación correcta; ejecución detenida por ' + {'wall_time':'límite de tiempo', 'output':'exceso de salida'}.get(execution['limit_reason'], execution['limit_reason']) + '.'
            elif not execution['ok']:
                result['message'] = 'Compilación correcta; la ejecución aislada falló. Revisa su código de salida y diagnóstico.'
            elif result['expectation']['matched'] is False:
                result['message'] = 'El programa terminó con código 0, pero su salida no coincide con el resultado esperado.'
            elif expected_output is not None:
                result['message'] = 'Compilación correcta, ejecución con código 0 y salida igual a la esperada para este caso de prueba.'
            else:
                result['message'] = 'Compilación correcta y proceso terminado con código 0. No se proporcionó una salida esperada; esto no demuestra corrección funcional.'
            return result
    finally:
        _RUN_LOCK.release()

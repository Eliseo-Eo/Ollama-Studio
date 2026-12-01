"""Linux task supervision and resource limits, without preexec_fn in HTTP threads.

A dedicated, single-threaded child becomes a subreaper before launching the
command. It stays alive and reaps/kills adopted descendants, including a child
that changed session and whose original parent exited between samples.
TreeBudget samples aggregate RSS/CPU/process count; this supplements namespaces
and inherited kernel limits, and is not a cgroup memory reservation.
"""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import resource
import signal
import sys
import time

DEFAULT_LIMITS = {'address_space_bytes': 2 * 1024**3, 'resident_bytes': 512 * 1024**2,
                  'cpu_seconds': 25, 'processes': 32, 'user_processes': 256,
                  'file_bytes': 16 * 1024**2, 'open_files': 128}
CLEANUP_SECONDS = 1.5


def process_table():
    result = {}
    for path in Path('/proc').iterdir():
        if not path.name.isdecimal():
            continue
        try:
            fields = (path / 'stat').read_text().rsplit(')', 1)[1].split()
            result[int(path.name)] = {'parent': int(fields[1]), 'start': int(fields[19]),
                                      'cpu': int(fields[11]) + int(fields[12]),
                                      'child_cpu': int(fields[13]) + int(fields[14]),
                                      'rss': max(0, int(fields[21])) * os.sysconf('SC_PAGE_SIZE'),
                                      'state': fields[0]}
        except (OSError, ValueError, IndexError):
            continue
    return result


def process_start(pid):
    try:
        fields = (Path('/proc') / str(pid) / 'stat').read_text().rsplit(')', 1)[1].split()
        return int(fields[19])
    except (OSError, ValueError, IndexError):
        return None


def signal_identity(pid, start, signum):
    """Pin an observed PID with pidfd when supported; never trust a PID alone."""
    descriptor = None
    try:
        if hasattr(os, 'pidfd_open') and hasattr(signal, 'pidfd_send_signal'):
            try:
                descriptor = os.pidfd_open(pid)
            except OSError as exc:
                # An unavailable pidfd API is different from an exited PID.
                if exc.errno not in {38, 22}:  # ENOSYS/EINVAL on older kernels.
                    return False
        if start is None or process_start(pid) != start:
            return False
        if descriptor is not None:
            signal.pidfd_send_signal(descriptor, signum)
        else:
            os.kill(pid, signum)
        return True
    except (ProcessLookupError, PermissionError):
        return False
    finally:
        if descriptor is not None:
            os.close(descriptor)


def uid_task_count():
    """RLIMIT_NPROC counts all host-UID threads, including browsers and Ollama."""
    uid, count = os.getuid(), 0
    for path in Path('/proc').iterdir():
        if not path.name.isdecimal():
            continue
        try:
            values = {}
            for line in (path / 'status').read_text().splitlines():
                key, _, value = line.partition(':')
                if key in {'Uid', 'Threads'}:
                    values[key] = value.split()
            if int(values['Uid'][0]) == uid:
                count += int(values['Threads'][0])
        except (OSError, ValueError, KeyError, IndexError):
            continue
    if count < 1:
        raise ValueError('No se pudo medir el uso de procesos del usuario; no se inicia la prueba.')
    return count


def effective_limits(requested):
    if requested is None:
        return None
    if not isinstance(requested, dict) or set(requested) != set(DEFAULT_LIMITS) or any(
            type(value) is not int or value < 1 for value in requested.values()):
        raise ValueError('Límites de ejecución incompletos o inválidos.')
    result = dict(requested)
    # Keep room for this task even when the user already owns >256 threads.
    # The task's own process quota remains result['processes'], sampled below.
    result['user_processes'] = max(result['user_processes'], uid_task_count() + result['processes'] + 16)
    inherited = resource.getrlimit(resource.RLIMIT_NPROC)[1]
    if inherited != resource.RLIM_INFINITY:
        result['user_processes'] = min(result['user_processes'], inherited)
    return result


class TreeBudget:
    def __init__(self, pid, limits):
        self.pid, self.limits = pid, limits
        self.known = {}
        self.total_cpu_ticks = 0
        self.peak_rss = 0
        self.peak_processes = 0
        self.observe()

    def observe(self):
        table = process_table()
        if not self.known and self.pid in table:
            self.known[self.pid] = table[self.pid]['start']
        active = {pid for pid, start in self.known.items() if pid in table and table[pid]['start'] == start}
        while True:
            additions = {pid for pid, item in table.items() if item['parent'] in active and pid not in active}
            if not additions:
                break
            for pid in additions:
                self.known[pid] = table[pid]['start']
            active.update(additions)
        live = [table[pid] for pid in active if table[pid]['state'] not in {'Z', 'X'}]
        # Reaped descendants transfer CPU time to the reaper's child counters.
        # Counting those counters avoids losing short-lived workers between
        # samples without double-counting an already reaped historical PID.
        current_cpu = sum(table[pid]['cpu'] + table[pid].get('child_cpu', 0) for pid in active)
        self.total_cpu_ticks = max(self.total_cpu_ticks, current_cpu)
        resident = sum(item['rss'] for item in live)
        self.peak_rss = max(self.peak_rss, resident)
        self.peak_processes = max(self.peak_processes, len(live))
        if resident > self.limits['resident_bytes']:
            return f"Prueba detenida: el conjunto de procesos superó {self.limits['resident_bytes'] // 1024**2} MiB de memoria residente."
        if len(live) > self.limits['processes']:
            return 'Prueba detenida: demasiados procesos descendientes.'
        if self.total_cpu_ticks / os.sysconf('SC_CLK_TCK') > self.limits['cpu_seconds']:
            return 'Prueba detenida: se agotó el presupuesto de CPU.'
        return None

    def terminate(self):
        """Last-resort cleanup; ordinary cleanup belongs to the live subreaper."""
        try:
            self.observe()
            for pid, start in reversed(list(self.known.items())):
                signal_identity(pid, start, signal.SIGKILL)
        except OSError:
            pass


def apply_limits(limits):
    for kind, amount in [(resource.RLIMIT_AS, limits['address_space_bytes']),
                         (resource.RLIMIT_CPU, limits['cpu_seconds']),
                         (resource.RLIMIT_NPROC, limits['user_processes']),
                         (resource.RLIMIT_FSIZE, limits['file_bytes']),
                         (resource.RLIMIT_NOFILE, limits['open_files']), (resource.RLIMIT_CORE, 0)]:
        _, inherited = resource.getrlimit(kind)
        amount = min(amount, inherited) if inherited != resource.RLIM_INFINITY else amount
        resource.setrlimit(kind, (amount, amount))


def _become_subreaper():
    library = ctypes.CDLL(None, use_errno=True)
    library.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    library.prctl.restype = ctypes.c_int
    if library.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), 'No se pudo activar la supervisión de descendientes.')
    if library.prctl(1, signal.SIGTERM, 0, 0, 0) != 0:  # PR_SET_PDEATHSIG
        raise OSError(ctypes.get_errno(), 'No se pudo activar el cierre al terminar el servidor.')


def _direct_children():
    value = Path('/proc/self/task') / str(os.getpid()) / 'children'
    try:
        return [int(item) for item in value.read_text().split()]
    except FileNotFoundError:
        # Some Linux builds omit CONFIG_CHECKPOINT_RESTORE's children file.
        # The subreaper remains alive, so adopted children still have this PPID
        # and cannot disappear into PID 1 between these census operations.
        return [pid for pid, item in process_table().items() if item['parent'] == os.getpid()]


def _reap_children(main_pid, main_status):
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return main_status, False
        if pid == 0:
            return main_status, True
        if pid == main_pid:
            main_status = status


def _cleanup_children(main_pid, main_status):
    deadline = time.monotonic() + CLEANUP_SECONDS
    while True:
        main_status, pending = _reap_children(main_pid, main_status)
        if not pending:
            return main_status, True
        # A direct child cannot have its PID reused before this single-threaded
        # reaper calls waitpid. pidfd additionally pins the signal target.
        for pid in _direct_children():
            signal_identity(pid, process_start(pid), signal.SIGKILL)
        if time.monotonic() >= deadline:
            return main_status, False
        time.sleep(.01)


def supervise(command, limits):
    """Keep an owning ancestor alive until all its children have been reaped."""
    stopped = False
    def stopping(_signum, _frame):
        nonlocal stopped
        stopped = True
    signal.signal(signal.SIGTERM, stopping)
    signal.signal(signal.SIGINT, stopping)
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    expected_parent = int(os.environ.get('STUDIO_LIMIT_PARENT_PID', os.getppid()))
    _become_subreaper()
    if os.getppid() != expected_parent or stopped:
        return 125
    pid = os.fork()  # This fresh launcher has one thread; never fork the HTTP server.
    if pid == 0:
        try:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            os.environ.pop('STUDIO_LIMIT_PARENT_PID', None)
            if limits:
                apply_limits(limits)
            os.execvpe(command[0], command, os.environ)
        except BaseException as exc:
            with_exception = ('No se pudo preparar la ejecución limitada: ' + str(exc) + '\n').encode('utf-8', 'replace')
            try:
                os.write(2, with_exception[:4000])
            finally:
                os._exit(125)
    main_status = None
    try:
        while main_status is None and not stopped:
            main_status, _ = _reap_children(pid, main_status)
            if main_status is None:
                time.sleep(.01)
    finally:
        main_status, clean = _cleanup_children(pid, main_status)
    if not clean:
        print('No se pudo confirmar el cierre de todos los procesos de la prueba.', file=sys.stderr)
        return 125
    if stopped:
        return 143
    if main_status is None:
        return 125
    result = os.waitstatus_to_exitcode(main_status)
    return result if result >= 0 else 128 - result


def main():
    try:
        limits = json.loads(sys.argv[1])
        command = sys.argv[2:]
        if not command or limits is not None and (not isinstance(limits, dict) or set(limits) != set(DEFAULT_LIMITS) or any(type(value) is not int or value < 1 for value in limits.values())):
            raise ValueError('Límites de ejecución incompletos.')
        return supervise(command, limits)
    except (OSError, ValueError, IndexError) as exc:
        print('No se pudo preparar la ejecución limitada: ' + str(exc), file=sys.stderr)
        return 125


if __name__ == '__main__':
    raise SystemExit(main())

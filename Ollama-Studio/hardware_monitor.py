"""Bounded Linux host metrics, independent of Ollama and third-party packages.

RAM/swap describe the entire machine, not an Ollama process. CPU usage is the
change in the aggregate /proc/stat counters; the first sample has no percentage.
GPU memory stays in MiB for the existing UI contract; RAM/swap are bytes.
Unavailable values are None so a missing measurement never becomes a fake zero.
"""
from __future__ import annotations

import copy
import csv
import io
import math
import os
import platform
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time


from engine_profile import NVIDIA_UUID
from linux_telemetry import DiskMonitor, memory_pressure, process_usage

PROC_LIMIT = 2 * 1024 * 1024
GPU_OUTPUT_LIMIT = 1024 * 1024
GPU_QUERY = ('index,uuid,name,memory.total,memory.used,memory.free,'
             'utilization.gpu,temperature.gpu,driver_version,pci.bus_id')
NVIDIA_EXTRAS = ('power.draw', 'clocks.current.graphics', 'clocks.current.memory', 'fan.speed',
                 'pcie.link.gen.current', 'pcie.link.gen.max', 'pcie.link.width.current',
                 'pcie.link.width.max', 'compute_cap')
EXTRA_KEYS = ('watts', 'core_mhz', 'memory_mhz', 'fan_percent', 'pcie_generation',
              'pcie_max_generation', 'pcie_width', 'pcie_max_width', 'compute_capability')
SYSFS_LIMIT = 4096
MAX_GPUS = 64
VENDORS = {'1002': 'AMD', '8086': 'Intel', '10de': 'NVIDIA'}
GPU_METRICS = ('total', 'used', 'free', 'util', 'temp')


def _number(value, *, minimum=0, maximum=None):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number) or number < minimum or (maximum is not None and number > maximum):
        return None
    return int(number) if number.is_integer() else number


def _cpu_counters(text):
    """Return aggregate (total, idle+iowait) without double-counting guests."""
    counters = None
    cores = 0
    for line in text.splitlines():
        fields = line.split()
        if not fields:
            continue
        if fields[0] == 'cpu':
            if len(fields) < 5:
                raise ValueError('La línea cpu de /proc/stat está incompleta.')
            try:
                values = [int(value) for value in fields[1:9]]
            except ValueError:
                raise ValueError('Los contadores de CPU no son válidos.') from None
            if any(value < 0 for value in values):
                raise ValueError('Los contadores de CPU no son válidos.')
            # guest and guest_nice, if present, are already counted in user/nice.
            counters = (sum(values), values[3] + (values[4] if len(values) > 4 else 0))
        elif re.fullmatch(r'cpu\d+', fields[0]):
            cores += 1
    if counters is None:
        raise ValueError('No se encontró el contador global de CPU.')
    return counters, cores


def _memory(text):
    info = {}
    for line in text.splitlines():
        match = re.fullmatch(r'([A-Za-z_()]+):\s*(\d+)\s+kB\s*', line)
        if match:
            info[match.group(1)] = int(match.group(2)) * 1024
    total = info.get('MemTotal')
    available = info.get('MemAvailable')
    ram = {'total': total, 'available': available, 'used': None, 'percent': None, 'free': info.get('MemFree')}
    if 'Cached' in info and 'SReclaimable' in info and 'Shmem' in info:
        ram['reclaimable_cache'] = max(0, info['Cached'] + info['SReclaimable'] - info['Shmem'])
    if total is not None and total > 0 and available is not None and 0 <= available <= total:
        ram['used'] = total - available
        ram['percent'] = round(ram['used'] / total * 100, 1)
    else:
        if available is not None and (not total or available > total):
            ram['available'] = None
        ram['error'] = 'No se pudo medir RAM con MemTotal y MemAvailable; no se toma la caché como memoria ocupada.'
    swap_total = info.get('SwapTotal')
    swap_free = info.get('SwapFree')
    swap_used = None
    if swap_total is not None and swap_free is not None and 0 <= swap_free <= swap_total:
        swap_used = swap_total - swap_free
    swap = {'total': swap_total, 'used': swap_used}
    if swap_used is None:
        swap['error'] = 'No hay una medición válida de SwapTotal y SwapFree.'
    return ram, swap


def _label(value):
    value = re.sub(r'[\x00-\x1f\x7f]', '', str(value)).strip()
    if value.casefold().strip('[] ') in {'n/a', 'not supported', 'not available', 'unknown error', ''}:
        return None
    return value[:200]


def _pci_bus(value):
    """Normalize NVIDIA's eight-digit PCI domain and lspci's four-digit one."""
    match = re.fullmatch(r'([0-9a-f]{4,8}):([0-9a-f]{2}):([0-9a-f]{2})\.([0-7])', str(value).strip(), re.I)
    if not match:
        return None
    domain, bus, device, function = match.groups()
    return f'{int(domain, 16):04x}:{bus.lower()}:{device.lower()}.{function}'


def _hex_id(value):
    match = re.fullmatch(r'(?:0x)?([0-9a-f]{4})', str(value).strip(), re.I)
    return match.group(1).lower() if match else None


def _telemetry(gpu):
    """Identification and measurement are distinct; zero is a valid reading."""
    gpu['identified'] = True
    gpu['metrics_available'] = [field for field in GPU_METRICS if gpu.get(field) is not None]
    count = len(gpu['metrics_available'])
    gpu['measurement_status'] = 'measured' if count == len(GPU_METRICS) else ('partial' if count else 'unknown')
    return gpu


def _empty_gpu(vendor_id, device_id=None):
    vendor = VENDORS.get(vendor_id, 'PCI')
    identity = ':'.join(part for part in (vendor_id, device_id) if part)
    gpu = {'name': f'GPU {vendor}' + (f' [{identity}]' if identity else ''),
           'vendor': vendor, 'vendor_id': vendor_id, 'device_id': device_id,
           'total': None, 'used': None, 'free': None, 'util': None, 'temp': None,
           'source': 'sysfs', 'memory_type': 'shared_or_unknown' if vendor == 'Intel' else 'unknown'}
    if vendor == 'Intel':
        gpu['memory_note'] = ('Puede utilizar memoria compartida o tener memoria dedicada no expuesta por este controlador. '
                              'La RAM del sistema no se cuenta como VRAM.')
    return gpu


def _gpu_rows(text):
    if len(text) > GPU_OUTPUT_LIMIT:
        return [], 'La salida de nvidia-smi excedió el límite de lectura.'
    gpus, bad_rows = [], 0
    try:
        reader = csv.reader(io.StringIO(text), skipinitialspace=True, strict=True)
        for values in reader:
            if not values or all(not value.strip() for value in values):
                continue
            if len(values) not in (9, 10, 10 + len(NVIDIA_EXTRAS)):
                bad_rows += 1
                continue
            fields = [value.strip() for value in values]
            index, uuid, name, total, used, free, util, temp, driver = fields[:9]
            index = _number(index)
            if index is not None and not isinstance(index, int):
                index = None
            total, used, free = _number(total), _number(used), _number(free)
            total = total if total and total > 0 else None
            if total is not None:
                used = used if used is None or used <= total else None
                free = free if free is None or free <= total else None
            gpu = {'name': _label(name) or ('GPU NVIDIA ' + str(index) if index is not None else 'GPU NVIDIA'),
                   'total': total, 'used': used, 'free': free,
                   'util': _number(util, maximum=100), 'temp': _number(temp, maximum=200),
                   'vendor': 'NVIDIA', 'vendor_id': '10de', 'source': 'nvidia-smi',
                   'memory_type': 'reported_vram' if total is not None else 'unknown'}
            if index is not None:
                gpu['index'] = index
            if _label(uuid):
                gpu['uuid'] = _label(uuid)
            if _label(driver):
                gpu['driver'] = _label(driver)
                gpu['driver_version'] = _label(driver)
            if len(fields) >= 10 and _pci_bus(fields[9]):
                gpu['pci_bus_id'] = _pci_bus(fields[9])
            for key, value in zip(EXTRA_KEYS, fields[10:]):
                gpu[key] = _number(value, maximum=100 if key == 'fan_percent' else None)
            gpus.append(_telemetry(gpu))
            if len(gpus) >= MAX_GPUS:
                break
    except csv.Error:
        bad_rows += 1
    if bad_rows:
        return gpus, 'nvidia-smi devolvió filas que no se pudieron interpretar; se muestran las mediciones válidas.'
    if not gpus:
        return [], 'nvidia-smi no informó ninguna GPU NVIDIA.'
    return gpus, None


class HardwareMonitor:
    """One shared monitor per server; sample() returns an independent snapshot.

    The cache avoids duplicate subprocesses from simultaneous requests. A poll
    after cache_seconds obtains the next CPU delta; no background sleep/thread
    is needed. nvidia-smi is limited to three seconds; optional local lspci
    identification takes at most two seconds and is cached for one minute.
    sysfs is read-only. No RAM or graphics aperture is counted as GPU VRAM.
    Constructor dependencies are injectable for deterministic fixture tests.
    """

    def __init__(self, proc_root='/proc', *, drm_root='/sys/class/drm', cache_seconds=2.0,
                 run_command=None, locate_command=None, clock=None, monotonic=None,
                 sys_root=None, targets=None, ownership=None, identity=None):
        self.proc_root = Path(proc_root)
        self.drm_root = Path(drm_root)
        self.sys_root = Path(sys_root or ('/sys' if self.proc_root == Path('/proc') else self.proc_root.parent/'sys'))
        self.disks = DiskMonitor(self.proc_root, self.sys_root, targets or {})
        self.ownership, self.identity = ownership, identity
        self._extended_query = True
        self._per_cpu = {}
        self._cpu_metadata = None
        cache = _number(cache_seconds, maximum=60)
        if cache is None:
            raise ValueError('cache_seconds debe estar entre 0 y 60 segundos.')
        self.cache_seconds = cache
        self._run_command = run_command or subprocess.run
        self._locate_command = locate_command or shutil.which
        self._clock = clock or time.time
        self._monotonic = monotonic or time.monotonic
        self._lock = threading.Lock()
        self._cached = None
        self._cached_at = None
        self._previous_cpu = None
        self._cpu_name = None
        self._pci_cache = None
        self._pci_cached_at = None

    def _read(self, name):
        with (self.proc_root / name).open('rb') as source:
            data = source.read(PROC_LIMIT + 1)
        if len(data) > PROC_LIMIT:
            raise ValueError('La lectura de /proc superó el límite permitido.')
        return data.decode('utf-8', errors='replace')

    def _cpu(self):
        result = {'percent': None, 'cores': os.cpu_count() or 1,
                  'load1': None, 'load5': None, 'load15': None}
        try:
            # Load average counts tasks; it is not a percentage of CPU usage.
            fields = self._read('loadavg').split()
            if len(fields) >= 3:
                for field, value in zip(('load1', 'load5', 'load15'), fields[:3]):
                    result[field] = _number(value)
        except (OSError, ValueError):
            pass
        try:
            stat_text = self._read('stat')
            counters, cores = _cpu_counters(stat_text)
            result['logical_cores'] = cores or result['cores']
            next_cpu = {}
            result['per_cpu'] = []
            for line in stat_text.splitlines():
                fields = line.split()
                if not fields or not re.fullmatch(r'cpu\d+', fields[0]) or len(next_cpu) >= 512:
                    continue
                cpu = int(fields[0][3:])
                try:
                    series, _ = _cpu_counters(line.replace(fields[0], 'cpu', 1))
                except ValueError:
                    continue
                previous = self._per_cpu.get(cpu)
                delta = series[0] - previous[0] if previous else 0
                idle = series[1] - previous[1] if previous else 0
                percent = round((delta-idle)/delta*100, 1) if delta > 0 and 0 <= idle <= delta else None
                result['per_cpu'].append({'cpu': cpu, 'percent': percent})
                next_cpu[cpu] = series
            self._per_cpu = next_cpu
            if cores:
                result['cores'] = cores
            if self._previous_cpu is not None:
                delta_total = counters[0] - self._previous_cpu[0]
                delta_idle = counters[1] - self._previous_cpu[1]
                if delta_total > 0 and 0 <= delta_idle <= delta_total:
                    result['percent'] = round((delta_total - delta_idle) / delta_total * 100, 1)
            self._previous_cpu = counters
        except (OSError, ValueError) as exc:
            self._previous_cpu = None
            result['error'] = 'No se pudo leer la CPU desde /proc/stat: ' + str(exc)[:200]
        if self._cpu_metadata is None:
            metadata, physical = {'architecture': platform.machine()}, set()
            try:
                for stanza in self._read('cpuinfo').split('\n\n')[:512]:
                    values = {key.strip(): value.strip() for line in stanza.splitlines()
                              if (parts := line.partition(':'))[1] for key, _, value in [parts]}
                    if values.get('physical id') is not None and values.get('core id') is not None:
                        physical.add((values['physical id'], values['core id']))
                    for field, keys in (('name', ('model name', 'Hardware', 'Processor')),
                                        ('vendor', ('vendor_id', 'CPU implementer'))):
                        for key in keys:
                            if values.get(key) and not metadata.get(field):
                                metadata[field] = _label(values[key])
            except (OSError, ValueError):
                pass
            self._cpu_metadata = {**metadata, 'physical_cores': len(physical) or None}
        result.update(self._cpu_metadata)
        current, maximum = [], []
        for cpu in self._entries(self.sys_root/'devices/system/cpu', r'cpu\d+', limit=64):
            frequency = cpu/'cpufreq'
            reading = _number(self._sys_read(frequency/'scaling_cur_freq'))
            cap = _number(self._sys_read(frequency/'cpuinfo_max_freq'))
            if reading is not None:
                current.append(reading)
            if cap is not None:
                maximum.append(cap)
        result.update(current_mhz=round(sum(current)/len(current)/1000, 1) if current else None,
                      maximum_mhz=max(maximum)/1000 if maximum else None, temperature=None)
        for sensor in self._entries(self.sys_root/'class/hwmon', r'hwmon\d+', limit=24):
            name = self._sys_read(sensor/'name')
            if name not in {'coretemp', 'k10temp', 'zenpower', 'cpu_thermal', 'x86_pkg_temp'}:
                continue
            raw = _number(self._sys_read(sensor/'temp1_input'), minimum=-100000, maximum=200000)
            if raw is not None:
                result['temperature'] = raw/1000
                result['temperature_sensor'] = self._sys_read(sensor/'temp1_label') or name
                break
        return result

    def _nvidia_gpus(self):
        try:
            executable = self._locate_command('nvidia-smi')
            if not executable:
                return [], 'nvidia-smi no está disponible; la aplicación puede seguir funcionando.'
            query = GPU_QUERY + ',' + ','.join(NVIDIA_EXTRAS) if self._extended_query else GPU_QUERY
            completed = self._nvidia_query(executable, '--query-gpu=' + query)
            if completed.returncode != 0 and self._extended_query and 'field' in (completed.stderr or '').lower():
                self._extended_query = False
                completed = self._nvidia_query(executable, '--query-gpu=' + GPU_QUERY)
            if completed.returncode != 0:
                detail = _label(completed.stderr or '') or 'sin detalle del controlador'
                return [], 'nvidia-smi no pudo consultar la GPU: ' + detail
            if not isinstance(completed.stdout, str):
                return [], 'nvidia-smi no devolvió una respuesta de texto válida.'
            return _gpu_rows(completed.stdout)
        except subprocess.TimeoutExpired:
            return [], 'La consulta de GPU superó 3 segundos; se intentará de nuevo en la próxima muestra.'
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return [], 'No se pudo consultar la GPU: ' + (_label(exc) or 'error del sistema')

    def _nvidia_query(self, executable, query):
        return self._run_command([executable, query, '--format=csv,noheader,nounits'],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 encoding='utf-8', errors='replace', timeout=3, check=False)

    def _attribute(self, gpus, ownership):
        if not self.identity or not ownership:
            return []
        records = ownership.get('processes', [])
        actual = {row['pid']: row for row in process_usage(records, self.identity, self.proc_root)}
        if not any(gpu.get('source') == 'nvidia-smi' for gpu in gpus):
            return list(actual.values())
        engine = {entry['identity']['pid']: entry['identity'] for entry in ownership.get('engine', [])}
        runners = {entry['identity']['pid']: entry['identity'] for entry in ownership.get('runners', [])}
        executable = self._locate_command('nvidia-smi')
        try:
            result = self._nvidia_query(executable, '--query-compute-apps=gpu_uuid,pid,used_gpu_memory')
            if result.returncode or not isinstance(result.stdout, str) or len(result.stdout) > GPU_OUTPUT_LIMIT:
                return list(actual.values())
            observed = {}
            for row in csv.reader(io.StringIO(result.stdout), skipinitialspace=True):
                if len(row) != 3 or not NVIDIA_UUID.fullmatch(row[0].strip()):
                    continue
                card = row[0].strip().lower()
                pid = _number(row[1])
                if type(pid) is not int or pid < 1:
                    continue
                entries = observed.setdefault(card, {})
                entries[pid] = _number(row[2])
            for gpu in gpus:
                if gpu.get('source') != 'nvidia-smi' or not gpu.get('uuid'):
                    continue
                entries = observed.get(gpu['uuid'].lower(), {})
                owned = [{'pid': pid, 'start_ticks': runners[pid]['start_ticks'], 'vram_mib': used}
                         for pid, used in entries.items() if pid in runners and self.identity(runners[pid])]
                gpu['attribution'] = {'source': 'nvidia-smi compute-apps', 'processes': owned,
                                      'other_compute_processes': sum(pid not in engine for pid in entries),
                                      'own_vram_mib': sum(row['vram_mib'] for row in owned) if owned and
                                      all(row['vram_mib'] is not None for row in owned) else None,
                                      'compute_activity': None}
        except (OSError, ValueError, csv.Error, subprocess.SubprocessError, TypeError):
            pass
        return list(actual.values())

    @staticmethod
    def _sys_read(path):
        try:
            with path.open('rb') as source:
                data = source.read(SYSFS_LIMIT + 1)
            if len(data) > SYSFS_LIMIT:
                return None
            return data.decode('utf-8', errors='replace').strip()
        except (OSError, ValueError):
            return None

    @staticmethod
    def _entries(path, pattern, limit=MAX_GPUS):
        """Bound enumeration and ignore DRM connectors and render-node aliases."""
        entries = []
        try:
            with os.scandir(path) as iterator:
                for count, entry in enumerate(iterator):
                    if count >= 1024:
                        break
                    if re.fullmatch(pattern, entry.name):
                        entries.append(Path(entry.path))
                        if len(entries) >= limit:
                            break
        except OSError:
            pass
        return sorted(entries, key=lambda path: path.name)

    def _pci_catalog(self):
        now = self._monotonic()
        if self._pci_cache is not None and self._pci_cached_at is not None and 0 <= now - self._pci_cached_at < 60:
            return self._pci_cache
        catalog = {}
        try:
            executable = self._locate_command('lspci')
            if executable:
                # No -q/-Q: names come only from the locally installed PCI IDs.
                completed = self._run_command(
                    [executable, '-D', '-nn'], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding='utf-8', errors='replace', timeout=2, check=False)
                if completed.returncode == 0 and isinstance(completed.stdout, str) and len(completed.stdout) <= GPU_OUTPUT_LIMIT:
                    for line in completed.stdout.splitlines():
                        match = re.match(r'^([0-9a-f:.]+)\s+[^\n]*?\[03[0-9a-f]{2}\]:\s+(.+)$', line, re.I)
                        if not match:
                            continue
                        bus = _pci_bus(match.group(1))
                        identity = re.search(r'\[([0-9a-f]{4}):([0-9a-f]{4})\](?:\s|$)', match.group(2), re.I)
                        if not bus or not identity:
                            continue
                        vendor_id, device_id = [part.lower() for part in identity.groups()]
                        gpu = _empty_gpu(vendor_id, device_id)
                        gpu.update({'pci_bus_id': bus, 'source': 'pci'})
                        name = _label(match.group(2)[:identity.start()].strip())
                        if name:
                            gpu['name'] = name
                        catalog[bus] = gpu
                        if len(catalog) >= MAX_GPUS:
                            break
        except (OSError, ValueError, subprocess.SubprocessError):
            # Naming is optional; sysfs IDs still provide honest identification.
            pass
        self._pci_cache = catalog
        self._pci_cached_at = self._monotonic()
        return catalog

    def _drm_gpus(self, catalog):
        output, seen = [], set()
        for card in self._entries(self.drm_root, r'card\d+'):
            device = card / 'device'
            vendor_id = _hex_id(self._sys_read(device / 'vendor'))
            if vendor_id is None:
                continue
            device_id = _hex_id(self._sys_read(device / 'device'))
            uevent = {}
            for line in (self._sys_read(device / 'uevent') or '').splitlines():
                key, separator, value = line.partition('=')
                if separator:
                    uevent[key] = value
            try:
                real_device = device.resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            bus = _pci_bus(uevent.get('PCI_SLOT_NAME')) or _pci_bus(real_device.name)
            identity = bus or str(real_device)
            if identity in seen:
                continue
            seen.add(identity)
            gpu = _empty_gpu(vendor_id, device_id)
            gpu.update({'drm_card': card.name, 'index': int(card.name[4:])})
            if bus:
                gpu['pci_bus_id'] = bus
                if bus in catalog:
                    gpu['name'] = catalog[bus]['name']
            driver = _label(uevent.get('DRIVER', ''))
            try:
                if (device / 'driver').is_symlink():
                    driver = _label((device / 'driver').resolve(strict=True).name) or driver
            except (OSError, RuntimeError):
                pass
            if driver:
                gpu['driver'] = gpu['kernel_driver'] = driver
            if vendor_id == '1002':
                # Linux amdgpu reports these counters in bytes. GTT, visible
                # apertures and system RAM are deliberately not substituted.
                total = _number(self._sys_read(device / 'mem_info_vram_total'))
                used = _number(self._sys_read(device / 'mem_info_vram_used'))
                free = _number(self._sys_read(device / 'mem_info_vram_free'))
                if total is not None and total > 0:
                    gpu['total'] = total / (1024 ** 2)
                    gpu['memory_type'] = 'reported_vram'
                    if used is not None and used <= total:
                        gpu['used'] = used / (1024 ** 2)
                    if free is not None and free <= total:
                        gpu['free'] = free / (1024 ** 2)
                    elif free is None and gpu['used'] is not None:
                        gpu['free'] = (total - used) / (1024 ** 2)
                        gpu['free_derived'] = True
                gpu['util'] = _number(self._sys_read(device / 'gpu_busy_percent'), maximum=100)
            # The hwmon directory belongs to this GPU, not the CPU/global tree.
            for hwmon in self._entries(device / 'hwmon', r'hwmon\d+', limit=8):
                sensor = _number(self._sys_read(hwmon / 'temp1_input'), minimum=-100000, maximum=200000)
                if sensor is not None:
                    gpu['temp'] = sensor / 1000
                    break
            output.append(_telemetry(gpu))
        return output

    def _gpus(self):
        gpus, nvidia_error = self._nvidia_gpus()
        catalog = self._pci_catalog()
        fallback = self._drm_gpus(catalog)
        seen_fallback = {gpu.get('pci_bus_id') for gpu in fallback}
        fallback.extend(copy.deepcopy(gpu) for bus, gpu in catalog.items() if bus not in seen_fallback)
        by_bus = {gpu['pci_bus_id']: gpu for gpu in gpus if gpu.get('pci_bus_id')}
        nvidia_without_bus = any(not gpu.get('pci_bus_id') for gpu in gpus)
        for gpu in fallback:
            bus = gpu.get('pci_bus_id')
            if bus and bus in by_bus:
                # Keep nvidia-smi measurements/version; enrich identification.
                original = by_bus[bus]
                for field in ('device_id', 'kernel_driver', 'drm_card'):
                    if gpu.get(field) is not None:
                        original[field] = gpu[field]
                continue
            if gpu.get('vendor') == 'NVIDIA' and nvidia_without_bus:
                # Legacy nine-column fixtures/outputs have no join key. Avoid
                # presenting the same NVIDIA hardware twice under two names.
                continue
            if len(gpus) >= MAX_GPUS:
                break
            gpus.append(_telemetry(gpu))
            if bus:
                by_bus[bus] = gpu
        if gpus:
            if nvidia_error and any(gpu.get('vendor') == 'NVIDIA' for gpu in gpus):
                return gpus, nvidia_error
            return gpus, None
        message = 'No se identificó una GPU mediante nvidia-smi, DRM o PCI; las métricas no están disponibles.'
        return [], message + (' ' + nvidia_error if nvidia_error else '')

    def invalidate(self):
        with self._lock:
            self._cached = None
            self._cached_at = None

    def active_processes(self):
        """Actualiza la atribución sin repetir consultas de sensores y discos."""
        with self._lock:
            inventory = (self._cached or {}).get('gpus', [])
            gpus = [{key: card[key] for key in ('id', 'name', 'uuid', 'source') if key in card}
                    for card in inventory]
            ownership = self.ownership() if self.ownership else None
            processes = self._attribute(gpus, ownership)
            return {'gpus': gpus, 'processes': processes, 'sampled_at': self._clock()}

    def sample(self, interval=None):
        cache = self.cache_seconds if interval is None else max(1, min(5, interval))
        with self._lock:
            now = self._monotonic()
            if self._cached is not None and self._cached_at is not None and 0 <= now - self._cached_at < cache:
                return copy.deepcopy(self._cached)
            cpu = self._cpu()
            try:
                ram, swap = _memory(self._read('meminfo'))
            except (OSError, ValueError) as exc:
                error = 'No se pudo leer la memoria desde /proc/meminfo: ' + str(exc)[:200]
                ram = {'total': None, 'available': None, 'used': None, 'percent': None, 'error': error}
                swap = {'total': None, 'used': None, 'error': error}
            gpus, gpu_error = self._gpus()
            ram['pressure_avg10'] = memory_pressure(self._sys_read(self.proc_root/'pressure/memory') or '')
            ids = [gpu.get('uuid', '').lower() for gpu in gpus if gpu.get('uuid')]
            for gpu in gpus:
                uid = gpu.get('uuid', '')
                bus = gpu.get('pci_bus_id')
                gpu['id'] = uid if uid else 'pci:' + bus if bus else 'drm:' + str(gpu.get('drm_card', gpu.get('index', '?')))
                major = _number(str(gpu.get('driver_version', '')).split('.')[0])
                capability = gpu.get('compute_capability')
                cuda = bool(NVIDIA_UUID.fullmatch(uid) and ids.count(uid.lower()) == 1 and gpu.get('source') == 'nvidia-smi'
                            and (capability is None or capability >= 5) and (major is None or major >= 550)
                            and (capability is None or capability >= 6.3 or major is None or major >= 570))
                gpu['backend'] = 'cuda' if cuda else None
                gpu['selectable'] = cuda
                if bus:
                    device = self.sys_root/'bus/pci/devices'/bus
                    gpu['numa_node'] = _number(self._sys_read(device/'numa_node'))
                    try:
                        gpu['pci_topology'] = [part for part in device.resolve().parts if _pci_bus(part)]
                    except (OSError, RuntimeError):
                        gpu['pci_topology'] = []
                    for key, name in (('pcie_width','current_link_width'), ('pcie_max_width','max_link_width')):
                        if gpu.get(key) is None:
                            gpu[key] = _number(self._sys_read(device/name), maximum=64)
            ownership = self.ownership() if self.ownership else None
            processes = self._attribute(gpus, ownership)
            sample = {'cpu': cpu, 'ram': ram, 'swap': swap, 'gpus': gpus,
                      'storage': self.disks.sample(now), 'processes': processes,
                      'sampled_at': self._clock(),
                      'sampling': cpu['percent'] is None and self._previous_cpu is not None}
            if gpu_error:
                sample['gpu_error'] = gpu_error
            self._cached = sample
            self._cached_at = self._monotonic()
            return copy.deepcopy(sample)

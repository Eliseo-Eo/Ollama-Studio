"""Lecturas acotadas de Linux para discos y procesos propios."""
from __future__ import annotations

import os
from pathlib import Path
import re

BLOCK_TYPES = {'ext2', 'ext3', 'ext4', 'btrfs', 'xfs', 'f2fs', 'vfat', 'exfat', 'ntfs', 'ntfs3', 'zfs', 'overlay', 'tmpfs'}


def read_small(path, limit=64 * 1024):
    try:
        with Path(path).open('rb') as file:
            raw = file.read(limit + 1)
        if len(raw) <= limit:
            return raw.decode('utf-8', errors='replace')
    except OSError:
        pass
    return ''


def integer(token, minimum=0):
    try:
        number = int(token)
        return number if number >= minimum else None
    except (ValueError, TypeError):
        return None


def _octal(value):
    return re.sub(r'\\([0-7]{3})', lambda match: chr(int(match[1], 8)), value)


def _mounts(text):
    result = []
    for line in text.splitlines()[:2048]:
        left, sep, right = line.partition(' - ')
        fields, last = left.split(), right.split()
        if sep and len(fields) >= 6 and len(last) >= 2 and re.fullmatch(r'\d+:\d+', fields[2]):
            point = Path(_octal(fields[4]))
            if point.is_absolute():
                result.append((point, fields[2], last[0], _octal(last[1])))
    return result


def _diskstats(text):
    stats = {}
    for line in text.splitlines()[:1024]:
        row = line.split()
        if len(row) >= 14:
            values = tuple(integer(row[i]) for i in (3, 5, 7, 9, 12))
            if all(value is not None for value in values):
                stats[':'.join(row[:2])] = values
    return stats


def _rates(current, prior, interval):
    if current is None or prior is None or not interval or interval <= 0:
        return {}
    difference = [new - old for new, old in zip(current, prior)]
    if min(difference) < 0:
        return {}
    reads, sectors_read, writes, sectors_written, io_ms = difference
    return {'read_ops_s': round(reads / interval, 1), 'write_ops_s': round(writes / interval, 1),
            'read_bytes_s': round(sectors_read * 512 / interval), 'write_bytes_s': round(sectors_written * 512 / interval),
            'busy_percent': min(100, round(io_ms / interval / 10, 1))}


class DiskMonitor:
    def __init__(self, proc, sysfs, targets):
        self.proc, self.sysfs = proc, sysfs
        self.targets = {key: Path(path) for key, path in targets.items()}
        self.previous = {}, None

    def sample(self, now):
        mounts = _mounts(read_small(self.proc/'self/mountinfo', 512 * 1024))
        current = _diskstats(read_small(self.proc/'diskstats', 512 * 1024))
        previous, at = self.previous
        self.previous = current, now
        targets = {}
        for role, path in self.targets.items():
            best = max((mount for mount in mounts if path.is_relative_to(mount[0])),
                       key=lambda mount: len(mount[0].parts), default=None)
            if best:
                targets.setdefault(best[0:2], []).append(role)
        results = []
        seen = set()
        ordered = sorted(mounts, key=lambda mount: ((mount[0], mount[1]) not in targets, len(mount[0].parts)))
        for point, key, filesystem, name in ordered:
            if key in seen or ((point, key) not in targets and not name.startswith('/dev/')):
                continue
            seen.add(key)
            volume = {'id': key, 'name': Path(name).name[:100], 'filesystem': filesystem,
                      'roles': [role for (item, ident), roles in targets.items() if ident == key for role in roles],
                      'total': None, 'available': None, 'used': None, 'kind': None}
            if filesystem in BLOCK_TYPES or name.startswith('/dev/') and filesystem not in {'fuse.sshfs', 'nfs', 'cifs'}:
                try:
                    capacity = os.statvfs(point)
                    volume.update(total=capacity.f_blocks * capacity.f_frsize,
                                  available=capacity.f_bavail * capacity.f_frsize,
                                  used=(capacity.f_blocks - capacity.f_bfree) * capacity.f_frsize)
                except OSError:
                    pass
            device = self.sysfs/'dev/block'/key
            try:
                attached_devices = (device, device.resolve().parent)
            except (OSError, RuntimeError):
                attached_devices = (device,)
            for attached in attached_devices:
                rotating = read_small(attached/'queue/rotational', 128).strip()
                if rotating in {'1', '0'}:
                    volume['kind'] = 'rotacional' if rotating == '1' else 'no rotacional'
                    if attached.name.startswith('nvme') or volume['name'].startswith('nvme'):
                        volume['kind'] = 'NVMe'
                    break
            volume.update(_rates(current.get(key), previous.get(key), now-at if at is not None else None))
            results.append(volume)
            if len(results) >= 32:
                break
        return results


def memory_pressure(text):
    result = {}
    for line in text.splitlines()[:4]:
        fields = line.split()
        if fields and fields[0] in {'some', 'full'}:
            match = next((key[6:] for key in fields[1:] if key.startswith('avg10=')), None)
            if isinstance(match, str) and re.fullmatch(r'\d{1,3}(?:\.\d+)?', match) and float(match) <= 100:
                result[fields[0]] = float(match)
    return result


def _proc_values(root, keys, name):
    values = {}
    for line in read_small(root/name).splitlines():
        key, _, remaining = line.partition(':')
        parts = remaining.split()
        if key in keys and parts:
            value = integer(parts[0])
            if value is not None:
                values[key] = value * (1024 if parts[1:] == ['kB'] else 1)
    return values


def process_usage(records, identity, proc_root=Path('/proc')):
    output, seen = [], set()
    for entry in records[:48]:
        record = entry['identity']
        pid = record['pid']
        if pid in seen or not identity(record):
            continue
        seen.add(pid)
        path = proc_root/str(pid)
        mem = _proc_values(path, {'Rss', 'Pss', 'Shared_Clean', 'Shared_Dirty'}, 'smaps_rollup')
        rss = mem.get('Rss')
        if rss is None:
            rss = _proc_values(path, {'VmRSS'}, 'status').get('VmRSS')
        io = _proc_values(path, {'read_bytes', 'write_bytes'}, 'io')
        shared = None
        if 'Shared_Clean' in mem and 'Shared_Dirty' in mem:
            shared = mem['Shared_Clean'] + mem['Shared_Dirty']
        if identity(record):
            output.append({'pid': pid, 'start_ticks': record['start_ticks'], 'role': entry['role'],
                           'rss': rss, 'pss': mem.get('Pss'), 'shared_rss': shared,
                           'read_bytes': io.get('read_bytes'), 'write_bytes': io.get('write_bytes')})
    return output

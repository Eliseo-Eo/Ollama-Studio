#!/usr/bin/env python3
"""Informe local de hardware con identificadores de dispositivo seudonimizados."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hardware_monitor import HardwareMonitor
from installation_identity import read_installation
from portable_runtime import layout
from release_activation import installation_root, release_label


def report(root):
    read_installation(root)
    paths = layout(root, create=False)
    monitor = HardwareMonitor(targets={'studio': root, 'models': paths['models']}, cache_seconds=0)
    monitor.sample()
    time.sleep(.35)
    sample = monitor.sample()
    device_rows = []
    for gpu in sample['gpus']:
        identity = hashlib.sha256(gpu['id'].encode()).hexdigest()[:12]
        keep = ('name','vendor','pci_bus_id','driver_version','backend','selectable','total','used','free','util','temp',
                'watts','core_mhz','memory_mhz','fan_percent','pcie_generation','pcie_width','pcie_max_generation',
                'pcie_max_width','measurement_status')
        device_rows.append({'alias': identity, **{key: gpu.get(key) for key in keep}})
    storage = [{key: disk[key] for key in ('filesystem','roles','total','available','used','kind')} for disk in sample['storage']]
    return {'studio': release_label(paths['code']), 'timestamp': sample['sampled_at'], 'cpu': sample['cpu'],
            'memory': sample['ram'], 'swap': sample['swap'], 'storage': storage, 'gpus': device_rows,
            'mode': 'inventario de hardware', 'gpu_measurement': 'estado global durante la muestra'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=installation_root(ROOT), help='Raíz registrada que se va a medir.')
    args = parser.parse_args()
    try:
        root = args.root.resolve(strict=True)
        data = report(root)
        target = root/'.portable/data/benchmarks/diagnostico'
        os.umask(0o077)
        for parent in (target.parent, target):
            if parent.is_symlink():
                raise ValueError('La carpeta privada de diagnósticos es un enlace.')
            parent.mkdir(mode=0o700, exist_ok=True)
        stamp = time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6]
        with (target/(stamp+'.json')).open('x', encoding='utf-8') as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.write('\n')
        fields = list(data['gpus'][0]) if data['gpus'] else ['alias','name','vendor','measurement_status']
        with (target/(stamp+'.csv')).open('x', encoding='utf-8', newline='') as file:
            writer = csv.DictWriter(file, fields)
            writer.writeheader()
            for row in data['gpus']:
                writer.writerow({key: '\'' + value if isinstance(value,str) and value.startswith(('=','+','-','@')) else value
                                 for key,value in row.items()})
        print('Diagnóstico guardado en la carpeta privada de benchmarks de Studio.')
    except (OSError, ValueError) as exc:
        parser.exit(2, str(exc) + '\n')


if __name__ == '__main__':
    main()

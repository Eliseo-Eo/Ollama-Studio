"""Versioned internal contract for a future user-facing compute selector."""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess

DEVICE_FILTERS = ('CUDA_VISIBLE_DEVICES', 'HIP_VISIBLE_DEVICES', 'ROCR_VISIBLE_DEVICES',
                  'GPU_DEVICE_ORDINAL', 'GGML_VK_VISIBLE_DEVICES', 'ZE_AFFINITY_MASK')
NVIDIA_UUID = re.compile(r'GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z')


def engine_overrides(path):
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return {}
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 8192:
        raise ValueError('El perfil privado de cómputo no es un archivo válido.')
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or data.get('schema') != 1 or set(data) - {'schema','mode','devices'}:
        raise ValueError('No se reconoce el esquema de cómputo.')
    mode, devices = data.get('mode'), data.get('devices', [])
    if mode in ('auto','cpu') and devices == []:
        if mode == 'auto':
            return {}
        return {'CUDA_VISIBLE_DEVICES':'-1','ROCR_VISIBLE_DEVICES':'-1','HIP_VISIBLE_DEVICES':'-1','OLLAMA_VULKAN':'0'}
    if (mode != 'cuda' or not isinstance(devices, list) or not 0 < len(devices) <= 32
            or any(not isinstance(x, str) or not NVIDIA_UUID.fullmatch(x) for x in devices)
            or len({item.lower() for item in devices}) != len(devices)):
        raise ValueError('El perfil de GPU debe incluir UUID NVIDIA válidos y distintos.')
    return {'CUDA_VISIBLE_DEVICES':','.join(devices),'ROCR_VISIBLE_DEVICES':'-1',
            'HIP_VISIBLE_DEVICES':'-1','OLLAMA_VULKAN':'0'}



def apply_profile(environment, path):
    """Auto respects inherited compute filters. An explicit mode replaces runner filters."""
    overrides = engine_overrides(path)
    if overrides:
        for key in DEVICE_FILTERS:
            environment.pop(key, None)
        environment.update(overrides)
    return {
        'mode': 'auto' if not overrides else 'cpu' if overrides['CUDA_VISIBLE_DEVICES'] == '-1' else 'cuda',
        'source': 'environment' if not overrides else 'profile',
        'filters': {key: environment[key] for key in (*DEVICE_FILTERS,'OLLAMA_VULKAN') if key in environment},
    }


def validate_available(profile):
    if profile['mode'] != 'cuda':
        return
    requested = profile['filters']['CUDA_VISIBLE_DEVICES'].lower().split(',')
    try:
        command = subprocess.run(
            ['nvidia-smi','--query-gpu=uuid','--format=csv,noheader'],
            capture_output=True, text=True, check=True, timeout=4,
            env={'PATH':'/usr/bin:/bin', 'LC_ALL':'C'},
        )
        visible = {line.strip().lower() for line in command.stdout.splitlines() if NVIDIA_UUID.fullmatch(line.strip())}
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError('No se pudo comprobar el perfil NVIDIA con nvidia-smi. Revisa el perfil privado.') from exc
    if not set(requested) <= visible:
        raise ValueError('El perfil contiene una GPU NVIDIA que este equipo no muestra. Revisa el perfil privado.')

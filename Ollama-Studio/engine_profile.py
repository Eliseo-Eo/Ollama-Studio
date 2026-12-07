"""Versioned internal contract for a future user-facing compute selector."""
from __future__ import annotations

import json
from pathlib import Path
import re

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
            or len(set(devices)) != len(devices)):
        raise ValueError('El perfil de GPU debe incluir UUID NVIDIA válidos y distintos.')
    return {'CUDA_VISIBLE_DEVICES':','.join(devices),'ROCR_VISIBLE_DEVICES':'-1',
            'HIP_VISIBLE_DEVICES':'-1','OLLAMA_VULKAN':'0'}

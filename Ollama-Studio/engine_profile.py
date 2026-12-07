"""Estado persistente y validación de cómputo del motor privado."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess

DEVICE_FILTERS = ('CUDA_VISIBLE_DEVICES', 'HIP_VISIBLE_DEVICES', 'ROCR_VISIBLE_DEVICES',
                  'GPU_DEVICE_ORDINAL', 'GGML_VK_VISIBLE_DEVICES', 'ZE_AFFINITY_MASK',
                  'ONEAPI_DEVICE_SELECTOR', 'SYCL_DEVICE_FILTER')
NVIDIA_UUID = re.compile(r'GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z')
OPERATION = re.compile(r'[0-9a-f]{32}\Z')
CPU_FILTERS = {'CUDA_VISIBLE_DEVICES': '-1', 'HIP_VISIBLE_DEVICES': '-1', 'ROCR_VISIBLE_DEVICES': '-1',
               'GGML_VK_VISIBLE_DEVICES': '-1', 'ZE_AFFINITY_MASK': '-1', 'OLLAMA_VULKAN': '0',
               'OLLAMA_LLM_LIBRARY': 'cpu'}


def normalize_selection(value):
    if not isinstance(value, dict) or set(value) - {'mode', 'devices', 'spread'}:
        raise ValueError('El perfil solo admite el modo, UUID NVIDIA y la opción de reparto.')
    mode, devices, spread = value.get('mode'), value.get('devices', []), value.get('spread', False)
    if mode not in ('auto', 'cpu', 'cuda', 'all') or type(spread) is not bool or not isinstance(devices, list):
        raise ValueError('Selecciona un perfil de cómputo admitido.')
    if len(devices) > 32 or any(not isinstance(card, str) or not NVIDIA_UUID.fullmatch(card) for card in devices):
        raise ValueError('Selecciona hasta 32 UUID NVIDIA válidos.')
    normalized = ['GPU-' + card[4:].lower() for card in devices]
    if len(set(normalized)) != len(normalized) or bool(normalized) != (mode == 'cuda'):
        raise ValueError('Selecciona UUID distintos para el perfil NVIDIA individual o múltiple.')
    if spread and (mode not in ('all', 'cuda') or mode == 'cuda' and len(normalized) < 2):
        raise ValueError('El reparto experimental necesita al menos dos GPU.')
    return {'mode': mode, 'devices': normalized, 'spread': spread}


def _profile_bytes(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError('El perfil privado de cómputo no es un archivo válido.') from exc
    with os.fdopen(fd, 'rb') as stream:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_size > 8192:
            raise ValueError('El perfil privado de cómputo no es un archivo válido.')
        raw = stream.read(8193)
    if len(raw) > 8192:
        raise ValueError('El perfil privado de cómputo supera el límite.')
    return raw


def _digest(raw):
    return hashlib.sha256(raw).hexdigest() if raw is not None else None


def load_profile(path):
    path = Path(path)
    legacy = _profile_bytes(path)
    journal = _profile_bytes(path.with_name('engine-profile.state.json'))
    state = json.loads(journal) if journal is not None else None
    if isinstance(state, dict) and (state.get('projection_sha256') == _digest(legacy) or state.get('status') == 'applying'):
        value = {key: content for key, content in state.items() if key != 'projection_sha256'}
    else:
        value = json.loads(legacy) if legacy is not None else {'schema': 1, 'mode': 'auto'}
    if isinstance(value, dict) and type(value.get('schema')) is int and value['schema'] == 1:
        if set(value) - {'schema', 'mode', 'devices'} or value.get('mode') not in ('auto', 'cpu', 'cuda'):
            raise ValueError('No se reconoce el perfil de cómputo anterior.')
        return {'schema': 2, 'requested': normalize_selection({k: v for k, v in value.items() if k != 'schema'}),
                'applied': None, 'status': 'pending', 'operation': None, 'error': None}
    keys = {'schema', 'requested', 'applied', 'status', 'operation', 'error'}
    if (not isinstance(value, dict) or set(value) != keys or type(value['schema']) is not int or value['schema'] != 2
            or value['status'] not in ('pending', 'applying', 'applied', 'recovered', 'failed')
            or value['operation'] is not None and not OPERATION.fullmatch(str(value['operation']))
            or value['error'] is not None and (not isinstance(value['error'], str) or len(value['error']) > 500)):
        raise ValueError('No se reconoce el esquema de cómputo.')
    value['requested'] = normalize_selection(value['requested'])
    if value['applied'] is not None:
        value['applied'] = normalize_selection(value['applied'])
    return value



def save_profile(path, state, write_json, *, effective=None):
    """Registra la transacción y deja una proyección compatible con el arranque de RC3.

    Si un usuario edita la proyección, la huella invalida el estado normal anterior.
    Ante una escritura interrumpida manda el último perfil confirmado del diario.
    """
    path = Path(path)
    if effective is not None:
        mode = effective['mode']
        legacy = {'schema': 1, 'mode': 'cuda' if mode in ('all', 'cuda') else mode}
        if legacy['mode'] == 'cuda':
            legacy['devices'] = effective['permitted_gpu']
        write_json(path, legacy)
    digest = _digest(_profile_bytes(path))
    write_json(path.with_name('engine-profile.state.json'), {**state, 'projection_sha256': digest})

def nvidia_uuids():
    try:
        result = subprocess.run(['/usr/bin/nvidia-smi', '--query-gpu=uuid', '--format=csv,noheader'],
                                capture_output=True, text=True, check=True, timeout=3,
                                env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'})
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError('No se pudo comprobar qué GPU NVIDIA muestra el controlador.') from exc
    return sorted({'GPU-' + line[4:].lower() for line in (row.strip() for row in result.stdout.splitlines()[:64])
                   if NVIDIA_UUID.fullmatch(line)})


def permitted_nvidia(inventory, cuda_mask):
    if cuda_mask is None:
        return sorted(inventory), None
    tokens = cuda_mask.split(',') if cuda_mask else []
    if not tokens or tokens == ['-1']:
        return [], 'El entorno restringe el acceso a NVIDIA.'
    if any(not NVIDIA_UUID.fullmatch(token) for token in tokens):
        return [], 'El entorno usa un filtro CUDA por índice o parcial. Usa Automático para conservar su interpretación.'
    ids = {'GPU-' + token[4:].lower() for token in tokens}
    return sorted(ids & set(inventory)), 'Se respeta el filtro CUDA heredado.'


def effective_profile(environment, selection, *, discover=nvidia_uuids):
    selected = normalize_selection(selection)
    mode, requested = selected['mode'], selected['devices']
    inherited = [key for key in (*DEVICE_FILTERS, 'OLLAMA_VULKAN') if key in environment]
    visible = None
    if mode == 'cpu':
        for key in DEVICE_FILTERS:
            environment.pop(key, None)
        environment.update(CPU_FILTERS)
        visible, backend = [], 'cpu'
    elif mode in ('cuda', 'all'):
        allowed, note = permitted_nvidia(discover(), environment.get('CUDA_VISIBLE_DEVICES'))
        visible = allowed if mode == 'all' else requested
        if not visible or not set(visible) <= set(allowed):
            raise ValueError(note or 'El controlador no muestra uno o más UUID seleccionados.')
        if selected['spread'] and len(visible) < 2:
            raise ValueError('El reparto experimental necesita dos GPU NVIDIA disponibles.')
        for key in DEVICE_FILTERS:
            if key != 'CUDA_VISIBLE_DEVICES':
                environment.pop(key, None)
        environment.update({'CUDA_VISIBLE_DEVICES': ','.join(visible), 'HIP_VISIBLE_DEVICES': '-1',
                            'ROCR_VISIBLE_DEVICES': '-1', 'GGML_VK_VISIBLE_DEVICES': '-1', 'OLLAMA_VULKAN': '0',
                            'OLLAMA_SCHED_SPREAD': '1' if selected['spread'] else '0'})
        backend = 'cuda'
    else:
        backend = 'auto'
    return {'selection': selected, 'mode': mode, 'backend': backend, 'permitted_gpu': visible,
            'inherited_filters': inherited, 'source': 'environment' if mode == 'auto' else 'profile'}


# API histórica conservada para iniciadores, fixtures y perfiles escritos en 3.8.2.
def engine_overrides(path):
    state = load_profile(path)
    conf = state['applied'] or state['requested']
    env = {}
    effective_profile(env, conf, discover=lambda: conf['devices'] if conf['mode'] != 'all' else nvidia_uuids())
    return env


def apply_profile(environment, path):
    overrides = engine_overrides(path)
    if overrides:
        for key in DEVICE_FILTERS:
            environment.pop(key, None)
        environment.update(overrides)
    return {'mode': 'auto' if not overrides else 'cpu' if overrides['CUDA_VISIBLE_DEVICES'] == '-1' else 'cuda',
            'source': 'environment' if not overrides else 'profile',
            'filters': {key: environment[key] for key in (*DEVICE_FILTERS, 'OLLAMA_VULKAN') if key in environment}}


def validate_available(profile):
    if profile['mode'] == 'cuda':
        requested = profile['filters']['CUDA_VISIBLE_DEVICES'].lower().split(',')
        if not set(requested) <= {item.lower() for item in nvidia_uuids()}:
            raise ValueError('El perfil contiene una GPU NVIDIA que este equipo no muestra.')

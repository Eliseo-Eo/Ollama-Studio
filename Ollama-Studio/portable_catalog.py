"""A small, offline catalogue of explicit local Ollama model tags.

Download sizes are approximate decimal GB from the official tag pages. VRAM
figures are our conservative planning estimates in GiB for a modest 4K context,
not measured benchmarks or guarantees. Installed sizes come from Ollama.
"""
from __future__ import annotations

import copy
import math

VERIFIED_AT = '2026-12-01'
_QWEN_CODER = 'https://ollama.com/library/qwen2.5-coder/tags'
_QWEN35 = 'https://ollama.com/library/qwen3.5/tags'
_QWEN3 = 'https://ollama.com/library/qwen3/tags'
_GEMMA = 'https://ollama.com/library/gemma3/tags'

CATALOG = (
    {'id': 1, 'name': 'Qwen Coder 1.5B', 'tag': 'qwen2.5-coder:1.5b',
     'size_gb': .986, 'size_label': '0.99 GB', 'vram_gb_estimate': 2.5,
     'purpose': 'Código sencillo y tareas pequeñas con poca memoria.',
     'capabilities': ['tools'], 'source': _QWEN_CODER},
    {'id': 2, 'name': 'Qwen Coder 3B', 'tag': 'qwen2.5-coder:3b',
     'size_gb': 1.9, 'size_label': '1.9 GB', 'vram_gb_estimate': 3.5,
     'purpose': 'Programación ligera, carpetas y edición de archivos.',
     'capabilities': ['tools'], 'source': _QWEN_CODER},
    {'id': 3, 'name': 'Qwen 3.5 · 2B', 'tag': 'qwen3.5:2b',
     'size_gb': 3.1, 'size_label': '2.7–3.1 GB', 'vram_gb_estimate': 4.5,
     'purpose': 'Asistente general ligero con análisis de imágenes.',
     'capabilities': ['tools', 'vision', 'thinking'], 'source': _QWEN35},
    {'id': 4, 'name': 'Qwen 3.5 · 4B', 'tag': 'qwen3.5:4b',
     'size_gb': 4.0, 'size_label': '3.3–4.0 GB', 'vram_gb_estimate': 5.5,
     'purpose': 'Asistente general, documentos, imágenes y herramientas.',
     'capabilities': ['tools', 'vision', 'thinking'], 'source': _QWEN35},
    {'id': 5, 'name': 'Gemma 3 · 4B', 'tag': 'gemma3:4b',
     'size_gb': 3.4, 'size_label': '3.4 GB', 'vram_gb_estimate': 5.5,
     'purpose': 'Conversación y análisis visual; herramientas mediante compatibilidad JSON.',
     'capabilities': ['vision'], 'source': _GEMMA},
    {'id': 6, 'name': 'Qwen Coder 7B', 'tag': 'qwen2.5-coder:7b',
     'size_gb': 4.7, 'size_label': '4.7 GB', 'vram_gb_estimate': 7.0,
     'purpose': 'Código y correcciones de mayor alcance.',
     'capabilities': ['tools'], 'source': _QWEN_CODER},
    {'id': 7, 'name': 'Qwen 3 · 8B', 'tag': 'qwen3:8b',
     'size_gb': 5.2, 'size_label': '5.2 GB', 'vram_gb_estimate': 8.0,
     'purpose': 'Razonamiento y análisis de texto; sin visión.',
     'capabilities': ['tools', 'thinking'], 'source': _QWEN3},
    {'id': 8, 'name': 'Qwen 3.5 · 9B', 'tag': 'qwen3.5:9b',
     'size_gb': 7.6, 'size_label': '6.6–7.6 GB', 'vram_gb_estimate': 10.5,
     'purpose': 'Trabajo general con documentos, imágenes y herramientas en GPU de 16 GiB.',
     'capabilities': ['tools', 'vision', 'thinking'], 'source': _QWEN35},
    {'id': 9, 'name': 'Qwen Coder 14B', 'tag': 'qwen2.5-coder:14b',
     'size_gb': 9.0, 'size_label': '9.0 GB', 'vram_gb_estimate': 12.0,
     'purpose': 'Edición y análisis de código en proyectos mayores.',
     'capabilities': ['tools'], 'source': _QWEN_CODER},
    {'id': 10, 'name': 'Qwen 3 · 14B', 'tag': 'qwen3:14b',
     'size_gb': 9.3, 'size_label': '9.3 GB', 'vram_gb_estimate': 12.5,
     'purpose': 'Razonamiento y análisis de texto con más memoria disponible.',
     'capabilities': ['tools', 'thinking'], 'source': _QWEN3},
    {'id': 11, 'name': 'Qwen Coder 0.5B', 'tag': 'qwen2.5-coder:0.5b',
     'size_gb': .398, 'size_label': '398 MB', 'vram_gb_estimate': 1.5,
     'purpose': 'Fragmentos de código y explicaciones breves con memoria limitada.',
     'capabilities': ['tools'], 'source': _QWEN_CODER},
    {'id': 12, 'name': 'Qwen 3 · 0.6B', 'tag': 'qwen3:0.6b',
     'size_gb': .523, 'size_label': '523 MB', 'vram_gb_estimate': 1.5,
     'purpose': 'Chat breve y pruebas rápidas de texto. Adecuado para preguntas sencillas.',
     'capabilities': ['tools', 'thinking'], 'source': _QWEN3},
    {'id': 13, 'name': 'Qwen 3 · 1.7B', 'tag': 'qwen3:1.7b',
     'size_gb': 1.4, 'size_label': '1.4 GB', 'vram_gb_estimate': 2.5,
     'purpose': 'Conversación ligera, resúmenes cortos y tareas sencillas de texto.',
     'capabilities': ['tools', 'thinking'], 'source': _QWEN3},
    {'id': 14, 'name': 'Qwen 3 · 4B', 'tag': 'qwen3:4b',
     'size_gb': 2.5, 'size_label': '2.5 GB', 'vram_gb_estimate': 4.0,
     'purpose': 'Asistente general de texto, análisis y razonamiento con contexto moderado.',
     'capabilities': ['tools', 'thinking'], 'source': _QWEN3},
)


def _positive(value, *, zero=False):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return value if math.isfinite(value) and (value >= 0 if zero else value > 0) else None


def recommend_model(model, vram_gb=None):
    """Estimate using available dedicated VRAM in GiB; never sum GPU memory."""
    needed = _positive(model.get('vram_gb_estimate'))
    available = _positive(vram_gb, zero=True)
    detail = ('Orientación con contexto de 4K; imágenes, caché y otras aplicaciones '
              'pueden necesitar más memoria. Confirma con «Probar» después de descargar.')
    if needed is None or available is None:
        return {'level': 'unknown', 'label': 'VRAM sin medir',
                'detail': 'No hay VRAM dedicada disponible medida. Puede usar CPU/RAM; la velocidad no está estimada.'}
    if needed <= available * .85:
        return {'level': 'recommended', 'label': 'Buen margen estimado', 'detail': detail}
    if needed <= available:
        return {'level': 'tight', 'label': 'Memoria ajustada', 'detail': detail}
    return {'level': 'ram', 'label': 'Puede necesitar RAM y CPU',
            'detail': f'Se estiman {needed:g} GiB con contexto de 4K y hay {available:.1f} GiB de VRAM disponible. Puede responder más despacio.'}


def available_vram(gpus):
    """Return largest measured dedicated free VRAM, in GiB, or None.

    If only total memory is known it is not falsely presented as available.
    The hardware monitor reports GPU memory in MiB.
    """
    values = []
    for gpu in gpus or []:
        if not isinstance(gpu, dict) or gpu.get('memory_type') == 'shared_or_unknown':
            continue
        free = _positive(gpu.get('free'), zero=True)
        total = _positive(gpu.get('total'))
        if free is not None and total is not None and free <= total:
            values.append(free / 1024)
    return max(values) if values else None


def catalogue_for_hardware(gpus=None, installed_names=()):
    installed = set(installed_names or ())
    available = available_vram(gpus)
    result = []
    for entry in CATALOG:
        item = copy.deepcopy(entry)
        item.update(verified_at=VERIFIED_AT, installed=item['tag'] in installed,
                    vram_unit='GiB', context_estimate=4096,
                    recommendation=recommend_model(item, available))
        item['gpu_recommendations'] = [
            {'gpu': label, 'vram_gib': memory, **recommend_model(item, memory)}
            for label, memory in [('GTX 1660 Ti', 6), ('RTX 4060 Ti · 8 GiB', 8),
                                  ('RTX 4060 Ti · 16 GiB', 16), ('RTX 5080', 16)]
        ]
        result.append(item)
    return result


def recommended_catalog(hardware=None):
    """Return catalogue entries for a hardware-monitor dictionary or GPU list."""
    gpus = hardware.get('gpus', []) if isinstance(hardware, dict) else hardware
    return catalogue_for_hardware(gpus)


def recommended_tag(gpus=None):
    """Conservative initial suggestion; does not download or select a model."""
    available = available_vram(gpus)
    if available is not None and available >= 12.5:
        return 'qwen3.5:9b'
    if available is not None and available >= 6.5:
        return 'qwen3.5:4b'
    return 'qwen2.5-coder:3b'


def find_model(value):
    """Resolve an explicit catalogue number/tag without permitting cloud tags."""
    if isinstance(value, bool):
        return None
    for item in CATALOG:
        if str(value).strip() in (str(item['id']), item['tag']):
            return copy.deepcopy(item)
    return None

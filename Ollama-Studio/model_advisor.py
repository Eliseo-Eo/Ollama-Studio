"""Local, explicitly estimated hardware guidance. No ranking by parameter count."""
from __future__ import annotations

import math

GIB = 1024 ** 3


def _nonnegative(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _context(value):
    value = _nonnegative(value)
    return int(value) if value is not None and value >= 1 else 8192


def _reference_gpu(runtime):
    """Use one measured physical GPU. Never add separate cards' VRAM."""
    gpus = [gpu for gpu in (runtime.get('gpus') or []) if isinstance(gpu, dict)
            and gpu.get('memory_type') not in {'shared', 'shared_or_unknown'}
            and (_nonnegative(gpu.get('total')) or 0) > 0]
    return max(gpus, key=lambda gpu: _nonnegative(gpu.get('total')), default=None)


def _identified_gpu(runtime):
    return next((gpu for gpu in (runtime.get('gpus') or [])
                 if isinstance(gpu, dict) and (gpu.get('name') or gpu.get('vendor'))), None)


def _unknown(detail='Consulta el hardware y prueba el modelo en esta PC.'):
    return {'level': 'unknown', 'label': 'Sin medición suficiente',
            'detail': detail, 'estimated': True}


def recommendation(model, vram_gib, *, free_gib=None, context=8192):
    weight = (_nonnegative(model.get('size')) or 0) / GIB
    vram_gib = _nonnegative(vram_gib)
    context = _context(context)
    if not weight or not vram_gib:
        return _unknown()
    free = _nonnegative(free_gib) if free_gib is not None else vram_gib
    if free is None:
        return _unknown('La memoria libre no tiene una medición válida. Prueba el modelo en esta PC.')
    available = min(vram_gib, free)
    # A reserve is a screening heuristic, not a KV-cache measurement. Exact
    # memory depends on architecture, backend, batch, context and other apps.
    reserve = max(.8, vram_gib * .10) + max(0, context - 4096) / 8192 * .35
    if weight + reserve < available * .88:
        level, label = 'recommended', 'Candidato con margen'
    elif weight < available * .95 and weight + reserve < available * 1.10:
        level, label = 'tight', 'Memoria ajustada'
    else:
        level, label = 'ram', 'Puede necesitar RAM / CPU'
    return {'level': level, 'label': label, 'estimated': True,
            'detail': f'Estimación por peso para {context:,} tokens. El contexto, la arquitectura y otras aplicaciones cambian el consumo. La memoria no demuestra compatibilidad del controlador o backend. Compruébalo con «Probar».',
            'model_gib': round(weight, 2), 'available_gib': round(available, 2),
            'vram_gib': round(vram_gib, 2), 'context': context}


def equipment_profile(runtime):
    gpu = _reference_gpu(runtime)
    if gpu is None:
        identified = _identified_gpu(runtime)
        if identified is not None:
            name = identified.get('name') or 'GPU identificada'
            description = ('La GPU está identificada, pero su VRAM dedicada no se ha medido. '
                           'La RAM del sistema no se usa como VRAM. Empieza con un modelo pequeño y usa «Probar»; '
                           'la identificación no confirma compatibilidad con el backend de Ollama.')
            if identified.get('memory_note'):
                description += ' ' + identified['memory_note']
            return {'id': 'unknown', 'label': f'{name} · VRAM sin medir',
                    'gpu_name': name, 'num_ctx': 4096, 'measured': False, 'identified': True,
                    'vendor': identified.get('vendor'), 'memory_type': identified.get('memory_type', 'unknown'),
                    'description': description}
        return {'id': 'unknown', 'label': 'Equipo sin GPU identificada', 'num_ctx': 4096,
                'measured': False, 'identified': False,
                'description': 'No se pudo medir la VRAM de una GPU. Empieza con un modelo pequeño y prueba su funcionamiento; esto no identifica qué backend usará Ollama.'}
    total = _nonnegative(gpu['total']) / 1024
    name = gpu.get('name') or 'GPU detectada'
    description = 'Perfil inicial según la VRAM detectada en esta tarjeta; el contexto adecuado se comprueba con cada modelo. No garantiza compatibilidad del controlador o backend.'
    if len(runtime.get('gpus') or []) > 1:
        description += ' Se usa como referencia la tarjeta con más VRAM, sin sumar la memoria de varias GPU.'
    result = {'id': 'large' if total >= 12 else 'small', 'label': f'{name} · {total:.1f} GiB',
              'gpu_name': name, 'num_ctx': 8192 if total >= 12 else 4096,
              'vram_gib': round(total, 2), 'measured': True, 'identified': True,
              'vendor': gpu.get('vendor'), 'memory_type': gpu.get('memory_type', 'unknown'),
              'description': description}
    for field in ('index', 'uuid'):
        if gpu.get(field) is not None:
            result['gpu_' + field] = gpu[field]
    return result


def advise_models(models, runtime, context=8192):
    profile = equipment_profile(runtime)
    gpu = _reference_gpu(runtime)
    context = _context(context)
    running = {m.get('name') or m.get('model'): m for m in (runtime.get('running') or []) if isinstance(m, dict)}
    output = []
    for model in models:
        item = dict(model)
        item['gpu_recommendations'] = []
        for name, capacity in [('GTX 1660 Ti', 6), ('RTX 4060 Ti', 8),
                               ('RTX 4060 Ti', 16), ('RTX 5080', 16)]:
            comparison = recommendation(item, capacity, context=context)
            comparison.update({'gpu': name, 'comparison': True, 'vram_gib': capacity})
            comparison['detail'] = f'Comparación orientativa con {capacity} GiB de capacidad total; no es una GPU detectada ni memoria libre medida. ' + comparison['detail']
            item['gpu_recommendations'].append(comparison)
        if gpu:
            # Free memory already includes the selected model if loaded.
            # Restore that allocation only for its own screening estimate.
            loaded = running.get(item.get('name') or item.get('model'), {})
            total = _nonnegative(gpu['total'])
            free = _nonnegative(gpu.get('free'))
            if free is None:
                used = _nonnegative(gpu.get('used'))
                if used is not None and used <= total:
                    free = total - used
            if free is None or free > total:
                assessment = _unknown('Se detectó la GPU, pero no se midió su VRAM libre. Usa «Probar»; el tamaño por sí solo no demuestra compatibilidad.')
            else:
                actual_free = free / 1024
                reuse = 0
                if len(runtime.get('gpus') or []) == 1:
                    reuse = min(total / 1024 - actual_free, (_nonnegative(loaded.get('size_vram')) or 0) / GIB)
                assessment = recommendation(item, total / 1024, free_gib=actual_free + reuse, context=context)
                assessment['free_gib'] = round(actual_free, 2)
                if reuse:
                    assessment['reusable_model_gib'] = round(reuse, 2)
                    assessment['detail'] += f' Se incluyen {reuse:.2f} GiB que Ollama ya asignó a este modelo en la única GPU detectada.'
            assessment['gpu'] = gpu.get('name') or 'GPU detectada'
            assessment['vram_gib'] = round(total / 1024, 2)
            assessment['measured_gpu'] = True
            assessment['detail'] = f"{assessment['gpu']} · {total / 1024:.1f} GiB detectados. " + assessment['detail']
            if len(runtime.get('gpus') or []) > 1:
                assessment['detail'] += ' Se evalúa una sola tarjeta; no se suma VRAM entre GPU.'
            item['recommendation'] = assessment
        else:
            identified = _identified_gpu(runtime)
            if identified:
                assessment = _unknown(profile['description'])
                assessment.update({'gpu': identified.get('name') or 'GPU identificada',
                                   'identified_gpu': True, 'measured_gpu': False,
                                   'vendor': identified.get('vendor'),
                                   'memory_type': identified.get('memory_type', 'unknown')})
                item['recommendation'] = assessment
            else:
                item['recommendation'] = recommendation(item, 0, context=context)
        output.append(item)
    return output, profile

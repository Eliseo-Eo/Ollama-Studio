"""Captura separada del transporte de Ollama, sin acceso al contenido del historial."""
from time import monotonic_ns

OLLAMA_FIELDS = ('total_duration', 'load_duration', 'prompt_eval_count', 'prompt_eval_cached_count',
                 'prompt_eval_duration', 'eval_count', 'eval_duration')


def rate(count, duration):
    return round(count * 1e9 / duration, 2) if count is not None and duration else None


class GenerationMetrics:
    """Adaptador por tarea para las distintas estrategias de conversación e investigación."""

    def __init__(self, client):
        self.client = client
        self.calls = []

    def json(self, *args, **kwargs):
        return self.client.json(*args, **kwargs)

    def stream_chat(self, payload, stop):
        started = monotonic_ns()
        call = {'number': len(self.calls) + 1, 'model': payload.get('model'),
                'first_packet_ms': None, 'first_text_fragment_ms': None, 'first_thinking_fragment_ms': None,
                'completed': False, 'ollama': {}}
        call.update(load_ms=None, prefill_ms=None, decode_ms=None, engine_total_ms=None,
                    decode_tps=None, prefill_tps=None)
        self.calls.append(call)
        try:
            for chunk in self.client.stream_chat(payload, stop):
                elapsed = round((monotonic_ns() - started) / 1e6, 3)
                if call['first_packet_ms'] is None:
                    call['first_packet_ms'] = elapsed
                message = chunk.get('message')
                if isinstance(message, dict):
                    for source, target in (('content', 'first_text_fragment_ms'), ('thinking', 'first_thinking_fragment_ms')):
                        if call[target] is None and isinstance(message.get(source), str) and message[source]:
                            call[target] = elapsed
                if chunk.get('done') is True:
                    call['ollama'] = {key: chunk[key] for key in OLLAMA_FIELDS
                                      if type(chunk.get(key)) is int and chunk[key] >= 0}
                    stats = call['ollama']
                    for key, field in (('load_ms', 'load_duration'), ('prefill_ms', 'prompt_eval_duration'),
                                       ('decode_ms', 'eval_duration'), ('engine_total_ms', 'total_duration')):
                        if field in stats:
                            call[key] = round(stats[field] / 1e6, 3)
                    call['decode_tps'] = rate(stats.get('eval_count'), stats.get('eval_duration'))
                    call['prefill_tps'] = rate(stats.get('prompt_eval_count'), stats.get('prompt_eval_duration'))
                    call['completed'] = True
                yield chunk
        finally:
            call['transport_duration_ms'] = round((monotonic_ns() - started) / 1e6, 3)

    def snapshot(self):
        def total(field):
            values = [call['ollama'].get(field) for call in self.calls]
            return sum(values) if values and all(value is not None for value in values) else None

        prompt, generated, duration = (total(field) for field in ('prompt_eval_count', 'eval_count', 'eval_duration'))
        engine_total = total('total_duration')
        return {'model_calls': self.calls, 'model_total_input_tokens': prompt, 'model_total_output_tokens': generated,
                'model_cached_input_tokens': total('prompt_eval_cached_count'),
                'model_tokens_per_second': rate(generated, duration),
                'model_prompt_tokens_per_second': rate(prompt, total('prompt_eval_duration')),
                'model_engine_ms': round(engine_total / 1e6, 3) if engine_total is not None else None,
                'model_transport_ms': round(sum(call['transport_duration_ms'] for call in self.calls
                                                if 'transport_duration_ms' in call), 3) if self.calls else None}

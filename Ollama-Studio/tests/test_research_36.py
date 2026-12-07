"""Bounded cited synthesis and model options with deterministic public fixtures."""
import copy
import json
import threading
import unittest
from unittest.mock import patch

import research_engine as research
from test_research import FixtureWeb, SelectionClient, source, NOW


class SynthesisClient(SelectionClient):
    def __init__(self, mutate=None, cancel=None):
        super().__init__()
        self.mutate = mutate
        self.cancel = cancel
        self.shows = 0

    def json(self, path, data):
        self.shows += 1
        return {'capabilities': ['thinking'], 'thinking_levels': ['low', 'medium', 'high']}

    def stream_chat(self, payload, stop):
        incoming = json.loads(payload['messages'][-1]['content'])
        if 'sources' not in incoming:
            yield from super().stream_chat(payload, stop)
            return
        self.requests.append(copy.deepcopy(payload))
        if self.cancel is not None:
            self.cancel.set()
            raise InterruptedError('Cancelled synthesis')
        value = {'claims': [{'text': 'Las fuentes describen avances de investigación que requieren interpretar sus observaciones en conjunto.',
                            'supports': [{'source_id': item['source_id'], 'quote': item['excerpt']}
                                         for item in incoming['sources'][:2]]}]}
        if self.mutate:
            value = self.mutate(value)
        yield {'message': {'content': json.dumps(value)}}
        yield {'done': True, 'done_reason': 'stop', 'prompt_eval_count': 200,
               'eval_count': 30, 'eval_duration': 300000000}


class Research36Tests(unittest.TestCase):
    def run_research(self, client, options=None, stop=None):
        with patch('research_engine._now', return_value=NOW):
            return research.run_research(prompt='Investiga avances científicos y explica qué aportan.',
                config={'count': 2}, client=client, model='local:fixture', options=options,
                webtools=FixtureWeb([source(0), source(1)]), stop=stop)

    def test_synthesis_has_only_server_validated_source_ids_and_supports(self):
        client = SynthesisClient()
        result = self.run_research(client)
        synthesis = result['research']['synthesis']
        self.assertEqual(synthesis['state'], 'generated', synthesis)
        self.assertEqual(synthesis['source_ids'], ['S01', 'S02'])
        self.assertTrue(synthesis['support_validated'])
        self.assertEqual(synthesis['semantic_verification'], 'not_performed')
        self.assertIn('[S01] [S02]', result['text'])
        self.assertEqual(len(client.requests), 3)
        self.assertEqual(client.shows, 1)
        self.assertEqual(result['metrics']['total_input_tokens'], 400)
        self.assertEqual(result['metrics']['total_output_tokens'], 70)

    def test_thinking_and_temperature_apply_to_the_documented_phases(self):
        for selection in ('off', 'low'):
            with self.subTest(selection=selection):
                client = SynthesisClient()
                result = self.run_research(client, {'think': selection, 'temperature': 1.3,
                                                    'num_predict': 2048, 'num_ctx': 4096})
                self.assertEqual(result['research']['synthesis']['state'], 'generated')
                expected_think = False if selection == 'off' else 'low'
                self.assertTrue(all(request['think'] == expected_think for request in client.requests))
                self.assertEqual(client.requests[0]['options']['temperature'], 0)
                self.assertEqual(client.requests[0]['options']['num_predict'], 512)
                self.assertEqual(client.requests[-1]['options']['temperature'], 1.3)
                self.assertLessEqual(client.requests[-1]['options']['num_predict'], 2048)
                for request in client.requests:
                    self.assertLessEqual(research._estimate({'messages': request['messages'], 'format': request['format']})
                                         + request['options']['num_predict'] + 128, 4096)
                settings = result['research']['effective_model_options']
                self.assertEqual(settings['selection']['think'], expected_think)
                self.assertEqual(settings['synthesis']['temperature'], 1.3)

    def test_invalid_citation_quote_or_number_falls_back_without_publishing_claim(self):
        def wrong_id(data):
            data['claims'][0]['supports'][0]['source_id'] = 'S99'
            return data
        def fabricated_quote(data):
            data['claims'][0]['supports'][0]['quote'] = 'Un texto inventado que no corresponde a la página real.'
            return data
        def unsupported_number(data):
            data['claims'][0]['text'] = 'El estudio encontró exactamente 99999999 resultados positivos.'
            return data
        def invented_link(data):
            data['claims'][0]['text'] = 'Los resultados se encuentran en https://invented.example/fake'
            return data
        for mutate in (wrong_id, fabricated_quote, unsupported_number, invented_link):
            with self.subTest(mutate=mutate.__name__):
                result = self.run_research(SynthesisClient(mutate))
                self.assertEqual(result['research']['synthesis']['state'], 'extractive_fallback')
                self.assertEqual(result['research']['synthesis']['claims'], [])
                self.assertNotIn('99999999', result['text'])
                self.assertNotIn('invented.example', result['text'])
                self.assertTrue(all(item['summary'] for item in result['research']['articles']))

    def test_shared_model_budget_keeps_excerpts_when_no_synthesis_call_fits(self):
        client = SynthesisClient()
        result = self.run_research(client, {'max_steps': 2})
        self.assertEqual(len(client.requests), 2)
        self.assertEqual(result['metrics']['model_calls'], 2)
        self.assertEqual(result['research']['synthesis']['state'], 'extractive_fallback')
        self.assertEqual(result['research']['verified_count'], 2)

    def test_synthesis_cancel_preserves_sources_and_reports_cancelled(self):
        stop = threading.Event()
        result = self.run_research(SynthesisClient(cancel=stop), stop=stop)
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual(result['research']['verified_count'], 2)
        self.assertEqual(result['research']['exports'], [])
        self.assertEqual(result['research']['synthesis']['state'], 'extractive_fallback')
        self.assertFalse(result['research']['complete'])


if __name__ == '__main__':
    unittest.main()

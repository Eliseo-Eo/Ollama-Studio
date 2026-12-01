"""Real filesystem + deterministic model/compiler fixtures; no GPU claims."""
import hashlib
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from tests.test_engine import FakeClient, call_response, text_response, envelope
from tests.test_cobol import SOURCE, EXPECTED, good_phase
from agent_engine import run_agent
from workspace_tools import Workspace


def receipt(**kwargs):
    expected = kwargs.get('expected_output')
    only_syntax = kwargs.get('syntax_only', False)
    matched = None if expected is None or only_syntax else expected == EXPECTED
    return {'ok': matched is not False, 'verified': matched is not False, 'changed': False,
            'path': kwargs['path'], 'message': 'Fixture: syntax/compile/runtime receipts',
            'language': 'cobol', 'isolated': True,
            'source_sha256': hashlib.sha256(kwargs['content'].encode()).hexdigest(),
            'compilation': {**good_phase(), 'kind': 'syntax' if only_syntax else 'compile'},
            'execution': {'attempted': False, 'ok': False} if only_syntax else good_phase(EXPECTED),
            'expectation': {'provided': expected is not None, 'matched': matched}}


class CobolEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'project'; self.root.mkdir()
        self.workspace = Workspace(self.root, Path(self.temp.name) / 'state')
        self.events = []

    def tearDown(self):
        self.temp.cleanup()

    def invoke(self, responses, *, json=False):
        client = FakeClient(responses, caps=[] if json else ['tools'])
        with patch('workspace_tools.run_cobol', side_effect=receipt):
            result = run_agent(client=client, workspace=self.workspace,
                request={'model': 'fixture:3b', 'mode': 'agent', 'prompt': 'Crea un ejemplo for en COBOL y pruébalo internamente.',
                         'options': {'num_ctx': 8192}}, history=[], emit=self.events.append, stop=threading.Event())
        return result, client

    def test_native_workflow_has_actual_write_and_distinct_test_evidence(self):
        result, _ = self.invoke([
            call_response('write_file', {'path': 'for.cob', 'content': SOURCE}),
            call_response('run_code', {'path': 'for.cob', 'expected_output': EXPECTED}),
            text_response('El caso produce los números 1 a 5.')])
        self.assertEqual(result['status'], 'verified')
        self.assertEqual((self.root / 'for.cob').read_text(), SOURCE)
        check = result['evidence']['checks'][0]
        self.assertEqual(check['tool'], 'run_code')
        self.assertTrue(check['compilation']['ok'])
        self.assertTrue(check['execution']['ok'])
        self.assertTrue(check['expectation']['matched'])
        self.assertEqual(result['evidence']['pending_checks'], [])

    def test_json_protocol_executes_typed_runner(self):
        result, _ = self.invoke([
            text_response(envelope([('write_file', {'path': 'for.cob', 'content': SOURCE})])),
            text_response(envelope([('run_code', {'path': 'for.cob', 'expected_output': EXPECTED})])),
            text_response(envelope([], 'Caso verificado.'))], json=True)
        self.assertEqual(result['status'], 'verified')
        self.assertEqual(result['protocol'], 'json')

    def test_writing_or_syntax_alone_never_satisfies_requested_execution(self):
        result, client = self.invoke([
            call_response('write_file', {'path': 'for.cob', 'content': SOURCE}),
            call_response('check_file', {'path': 'for.cob'}),
            text_response('Probado y funciona.'), text_response('Probado y funciona.'), text_response('Probado y funciona.')])
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(result['evidence']['pending_checks'], ['for.cob'])
        self.assertTrue(any(e.get('kind') == 'execution_evidence' for e in result['errors']))
        self.assertEqual(len(client.requests), 5)

    def test_failed_case_is_not_cleared_by_uncompared_run(self):
        result, _ = self.invoke([
            call_response('write_file', {'path': 'for.cob', 'content': SOURCE}),
            call_response('run_code', {'path': 'for.cob', 'expected_output': 'incorrecto'}),
            call_response('run_code', {'path': 'for.cob'}), text_response('Terminé.')])
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(len(result['unresolved_errors']), 1)

    def test_edit_after_passing_test_requires_new_test(self):
        modified = SOURCE.replace('ejemplo-for', 'ejemplo-dos')
        result, client = self.invoke([
            call_response('write_file', {'path': 'for.cob', 'content': SOURCE}),
            call_response('run_code', {'path': 'for.cob', 'expected_output': EXPECTED}),
            call_response('read_file', {'path': 'for.cob'}),
            call_response('write_file', {'path': 'for.cob', 'content': modified}),
            text_response('Ya estaba probado.'),
            call_response('run_code', {'path': 'for.cob', 'expected_output': EXPECTED}), text_response('Última versión probada.')])
        self.assertEqual(result['status'], 'verified')
        self.assertEqual(len(result['evidence']['checks']), 2)
        self.assertTrue(any('última versión' in m.get('content', '') for m in client.requests[5]['messages']))


if __name__ == '__main__':
    unittest.main()

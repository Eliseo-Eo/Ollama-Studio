"""Local model fixtures plus real web-tool dispatch contracts, with no live web."""
import copy
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from agent_engine import run_agent
from web_tools import WEB_SCHEMAS, WebError
from test_engine import FakeClient, FakeWorkspace, call_response, envelope, text_response


URL = "https://example.com/noticia"


def search_result(results=True):
    return {"ok": True, "verified": True, "changed": False,
            "results": [{"url": URL, "title": "Noticia comprobable", "snippet": "Una actualización publicada hoy."}] if results else [],
            "sources": [{"url": URL, "title": "Noticia comprobable", "kind": "news", "accessed_at": "2026-11-30T12:00:00Z", "published_at": "2026-11-30", "evidence": "search_snippet"}] if results else [],
            "message": "Resultado del buscador"}


def page_result(text="La nueva versión incorpora una función de lectura."):
    return {"ok": True, "verified": True, "changed": False, "url": URL, "title": "Página leída", "text": text,
            "offset": 0, "chars": len(text), "next_offset": None, "complete": True,
            "sources": [{"url": URL, "title": "Página leída", "kind": "page", "accessed_at": "2026-11-30T12:00:01Z", "evidence": "page_text"}],
            "message": "Página leída"}


class FakeWeb:
    def __init__(self, outputs=None):
        self.outputs = list(outputs or [])
        self.calls = []

    def tools(self):
        return copy.deepcopy(WEB_SCHEMAS)

    def execute(self, name, args, stop=None):
        self.calls.append((name, copy.deepcopy(args)))
        if not self.outputs:
            raise AssertionError("No more web fixtures")
        value = self.outputs.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


class EngineWebTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = FakeWorkspace(self.temp.name)
        self.events = []
        self.stop = threading.Event()

    def tearDown(self):
        self.temp.cleanup()

    def run_web(self, client, web=None, *, prompt="Busca en Internet las noticias de hoy.", mode="chat", enabled=True, **extra):
        backend = web or FakeWeb()
        request = {"model": "local:test", "prompt": prompt, "mode": mode,
                   "web": {"enabled": enabled, "provider": "ddgs"},
                   "options": {"num_ctx": 4096, "num_predict": 1024}, **extra}
        with patch("agent_engine.WebTools", return_value=backend) as factory:
            result = run_agent(client=client, workspace=self.workspace, request=request, history=[], emit=self.events.append, stop=self.stop)
        return result, backend, factory

    def test_qwen_style_json_chat_can_search_and_read_real_tool_results(self):
        client = FakeClient([
            text_response(envelope([("web_search", {"query": "noticias ciencia", "kind": "news", "max_results": 3})])),
            text_response(envelope([("web_read", {"url": URL, "limit": 1000})])),
            text_response(envelope([], "La fuente describe una función nueva: " + URL)),
        ], caps=[])
        result, web, _ = self.run_web(client, FakeWeb([search_result(), page_result()]))
        self.assertEqual(result["status"], "responded", result)
        self.assertEqual([name for name, _ in web.calls], ["web_search", "web_read"])
        self.assertEqual(self.workspace.calls, [])
        self.assertEqual(result["evidence"]["sources"][0]["kind"], "page")
        self.assertTrue(result["evidence"]["sources"][0]["delivered_to_model"])
        self.assertTrue(result["evidence"]["web_requested"])
        self.assertEqual(result["changes"], [])
        self.assertIn("format", client.requests[0])
        self.assertNotIn("tools", client.requests[0])
        system = client.requests[0]["messages"][0]["content"]
        self.assertIn("Fecha y zona del servidor:", system)
        self.assertIn("sin JavaScript ni login", system)
        self.assertNotIn("write_file", system)

    def test_native_chat_exposes_only_two_web_tools_and_never_file_tools(self):
        client = FakeClient([call_response("web_search", {"query": "noticias ciencia"}), text_response("La noticia está aquí: " + URL)])
        result, _, _ = self.run_web(client, FakeWeb([search_result()]))
        self.assertEqual(result["status"], "responded")
        self.assertEqual({tool["function"]["name"] for tool in client.requests[0]["tools"]}, {"web_search", "web_read"})
        self.assertEqual(self.workspace.calls, [])

    def test_web_off_has_no_backend_and_does_not_mark_internet_request_complete(self):
        client = FakeClient([text_response("Ya busqué en Internet.")])
        result, web, factory = self.run_web(client, enabled=False)
        self.assertEqual(result["status"], "incomplete")
        self.assertFalse(result["evidence"]["web_enabled"])
        self.assertEqual(result["evidence"]["sources"], [])
        self.assertEqual(web.calls, [])
        factory.assert_not_called()
        self.assertIn("WEB desactivada", client.requests[0]["messages"][0]["content"])
        self.assertNotIn("tools", client.requests[0])

    def test_plain_chat_capability_question_does_not_force_search(self):
        client = FakeClient([text_response("Sí, con Web activada puedo consultar fuentes.")])
        result, web, _ = self.run_web(client, prompt="¿Puedes buscar en Internet?")
        self.assertEqual(result["status"], "responded")
        self.assertFalse(result["evidence"]["web_requested"])
        self.assertEqual(web.calls, [])

    def test_chat_rejects_entire_batch_if_model_tries_file_write(self):
        invalid = envelope([("web_search", {"query": "noticias"}), ("write_file", {"path": "no.txt", "content": "no"})])
        client = FakeClient([text_response(invalid)] * 3, caps=[])
        result, web, _ = self.run_web(client)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(web.calls, [])
        self.assertEqual(self.workspace.calls, [])
        self.assertFalse((pathlib.Path(self.temp.name) / "no.txt").exists())

    def test_claim_without_search_gets_two_corrections_then_incomplete(self):
        client = FakeClient([text_response("Ya lo investigué: https://invented.example/")] * 3)
        result, web, _ = self.run_web(client)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(len(client.requests), 3)
        self.assertEqual(result["evidence"]["sources"], [])
        self.assertEqual(web.calls, [])
        self.assertTrue(any(error["kind"] == "web_evidence" for error in result["errors"]))

    def test_failed_search_is_preserved_and_never_has_invented_sources(self):
        client = FakeClient([call_response("web_search", {"query": "noticias"}), text_response("Todo confirmado en https://invented.example/")])
        result, _, _ = self.run_web(client, FakeWeb([WebError("Proveedor respondió HTTP 429; no se cambió de proveedor.")]))
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["evidence"]["sources"], [])
        self.assertIn("HTTP 429", result["evidence"]["web_actions"][0]["message"])
        self.assertEqual(len(client.requests), 2)

    def test_empty_search_is_not_evidence_of_completed_research(self):
        client = FakeClient([call_response("web_search", {"query": "noticias"}), text_response("No encontré resultados.")])
        result, _, _ = self.run_web(client, FakeWeb([search_result(False)]))
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["evidence"]["sources"], [])
        self.assertTrue(result["evidence"]["web_actions"][0]["ok"])

    def test_source_panel_uses_server_urls_only(self):
        client = FakeClient([call_response("web_search", {"query": "noticias"}), text_response("Fuente extra: https://invented.example/")])
        result, _, _ = self.run_web(client, FakeWeb([search_result()]))
        self.assertEqual([s["url"] for s in result["evidence"]["sources"]], [URL])
        self.assertEqual(result["evidence"]["sources"][0]["evidence"], "search_snippet")

    def test_web_read_does_not_turn_a_public_pdf_question_into_project_reading(self):
        client = FakeClient([call_response("web_read", {"url": URL}), text_response("Este documento describe la versión nueva.")])
        result, _, _ = self.run_web(client, FakeWeb([page_result()]), mode="agent", prompt="Lee el documento en " + URL + " y explica su contenido.", options={"num_ctx": 8192, "num_predict": 1024})
        self.assertEqual(result["status"], "responded", result)
        self.assertFalse(result["evidence"]["reading_required"])
        self.assertEqual(result["evidence"]["files_read"], [])
        self.assertEqual(self.workspace.calls, [])

    def test_real_web_tool_blocks_private_url_before_worker(self):
        client = FakeClient([call_response("web_read", {"url": "http://127.0.0.1:11434/api/tags"}), text_response("No se pudo leer la dirección local.")])
        request = {"model": "local:test", "mode": "chat", "prompt": "Lee http://127.0.0.1:11434/api/tags", "web": {"enabled": True}, "options": {"num_ctx": 4096, "num_predict": 1024}}
        with patch("web_tools.run_worker", side_effect=AssertionError("must not reach network")):
            result = run_agent(client=client, workspace=self.workspace, request=request, history=[], emit=self.events.append, stop=self.stop)
        self.assertEqual(result["status"], "incomplete")
        self.assertFalse(result["evidence"]["web_actions"][0]["ok"])
        self.assertEqual(result["evidence"]["sources"], [])

    def test_requested_page_analysis_retries_reading_instead_of_accepting_links(self):
        client = FakeClient([
            call_response('web_search', {'query': 'documentación'}),
            text_response('Aquí está el enlace.'),
            call_response('web_read', {'url': URL}),
            text_response('El contenido leído describe una función de lectura.'),
        ])
        result, web, _ = self.run_web(client, FakeWeb([search_result(), page_result()]),
                                      prompt='Busca en internet la documentación y explica su contenido.')
        self.assertEqual(result['status'], 'responded', result)
        self.assertEqual([name for name, _ in web.calls], ['web_search', 'web_read'])
        self.assertTrue(any(event.get('text') == 'Abriendo el contenido de las fuentes antes de concluir' for event in self.events))

    def test_failed_read_cannot_be_reported_as_no_information_exists(self):
        client = FakeClient([
            call_response('web_search', {'query': 'documentación'}),
            call_response('web_read', {'url': URL}),
            text_response('No existe información sobre ese tema.'),
        ])
        result, _, _ = self.run_web(client, FakeWeb([search_result(), WebError('HTTP 403')]),
                                    prompt='Investiga en internet y resume el contenido.')
        self.assertEqual(result['status'], 'incomplete')
        self.assertNotIn('No existe información', result['text'])
        self.assertIn('quedó incompleto', result['text'])
        self.assertTrue(any(error['kind'] == 'web_reading' for error in result['errors']))


if __name__ == "__main__":
    unittest.main()

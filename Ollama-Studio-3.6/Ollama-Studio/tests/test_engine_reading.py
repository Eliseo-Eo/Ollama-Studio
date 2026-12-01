"""Regression tests for reading evidence and the content-search confusion."""
import copy
import pathlib
import sys
import tempfile
import threading
import unittest
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from agent_engine import ContextLimitError, Conversation, run_agent
from workspace_tools import Workspace
from test_engine import FakeClient, call_response, end, envelope, schema, text_response


class ReadingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp.name) / "project"
        self.root.mkdir()
        self.state = pathlib.Path(self.temp.name) / "state"
        self.workspace = Workspace(self.root, self.state)
        (self.root / "informe.txt").write_text("El curso tiene 24 estudiantes. La entrega es el viernes.", encoding="utf-8")
        self.events = []

    def tearDown(self):
        self.temp.cleanup()

    def invoke(self, client, *, mode="plan", prompt="¿Qué dice el archivo informe.txt?", **extra):
        return run_agent(client=client, workspace=self.workspace,
                         request={"model": "test:4b", "mode": mode, "prompt": prompt, "options": {}, **extra},
                         history=[], emit=self.events.append, stop=threading.Event())

    def test_empty_content_search_must_not_be_conclusion_about_filename(self):
        client = FakeClient([
            call_response("search_text", {"query": "informe.txt"}),
            text_response("No hay información porque no aparece informe.txt."),
            call_response("read_file", {"path": "informe.txt"}),
            text_response("El curso tiene 24 estudiantes y la entrega es el viernes."),
        ])
        result = self.invoke(client)
        self.assertEqual(result["status"], "responded", result)
        self.assertEqual(result["evidence"]["files_read"], ["informe.txt"])
        self.assertEqual(result["evidence"]["searches"][0]["matches"], 0)
        self.assertFalse(result["evidence"]["missing_reads"])
        correction = client.requests[2]["messages"][-1]["content"]
        self.assertIn("Cero coincidencias no demuestra", correction)
        self.assertIn("read_file", correction)
        self.assertNotIn("Registro del servidor", result["text"])
        self.assertNotIn("No se registraron cambios", result["text"])

    def test_only_searches_without_reads_cannot_mark_analysis_complete(self):
        client = FakeClient([
            call_response("search_text", {"query": "informe.txt"}),
            text_response("No encontré nada."),
            text_response("No encontré nada."),
            text_response("No encontré nada."),
        ])
        result = self.invoke(client)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["evidence"]["reads"], [])
        self.assertTrue(result["evidence"]["missing_reads"])
        self.assertEqual(sum(e.get("phase") == "correcting" for e in self.events), 2)
        self.assertEqual(len(client.requests), 4)

    def test_selected_read_is_injected_once_and_can_answer_without_new_tools(self):
        initial = self.workspace.execute("read_file", {"path": "informe.txt"})
        client = FakeClient([text_response("La entrega es el viernes.")])
        result = self.invoke(client, selected_files=[str(self.root / "informe.txt")], initial_reads=[{"tool": "read_file", **initial}])
        self.assertEqual(result["status"], "responded")
        self.assertEqual(result["action_count"], 0)
        self.assertEqual(result["evidence"]["files_read"], ["informe.txt"])
        supplied = client.requests[0]["messages"][-1]["content"]
        self.assertEqual(supplied.count("El curso tiene 24 estudiantes."), 1)
        self.assertIn("ARCHIVOS SELECCIONADOS", supplied)
        self.assertTrue(result["evidence"]["reads"][0]["complete"])

    def test_selected_second_file_cannot_be_covered_by_first_file_read(self):
        (self.root / "segundo.txt").write_text("Presupuesto de 500 pesos.")
        first = self.workspace.execute("read_file", {"path": "informe.txt"})
        client = FakeClient([
            text_response("Leí ambos."),
            call_response("read_file", {"path": "segundo.txt"}),
            text_response("El presupuesto es de 500 pesos y la entrega es el viernes."),
        ])
        result = self.invoke(client, prompt="Analiza estos archivos", selected_files=["informe.txt", "segundo.txt"], initial_reads=[{"tool": "read_file", **first}])
        self.assertEqual(result["status"], "responded")
        self.assertEqual(set(result["evidence"]["files_read"]), {"informe.txt", "segundo.txt"})
        self.assertEqual(len(client.requests), 3)

    def test_listing_filenames_does_not_require_content_read(self):
        client = FakeClient([
            call_response("list_files", {"path": "."}),
            text_response("Está informe.txt."),
        ])
        result = self.invoke(client, prompt="¿Qué archivos hay en esta carpeta?")
        self.assertEqual(result["status"], "responded")
        self.assertFalse(result["evidence"]["reading_required"])
        self.assertEqual(len(client.requests), 2)

    def test_failed_selected_read_cannot_be_counted_as_content(self):
        initial = {"tool": "read_file", "path": "no-existe.txt", "ok": False, "verified": False, "error": "No existe"}
        client = FakeClient([text_response("Lo leí."), text_response("Lo leí."), text_response("Lo leí.")])
        result = self.invoke(client, selected_files=["no-existe.txt"], initial_reads=[initial])
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["evidence"]["files_read"], [])
        self.assertEqual(result["evidence"]["missing_reads"], ["no-existe.txt"])

    def test_repeated_identical_search_is_executed_at_most_twice(self):
        calls = []
        original = self.workspace.execute
        def execute(name, args, stop=None):
            calls.append((name, args))
            return original(name, args, stop)
        self.workspace.execute = execute
        client = FakeClient([call_response("search_text", {"query": "imposible"}) for _ in range(4)])
        result = self.invoke(client)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(sum(name == "search_text" for name, _ in calls), 2)
        self.assertEqual(len(client.requests), 4)
        self.assertTrue(any(e["kind"] == "loop" for e in result["errors"]))

    def test_new_read_strategy_recovers_from_loop_warning(self):
        client = FakeClient([
            call_response("search_text", {"query": "imposible"}),
            call_response("search_text", {"query": "imposible"}),
            call_response("search_text", {"query": "imposible"}),
            call_response("read_file", {"path": "informe.txt"}),
            text_response("Leí el contenido: 24 estudiantes."),
        ])
        result = self.invoke(client)
        self.assertEqual(result["status"], "responded", result)
        self.assertFalse(result["unresolved_errors"])
        self.assertTrue(result["errors"])

    def test_read_after_write_is_not_rejected_as_repetition(self):
        client = FakeClient([
            call_response("read_file", {"path": "informe.txt"}),
            call_response("read_file", {"path": "informe.txt"}),
            call_response("replace_text", {"path": "informe.txt", "old": "24", "new": "25"}),
            call_response("read_file", {"path": "informe.txt"}),
            text_response("Ahora hay 25 estudiantes."),
        ])
        result = self.invoke(client, mode="agent", prompt="Lee informe.txt y cambia 24 por 25")
        self.assertEqual(result["status"], "verified", result)
        self.assertEqual(result["evidence"]["files_changed"], ["informe.txt"])
        self.assertEqual(result["evidence"]["write_operations"], 1)

    def test_chat_can_use_inline_attachment_without_tool_execution(self):
        client = FakeClient([text_response("La contraseña de ejemplo es demo.")])
        result = self.invoke(client, mode="chat", prompt="¿Qué dice el adjunto?", attachments=[{"id": "a1", "name": "nota.txt", "text": "Ejemplo demo", "chars": 12}])
        self.assertEqual(result["status"], "responded")
        self.assertEqual(result["action_count"], 0)
        self.assertNotIn("tools", client.requests[0])
        self.assertEqual(result["evidence"]["reads"][0]["id"], "a1")
        self.assertEqual(result["text"], "La contraseña de ejemplo es demo.")

    def test_large_attachment_is_explicit_reference_not_full_context(self):
        client = FakeClient([text_response("Solo puedo describir el fragmento disponible.")])
        result = self.invoke(client, mode="chat", prompt="Analiza este texto", attachments=[{"id": "long", "name": "largo.txt", "text": "A" * 50000, "chars": 50000}])
        self.assertEqual(result["status"], "responded", result)
        msg = client.requests[0]["messages"][-1]["content"]
        self.assertLess(len(msg), 15000)
        self.assertIn('"partial":true', msg)
        self.assertIn('"id":"long"', msg)
        self.assertFalse(result["evidence"]["reads"][0]["complete"])
        self.assertTrue(result["evidence"]["context_notes"])

    def test_find_files_in_plan_finds_name_then_reads_actual_content(self):
        client = FakeClient([
            call_response("find_files", {"query": "informe"}),
            call_response("read_file", {"path": "informe.txt"}),
            text_response("El archivo habla de un curso de 24 estudiantes."),
        ])
        result = self.invoke(client)
        self.assertEqual(result["status"], "responded", result)
        self.assertEqual(result["evidence"]["files_read"], ["informe.txt"])
        self.assertEqual(result["evidence"]["searches"][0]["tool"], "find_files")

    def test_export_real_docx_then_read_document(self):
        client = FakeClient([
            call_response("export_document", {"path": "informe.docx", "format": "docx", "title": "Informe de curso", "content": "## Resultados\n24 estudiantes completaron la actividad."}),
            call_response("read_document", {"path": "informe.docx"}),
            text_response("El documento quedó guardado."),
        ])
        result = self.invoke(client, mode="agent", prompt="Crea un informe Word con 24 estudiantes")
        self.assertEqual(result["status"], "verified", result)
        self.assertTrue(zipfile.is_zipfile(self.root / "informe.docx"))
        with zipfile.ZipFile(self.root / "informe.docx") as archive:
            self.assertIn("word/document.xml", archive.namelist())
        self.assertEqual(result["evidence"]["files_changed"], ["informe.docx"])
        self.assertEqual(result["evidence"]["files_read"], ["informe.docx"])
        self.assertTrue(result["evidence"]["reads"][0]["complete"])
        self.assertIn("24 estudiantes", client.requests[-1]["messages"][-1]["content"])
        self.assertEqual(result["text"], "El documento quedó guardado.")

    def test_export_xlsx_nested_union_scalar_schema(self):
        rows = [["Nombre", "Edad", "Activo", "Nota"], ["Ana", 25, True, None], ["Luis", 31, False, "Listo"]]
        client = FakeClient([
            call_response("export_document", {"path": "datos.xlsx", "format": "xlsx", "content": "", "rows": rows}),
            call_response("read_document", {"path": "datos.xlsx"}),
            text_response("El Excel está creado."),
        ])
        result = self.invoke(client, mode="agent", prompt="Crea un Excel con estos datos")
        self.assertEqual(result["status"], "verified", result)
        with zipfile.ZipFile(self.root / "datos.xlsx") as archive:
            xml = archive.read("xl/worksheets/sheet1.xml").decode()
            self.assertIn('t="b"', xml)
            self.assertIn("Ana", xml)
            self.assertIn("25", xml)
        self.assertFalse(result["unresolved_errors"])
        self.assertEqual(result["evidence"]["files_changed"], ["datos.xlsx"])

    def test_read_attachment_continues_preview_and_tracks_complete_ranges(self):
        full = "Inicio del contenido. " * 30 + "Final: matrícula de 24 alumnos."
        attachment = {"id": "attachment1", "name": "referencia.txt", "text": full, "chars": len(full), "kind": "text"}
        self.workspace = Workspace(self.root, self.state, readonly=True, attachments=[attachment])
        client = FakeClient([
            text_response("Solo vi el comienzo."),
            call_response("read_attachment", {"id": "attachment1", "offset": 100, "limit": 1000}),
            text_response("Al final indica matrícula de 24 alumnos."),
        ])
        result = self.invoke(client, prompt="Lee el documento completo y resúmelo", attachments=[{**attachment, "text": full[:100], "truncated": True}])
        self.assertEqual(result["status"], "responded", result)
        reading = result["evidence"]["reads"][0]
        self.assertEqual(reading["id"], "attachment1")
        self.assertEqual(reading["source"], "attachment")
        self.assertTrue(reading["complete"])
        self.assertEqual(reading["read_chars"], len(full))
        self.assertEqual(reading["ranges"], [[0, len(full)]])
        self.assertEqual(result["evidence"]["files_read"], [])

    def test_search_attachment_no_hits_never_counts_as_read(self):
        attachment = {"id": "attachment2", "name": "referencia.txt", "text": "Texto disponible pero no entregado", "kind": "text"}
        self.workspace = Workspace(self.root, self.state, readonly=True, attachments=[attachment])
        client = FakeClient([
            call_response("search_attachment", {"id": "attachment2", "query": "referencia.txt"}),
            text_response("Está vacío."), text_response("Está vacío."), text_response("Está vacío."),
        ])
        result = self.invoke(client, prompt="¿Qué dice el documento adjunto?", attachments=[{"id": "attachment2", "name": "referencia.txt", "chars": 34}])
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["evidence"]["reads"], [])
        self.assertEqual(result["evidence"]["searches"][0]["matches"], 0)

    def test_previous_speed_does_not_appear_as_current_processing_speed(self):
        client = FakeClient([
            call_response("read_file", {"path": "informe.txt"}),
            text_response("Leído"),
        ])
        self.invoke(client)
        processing = [i for i, event in enumerate(self.events) if event.get("phase") == "processing"]
        self.assertEqual(len(processing), 2)
        after = next(e for e in self.events[processing[1]+1:] if e.get("type") == "metrics")
        self.assertEqual(after["speed"], 0)
        self.assertTrue(after["estimated"])

    def test_omitted_history_is_exposed_without_inventing_an_ai_summary(self):
        result = self.invoke(FakeClient([text_response("Hola")]), mode="chat", prompt="Hola", history_omitted=12)
        self.assertTrue(result["metrics"]["compressed"])
        self.assertEqual(result["metrics"]["history_messages_omitted"], 12)
        self.assertEqual(result["metrics"]["compactions"], 0)
        self.assertEqual(result["metrics"]["reduction_kind"], "omission_and_excerpt")

    def test_prior_compacted_flag_does_not_increment_when_nothing_was_removed(self):
        conv = Conversation("system", {"role": "user", "content": "x" * 50000}, [], compacted=True)
        with self.assertRaises(ContextLimitError):
            conv.fit(4096, 1024, [], lambda e: None)
        self.assertEqual(conv.compactions, 0)

    def test_json_4k_can_read_create_and_edit_real_text(self):
        original = (self.root / "informe.txt").read_text()
        client = FakeClient([
            text_response(envelope([("read_file", {"path": "informe.txt"})])),
            text_response(envelope([("write_file", {"path": "copia.txt", "content": original})])),
            text_response(envelope([("replace_text", {"path": "copia.txt", "old": "24", "new": "25"})])),
            text_response(envelope([], "La copia está creada con 25 estudiantes.")),
        ], caps=[])
        result = self.invoke(client, mode="agent", prompt="Lee informe.txt, crea copia.txt con ese contenido y cambia 24 por 25.", options={"num_ctx": 4096, "num_predict": 1024})
        self.assertEqual(result["status"], "verified", result)
        self.assertEqual((self.root / "copia.txt").read_text(), original.replace("24", "25"))
        self.assertIn(original, client.requests[1]["messages"][-1]["content"])
        self.assertEqual(len(result["changes"]), 2)
        self.assertTrue(all(not any(key.startswith("_studio_") for key in message)
                            for payload in client.requests for message in payload["messages"]))

    def test_trimmed_disk_read_is_not_complete_model_context(self):
        (self.root / "informe.txt").write_text("A" * 6000)
        client = FakeClient([
            text_response(envelope([("read_file", {"path": "informe.txt"})])),
            text_response(envelope([], "Leí todo.")),
            text_response(envelope([], "Leí todo.")),
            text_response(envelope([], "Leí todo.")),
        ], caps=[])
        result = self.invoke(client, mode="agent", prompt="Lee el documento informe.txt completo y resume todo el contenido.", options={"num_ctx": 4096, "num_predict": 1024})
        self.assertEqual(result["status"], "incomplete", result)
        disk = result["evidence"]["disk_reads"][0]
        reading = result["evidence"]["reads"][0]
        self.assertTrue(disk["complete"])
        self.assertEqual(disk["read_chars"], 6000)
        self.assertFalse(reading["complete"])
        self.assertFalse(reading["received_complete"])
        self.assertEqual(reading["received_chars"], 1200)
        self.assertLessEqual(reading["read_chars"], 1200)
        self.assertTrue(result["evidence"]["pending_reads"])
        tool_text = client.requests[1]["messages"][-1]["content"]
        self.assertIn('"next_offset":1200', tool_text)
        self.assertNotIn("A" * 1201, tool_text)

    def test_read_removed_before_transport_stops_without_model_loop(self):
        (self.root / "informe.txt").write_text("A" * 6000)
        client = FakeClient([text_response(envelope([("read_file", {"path": "informe.txt"})]))], caps=[])
        result = self.invoke(client, mode="agent", prompt="Lee informe.txt completo. " + "Condiciones adicionales. " * 65,
                             selected_files=["informe.txt"], options={"num_ctx": 4096, "num_predict": 1024})
        self.assertEqual(result["status"], "incomplete", result)
        self.assertEqual(len(client.requests), 1)
        self.assertEqual(result["evidence"]["reads"], [])
        self.assertTrue(result["evidence"]["disk_reads"][0]["complete"])
        pending = result["evidence"]["pending_reads"][0]
        self.assertEqual((pending["path"], pending["offset"]), ("informe.txt", 0))
        self.assertIn("No se envió al modelo", result["text"])

    def test_prior_received_read_is_not_marked_available_after_compaction(self):
        verbose_call = call_response("list_files", {"path": "."})
        verbose_call[0]["message"]["content"] = "Explicación intermedia. " * 300
        client = FakeClient([
            call_response("read_file", {"path": "informe.txt"}),
            verbose_call,
            text_response("El contenido completo sigue disponible."),
        ])
        result = self.invoke(client, mode="agent", prompt="Lee informe.txt completo y después lista la carpeta.",
                             selected_files=["informe.txt"], options={"num_ctx": 4096, "num_predict": 1024})
        self.assertEqual(result["status"], "incomplete", result)
        reading = result["evidence"]["reads"][0]
        self.assertTrue(reading["received_complete"])
        self.assertFalse(reading["complete"])
        self.assertEqual(reading["read_chars"], 0)
        self.assertFalse(reading["in_context"])
        self.assertEqual(len(client.requests), 3)


if __name__ == "__main__":
    unittest.main()

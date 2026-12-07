"""Engine regressions use deterministic Ollama responses, never pretend a GPU run."""
import copy
import json
import pathlib
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from agent_engine import Conversation, ToolFormatError, parse_tool_text, run_agent


def schema(name, properties, required):
    return {"type": "function", "function": {"name": name, "description": name,
        "parameters": {"type": "object", "properties": properties, "required": required}}}

TOOLS = [
    schema("make_directory", {"path": {"type": "string"}}, ["path"]),
    schema("write_file", {"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"]),
    schema("read_file", {"path": {"type": "string"}}, ["path"]),
]


def end(**kwargs):
    return {"done": True, "done_reason": "stop", "prompt_eval_count": 100,
            "eval_count": 20, "eval_duration": 100_000_000, **kwargs}


def text_response(text, **kwargs):
    return [{"message": {"content": text}}, end(**kwargs)]


def call_response(name, arguments, **kwargs):
    return [{"message": {"tool_calls": [{"function": {"name": name, "arguments": arguments}}]}}, end(**kwargs)]


def envelope(actions, message=""):
    return json.dumps({"actions": [{"name": name, "arguments": args} for name, args in actions], "message": message})


class FakeClient:
    def __init__(self, responses, caps=None):
        self.responses = list(responses)
        self.requests = []
        self.caps = ["tools", "thinking"] if caps is None else caps

    def json(self, path, data=None):
        assert path == "/api/show"
        return {"capabilities": self.caps}

    def stream_chat(self, payload, stop):
        self.requests.append(copy.deepcopy(payload))
        if not self.responses:
            raise AssertionError("No more mock responses")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if callable(response):
            yield from response(stop)
        else:
            yield from response


class FakeWorkspace:
    def __init__(self, root):
        self.root = pathlib.Path(root)
        self.calls = []

    def tools(self, mode, allow_tests=False):
        # Deliberately includes writes in plan: the engine must filter them too.
        return copy.deepcopy(TOOLS)

    def execute(self, name, args, stop=None):
        self.calls.append((name, args))
        if args.get("path") == "error":
            raise ValueError("No permission")
        path = pathlib.Path(args.get("path", "."))
        if not path.is_absolute():
            path = self.root / path
        try:
            relative = str(path.relative_to(self.root))
        except ValueError:
            raise ValueError("Outside workspace")
        if name == "make_directory":
            before = path.exists()
            path.mkdir(parents=True, exist_ok=True)
            return {"ok": True, "verified": path.is_dir(), "changed": not before, "path": relative, "message": "Created"}
        if name == "write_file":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(args["content"])
            return {"ok": True, "verified": path.read_text() == args["content"], "changed": True, "path": relative, "message": "Written"}
        if name == "read_file":
            return {"ok": True, "verified": True, "changed": False, "path": relative, "text": path.read_text()}
        raise ValueError("Unknown tool")


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = FakeWorkspace(self.tmp.name)
        self.events = []
        self.stop = threading.Event()

    def tearDown(self):
        self.tmp.cleanup()

    def run(self, result=None):
        # unittest owns run; named helper below prevents accidental overrides.
        return super().run(result)

    def invoke(self, client, *, mode="agent", prompt="Crea una carpeta y un archivo", options=None, history=None, attachments=None):
        return run_agent(client=client, workspace=self.workspace,
                         request={"model": "test:3b", "mode": mode, "prompt": prompt,
                                  "options": options or {}, "attachments": attachments or []},
                         history=history or [], emit=self.events.append, stop=self.stop)

    def test_native_creates_actual_folder_and_file_and_accounts_all_steps(self):
        client = FakeClient([
            call_response("make_directory", {"path": "amor"}),
            call_response("write_file", {"path": "amor/hola.txt", "content": "Hola"}),
            text_response("Listo"),
        ])
        result = self.invoke(client)
        self.assertEqual(result["status"], "verified")
        self.assertEqual((self.workspace.root / "amor/hola.txt").read_text(), "Hola")
        self.assertEqual(len(result["changes"]), 2)
        self.assertEqual(result["metrics"]["total_input_tokens"], 300)
        self.assertEqual(result["metrics"]["total_output_tokens"], 60)
        self.assertEqual(client.requests[1]["messages"][-1]["role"], "tool")
        self.assertEqual(client.requests[1]["messages"][-1]["tool_name"], "make_directory")
        self.assertFalse(client.requests[0]["think"])

    def test_exact_screenshot_json_absolute_path_executes_not_prints(self):
        path = str(self.workspace.root / "amorcito")
        client = FakeClient([
            text_response(json.dumps({"name": "make_directory", "arguments": {"path": path}})),
            text_response(envelope([], "La carpeta está creada.")),
        ])
        result = self.invoke(client)
        self.assertEqual(result["status"], "verified")
        self.assertTrue((self.workspace.root / "amorcito").is_dir())
        self.assertEqual(result["protocol"], "json")
        self.assertNotIn("tools", client.requests[1])
        self.assertIsInstance(client.requests[1]["format"], dict)

    def test_model_without_native_tools_uses_typed_format_first(self):
        client = FakeClient([
            text_response(envelope([("write_file", {"path": "nota.txt", "content": "Datos"})])),
            text_response(envelope([], "Guardado.")),
        ], caps=["completion"])
        result = self.invoke(client)
        self.assertEqual(result["status"], "verified")
        self.assertNotIn("tools", client.requests[0])
        self.assertNotIn("think", client.requests[0])
        schema_obj = client.requests[0]["format"]
        variants = schema_obj["properties"]["actions"]["items"]["anyOf"]
        self.assertIn("write_file", [v["properties"]["name"]["enum"][0] for v in variants])

    def test_unsupported_native_protocol_falls_back(self):
        client = FakeClient([
            ValueError("model does not support tools"),
            text_response(envelope([("make_directory", {"path": "folder"})])),
            text_response(envelope([], "Listo")),
        ])
        result = self.invoke(client)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["protocol"], "json")
        self.assertTrue((self.workspace.root / "folder").is_dir())

    def test_instructions_answer_gets_one_repair_then_honest_no_changes(self):
        client = FakeClient([
            text_response("Ejecuta mkdir amor."),
            text_response(envelope([], "No tengo suficiente información.")),
        ])
        result = self.invoke(client)
        self.assertEqual(result["status"], "responded")
        self.assertEqual(self.workspace.calls, [])
        self.assertEqual(result["text"], "No tengo suficiente información.")
        self.assertEqual(result["evidence"]["write_operations"], 0)
        self.assertEqual(len(client.requests), 2)

    def test_invalid_typed_batch_does_not_execute_valid_prefix(self):
        client = FakeClient([
            text_response(envelope([
                ("make_directory", {"path": "must-not-exist"}),
                ("write_file", {"path": 123, "content": "wrong"}),
            ])),
            text_response(envelope([("make_directory", {"path": "correct"})])),
            text_response(envelope([], "Listo")),
        ], caps=["completion"])
        result = self.invoke(client)
        self.assertFalse((self.workspace.root / "must-not-exist").exists())
        self.assertTrue((self.workspace.root / "correct").exists())
        self.assertEqual(result["status"], "verified")

    def test_native_fragmented_arguments_are_assembled_once(self):
        client = FakeClient([
            [
                {"message": {"tool_calls": [{"function": {"index": 0, "name": "make_directory", "arguments": '{"path":'}}]}},
                {"message": {"tool_calls": [{"function": {"index": 0, "arguments": '"fragmented"}'}}]}},
                end(),
            ], text_response("Listo"),
        ])
        result = self.invoke(client)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(len(self.workspace.calls), 1)
        self.assertTrue((self.workspace.root / "fragmented").is_dir())

    def test_truncated_generation_never_executes_even_complete_prefix(self):
        client = FakeClient([call_response("make_directory", {"path": "never"}, done_reason="length")])
        result = self.invoke(client)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(self.workspace.calls, [])
        self.assertFalse((self.workspace.root / "never").exists())

    def test_cancel_during_generation_prevents_tool(self):
        def stream(stop):
            yield {"message": {"tool_calls": [{"function": {"name": "make_directory", "arguments": {"path": "never"}}}]}}
            stop.set()
            yield end()
        result = self.invoke(FakeClient([stream]))
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(self.workspace.calls, [])

    def test_cancel_between_calls_prevents_next_write(self):
        original = self.workspace.execute
        def execute(name, args, stop=None):
            res = original(name, args, stop)
            stop.set()
            return res
        self.workspace.execute = execute
        client = FakeClient([text_response(envelope([
            ("make_directory", {"path": "first"}),
            ("make_directory", {"path": "second"}),
        ]))], caps=["completion"])
        result = self.invoke(client)
        self.assertEqual(result["status"], "cancelled")
        self.assertTrue((self.workspace.root / "first").exists())
        self.assertFalse((self.workspace.root / "second").exists())
        self.assertEqual(len(result["changes"]), 1)

    def test_chat_never_executes_json(self):
        client = FakeClient([text_response('{"name":"make_directory","arguments":{"path":"never"}}')])
        result = self.invoke(client, mode="chat")
        self.assertEqual(result["status"], "responded")
        self.assertEqual(self.workspace.calls, [])
        self.assertNotIn("tools", client.requests[0])

    def test_plan_does_not_expose_or_execute_writes(self):
        client = FakeClient([
            call_response("make_directory", {"path": "never"}),
            text_response(envelope([], "Solo puedo analizar.")),
        ])
        result = self.invoke(client, mode="plan")
        self.assertEqual(self.workspace.calls, [])
        self.assertNotIn("make_directory", [t["function"]["name"] for t in client.requests[0]["tools"]])
        self.assertNotEqual(result["status"], "verified")

    def test_outside_absolute_path_error_not_success(self):
        client = FakeClient([
            call_response("make_directory", {"path": "/outside-should-never-exist"}),
            text_response("No pude crear la carpeta."),
        ])
        result = self.invoke(client)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["changes"], [])
        self.assertIn("Outside workspace", result["errors"][0]["message"])
        self.assertTrue(any(e.get("type") == "action" and e.get("status") == "error" for e in self.events))

    def test_huge_latest_request_is_not_silently_truncated(self):
        client = FakeClient([])
        result = self.invoke(client, prompt="x" * 50000, options={"num_ctx": 4096, "num_predict": 512})
        self.assertEqual(result["status"], "error")
        self.assertEqual(client.requests, [])
        self.assertIn("Divide los adjuntos", result["text"])

    def test_old_history_compacts_while_current_prompt_survives_exactly(self):
        current = "Analiza esta nueva solicitud completa."
        client = FakeClient([text_response("Análisis")])
        result = self.invoke(client, mode="plan", prompt=current,
                             history=[{"role": "user", "content": "very old " * 5000}],
                             options={"num_ctx": 8192, "num_predict": 1024})
        self.assertTrue(result["metrics"]["compressed"])
        self.assertEqual(client.requests[0]["messages"][-1]["content"], current)
        self.assertFalse(any("very old" in m.get("content", "") for m in client.requests[0]["messages"]))

    def test_connection_ends_without_done_does_not_execute(self):
        client = FakeClient([[{"message": {"tool_calls": [{"function": {"name": "make_directory", "arguments": {"path": "never"}}}]}}]])
        result = self.invoke(client)
        self.assertEqual(result["status"], "error")
        self.assertEqual(self.workspace.calls, [])

    def test_invalid_thinking_level_is_not_sent_unverified(self):
        result = self.invoke(FakeClient([text_response("OK")]), mode="chat", options={"think": "max"})
        self.assertEqual(result["status"], "responded")
        self.assertTrue(any(e.get("type") == "warning" and "esfuerzo" in e.get("text", "") for e in self.events))

    def test_nonvision_model_refuses_images_before_generation(self):
        client = FakeClient([], caps=["completion", "tools"])
        result = self.invoke(client, attachments=[{"name": "photo.png", "image": "abcd"}])
        self.assertEqual(result["status"], "error")
        self.assertEqual(client.requests, [])
        self.assertIn("no admite imágenes", result["text"])

    def test_invalid_tool_json_after_an_actual_action_is_not_final_success(self):
        client = FakeClient([
            call_response("make_directory", {"path": "good"}),
            text_response('{"name":"shell","arguments":{"command":"bad"}}'),
            text_response(envelope([], "Terminé")),
        ])
        result = self.invoke(client)
        self.assertTrue((self.workspace.root / "good").is_dir())
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(len(self.workspace.calls), 1)
        self.assertTrue(result["unresolved_errors"])
        self.assertEqual(len(client.requests), 3)

    def test_receipt_names_only_actual_verified_paths(self):
        client = FakeClient([
            call_response("make_directory", {"path": "real"}),
            text_response("Creé real e imaginaria"),
        ])
        result = self.invoke(client)
        self.assertEqual(result["text"], "Creé real e imaginaria")
        self.assertNotIn("Registro del servidor:", result["text"])
        self.assertEqual(result["evidence"]["files_changed"], ["real"])
        self.assertEqual([x["path"] for x in result["changes"]], ["real"])

    def test_json_protocol_never_sends_private_metadata_fields(self):
        client = FakeClient([
            text_response(envelope([("make_directory", {"path": "one"})])),
            text_response(envelope([], "OK")),
        ], caps=["completion"])
        self.invoke(client)
        for req in client.requests:
            for msg in req["messages"]:
                self.assertNotIn("_studio_result", msg)


class RealWorkspaceRegression(unittest.TestCase):
    def test_screenshot_json_creates_directory_and_file_on_disk(self):
        from workspace_tools import Workspace
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp) / "project"
            root.mkdir()
            state = pathlib.Path(temp) / "state"
            workspace = Workspace(root, state)
            client = FakeClient([
                text_response(json.dumps({"name": "make_directory", "arguments": {"path": str(root / "amorcito")}})),
                text_response(envelope([("write_file", {"path": str(root / "amorcito/hola.py"), "content": 'print("Hola mundo")\n'})])),
                text_response(envelope([("check_file", {"path": "amorcito/hola.py"})])),
                text_response(envelope([], "Creé la carpeta y el archivo; la sintaxis es válida.")),
            ])
            events = []
            result = run_agent(client=client, workspace=workspace,
                request={"model": "test:3b", "mode": "agent", "prompt": "Crea una carpeta amorcito con hola.py que imprima Hola mundo", "options": {}},
                history=[], emit=events.append, stop=threading.Event())
            self.assertEqual(result["status"], "verified", result)
            self.assertEqual((root / "amorcito/hola.py").read_text(), 'print("Hola mundo")\n')
            self.assertEqual(len(workspace.changes), 2)
            self.assertEqual(len(result["changes"]), 2)
            self.assertTrue((state / "changes.jsonl").is_file())
            self.assertEqual(sum(e.get("status") == "success" for e in events if e.get("type") == "action"), 3)
            self.assertEqual(result["metrics"]["total_output_tokens"], 80)

    def test_failed_write_then_successful_read_remains_incomplete(self):
        from workspace_tools import Workspace
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp) / "project"
            root.mkdir()
            (root / "existing.txt").write_text("Keep me")
            workspace = Workspace(root, pathlib.Path(temp) / "state")
            client = FakeClient([
                call_response("write_file", {"path": "existing.txt", "content": "Wrong overwrite"}),
                call_response("read_file", {"path": "existing.txt"}),
                text_response("Listo"),
            ])
            result = run_agent(client=client, workspace=workspace,
                request={"model": "test:4b", "mode": "agent", "prompt": "Cambia el texto", "options": {}},
                history=[], emit=lambda e: None, stop=threading.Event())
            self.assertEqual(result["status"], "incomplete")
            self.assertEqual((root / "existing.txt").read_text(), "Keep me")
            self.assertEqual(result["unresolved_errors"][0]["name"], "write_file")

    def test_equivalent_write_repairs_only_the_same_path_failure(self):
        from workspace_tools import Workspace
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp) / "project"
            root.mkdir()
            (root / "existing.txt").write_text("Keep me")
            workspace = Workspace(root, pathlib.Path(temp) / "state")
            client = FakeClient([
                call_response("write_file", {"path": str(root / "existing.txt"), "content": "Correct me"}),
                call_response("read_file", {"path": "existing.txt"}),
                call_response("replace_text", {"path": "existing.txt", "old": "Keep", "new": "Correct"}),
                text_response("Listo"),
            ])
            result = run_agent(client=client, workspace=workspace,
                request={"model": "test:4b", "mode": "agent", "prompt": "Cambia Keep por Correct", "options": {}},
                history=[], emit=lambda e: None, stop=threading.Event())
            self.assertEqual(result["status"], "verified")
            self.assertEqual((root / "existing.txt").read_text(), "Correct me")
            self.assertFalse(result["unresolved_errors"])
            self.assertTrue(result["errors"], "Historical error must stay in the audit")

    def test_syntax_failure_is_cleared_only_by_a_new_real_automatic_check(self):
        from workspace_tools import Workspace
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp) / "project"
            root.mkdir()
            workspace = Workspace(root, pathlib.Path(temp) / "state")
            client = FakeClient([
                call_response("write_file", {"path": "bad.py", "content": "def broken("}),
                call_response("check_file", {"path": "bad.py"}),
                call_response("write_file", {"path": "bad.py", "content": "print(1)"}),
                text_response("Ya funciona"),
            ])
            result = run_agent(client=client, workspace=workspace,
                request={"model": "test:4b", "mode": "agent", "prompt": "Crea un programa válido", "options": {}},
                history=[], emit=lambda e: None, stop=threading.Event())
            self.assertEqual(result["status"], "verified")
            self.assertFalse(result["unresolved_errors"])
            checks = result["evidence"]["checks"]
            self.assertEqual(len(checks), 2)
            self.assertFalse(checks[0]["ok"])
            self.assertTrue(checks[1]["ok"])
            self.assertTrue(checks[1]["automatic"])
            self.assertEqual(checks[1]["source_sha256"], result["changes"][-1]["sha256"])

    def test_real_existing_file_read_edit_backups_and_verification(self):
        from workspace_tools import Workspace
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp) / "project"
            root.mkdir()
            (root / "example.txt").write_text("Primera línea\nConservar esto\n")
            workspace = Workspace(root, pathlib.Path(temp) / "state")
            client = FakeClient([
                call_response("read_file", {"path": "example.txt"}),
                call_response("replace_text", {"path": "example.txt", "old": "Primera", "new": "Nueva"}),
                text_response("Cambio aplicado"),
            ])
            result = run_agent(client=client, workspace=workspace,
                request={"model": "test:4b", "mode": "agent", "prompt": "Cambia Primera por Nueva", "options": {}},
                history=[], emit=lambda e: None, stop=threading.Event())
            self.assertEqual(result["status"], "verified", result)
            self.assertEqual((root / "example.txt").read_text(), "Nueva línea\nConservar esto\n")
            backup = pathlib.Path(result["changes"][0]["backup"])
            self.assertEqual(backup.read_text(), "Primera línea\nConservar esto\n")
            self.assertTrue(result["changes"][0]["verified"])


class ParserTests(unittest.TestCase):
    def test_exact_fenced_json(self):
        calls, message = parse_tool_text('```json\n{"name":"make_directory","arguments":{"path":"amor"}}\n```', TOOLS)
        self.assertEqual(calls[0]["function"]["arguments"]["path"], "amor")

    def test_prose_with_json_example_is_not_executed(self):
        with self.assertRaises(ToolFormatError):
            parse_tool_text('Ejemplo, no ejecutarlo:\n{"name":"make_directory","arguments":{"path":"no"}}', TOOLS)

    def test_nested_document_is_not_treated_as_a_tool(self):
        with self.assertRaises(ToolFormatError):
            parse_tool_text('{"document":{"name":"make_directory","arguments":{"path":"no"}}}', TOOLS)

    def test_unknown_tool_and_extra_args_are_rejected(self):
        for text in ['{"name":"shell","arguments":{"command":"touch bad"}}',
                     '{"name":"make_directory","arguments":{"path":"a","sudo":true}}']:
            with self.assertRaises(ToolFormatError):
                parse_tool_text(text, TOOLS)

    def test_duplicate_keys_are_rejected(self):
        with self.assertRaises(ToolFormatError):
            parse_tool_text('{"name":"read_file","name":"write_file","arguments":{}}', TOOLS)

    def test_argument_string_supported_but_must_be_object(self):
        text = json.dumps({"name": "make_directory", "arguments": '{"path":"correct"}'})
        calls, _ = parse_tool_text(text, TOOLS)
        self.assertEqual(calls[0]["function"]["arguments"], {"path": "correct"})

    def test_history_compaction_never_breaks_native_tool_pair(self):
        conv = Conversation("system", {"role": "user", "content": "keep"}, [])
        conv.ledger = [{"tool": "write_file", "path": "a", "verified": True, "changed": True}]
        conv.rounds = [[{"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "write_file", "arguments": {"content": "x" * 12000}}}]},
                        {"role": "tool", "tool_name": "write_file", "content": '{"ok":true}'}]]
        messages, _ = conv.fit(4096, 1024, [], lambda e: None)
        self.assertFalse(any(m["role"] == "tool" for m in messages))
        self.assertIn('"verified":true', messages[0]["content"])
        self.assertEqual(messages[-1]["content"], "keep")


if __name__ == "__main__":
    unittest.main()

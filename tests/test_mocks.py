import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import httpx
from langchain_core.documents import Document

from chat_model import ChatModel
from evaluate_generation import generate, TRIAGE_CASES
from evaluate_resolution import CASES
from ticket_service import Review, TicketInput, TicketService, TicketStore
from triage_langgraph import ResolutionAgent, TicketTriageAgent


class TestModelMocks(unittest.TestCase):
    def setUp(self):
        self.model = Mock(spec=ChatModel)
        self.ticket = {"ticket_id": 11481, "text": "Login failed", "service": "Workspace"}
        self.valid = {"queue": "Technical Support", "priority": "medium", "type": "Incident",
                      "reason": "Login fails intermittently."}

    def test_bad_output_or_empty_input(self):
        agent = TicketTriageAgent(self.model)
        with self.assertRaises(ValueError):
            agent.triage({"text": "  "})
        self.model.generate_json.assert_not_called()
        for bad in [{"queue": "Unknown"}, {"priority": "urgent"}, {"reason": ""}, {"action": "assign"}]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.model.generate_json.return_value = {**self.valid, **bad}
                agent.triage(self.ticket)

    def test_no_self_retrieval_or_repeated_chunks(self):
        retriever = Mock()
        retriever.invoke.return_value = [
            Document(page_content="sample", metadata={"ticket_id": i}) for i in [11481, 1, 1, 2, 3]]
        self.model.generate_json.return_value = self.valid
        result = TicketTriageAgent(self.model, retriever, rag_top_k=2).triage(self.ticket)
        retriever.invoke.assert_called_once_with("Login failed")
        self.assertEqual(result["retrieved_ticket_ids"], [1, 2])
        messages = self.model.generate_json.call_args.args[0]
        self.assertEqual(len(json.loads(messages[-1]["content"])["history"]), 2)

    @patch("triage_langgraph.search_approved_kb")
    @patch("triage_langgraph.find_active_incidents")
    def test_model_observes_tool_result(self, status, kb):
        status.return_value = {"incident": {"id": "INC-500"}}
        self.model.generate_json.side_effect = [
            {"step": "find_active_incidents", "reason": "Check current status."},
            {"step": "link_incident", "reason": "Matched INC-500."},
        ]
        result = ResolutionAgent(planner=self.model).investigate(self.ticket)
        self.assertEqual(result["step"], "link_incident")
        self.assertIn("INC-500", self.model.generate_json.call_args.args[0][1]["content"])
        status.assert_called_once_with(None, "Workspace", "login")
        kb.assert_not_called()

    @patch("triage_langgraph.find_active_incidents", side_effect=[TimeoutError(), {"incident": None}])
    def test_timeout_retry_has_no_write(self, lookup):
        with tempfile.TemporaryDirectory() as folder:
            service = TicketService(TicketStore(Path(folder) / "support.db"))
            ticket = service.create(TicketInput(subject="Login", body="Failed", service="Analytics"))
            self.assertEqual(ticket["status"], "error")
            retried = service.review(ticket["id"], Review(action="retry", version=1))
            self.assertEqual(retried["status"], "waiting_approval")
            self.assertIsNone(retried["operation"])
            self.assertEqual(lookup.call_args_list, [call(service.store, "Analytics", "login"), call(service.store, "Analytics", "login")])

    @patch("chat_model.httpx.post")
    def test_chat_transport(self, post):
        with patch.dict(os.environ, {"CHAT_MODEL": "test", "CHAT_BASE_URL": "https://example.invalid/v1",
                                    "CHAT_API_KEY": "test-only"}):
            model = ChatModel()
        request = httpx.Request("POST", model.url)
        response = {"choices": [{"message": {"content": json.dumps(self.valid)}}]}
        post.return_value = httpx.Response(200, request=request, json=response)
        self.assertEqual(model.generate_json([]), self.valid)
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer test-only")
        post.return_value = httpx.Response(503, request=request)
        with self.assertRaises(httpx.HTTPStatusError):
            model.generate_json([])

    def test_report_includes_failures_and_original_generation(self):
        with tempfile.TemporaryDirectory() as folder:
            triage = Path(folder) / "triage.json"
            scenarios = Path(folder) / "cases.json"
            output = Path(folder) / "results.json"
            triage.write_text(json.dumps(json.loads(TRIAGE_CASES.read_text())[:2]))
            scenarios.write_text(json.dumps(json.loads(CASES.read_text())[:1]))
            self.model.generate_json.side_effect = [
                {"priority": "wrong"}, self.valid, self.valid,
                {"step": "find_active_incidents", "reason": "Check."},
                {"step": "link_incident", "reason": "Matched."},
            ]
            with patch("builtins.print"):
                summary = generate(self.model, "mock", output, triage, scenarios)
            self.assertEqual(summary["invalid_outputs"], 1)
            rows = json.loads(output.read_text())["cases"]
            self.assertEqual(rows[0]["generations"], [{"priority": "wrong"}])
            self.assertEqual(rows[-1]["generations"][-1]["step"], "link_incident")
            self.assertEqual(len(output.with_suffix(".jsonl").read_text().splitlines()), 3)

    def test_complete_replay_without_network(self):
        def answer(messages):
            data = json.loads(messages[-1]["content"])
            if "current_ticket" in data:
                self.assertNotIn("reference", data)
                return self.valid.copy()
            return {"step": data["allowed_steps"][0], "reason": "Scripted test step."}

        self.model.generate_json.side_effect = answer
        with tempfile.TemporaryDirectory() as folder, patch("builtins.print"):
            output = Path(folder) / "mock.json"
            summary = generate(self.model, "mock", output)
            self.assertEqual(summary["invalid_outputs"], 0)
            # A constant classifier misroutes the billing and product examples.
            self.assertEqual(summary["resolution"]["unexpected_write"], 4)
            self.assertEqual(summary["resolution"]["success"], summary["resolution"]["count"] - 4)
            self.assertEqual(len(output.with_suffix(".jsonl").read_text().splitlines()),
                             summary["triage_count"] + summary["resolution"]["count"])


class TestGeminiSettings(unittest.TestCase):
    @patch.dict(os.environ, {}, clear=True)
    @patch("chat_model.httpx.post")
    def test_local_key_stays_on_server(self, post):
        from app import create_app
        from starlette.testclient import TestClient
        from ticket_service import load_service

        with tempfile.TemporaryDirectory() as folder:
            os.environ["DATABASE_URL"] = str(Path(folder) / "desk.db")
            path = Path(folder) / ".env"
            path.write_text("GEMINI_API_KEY=local-test-only\nGEMINI_MODEL=test-model\n")
            with patch("chat_model.ENV_FILE", path):
                service = load_service()
            self.assertNotIn("GEMINI_API_KEY", os.environ)
            post.return_value = httpx.Response(403, request=httpx.Request("POST", "https://example.invalid"),
                                               text="local-test-only")
            with TestClient(create_app(service)) as client:
                result = client.post("/api/tickets", json={"subject": "Login", "body": "Failed", "mode": "workflow"})
                self.assertEqual(result.json()["status"], "error")
                self.assertNotIn("local-test-only", result.text)
                self.assertNotIn("local-test-only", client.get("/api/tickets").text)
                self.assertEqual(client.get("/.env").status_code, 404)
            self.assertEqual(post.call_args.args[0], "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
            self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer local-test-only")
            self.assertEqual(post.call_args.kwargs["json"]["model"], "test-model")

    @patch("chat_model.dotenv_values")
    def test_hosted_and_custom_endpoints_ignore_local_secrets(self, read):
        from chat_model import gemini_settings

        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(gemini_settings(hosted=True)[1])
            os.environ["GEMINI_API_KEY"] = "server-test-only"
            self.assertEqual(ChatModel().key, "server-test-only")
            os.environ.update(CHAT_MODEL="test", CHAT_BASE_URL="https://example.invalid/v1")
            self.assertIsNone(ChatModel().key)
        read.assert_not_called()

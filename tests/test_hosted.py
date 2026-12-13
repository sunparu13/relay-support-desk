import os
import tempfile
import unittest
from unittest.mock import patch

from starlette.testclient import TestClient

from hosted import hosted_app
from ticket_service import TicketService, TicketStore, load_service


class TestHostedDesk(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = TicketStore(directory.name + "/test.db")
        self.env = patch.dict(os.environ, {"DATABASE_URL": "postgresql://unused", "DESK_PASSWORD": "sandbox-pass"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(hosted_app(TicketService(self.store)))
        self.addCleanup(self.client.close)

    def test_requires_credentials_for_api_and_console(self):
        for path in ["/", "/api/tickets", "/api/tickets/1/review"]:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 401)
        self.client.auth = ("reviewer", "wrong")
        self.assertEqual(self.client.get("/api/tickets").status_code, 401)

    def test_authenticated_demo_and_review(self):
        self.client.auth = ("reviewer", "sandbox-pass")
        self.assertEqual(self.client.get("/").status_code, 200)
        payload = {"subject": "Login", "body": "Cannot sign in", "service": "Workspace"}
        result = self.client.post("/api/tickets", json=payload)
        self.assertEqual(result.status_code, 200)
        self.assertIn("no-store", result.headers["cache-control"])
        url = f"/api/tickets/{result.json()['id']}/review"
        review = {"action": "approve", "version": 1}
        blocked = self.client.post(url, json=review, headers={"sec-fetch-site": "cross-site"})
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(self.client.post(url, json=review).json()["status"], "assigned")

    @patch("ticket_service.TicketStore")
    def test_model_modes_require_server_configuration(self, store):
        store.return_value = self.store
        for key in ("", "test-server-key"):
            env = {"DATABASE_URL": "postgresql://unused", "DESK_PASSWORD": "sandbox-pass",
                   "GEMINI_API_KEY": key}
            with self.subTest(configured=bool(key)), patch.dict(os.environ, env, clear=True):
                service = load_service(hosted=True)
                with TestClient(hosted_app(service)) as client:
                    client.auth = ("reviewer", "sandbox-pass")
                    response = client.get("/api/tickets")
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["agent_available"], bool(key))
                    self.assertNotIn("test-server-key", response.text)
                    if not key:
                        for mode in ("workflow", "agent", "auto"):
                            payload = {"subject": "Login", "body": "Cannot sign in", "mode": mode}
                            result = client.post("/api/tickets", json=payload)
                            self.assertEqual(result.status_code, 422)
                            self.assertIn("requires a configured model", result.json()["error"])

    def test_missing_config_never_uses_local_disk(self):
        with patch.dict(os.environ, {"DATABASE_URL": "runs/temp.db"}):
            self.assertEqual(self.client.get("/api/tickets").status_code, 503)
            with self.assertRaises(ValueError):
                load_service(hosted=True)
        with patch.dict(os.environ, {"DESK_PASSWORD": ""}):
            self.assertEqual(self.client.get("/").status_code, 503)

    def test_local_modes_blocked_before_database_connection(self):
        for key in ["USE_BASELINE", "USE_MCP", "LOCAL_MODEL_PATH"]:
            with self.subTest(key=key), patch.dict(os.environ, {key: "1"}):
                with self.assertRaises(ValueError):
                    load_service(hosted=True)

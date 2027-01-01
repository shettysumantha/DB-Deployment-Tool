import json
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from core.ai_assistant import ollama_service


class FakeOllamaResponse:
    status = 200

    def read(self, _limit):
        return json.dumps({"response": "Use a disposable local demo database."}).encode("utf-8")


class FakeSqlResponse:
    status = 200

    def read(self, _limit):
        return json.dumps({
            "response": "```sql\nSELECT 1;\n```",
        }).encode("utf-8")


class FakeOllamaConnection:
    def __init__(self, host, port, timeout):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.request_args = None

    def request(self, method, path, body, headers):
        self.request_args = (method, path, json.loads(body), headers)

    def getresponse(self):
        return getattr(self, "response", FakeOllamaResponse())

    def close(self):
        pass


class OllamaServiceTests(unittest.TestCase):
    def test_assistant_is_disabled_by_default(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(ollama_service.assistant_enabled())

    def test_rejects_credentials_and_sql_definitions(self):
        unsafe_prompts = (
            "PG_PASSWORD=my-secret-value",
            "My password is my-secret-value",
            "postgresql://demo:secret@127.0.0.1/demo_db",
            "CREATE FUNCTION public.demo() RETURNS void AS $$ BEGIN END; $$ LANGUAGE plpgsql;",
            "SELECT * FROM app_security.users;",
        )
        for prompt in unsafe_prompts:
            with self.subTest(prompt=prompt), self.assertRaises(
                ollama_service.UnsafePromptError
            ):
                ollama_service._validate_prompt(prompt)

    def test_rejects_non_loopback_ollama_url(self):
        with patch.dict(os.environ, {
            "AI_ASSISTANT_ENABLED": "true",
            "OLLAMA_BASE_URL": "http://example.com:11434",
        }):
            with self.assertRaises(ollama_service.AssistantError):
                ollama_service.generate_answer("How do I prepare a safe demo?")

    def test_sends_question_only_to_loopback_ollama(self):
        connection = FakeOllamaConnection("127.0.0.1", 11434, 30)
        with patch.dict(os.environ, {
            "AI_ASSISTANT_ENABLED": "true",
            "OLLAMA_BASE_URL": "http://127.0.0.1:11434",
            "OLLAMA_MODEL": "qwen2.5:3b",
        }), patch.object(
            ollama_service, "HTTPConnection", return_value=connection
        ) as connect:
            answer = ollama_service.generate_answer("How do I prepare a safe demo?")

        self.assertEqual(answer, "Use a disposable local demo database.")
        connect.assert_called_once_with("127.0.0.1", 11434, timeout=120)
        method, path, payload, headers = connection.request_args
        self.assertEqual((method, path), ("POST", "/api/generate"))
        self.assertEqual(payload["model"], "qwen2.5:3b")
        self.assertFalse(payload["stream"])
        self.assertIn("How do I prepare a safe demo?", payload["prompt"])
        self.assertEqual(headers["Content-Type"], "application/json")

    def test_generates_only_unwrapped_read_only_sql(self):
        connection = FakeOllamaConnection("127.0.0.1", 11434, 120)
        connection.response = FakeSqlResponse()
        with patch.dict(os.environ, {
            "AI_ASSISTANT_ENABLED": "true",
            "OLLAMA_BASE_URL": "http://127.0.0.1:11434",
            "OLLAMA_MODEL": "qwen2.5:3b",
        }), patch.object(
            ollama_service, "HTTPConnection", return_value=connection
        ):
            sql = ollama_service.generate_sql("Show a simple database health check")

        self.assertEqual(sql, "SELECT 1;")
        self.assertIn("read-only SELECT query", connection.request_args[2]["prompt"])


class AssistantRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from core.security import security_service

        with patch.object(security_service, "initialize_security", return_value=True):
            import app as app_module
        cls.app_module = app_module

    def setUp(self):
        self.patches = [
            patch.object(self.app_module, "ensure_security_initialized", return_value=True),
            patch.object(
                self.app_module,
                "user_session_state",
                return_value={
                    "is_active": True,
                    "session_version": 1,
                    "must_change_password": False,
                },
            ),
            patch.object(self.app_module, "_permission_granted", return_value=False),
        ]
        for active_patch in self.patches:
            active_patch.start()
        self.addCleanup(self._stop_patches)
        self.client = self.app_module.app.test_client()
        with self.client.session_transaction() as user_session:
            user_session["user_id"] = 7
            user_session["session_version"] = 1
            user_session["_csrf_token"] = "test-csrf"

    def _stop_patches(self):
        for active_patch in reversed(self.patches):
            active_patch.stop()

    def test_assistant_chat_requires_csrf_token(self):
        response = self.client.post(
            "/api/assistant/chat",
            json={"message": "How do I prepare a safe demo?"},
        )

        self.assertEqual(response.status_code, 400)

    def test_assistant_chat_returns_local_answer(self):
        with patch.object(self.app_module, "assistant_enabled", return_value=True), patch.object(
            self.app_module, "generate_answer", return_value="Use a disposable database."
        ) as generate:
            response = self.client.post(
                "/api/assistant/chat",
                json={"message": "How do I prepare a safe demo?"},
                headers={"X-CSRFToken": "test-csrf"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"answer": "Use a disposable database."})
        generate.assert_called_once_with("How do I prepare a safe demo?")

    def test_assistant_page_requires_login(self):
        with self.client.session_transaction() as user_session:
            user_session.clear()

        response = self.client.get("/assistant")

        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.location)

    def test_force_login_clears_stale_session_and_preserves_return_target(self):
        with patch.object(self.app_module, "admin_exists", return_value=True):
            response = self.client.get(
                "/login?force=1&next=%2Fairflow%23run-monitor"
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'value="/airflow#run-monitor"', response.data)
        self.assertIn("dba_platform_session=", response.headers["Set-Cookie"])
        with self.client.session_transaction() as user_session:
            self.assertNotIn("user_id", user_session)

    def test_login_redirects_only_to_safe_local_return_targets(self):
        user = {
            "user_id": 12,
            "username": "test-user",
            "session_version": 1,
            "must_change_password": False,
        }
        with patch.object(self.app_module, "authenticate", return_value=user):
            response = self.client.post(
                "/login",
                data={
                    "identifier": "test-user",
                    "password": "test-password",
                    "next": "/airflow#run-monitor",
                },
                headers={"X-CSRFToken": "test-csrf"},
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/airflow#run-monitor")
        with self.client.session_transaction() as user_session:
            user_session["_csrf_token"] = "test-csrf"

        with patch.object(self.app_module, "authenticate", return_value=user):
            response = self.client.post(
                "/login",
                data={
                    "identifier": "test-user",
                    "password": "test-password",
                    "next": "//external.example/path",
                },
                headers={"X-CSRFToken": "test-csrf"},
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/dashboard")

    def test_expired_login_csrf_returns_to_login_with_a_fresh_form(self):
        with self.client.session_transaction() as user_session:
            user_session.clear()
            user_session["_csrf_token"] = "current-session-token"

        response = self.client.post(
            "/login",
            data={
                "identifier": "test-user",
                "password": "test-password",
                "csrf_token": "expired-form-token",
                "next": "/airflow#run-monitor",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn("error=csrf", response.location)
        self.assertIn("next=/airflow%23run-monitor", response.location)
        with patch.object(self.app_module, "admin_exists", return_value=True):
            login_response = self.client.get(response.location)

        self.assertEqual(login_response.status_code, 200)
        self.assertIn(b"Your sign-in page expired", login_response.data)
        self.assertIn(b'value="/airflow#run-monitor"', login_response.data)

    def test_authenticated_assistant_page_renders_demo(self):
        with patch.object(self.app_module, "assistant_enabled", return_value=True), patch.object(
            self.app_module, "configured_model", return_value="qwen2.5:3b"
        ), patch.object(self.app_module, "user_menus", return_value=[]), patch.object(
            self.app_module, "user_roles", return_value=[]
        ):
            response = self.client.get("/assistant")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"LOCAL AI", response.data)
        self.assertIn(b"Do not include credentials", response.data)
        self.assertIn(b"Human approval", response.data)

    def test_disabled_assistant_keeps_the_figma_workflow_visible(self):
        with patch.object(self.app_module, "assistant_enabled", return_value=False), patch.object(
            self.app_module, "user_menus", return_value=[]
        ), patch.object(self.app_module, "user_roles", return_value=[]):
            response = self.client.get("/assistant")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"OLLAMA DISABLED", response.data)
        self.assertIn(b"1 Ask", response.data)
        self.assertIn(b"SQL review and approval", response.data)
        self.assertIn(b"AI audit log", response.data)
        self.assertIn(b'id="assistantPrompt"', response.data)
        self.assertIn(b"AI_ASSISTANT_ENABLED=true", response.data)
        self.assertIn(b'data-sidebar-group="ai-assistant"', response.data)
        self.assertIn(b'id="assistant-workflow-links"', response.data)
        self.assertNotIn(b'data-sidebar-group="airflow"', response.data)
        self.assertNotIn(b'id="airflow-workflow-links"', response.data)
        self.assertIn(b'aria-expanded="false"', response.data)
        self.assertIn(b'hidden>', response.data)

    def test_airflow_sidebar_is_visible_for_roles_with_airflow_permission(self):
        with patch.object(self.app_module, "user_menus", return_value=[
            {"menu_code": "AIRFLOW"}
        ]), patch.object(self.app_module, "user_roles", return_value=[]):
            response = self.client.get("/assistant")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'data-sidebar-group="airflow"', response.data)
        self.assertIn(b'id="airflow-workflow-links"', response.data)

    def test_airflow_page_separates_pipeline_and_run_monitor_views(self):
        with patch.object(self.app_module, "_permission_granted", return_value=True), patch.object(
            self.app_module, "user_menus", return_value=[{"menu_code": "AIRFLOW"}]
        ), patch.object(
            self.app_module, "user_roles", return_value=[]
        ), patch.object(
            self.app_module, "user_has_role", return_value=False
        ), patch.object(
            self.app_module, "list_registered_dags", return_value=[{
                "dag_id": "user_details_etl",
                "display_name": "User details ETL",
                "description": "Incrementally syncs changed user fields.",
            }]
        ):
            response = self.client.get("/airflow")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="airflowPageTitle">Airflow pipelines</h1>', response.data)
        self.assertIn(b'class="airflow-pipelines-table"', response.data)
        self.assertIn(b'data-dag-id="user_details_etl"', response.data)
        self.assertIn(b'id="airflowRunDialog"', response.data)
        self.assertIn(b'id="run-monitor"', response.data)
        self.assertIn(b'id="airflowRunRows"', response.data)

    def test_airflow_page_requires_airflow_view_permission(self):
        with patch.object(self.app_module, "_permission_granted", return_value=False):
            response = self.client.get("/airflow")

        self.assertEqual(response.status_code, 403)

    def test_airflow_page_exposes_dag_registration_to_admins(self):
        with patch.object(self.app_module, "_permission_granted", return_value=True), patch.object(
            self.app_module, "user_has_role", return_value=True
        ), patch.object(self.app_module, "list_registered_dags", return_value=[]), patch.object(
            self.app_module, "user_menus", return_value=[{"menu_code": "AIRFLOW"}]
        ), patch.object(self.app_module, "user_roles", return_value=["ADMIN"]):
            response = self.client.get("/airflow")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Register a deployed DAG", response.data)
        self.assertIn(b"airflowDiscoverDags", response.data)
        self.assertIn(b"/admin/permissions", response.data)

    def test_assistant_page_renders_connected_saved_database(self):
        database = {
            "id": 5,
            "databaseAlias": "Demo",
            "databaseName": "testing_db",
            "environment": "T&D",
        }
        with patch.object(self.app_module, "assistant_enabled", return_value=True), patch.object(
            self.app_module, "configured_model", return_value="qwen2.5:3b"
        ), patch.object(self.app_module, "_permission_granted", return_value=True), patch.object(
            self.app_module, "list_databases", return_value=[database]
        ), patch.object(
            self.app_module, "_connected_database_record", return_value=database
        ), patch.object(self.app_module, "user_menus", return_value=[]), patch.object(
            self.app_module, "user_roles", return_value=[]
        ):
            response = self.client.get("/assistant")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Demo \xc2\xb7 testing_db (T&amp;D)", response.data)
        self.assertIn(b"testing_db (T&amp;D)", response.data)

    def test_ai_sql_generation_requires_a_connected_database(self):
        with patch.object(self.app_module, "assistant_enabled", return_value=True), patch.object(
            self.app_module, "_permission_granted", return_value=True
        ), patch.object(self.app_module, "_connected_database_record", return_value=None), patch.object(
            self.app_module, "generate_sql"
        ) as generate:
            response = self.client.post(
                "/api/assistant/sql",
                json={"message": "Show the largest tables"},
                headers={"X-CSRFToken": "test-csrf"},
            )

        self.assertEqual(response.status_code, 409)
        generate.assert_not_called()

    def test_ai_sql_generation_returns_a_validated_query(self):
        with patch.object(self.app_module, "assistant_enabled", return_value=True), patch.object(
            self.app_module, "_permission_granted", return_value=True
        ), patch.object(
            self.app_module,
            "_connected_database_record",
            return_value={"id": 5, "databaseName": "testing_db"},
        ), patch.object(
            self.app_module, "generate_sql", return_value="SELECT 1"
        ):
            response = self.client.post(
                "/api/assistant/sql",
                json={"message": "Show the largest tables"},
                headers={"X-CSRFToken": "test-csrf"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"sql": "SELECT 1"})

    def test_ai_sql_generation_rejects_non_read_only_model_output(self):
        with patch.object(self.app_module, "assistant_enabled", return_value=True), patch.object(
            self.app_module, "_permission_granted", return_value=True
        ), patch.object(
            self.app_module,
            "_connected_database_record",
            return_value={"id": 5, "databaseName": "testing_db"},
        ), patch.object(
            self.app_module, "generate_sql", return_value="DELETE FROM public.example"
        ):
            response = self.client.post(
                "/api/assistant/sql",
                json={"message": "Remove old records"},
                headers={"X-CSRFToken": "test-csrf"},
            )

        self.assertEqual(response.status_code, 422)
        self.assertIn("Only read-only", response.json["error"])

    def test_ai_sql_execution_requires_explicit_approval(self):
        with patch.object(self.app_module, "_permission_granted", return_value=True), patch.object(
            self.app_module, "_connected_database_record"
        ) as connected, patch.object(self.app_module, "execute_read_query") as execute:
            response = self.client.post(
                "/api/assistant/execute",
                json={"sql": "SELECT 1", "approved": False},
                headers={"X-CSRFToken": "test-csrf"},
            )

        self.assertEqual(response.status_code, 400)
        connected.assert_not_called()
        execute.assert_not_called()

    def test_ai_sql_execution_uses_read_only_runner_and_audits_fingerprint(self):
        database = {
            "id": 5,
            "databaseName": "testing_db",
            "host": "127.0.0.1",
        }
        result = {
            "columns": ["value"],
            "rows": [[1]],
            "truncated": False,
            "truncation_reason": None,
            "row_limit": 500,
        }
        with patch.object(self.app_module, "_permission_granted", return_value=True), patch.object(
            self.app_module, "_connected_database_record", return_value=database
        ), patch.object(
            self.app_module, "_payload_config", return_value={"database": "testing_db"}
        ), patch.object(
            self.app_module, "execute_read_query", return_value=result
        ) as execute, patch.object(self.app_module, "audit_event") as audit:
            response = self.client.post(
                "/api/assistant/execute",
                json={"sql": "SELECT 1;", "approved": True},
                headers={"X-CSRFToken": "test-csrf"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, result)
        execute.assert_called_once_with({"database": "testing_db"}, "SELECT 1")
        self.assertEqual(audit.call_count, 2)
        self.assertEqual(audit.call_args_list[0].args[0], "AI_SQL_EXECUTION_APPROVED")
        self.assertEqual(audit.call_args_list[1].args[0], "AI_SQL_EXECUTED")
        self.assertIn("sql_sha256", audit.call_args_list[0].kwargs["details"])

    def test_dashboard_links_to_authenticated_assistant(self):
        with patch.object(self.app_module, "assistant_enabled", return_value=True), patch.object(
            self.app_module, "user_menus", return_value=[]
        ), patch.object(self.app_module, "user_roles", return_value=[]):
            response = self.client.get("/dashboard")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'href="/assistant"', response.data)

    def test_chat_api_requires_login(self):
        with self.client.session_transaction() as user_session:
            user_session.clear()
            user_session["_csrf_token"] = "test-csrf"

        response = self.client.post(
            "/api/assistant/chat",
            json={"message": "How do I prepare a safe demo?"},
            headers={"X-CSRFToken": "test-csrf"},
        )

        self.assertEqual(response.status_code, 401)

    def test_airflow_page_does_not_render_unsafe_configured_url(self):
        with patch.dict(os.environ, {"AIRFLOW_BASE_URL": "javascript:alert(1)"}), patch.object(
            self.app_module, "_permission_granted", return_value=True
        ), patch.object(
            self.app_module, "list_registered_dags", return_value=[]
        ), patch.object(
            self.app_module, "user_has_role", return_value=False
        ), patch.object(
            self.app_module, "user_menus", return_value=[]
        ), patch.object(self.app_module, "user_roles", return_value=[]):
            response = self.client.get("/airflow")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"AIRFLOW URL NOT CONFIGURED", response.data)
        self.assertNotIn(b"javascript:", response.data)

    def test_airflow_page_keeps_api_credentials_server_side(self):
        with patch.dict(os.environ, {
            "AIRFLOW_BASE_URL": "http://127.0.0.1:8080",
            "AIRFLOW_API_USERNAME": "airflow-user",
            "AIRFLOW_API_PASSWORD": "airflow-secret",
        }), patch.object(self.app_module, "_permission_granted", return_value=True), patch.object(
            self.app_module, "user_menus", return_value=[]
        ), patch.object(self.app_module, "user_roles", return_value=[]), patch.object(
            self.app_module, "user_has_role", return_value=False
        ), patch.object(self.app_module, "list_registered_dags", return_value=[{
            "dag_id": "user_details_etl",
            "display_name": "User details ETL",
            "description": "Incrementally syncs users.",
        }]):
            response = self.client.get("/airflow")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'data-airflow-configured="true"', response.data)
        self.assertIn(b'href="http://127.0.0.1:8080"', response.data)
        self.assertIn(b"user_details_etl", response.data)
        self.assertNotIn(b"airflow-user", response.data)
        self.assertNotIn(b"airflow-secret", response.data)

    def test_airflow_overview_returns_dag_run_details(self):
        overview = {
            "health": {"scheduler": "healthy"},
            "dags": [{"dag_id": "ai_audit_log_summary", "runs": []}],
        }
        with patch.object(self.app_module, "_permission_granted", return_value=True), patch.object(
            self.app_module, "airflow_client_from_environment"
        ) as client_factory, patch.object(
            self.app_module, "list_registered_dags", return_value=[]
        ):
            client_factory.return_value.overview.return_value = overview
            response = self.client.get("/api/airflow/overview?page=4")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, overview)
        client_factory.return_value.overview.assert_called_once_with(
            [], run_page=4
        )

    def test_airflow_overview_returns_explicit_unavailable_error(self):
        with patch.object(self.app_module, "_permission_granted", return_value=True), patch.object(
            self.app_module,
            "airflow_client_from_environment",
            side_effect=self.app_module.AirflowError("Set AIRFLOW_BASE_URL to connect."),
        ), patch.object(self.app_module, "list_registered_dags", return_value=[]):
            response = self.client.get("/api/airflow/overview")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json, {"error": "Set AIRFLOW_BASE_URL to connect."})

    def test_airflow_trigger_rejects_unregistered_dags(self):
        with patch.object(self.app_module, "_permission_granted", return_value=True), patch.object(
            self.app_module, "airflow_client_from_environment"
        ) as client_factory, patch.object(
            self.app_module, "list_registered_dags", return_value=[]
        ):
            response = self.client.post(
                "/api/airflow/dags/unregistered_dag/runs",
                json={},
                headers={"X-CSRFToken": "test-csrf"},
            )

        self.assertEqual(response.status_code, 404)
        client_factory.assert_not_called()

    def test_airflow_trigger_returns_run_details(self):
        run = {
            "dag_id": "ai_audit_log_summary",
            "dag_run_id": "manual__123",
            "state": "queued",
        }
        with patch.object(self.app_module, "_permission_granted", return_value=True), patch.object(
            self.app_module, "airflow_client_from_environment"
        ) as client_factory, patch.object(
            self.app_module,
            "list_registered_dags",
            return_value=[{"dag_id": "ai_audit_log_summary"}],
        ):
            client_factory.return_value.trigger_dag.return_value = run
            response = self.client.post(
                "/api/airflow/dags/ai_audit_log_summary/runs",
                json={},
                headers={"X-CSRFToken": "test-csrf"},
            )

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json, {"run": run})
        call_args = client_factory.return_value.trigger_dag.call_args.args
        self.assertEqual(call_args[0], "ai_audit_log_summary")
        self.assertTrue(call_args[1].startswith("manual__"))

    def test_airflow_trigger_allows_user_details_etl(self):
        run = {
            "dag_id": "user_details_etl",
            "dag_run_id": "manual__123",
            "state": "queued",
        }
        with patch.object(self.app_module, "_permission_granted", return_value=True), patch.object(
            self.app_module, "airflow_client_from_environment"
        ) as client_factory, patch.object(
            self.app_module,
            "list_registered_dags",
            return_value=[{"dag_id": "user_details_etl"}],
        ):
            client_factory.return_value.trigger_dag.return_value = run
            response = self.client.post(
                "/api/airflow/dags/user_details_etl/runs",
                json={},
                headers={"X-CSRFToken": "test-csrf"},
            )

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json, {"run": run})
        self.assertEqual(
            client_factory.return_value.trigger_dag.call_args.args[0],
            "user_details_etl",
        )

    def test_airflow_pause_route_updates_registered_dag(self):
        with patch.object(self.app_module, "_permission_granted", return_value=True), patch.object(
            self.app_module, "list_registered_dags", return_value=[{"dag_id": "user_details_etl"}]
        ), patch.object(self.app_module, "airflow_client_from_environment") as client_factory:
            client_factory.return_value.set_dag_paused.return_value = True
            response = self.client.post(
                "/api/airflow/dags/user_details_etl/pause",
                json={"paused": True},
                headers={"X-CSRFToken": "test-csrf"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"dag_id": "user_details_etl", "is_paused": True})
        client_factory.return_value.set_dag_paused.assert_called_once_with(
            "user_details_etl", True
        )

    def test_airflow_graph_route_returns_task_progress(self):
        graph = {
            "dag_id": "user_details_etl",
            "dag_run_id": "manual__123",
            "tasks": [{"task_id": "stage", "state": "running"}],
        }
        with patch.object(self.app_module, "_permission_granted", return_value=True), patch.object(
            self.app_module, "list_registered_dags", return_value=[{"dag_id": "user_details_etl"}]
        ), patch.object(self.app_module, "airflow_client_from_environment") as client_factory:
            client_factory.return_value.dag_graph.return_value = graph
            response = self.client.get(
                "/api/airflow/dags/user_details_etl/runs/manual__123/graph"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, graph)

    def test_airflow_logs_route_returns_failed_task_logs(self):
        logs = {
            "logs": [{"task_id": "apply", "state": "failed", "content": "database error"}],
            "omitted_count": 0,
        }
        with patch.object(self.app_module, "_permission_granted", return_value=True), patch.object(
            self.app_module, "list_registered_dags", return_value=[{"dag_id": "user_details_etl"}]
        ), patch.object(self.app_module, "airflow_client_from_environment") as client_factory:
            client_factory.return_value.failed_task_logs.return_value = logs
            response = self.client.get(
                "/api/airflow/dags/user_details_etl/runs/manual__123/logs"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, logs)

    def test_airflow_retry_route_retries_failed_tasks_in_the_same_run(self):
        result = {
            "dag_id": "user_details_etl",
            "dag_run_id": "manual__123",
            "retried_task_ids": ["apply"],
            "cleared_task_count": 1,
        }
        with patch.object(self.app_module, "_permission_granted", return_value=True), patch.object(
            self.app_module, "list_registered_dags", return_value=[{"dag_id": "user_details_etl"}]
        ), patch.object(self.app_module, "airflow_client_from_environment") as client_factory:
            client_factory.return_value.retry_failed_tasks.return_value = result
            response = self.client.post(
                "/api/airflow/dags/user_details_etl/runs/manual__123/retry",
                json={},
                headers={"X-CSRFToken": "test-csrf"},
            )

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json, {"retry": result})

    def test_airflow_admin_can_register_a_discovered_dag(self):
        with patch.object(self.app_module, "user_has_role", return_value=True), patch.object(
            self.app_module, "_permission_granted", return_value=True
        ), patch.object(self.app_module, "airflow_client_from_environment") as client_factory, patch.object(
            self.app_module, "register_dag", return_value={
                "dag_id": "new_etl",
                "display_name": "New ETL",
                "description": "New pipeline",
            }
        ) as register:
            client_factory.return_value.discovered_dags.return_value = [{
                "dag_id": "new_etl",
                "dag_display_name": "New ETL",
                "description": "New pipeline",
            }]
            response = self.client.post(
                "/api/admin/airflow/dags",
                json={"dag_id": "new_etl"},
                headers={"X-CSRFToken": "test-csrf"},
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["dag"]["dag_id"], "new_etl")
        register.assert_called_once_with("new_etl", "New ETL", "New pipeline", 7)

    def test_non_admin_cannot_register_airflow_dags(self):
        with patch.object(self.app_module, "user_has_role", return_value=False), patch.object(
            self.app_module, "airflow_client_from_environment"
        ) as client_factory:
            response = self.client.post(
                "/api/admin/airflow/dags",
                json={"dag_id": "new_etl"},
                headers={"X-CSRFToken": "test-csrf"},
            )

        self.assertEqual(response.status_code, 403)
        client_factory.assert_not_called()

    def test_ai_audit_log_escapes_like_wildcard_and_returns_events(self):
        timestamp = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
        connection = MagicMock()
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [
            (
                "AI_SQL_EXECUTED",
                {
                    "database_name": "testing_db",
                    "row_count": 1,
                    "sql_sha256": "a" * 64,
                },
                timestamp,
            )
        ]

        with patch.object(self.app_module, "security_connection", return_value=connection):
            response = self.client.get("/api/assistant/audit-log")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json["events"],
            [{
                "action": "AI_SQL_EXECUTED",
                "database": "testing_db",
                "row_count": 1,
                "sql_sha256": "a" * 64,
                "timestamp": timestamp.isoformat(),
            }],
        )
        query, parameters = cursor.execute.call_args.args
        self.assertIn("LIKE 'AI!_SQL!_%%' ESCAPE '!'", query)
        self.assertEqual(parameters, (7,))

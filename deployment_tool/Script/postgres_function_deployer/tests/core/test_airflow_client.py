import base64
import json
import unittest
from unittest.mock import MagicMock, patch

from core.airflow.airflow_client import AirflowClient, AirflowError


class AirflowClientTests(unittest.TestCase):
    def test_rejects_remote_http_airflow_url(self):
        with self.assertRaisesRegex(AirflowError, "must use HTTPS"):
            AirflowClient("http://airflow.example.com", "user", "password")

    def test_allows_loopback_http_and_requires_credentials(self):
        client = AirflowClient("http://127.0.0.1:8080/", "user", "password")
        self.assertEqual(client.base_url, "http://127.0.0.1:8080")
        with self.assertRaisesRegex(AirflowError, "AIRFLOW_API_USERNAME"):
            AirflowClient("http://localhost:8080", "", "")

    def test_api_requests_include_basic_auth_and_json_payload(self):
        client = AirflowClient("https://airflow.example.com", "user", "secret")
        response = MagicMock()
        response.read.return_value = json.dumps({
            "dag_run_id": "manual__123",
            "state": "queued",
        }).encode("utf-8")
        response.__enter__.return_value = response
        opener = MagicMock()
        opener.open.return_value = response
        client._opener = opener

        run = client.trigger_dag("ai_audit_log_summary", "manual__123")

        self.assertEqual(run["dag_run_id"], "manual__123")
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, (
            "https://airflow.example.com/api/v1/"
            "dags/ai_audit_log_summary/dagRuns"
        ))
        self.assertEqual(
            request.get_header("Authorization"),
            "Basic " + base64.b64encode(b"user:secret").decode("ascii"),
        )
        self.assertEqual(json.loads(request.data), {
            "dag_run_id": "manual__123",
            "conf": {},
        })

    def test_rejects_dag_ids_outside_the_workflow_allowlist(self):
        client = AirflowClient("http://localhost:8080", "user", "password")
        with patch.object(client, "_request") as request:
            with self.assertRaisesRegex(AirflowError, "not available"):
                client.trigger_dag("unexpected_dag", "manual__123")
        request.assert_not_called()

    def test_overview_only_requests_runs_for_known_deployed_dags(self):
        client = AirflowClient("http://localhost:8080", "user", "password")
        with patch.object(client, "health", return_value={"scheduler": "healthy"}), patch.object(
            client,
            "dags",
            return_value=[
                {
                    "dag_id": "ai_audit_log_summary",
                    "available": True,
                    "is_active": True,
                    "is_paused": False,
                },
                {
                    "dag_id": "ai_audit_log_daily_summary",
                    "available": False,
                    "is_active": False,
                    "is_paused": False,
                },
            ],
        ), patch.object(
            client, "dag_runs", return_value=[{"dag_run_id": "manual__123"}]
        ) as dag_runs:
            overview = client.overview()

        self.assertEqual(overview["health"], {"scheduler": "healthy"})
        self.assertEqual(overview["dags"][0]["runs"], [{"dag_run_id": "manual__123"}])
        self.assertEqual(overview["dags"][1]["runs"], [])
        dag_runs.assert_called_once_with("ai_audit_log_summary")

    def test_dags_includes_the_user_details_etl_workflow(self):
        client = AirflowClient("http://localhost:8080", "user", "password")
        with patch.object(
            client,
            "_request",
            return_value={
                "dags": [
                    {"dag_id": "ai_audit_log_summary", "is_active": True, "is_paused": False},
                    {"dag_id": "ai_audit_log_daily_summary", "is_active": True, "is_paused": False},
                    {"dag_id": "user_details_etl", "is_active": True, "is_paused": False},
                ]
            },
        ):
            dags = client.dags()

        user_etl = next(dag for dag in dags if dag["dag_id"] == "user_details_etl")
        self.assertTrue(user_etl["available"])
        self.assertEqual(user_etl["schedule"], "Daily")

    def test_user_details_etl_can_be_triggered(self):
        client = AirflowClient("http://localhost:8080", "user", "password")
        with patch.object(
            client,
            "_request",
            return_value={"dag_run_id": "manual__123", "state": "queued"},
        ) as request:
            run = client.trigger_dag("user_details_etl", "manual__123")

        self.assertEqual(run["dag_id"], "user_details_etl")
        self.assertEqual(run["state"], "queued")
        request.assert_called_once_with(
            "POST",
            "dags/user_details_etl/dagRuns",
            {"dag_run_id": "manual__123", "conf": {}},
        )

import base64
import json
import unittest
from datetime import datetime, timedelta, timezone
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
            client,
            "dag_run_page",
            return_value=([{
                "dag_id": "ai_audit_log_summary",
                "dag_run_id": "manual__123",
            }], 1),
        ) as dag_run_page:
            registered = [
                {"dag_id": "ai_audit_log_summary"},
                {"dag_id": "ai_audit_log_daily_summary"},
            ]
            overview = client.overview(registered)

        self.assertEqual(overview["health"], {"scheduler": "healthy"})
        self.assertEqual(overview["dags"][0]["runs"], [{
            "dag_id": "ai_audit_log_summary",
            "dag_run_id": "manual__123",
        }])
        self.assertEqual(overview["dags"][1]["runs"], [])
        dag_run_page.assert_called_once_with("ai_audit_log_summary")

    def test_dag_run_page_fetches_at_most_ten_runs(self):
        client = AirflowClient("http://localhost:8080", "user", "password")
        with patch.object(
            client,
            "_request",
            return_value={"dag_runs": [], "total_entries": 0},
        ) as request:
            runs, total = client.dag_run_page("sample_etl", limit=100, offset=7)

        self.assertEqual(runs, [])
        self.assertEqual(total, 0)
        self.assertEqual(
            request.call_args.args[1],
            "dags/sample_etl/dagRuns?limit=10&offset=7&order_by=-execution_date",
        )

    def test_overview_paginates_global_run_history_across_dags(self):
        client = AirflowClient("http://localhost:8080", "user", "password")
        dag_ids = ["first_etl", "second_etl"]
        base_date = datetime(2026, 1, 1, tzinfo=timezone.utc)
        runs_by_dag = {}
        for dag_offset, dag_id in enumerate(dag_ids):
            runs_by_dag[dag_id] = [
                {
                    "dag_id": dag_id,
                    "dag_run_id": f"{dag_id}_{index}",
                    "logical_date": (
                        base_date + timedelta(minutes=index * 2 + dag_offset)
                    ).isoformat().replace("+00:00", "Z"),
                }
                for index in range(11)
            ]
            runs_by_dag[dag_id].sort(
                key=client._run_order_key,
                reverse=True,
            )

        def fetch_page(dag_id, limit=10, offset=0):
            return runs_by_dag[dag_id][offset:offset + limit], len(runs_by_dag[dag_id])

        registered = [{"dag_id": dag_id} for dag_id in dag_ids]
        dags = [
            {"dag_id": dag_id, "available": True}
            for dag_id in dag_ids
        ]
        with patch.object(client, "health", return_value={}), patch.object(
            client, "dags", return_value=dags
        ), patch.object(client, "dag_run_page", side_effect=fetch_page) as fetch:
            overview = client.overview(registered, run_page=2)

        actual_runs = overview["runs"]
        expected_runs = sorted(
            [run for runs in runs_by_dag.values() for run in runs],
            key=client._run_order_key,
            reverse=True,
        )[10:20]
        self.assertEqual(
            [run["dag_run_id"] for run in actual_runs],
            [run["dag_run_id"] for run in expected_runs],
        )
        self.assertEqual(overview["run_pagination"], {
            "page": 2,
            "page_size": 10,
            "total": 22,
            "total_pages": 3,
        })
        self.assertEqual(
            [call.kwargs.get("offset", 0) for call in fetch.call_args_list],
            [0, 0, 10, 10],
        )

    def test_dags_merges_airflow_schedule_with_registered_metadata(self):
        client = AirflowClient("http://localhost:8080", "user", "password")
        with patch.object(
            client,
            "discovered_dags",
            return_value=[{
                "dag_id": "user_details_etl",
                "is_active": True,
                "is_paused": False,
                "timetable_description": "Every 15 minutes",
            }],
        ):
            dags = client.dags([{
                "dag_id": "user_details_etl",
                "display_name": "User details ETL",
                "description": "Incrementally syncs users.",
            }])

        user_etl = next(dag for dag in dags if dag["dag_id"] == "user_details_etl")
        self.assertTrue(user_etl["available"])
        self.assertEqual(user_etl["schedule"], "Every 15 minutes")
        self.assertEqual(user_etl["display_name"], "User details ETL")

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

    def test_pausing_uses_airflow_update_mask(self):
        client = AirflowClient("http://localhost:8080", "user", "password")
        with patch.object(
            client,
            "_request",
            return_value={"is_paused": True},
        ) as request:
            paused = client.set_dag_paused("user_details_etl", True)

        self.assertTrue(paused)
        request.assert_called_once_with(
            "PATCH",
            "dags/user_details_etl?update_mask=is_paused",
            {"is_paused": True},
        )

    def test_graph_includes_task_dependencies_and_run_state(self):
        client = AirflowClient("http://localhost:8080", "user", "password")
        with patch.object(
            client,
            "_request",
            side_effect=[
                {"tasks": [
                    {
                        "task_id": "extract",
                        "downstream_task_ids": ["load"],
                    },
                    {
                        "task_id": "load",
                        "downstream_task_ids": [],
                    },
                ]},
                {"task_instances": [
                    {"task_id": "extract", "state": "success", "try_number": 1},
                    {"task_id": "load", "state": "failed", "try_number": 2},
                ]},
            ],
        ):
            graph = client.dag_graph("sample_etl", "scheduled__123")

        self.assertEqual(graph["tasks"][0]["state"], "success")
        self.assertEqual(graph["tasks"][0]["downstream_task_ids"], ["load"])
        self.assertEqual(graph["tasks"][1]["state"], "failed")
        self.assertEqual(graph["tasks"][1]["try_number"], 2)
        self.assertEqual(graph["tasks"][1]["upstream_task_ids"], ["extract"])

    def test_failed_task_logs_return_error_output(self):
        client = AirflowClient("http://localhost:8080", "user", "password")
        with patch.object(
            client,
            "_request",
            side_effect=[
                {"task_instances": [
                    {"task_id": "load", "state": "failed", "try_number": 2},
                    {"task_id": "extract", "state": "success", "try_number": 1},
                ]},
                {"content": "ValueError: bad row"},
            ],
        ) as request:
            logs = client.failed_task_logs("sample_etl", "scheduled__123")

        self.assertEqual(len(logs["logs"]), 1)
        self.assertEqual(logs["logs"][0]["task_id"], "load")
        self.assertIn("ValueError", logs["logs"][0]["content"])
        self.assertTrue(request.call_args_list[1].args[1].endswith("/logs/2?full_content=true"))

    def test_failed_task_logs_are_bounded(self):
        client = AirflowClient("http://localhost:8080", "user", "password")
        with patch.object(
            client,
            "_request",
            side_effect=[
                {"task_instances": [
                    {"task_id": "load", "state": "failed", "try_number": 1}
                ]},
                {"content": "x" * (30 * 1024)},
            ],
        ):
            result = client.failed_task_logs("sample_etl", "scheduled__123")

        self.assertTrue(result["logs"][0]["truncated"])
        self.assertLessEqual(len(result["logs"][0]["content"].encode("utf-8")), 24 * 1024)

    def test_failed_task_logs_return_at_most_ten_entries(self):
        client = AirflowClient("http://localhost:8080", "user", "password")
        instances = [
            {"task_id": f"failed_{index}", "state": "failed", "try_number": 1}
            for index in range(12)
        ]
        with patch.object(client, "task_instances", return_value=instances), patch.object(
            client, "_request", return_value={"content": "failure"}
        ) as request:
            result = client.failed_task_logs("sample_etl", "scheduled__123")

        self.assertEqual(len(result["logs"]), 10)
        self.assertEqual(result["omitted_count"], 2)
        self.assertEqual(request.call_count, 10)

    def test_retry_clears_only_failed_tasks_for_the_existing_run(self):
        client = AirflowClient("http://localhost:8080", "user", "password")
        with patch.object(
            client,
            "_request",
            side_effect=[
                {"task_instances": [
                    {"task_id": "failed_task", "state": "failed"},
                    {"task_id": "blocked_task", "state": "upstream_failed"},
                    {"task_id": "done_task", "state": "success"},
                ]},
                {"task_instances": [{}, {}, {}]},
            ],
        ) as request:
            result = client.retry_failed_tasks("sample_etl", "scheduled__123")

        self.assertEqual(result["retried_task_ids"], ["blocked_task", "failed_task"])
        self.assertEqual(request.call_args_list[1].args[1], "dags/sample_etl/clearTaskInstances")
        self.assertEqual(request.call_args_list[1].args[2]["dag_run_id"], "scheduled__123")
        self.assertEqual(request.call_args_list[1].args[2]["task_ids"], ["blocked_task", "failed_task"])
        self.assertFalse(request.call_args_list[1].args[2]["dry_run"])

    def test_retry_rejects_runs_without_failed_tasks(self):
        client = AirflowClient("http://localhost:8080", "user", "password")
        with patch.object(
            client,
            "_request",
            return_value={"task_instances": [
                {"task_id": "done_task", "state": "success"}
            ]},
        ) as request:
            with self.assertRaisesRegex(AirflowError, "no failed tasks"):
                client.retry_failed_tasks("sample_etl", "scheduled__123")

        request.assert_called_once()

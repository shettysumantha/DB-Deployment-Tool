import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from core.airflow import registry


class AirflowRegistryTests(unittest.TestCase):
    def setUp(self):
        self.connection = MagicMock()
        self.conn = self.connection.__enter__.return_value
        self.cursor = self.conn.cursor.return_value.__enter__.return_value

    def test_lists_only_enabled_workflows(self):
        self.cursor.fetchall.return_value = [
            ("user_details_etl", "User details ETL", "Incremental user sync.")
        ]
        with patch.object(
            registry, "security_connection", return_value=self.connection
        ):
            dags = registry.list_registered_dags()

        self.assertEqual(dags, [{
            "dag_id": "user_details_etl",
            "display_name": "User details ETL",
            "description": "Incremental user sync.",
        }])
        self.assertIn("WHERE is_enabled", self.cursor.execute.call_args.args[0])

    def test_rejects_invalid_dag_id_before_database_access(self):
        with patch.object(registry, "security_connection") as connection:
            with self.assertRaisesRegex(ValueError, "DAG ID is invalid"):
                registry.register_dag("bad/dag", "Bad", "", 7)

        connection.assert_not_called()

    def test_registers_and_reenables_workflow(self):
        self.cursor.fetchone.return_value = (
            "new_etl",
            "New ETL",
            "A new workflow.",
        )
        with patch.object(
            registry, "security_connection", return_value=self.connection
        ):
            dag = registry.register_dag("new_etl", "New ETL", "A new workflow.", 7)

        self.assertEqual(dag["dag_id"], "new_etl")
        self.assertIn("ON CONFLICT (dag_id) DO UPDATE", self.cursor.execute.call_args.args[0])
        self.conn.commit.assert_called_once()

    def test_unregisters_without_deleting_airflow_history(self):
        self.cursor.fetchone.return_value = ("new_etl",)
        with patch.object(
            registry, "security_connection", return_value=self.connection
        ):
            unregistered = registry.unregister_dag("new_etl")

        self.assertTrue(unregistered)
        query = self.cursor.execute.call_args.args[0]
        self.assertIn("SET is_enabled = FALSE", query)
        self.assertNotIn("DELETE FROM", query)

    def test_migration_seeds_registry_and_role_permissions(self):
        migration = (
            Path(__file__).resolve().parents[2]
            / "database"
            / "migrations"
            / "20270102_airflow_workflow_registry.sql"
        ).read_text(encoding="utf-8")

        self.assertIn("CREATE TABLE IF NOT EXISTS app_security.airflow_dag_registry", migration)
        self.assertIn("'AIRFLOW'", migration)
        self.assertIn("can_execute", migration)
        self.assertIn("user_menu_access", migration)
        self.assertIn("ON CONFLICT (role_id, menu_id) DO NOTHING", migration)
        self.assertNotIn("UPDATE app_security.role_menu_permissions", migration)


if __name__ == "__main__":
    unittest.main()

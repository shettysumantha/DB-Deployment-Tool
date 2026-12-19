import unittest
from unittest.mock import patch

from modules.db_compare.services import registry_service


class RegistryServiceTests(unittest.TestCase):
    def test_application_database_url_decodes_escaped_connection_values(self):
        database_url = (
            "postgresql://db%40user:p%40ss%2F%25@127.0.0.1:5432/"
            "test%2Fdatabase?sslmode=require"
        )
        with patch.object(registry_service, "APP_DATABASE_URL", database_url):
            config = registry_service._application_database_config()

        self.assertEqual(config["database"], "test/database")
        self.assertEqual(config["username"], "db@user")
        self.assertEqual(config["password"], "p@ss/%")


class CompareConnectionRouteTests(unittest.TestCase):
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
            patch.object(self.app_module, "require_any_permission", return_value=None),
            patch.object(self.app_module, "module_permission", return_value=True),
            patch.object(self.app_module, "_payload_config", return_value={"host": "db"}),
            patch.object(self.app_module, "test_connection", return_value={"database": "test_db"}),
            patch.object(
                self.app_module,
                "ensure_registry",
                side_effect=RuntimeError("registry unavailable"),
            ),
        ]
        for active_patch in self.patches:
            active_patch.start()
        self.addCleanup(self._stop_patches)
        self.client = self.app_module.app.test_client()
        self.session_id = "registry-failure-test"
        with self.client.session_transaction() as user_session:
            user_session.update(
                user_id=7,
                username="admin",
                session_version=1,
                _csrf_token="test-csrf",
                sid=self.session_id,
            )

    def _stop_patches(self):
        for active_patch in reversed(self.patches):
            active_patch.stop()

    def test_comparison_page_enables_deployment_actions_for_users_with_execute_permission(self):
        response = self.client.get("/comparison")
        page = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        self.assertIn('data-can-deploy="true"', page)
        self.assertIn('id="downloadCompareBtn"', page)
        self.assertIn('id="generateBtnBottom"', page)
        self.assertIn("Move to Live", page)

    def test_comparison_page_hides_deployment_actions_without_execute_permission(self):
        with patch.object(
            self.app_module,
            "module_permission",
            side_effect=lambda _user_id, _module_code, permission="can_view": permission == "can_view",
        ):
            response = self.client.get("/comparison")
        page = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        self.assertIn('data-can-deploy="false"', page)
        self.assertIn('id="downloadCompareBtn"', page)
        self.assertIn('class="generated-sql-panel history-panel mt-4 d-none"', page)

    def test_failed_live_registry_setup_does_not_save_connection_in_session_vault(self):
        response = self.client.post(
            "/api/test-live-connection",
            json={"database_id": 17},
            headers={"X-CSRFToken": "test-csrf"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertNotIn(self.session_id, self.app_module.vault)

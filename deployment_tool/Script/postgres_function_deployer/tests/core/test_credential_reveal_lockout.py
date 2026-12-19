import unittest
from unittest.mock import MagicMock, patch

from core.security import security_service
from werkzeug.security import generate_password_hash


class CredentialRevealLockoutTests(unittest.TestCase):
    def test_password_verification_checks_the_current_active_account(self):
        database = MagicMock()
        cursor = database.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (generate_password_hash("current-password"),)

        with patch.object(
            security_service,
            "security_connection",
            return_value=database,
        ):
            self.assertTrue(security_service.verify_user_password(7, "current-password"))
            self.assertFalse(security_service.verify_user_password(7, "incorrect-password"))

        query = cursor.execute.call_args.args[0]
        self.assertIn("WHERE user_id = %s AND is_active", query)
        self.assertNotIn("login_audit", query)

    def test_lockout_checks_failed_reveals_for_the_account_and_ip(self):
        database = MagicMock()
        cursor = database.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (True,)

        with patch.object(
            security_service,
            "security_connection",
            return_value=database,
        ):
            locked = security_service.credential_reveal_is_locked(7, "127.0.0.1")

        self.assertTrue(locked)
        query, parameters = cursor.execute.call_args.args
        self.assertIn("DATABASE_CREDENTIAL_REVEAL_FAILED", query)
        self.assertIn("INTERVAL '15 minutes'", query)
        self.assertEqual(parameters, (7, "127.0.0.1"))


if __name__ == "__main__":
    unittest.main()

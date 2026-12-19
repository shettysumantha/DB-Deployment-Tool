import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from modules.db_compare.services.backup_service import create_backup


class BackupServiceTests(unittest.TestCase):
    def test_long_function_signature_creates_a_windows_safe_backup_filename(self):
        signature = (
            "public.fn_surveydelete_final_p_userid_integer_p_roleid_integer_"
            "p_burid_integer_p_olid_integer_p_nodetypeid_integer_p_activityid_integer_"
            "p_selectedby_integer_p_eneteredvalue_text_p_distnid_integer_p_cardid_text_"
            "p_consentdetails_jsonb_deletetype_integer_sequencenumber_integer"
        )
        record = {"signature": signature, "definition": "CREATE FUNCTION test()"}

        with tempfile.TemporaryDirectory() as temp_dir:
            with patch(
                "modules.db_compare.services.backup_service.BACKUP_ROOT",
                Path(temp_dir),
            ):
                backup = create_backup(
                    "FUNCTION", record, "DEP_test", "20261219", "UPDATED"
                )
                filename = Path(backup["file_path"]).name
                self.assertLessEqual(len(filename), 255)
                self.assertIn(
                    hashlib.sha256(signature.encode("utf-8")).hexdigest()[:12],
                    filename,
                )
                self.assertTrue(Path(backup["file_path"]).is_file())

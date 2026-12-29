"""Taking back the newest edit only when it is to the named file."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import nalu_cli
import nalu_code_engine as code_eng


class UndoPath(unittest.TestCase):
    def test_only_the_named_files_newest_edit_is_taken_back(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            backups = root / "bk"
            a, b = root / "a.py", root / "b.py"
            a.write_text("x = 1\n")
            b.write_text("y = 1\n")
            code_eng.apply_transactional_edit(a, backup_dir=backups, find_text="x = 1", replace_text="x = 2")
            code_eng.apply_transactional_edit(b, backup_dir=backups, find_text="y = 1", replace_text="y = 2")
            real = code_eng.undo_last_edit
            with mock.patch.object(code_eng, "BACKUP_DIR", backups), mock.patch.object(code_eng, "undo_last_edit", lambda **k: real(backup_dir=backups, **k)), redirect_stdout(io.StringIO()):
                self.assertEqual(nalu_cli.cmd_undo(only=str(a)), 1)  # the newest edit is b's
                self.assertEqual((a.read_text(), b.read_text()), ("x = 2\n", "y = 2\n"))
                self.assertEqual(nalu_cli.cmd_undo(only=str(b)), 0)
                self.assertEqual(b.read_text(), "y = 1\n")
                self.assertEqual(nalu_cli.cmd_undo(only=str(a)), 0)
                self.assertEqual(a.read_text(), "x = 1\n")


if __name__ == "__main__":
    unittest.main()

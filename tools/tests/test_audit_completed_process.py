"""The Android audit must not treat the last successful dump as the current screen."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

from tools.audit_completed_process import Audit, UiSnapshotUnavailable


class SnapshotTest(TestCase):
    def test_failed_dump_never_reads_the_previous_screen(self):
        with TemporaryDirectory() as folder:
            audit = Audit(Path(folder))
            with mock.patch.object(audit, "text", return_value="ERROR: null root node returned by UiTestAutomationBridge."), \
                    mock.patch.object(audit, "call", return_value=SimpleNamespace(stdout=b'<node text="old"/>')) as read:
                with self.assertRaises(UiSnapshotUnavailable):
                    audit.snapshot("next")
                read.assert_not_called()
                self.assertFalse((audit.folder / "next.xml").exists())

    def test_success_uses_the_confirmed_path(self):
        with TemporaryDirectory() as folder:
            audit = Audit(Path(folder))
            target = "/data/local/tmp/b02-completed-process.xml"
            message = "UI hierchary dumped to: " + target
            with mock.patch.object(audit, "text", return_value=message), \
                    mock.patch.object(audit, "call", return_value=SimpleNamespace(stdout=b'<node text="now"/>')) as read:
                self.assertEqual("now", audit.snapshot("next").get("text"))
                read.assert_called_once_with("read-ui", "exec-out", "cat", target)

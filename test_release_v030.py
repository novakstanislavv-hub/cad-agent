"""Local job runner and GUI regression tests for the 0.3.0 release candidate."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import ezdxf
import tkinter as tk
from cad_agent import sha256
from cad_gui import ControlCenter
from job_runner import EXTENDED, execute, format_summary, import_job, parse_job, read_job, read_job_details


def job(operation=EXTENDED, **extra):
    return json.dumps({"schema_version": 1, "operation": operation, "input": "fixture.dxf", **extra})


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "fixture.dxf"
        doc = ezdxf.new("R2018")
        doc.units = 4
        m = doc.modelspace()
        m.add_lwpolyline([(0, 0, 1), (2, 0, 0)], format="xyb")
        m.add_text("PRIVATE TEST TEXT")
        doc.saveas(self.path)
        self.before = sha256(self.path)

    def test_allowed_operations(self):
        for op in ("inspect_dxf", "analyze_dxf", EXTENDED):
            self.assertEqual(parse_job(job(op).encode())["operation"], op)
        self.assertEqual(parse_job(job(meters_per_unit=1, unit_evidence="test").encode())["meters_per_unit"], 1)

    def test_reject_invalid_jobs(self):
        invalid = [job("execute_shell"), job(input="../fixture.dxf"), job(input="CON.dxf"),
                   job("analyze_dxf", meters_per_unit=1, unit_evidence="test"),
                   job(meters_per_unit=1), job(unit_evidence="test"),
                   job(meters_per_unit=True, unit_evidence="test"), job(meters_per_unit=-1, unit_evidence="test"),
                   job(meters_per_unit=float("nan"), unit_evidence="test"),
                   job(meters_per_unit=float("inf"), unit_evidence="test"),
                   job(meters_per_unit=10**1000, unit_evidence="test"),
                   job(meters_per_unit=1, unit_evidence=" "), job(meters_per_unit=1, unit_evidence="bad\nline"),
                   job(schema_version=True), job(extra="not allowed"),
                   '{"schema_version":1,"operation":"analyze_dxf","input":"fixture.dxf","input":"other.dxf"}']
        for raw in invalid:
            with self.subTest(raw=raw[:90]):
                with self.assertRaises(ValueError):
                    parse_job(raw.encode())

    def test_extended_and_legacy_jobs(self):
        old = import_job(job("analyze_dxf"), self.path.parent)
        new = import_job(job(meters_per_unit=1, unit_evidence="PRIVATE EVIDENCE"), self.path.parent)
        inspect = import_job(job("inspect_dxf"), self.path.parent)
        self.assertFalse(list(self.path.parent.glob("cad-agent-result-*")))
        _, legacy = execute(old)
        p, report = execute(new)
        _, simple = execute(inspect)
        self.assertEqual(legacy["inventory"]["analyzer_version"], "0.1.0")
        self.assertEqual(simple["inventory"]["objects"], 2)
        self.assertEqual(report["inventory"]["summary"]["measured_objects"], 1)
        self.assertEqual(report["inventory"]["summary"]["units_status"], "user_confirmed")
        self.assertTrue(all(report["inventory"][k] == v for k, v in legacy["inventory"].items() if k != "analyzer_version"))
        self.assertEqual(json.loads(p.read_text(encoding="utf-8")), report)
        self.assertEqual(sha256(self.path), self.before)
        self.assertEqual(sha256(new), report["job_sha256"])
        summary = format_summary(report)
        self.assertIn("ANALYZER_VERSION: 0.3.0", summary)
        self.assertIn("JOB PASSED", summary)
        for secret in ("PRIVATE TEST TEXT", "PRIVATE EVIDENCE", self.before, str(self.path), self.path.name):
            self.assertNotIn(secret, summary)
        p2, _ = execute(new)
        self.assertNotEqual(p, p2)
        self.assertTrue(p.exists())

    def test_preview_hash_and_legacy_read_job(self):
        path = import_job(job(), self.path.parent)
        _, _, before, details = read_job_details(path)
        self.assertEqual(read_job(path)[3], EXTENDED)
        self.assertEqual(details["operation"], EXTENDED)
        path.write_text(job("inspect_dxf"), encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "since preview"):
            execute(path, expected_job_sha256=before)
        self.assertFalse(list(self.path.parent.glob("cad-agent-result-*")))

    def test_source_link_rejected_if_supported(self):
        link = self.path.parent / "link.dxf"
        try:
            link.symlink_to(self.path)
        except OSError:
            self.skipTest("Symlink unavailable on this system")
        with self.assertRaises(ValueError):
            import_job(job(input="link.dxf"), self.path.parent)


class GuiTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "fixture.dxf"
        doc = ezdxf.new("R2018")
        doc.modelspace().add_lwpolyline([(0, 0, 1), (2, 0, 0)], format="xyb")
        doc.saveas(self.path)
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        self.addCleanup(self.root.destroy)
        self.root.withdraw()
        self.ui = ControlCenter(self.root)

    def finish_job(self):
        deadline = time.monotonic() + 15
        while self.ui.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertFalse(self.ui.busy)

    def test_import_preview_run_and_copy(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(job(meters_per_unit=1, unit_evidence="PRIVATE EVIDENCE"))
        with patch("cad_gui.filedialog.askdirectory", return_value=str(self.path.parent)):
            self.ui.import_clipboard()
        preview = self.ui.output.get("1.0", "end")
        self.assertIn("METERS PER UNIT: 1", preview)
        self.assertIn("PRIVATE EVIDENCE", preview)
        self.assertFalse(list(self.path.parent.glob("cad-agent-result-*")))
        self.assertIsNone(self.ui.result)
        self.ui.run()
        self.finish_job()
        self.assertTrue(self.ui.result.is_file())
        self.ui.copy()
        copied = self.root.clipboard_get()
        self.assertIn("CURVED_POLYLINES_MEASURED: 1", copied)
        self.assertIn("JOB PASSED", copied)
        self.assertNotIn("PRIVATE EVIDENCE", copied)
        self.assertNotIn(str(self.path.parent), copied)

    def test_modified_job_rejected_and_invalid_selection_disabled(self):
        path = import_job(job(), self.path.parent)
        self.ui.select(path)
        path.write_text(job("inspect_dxf"), encoding="utf-8")
        self.ui.run()
        self.finish_job()
        self.assertIsNone(self.ui.result)
        self.assertIn("since preview", self.ui.output.get("1.0", "end"))
        path.write_text(job("not_allowed"), encoding="utf-8")
        with patch("cad_gui.filedialog.askopenfilename", return_value=str(path)):
            self.ui.choose()
        self.assertIsNone(self.ui.job)
        self.assertEqual(str(self.ui.run_btn.cget("state")), "disabled")
        self.assertFalse(list(self.path.parent.glob("cad-agent-result-*")))


if __name__ == "__main__":
    unittest.main(verbosity=2)

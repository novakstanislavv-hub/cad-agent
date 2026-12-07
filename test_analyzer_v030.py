"""Regression and synthetic integration checks of the 0.3.0 report."""
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ezdxf
from ezdxf.xclip import XClip
from dxf_analyzer import digest, analyze as legacy_analyze
from dxf_analyzer_v020 import analyze as analyze_v020
import dxf_analyzer_v030 as v030


class AnalyzerTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "fixture.dxf"
        doc = ezdxf.new("R2018")
        doc.units = 4
        layer = doc.layers.new("NETWORK", dxfattribs={"color": 3})
        layer.lock()
        doc.layers.new("UNUSED_LAYER")
        b = doc.blocks.new("INNER", base_point=(1, 0))
        b.add_lwpolyline([(1, 0, 1), (3, 0, 0)], format="xyb")
        b.add_mline([(1, 0), (4, 4)])
        b.add_hatch().paths.add_polyline_path([(1, 0), (3, 0), (3, 2), (1, 2)], is_closed=True)
        b.add_attdef("DN", (1, 0), "DEFAULT")
        b.add_text("Test DN")
        outer = doc.blocks.new("OUTER")
        outer.add_blockref("INNER", (2, 0), dxfattribs={"rotation": 90})
        m = doc.modelspace()
        ref = m.add_blockref("OUTER", (10, 0), dxfattribs={"layer": "NETWORK", "xscale": 2, "yscale": 2, "zscale": 2})
        ref.add_attrib("ID", "TEST")
        m.add_blockref("INNER", (20, 0), dxfattribs={"column_count": 2, "column_spacing": 10})
        m.add_blockref("INNER", (40, 0), dxfattribs={"xscale": 2})
        m.add_line((0, 0), (3, 4))
        m.add_point((1, 2, 3))
        m.add_circle((0, 0), 2)
        external = doc.blocks.new("EXTERNAL", dxfattribs={"flags": 4, "xref_path": "missing.dwg"})
        external.add_lwpolyline([(0, 0, 1), (2, 0, 0)], format="xyb")
        m.add_blockref("EXTERNAL", (0, 0))
        unused = doc.blocks.new("UNUSED")
        unused.add_line((0, 0), (1000, 0))
        clipped = m.add_blockref("INNER", (50, 0))
        XClip(clipped).set_block_clipping_path([(0, 0), (2, 2)])
        doc.saveas(self.path)
        self.before = digest(self.path)
        self.legacy = legacy_analyze(self.path)
        self.old = analyze_v020(self.path, 1, "synthetic control")
        self.report = v030.analyze(self.path, 1, "synthetic control")
        self.expanded = self.report["expanded"]

    def test_legacy_fields_identical(self):
        self.assertTrue(all(self.report[k] == value for k, value in self.legacy.items() if k != "analyzer_version"))

    def test_original_rows_preserved(self):
        old = {v030.entity_key(r): r for r in self.old["expanded"]["entities"]}
        new = {v030.entity_key(r): r for r in self.expanded["entities"]}
        for k, row in old.items():
            self.assertTrue(all(new[k][field] == value for field, value in row.items()))
        self.assertEqual(self.old["expanded"]["instances"], self.expanded["instances"])
        self.assertEqual(self.old["expanded"]["definitions"], self.expanded["definitions"])

    def test_nested_curves_and_array(self):
        rows = [r for r in self.expanded["entities"] if r["type"] == "LWPOLYLINE"]
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["layer"], "NETWORK")
        self.assertAlmostEqual(rows[0]["length"], 2*math.pi)
        self.assertAlmostEqual(rows[1]["length"], math.pi)
        self.assertAlmostEqual(rows[2]["length"], math.pi)
        self.assertNotIn("length", rows[3])
        self.assertEqual(len(rows[0]["path"]), 2)

    def test_mline_and_hatch_separate(self):
        m = [r for r in self.expanded["entities"] if r["type"] == "MLINE"]
        h = [r for r in self.expanded["entities"] if r["type"] == "HATCH"]
        self.assertEqual(len(m), 4)
        self.assertEqual(len(h), 4)
        self.assertAlmostEqual(m[0]["reference_length"], 10)
        self.assertAlmostEqual(h[0]["boundaries"][0]["boundary_algebraic_area_magnitude"], 16)
        self.assertTrue(all("length" not in r for r in m+h))
        self.assertAlmostEqual(sum(self.expanded["length_by_layer"].values()), 5+4*math.pi)

    def test_exclusions_and_catalog(self):
        reasons = self.expanded["exclusions_by_reason"]
        self.assertEqual(reasons, {"non-circular transformed bulge": 1, "MLINE reference geometry only": 4,
                                  "HATCH boundary inventory only": 4, "external reference not followed": 1,
                                  "clipped block not expanded": 1})
        cat = self.report["catalog"]
        layer = next(r for r in cat["layers"] if r["name"] == "NETWORK")
        self.assertTrue(layer["locked"])
        self.assertEqual(layer["color_aci"], 3)
        self.assertEqual(layer["measured"], 1)
        block = next(r for r in cat["blocks"] if r["name"] == "INNER")
        self.assertEqual(block["expanded_instance_count"], 4)
        self.assertEqual(block["attribute_tags"], {"DN": 1})
        self.assertEqual(len(cat["texts"]), 8)
        self.assertEqual(len(cat["attributes"]), 1)

    def test_summary_and_hash(self):
        s = self.report["summary"]
        self.assertEqual(s["analyzer_version"], "0.3.0")
        self.assertEqual(s["measured_objects"], 4)
        self.assertEqual(s["curved_polylines_measured"], 3)
        self.assertEqual(s["expanded_objects"], self.old["expanded"]["objects"] + 8)
        self.assertEqual(s["units_status"], "user_confirmed")
        self.assertEqual(digest(self.path), self.before)
        self.assertFalse(s["limit_hit"])
        self.assertEqual(v030.analyze(self.path)["summary"]["units_status"], "unconfirmed")

    def test_visit_limit_respected(self):
        with patch("dxf_analyzer_v020.MAX_VISITS", 7):
            report = v030.analyze(self.path)
        self.assertTrue(report["expanded"]["limit_hit"])
        self.assertTrue(report["summary"]["limit_hit"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

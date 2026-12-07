"""Synthetic geometry tests; no project data, no AutoCAD required."""
import hashlib
import math
from pathlib import Path
import tempfile
import unittest

import ezdxf
from ezdxf.math import Matrix44
from dxf_geometry_v030 import polyline_geometry, mline_geometry, hatch_geometry


class GeometryTests(unittest.TestCase):
    def setUp(self):
        self.doc = ezdxf.new("R2018")
        self.model = self.doc.modelspace()

    def poly(self, points, closed=False, matrix=None, **attrs):
        e = self.model.add_lwpolyline(points, format="xyb", close=closed, dxfattribs=attrs)
        return polyline_geometry(e, matrix if matrix is not None else Matrix44())

    def length(self, result, expected):
        row, reason = result
        self.assertIsNone(reason)
        self.assertAlmostEqual(row["length"], expected, places=10)
        return row

    def test_positive_and_negative_semicircle(self):
        for b in (1, -1):
            row = self.length(self.poly([(0, 0, b), (2, 0, 0)]), math.pi)
            self.assertEqual(row["segments"][0]["source_bulge"], b)

    def test_minor_and_major_arcs(self):
        self.length(self.poly([(1, 0, math.tan(math.pi/8)), (0, 1, 0)]), math.pi/2)
        self.length(self.poly([(1, 0, -math.tan(3*math.pi/8)), (0, 1, 0)]), 3*math.pi/2)

    def test_mixed_and_closed(self):
        row = self.length(self.poly([(0, 0, 0), (3, 0, 1), (3, 4, -1)], True), 3 + 2*math.pi + 2.5*math.pi)
        self.assertEqual([x["kind"] for x in row["segments"]], ["line", "arc", "arc"])

    def test_last_open_bulge_ignored(self):
        self.length(self.poly([(0, 0, 0), (3, 4, 1)]), 5)

    def test_tiny_bulge(self):
        self.length(self.poly([(0, 0, 1e-200), (2, 0, 0)]), 2)

    def test_mirror_rotate_scale(self):
        transform = Matrix44.scale(-2, 2, 4) * Matrix44.z_rotate(math.pi/3) * Matrix44.translate(10, -5, 3)
        self.length(self.poly([(0, 0, 1), (2, 0, 0)], matrix=transform), 2*math.pi)

    def test_tilted_ocs_plane(self):
        self.length(self.poly([(0, 0, 1), (2, 0, 0)], matrix=Matrix44.scale(2, 3, 2), extrusion=(0, 1, 0)), 2*math.pi)

    def test_nonuniform_arc_no_length(self):
        row, reason = self.poly([(0, 0, 1), (2, 0, 0)], matrix=Matrix44.scale(2, 3, 1))
        self.assertEqual(reason, "non-circular transformed bulge")
        self.assertNotIn("length", row)

    def test_nonuniform_straight_length(self):
        self.length(self.poly([(0, 0, 0), (3, 4, 0)], matrix=Matrix44.scale(2, 3, 1)), math.hypot(6, 12))

    def test_degenerate_chord_no_length(self):
        row, reason = self.poly([(0, 0, 1), (0, 0, 0)])
        self.assertEqual(reason, "zero chord with nonzero bulge")
        self.assertNotIn("length", row)

    def test_old_2d_and_3d_polyline(self):
        p = self.model.add_polyline2d([(0, 0), (2, 0)])
        p.vertices[0].dxf.bulge = -1
        self.length(polyline_geometry(p, Matrix44()), math.pi)
        p = self.model.add_polyline3d([(0, 0, 0), (3, 4, 12)])
        self.length(polyline_geometry(p, Matrix44()), 13)

    def test_mline_reference_only(self):
        e = self.model.add_mline([(0, 0), (3, 0), (3, 4)], close=True)
        row = mline_geometry(e, Matrix44.scale(2, 2, 1))
        self.assertEqual(row["reference_length"], 24)
        self.assertNotIn("length", row)

    def test_hatch_boundary_area_not_net_area(self):
        h = self.model.add_hatch()
        h.paths.add_polyline_path([(0, 0), (4, 0), (4, 3), (0, 3)], is_closed=True)
        h.paths.add_polyline_path([(1, 1), (2, 1), (2, 2), (1, 2)], is_closed=True, flags=0)
        h.paths.add_polyline_path([(0, 0, 1), (2, 0, 1)], is_closed=True)
        e = h.paths.add_edge_path()
        e.add_arc((0, 0), 1, 0, 90)
        row = hatch_geometry(h, Matrix44.scale(2, 3, 1))
        self.assertEqual(row["boundaries"][0]["boundary_algebraic_area_magnitude"], 72)
        self.assertEqual(row["boundaries"][1]["boundary_algebraic_area_magnitude"], 6)
        self.assertNotIn("boundary_algebraic_area_magnitude", row["boundaries"][2])
        self.assertEqual(row["boundaries"][3]["edge_types"], {"ArcEdge": 1})
        self.assertNotIn("area", row)

    def test_saved_dxf_is_not_modified(self):
        self.model.add_lwpolyline([(0, 0, 1), (2, 0, 0)], format="xyb")
        self.model.add_mline([(0, 0), (3, 4)])
        self.model.add_hatch().paths.add_polyline_path([(0, 0), (2, 0), (2, 2)], is_closed=True)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fixture.dxf"
            self.doc.saveas(path)
            original = hashlib.sha256(path.read_bytes()).digest()
            rows = list(ezdxf.readfile(path).modelspace())
            self.length(polyline_geometry(rows[0], Matrix44()), math.pi)
            self.assertEqual(mline_geometry(rows[1], Matrix44())["reference_length"], 5)
            self.assertEqual(hatch_geometry(rows[2], Matrix44())["boundaries"][0]["boundary_algebraic_area_magnitude"], 2)
            self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), original)


if __name__ == "__main__":
    unittest.main(verbosity=2)

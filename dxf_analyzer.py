"""Read-only DXF inventory; graphic lengths are not demolition quantities."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import sys
import tempfile

import ezdxf
from ezdxf.math import arc_angle_span_deg

VERSION = "0.1.0"
REPO = Path(__file__).resolve().parent


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def length_of_points(points, closed):
    pairs = list(zip(points, points[1:]))
    if closed and len(points) > 1:
        pairs.append((points[-1], points[0]))
    return math.fsum(math.dist(a, b) for a, b in pairs)


def analyze(path):
    path = Path(path).resolve(strict=True)
    if path.is_relative_to(REPO) or path.suffix.lower() != ".dxf" or not path.is_file():
        raise ValueError("Select a local DXF outside the repository.")
    before = digest(path)
    doc = ezdxf.readfile(path)
    entities = []
    totals = defaultdict(list)
    skipped = Counter()
    model = doc.modelspace()
    for e in model:
        kind = e.dxftype()
        row = {"type": kind, "layer": e.dxf.layer, "handle": e.dxf.handle}
        if kind == "LINE":
            row.update(start=list(e.dxf.start), end=list(e.dxf.end),
                       length=math.dist(e.dxf.start, e.dxf.end), coordinate_system="WCS")
        elif kind == "LWPOLYLINE":
            points = [list(p) for p in e.vertices_in_wcs()]
            row.update(vertices=points, closed=e.closed, coordinate_system="WCS")
            if any(p[0] != 0 for p in e.get_points("b")):
                row["not_measured"] = "Bulge segments not supported in this version."
            else:
                row["length"] = length_of_points(points, e.closed)
        elif kind == "POLYLINE":
            if not (e.is_2d_polyline or e.is_3d_polyline) or e.dxf.flags & 6:
                row["not_measured"] = "Mesh, curve-fit or spline-fit polyline."
            elif any(v.dxf.get("bulge", 0) != 0 for v in e.vertices):
                row["not_measured"] = "Bulge segments not supported in this version."
            else:
                points = [list(p) for p in e.points_in_wcs()]
                row.update(vertices=points, closed=e.is_closed, coordinate_system="WCS",
                           length=length_of_points(points, e.is_closed))
        elif kind in {"ARC", "CIRCLE"}:
            radius = float(e.dxf.radius)
            if radius <= 0 or not math.isfinite(radius):
                raise ValueError("Invalid radius.")
            row.update(center=list(e.ocs().to_wcs(e.dxf.center)), radius=radius,
                       diameter=2 * radius, coordinate_system="WCS")
            if kind == "ARC":
                span = arc_angle_span_deg(e.dxf.start_angle, e.dxf.end_angle)
                row.update(start_angle_ocs=e.dxf.start_angle, end_angle_ocs=e.dxf.end_angle,
                           length=radius * math.radians(span))
            else:
                row["circumference"] = 2 * math.pi * radius
        elif kind in {"TEXT", "MTEXT"}:
            row.update(text=e.dxf.text if kind == "TEXT" else e.plain_text(),
                       insert=list(e.dxf.insert), coordinate_system="OCS" if kind == "TEXT" else "WCS")
        elif kind == "INSERT":
            row.update(name=e.dxf.name, insert=list(e.dxf.insert), coordinate_system="OCS",
                       instance_count=e.mcount, rotation=e.dxf.rotation,
                       scale=[e.dxf.xscale, e.dxf.yscale, e.dxf.zscale],
                       attributes=[{"tag": a.dxf.tag, "text": a.dxf.text} for a in e.attribs],
                       not_measured="Block contents not expanded; external references not followed.")
        else:
            row["not_measured"] = "Entity type not supported in this version."
        if "length" in row:
            totals[row["layer"]].append(row["length"])
        if "not_measured" in row:
            skipped[kind] += 1
        entities.append(row)
    if digest(path) != before:
        raise RuntimeError("Source changed during inspection.")
    return {
        "analyzer_version": VERSION, "dxf_version": doc.dxfversion,
        "insunits": int(doc.units), "length_unit": "drawing units (not converted)",
        "scope": "top-level modelspace only; graphic lengths, not network quantities",
        "source_sha256": before, "source_unchanged": True,
        "objects": len(entities), "types": dict(Counter(r["type"] for r in entities)),
        "layers": dict(Counter(r["layer"] for r in entities)),
        "defined_layers": sorted(layer.dxf.name for layer in doc.layers),
        "length_by_layer": {layer: math.fsum(values) for layer, values in sorted(totals.items())},
        "not_measured_by_type": dict(skipped), "entities": entities,
        "limitations": ["No automatic network classification or text-to-network association.",
                        "No paper space, nested blocks or external references.",
                        "Bulges, fitted polylines and unsupported types excluded from length totals.",
                        "Circle circumferences excluded from length totals.",
                        "Confirm scale, units, purpose and demolition scope independently."],
    }


def self_test():
    home = Path.home().resolve()
    if home.is_relative_to(REPO):
        raise RuntimeError("Test workspace must be outside the repository.")
    with tempfile.TemporaryDirectory(prefix="cad-analyzer-test-", dir=home) as folder:
        path = Path(folder) / "fixture.dxf"
        doc = ezdxf.new("R2018")
        doc.units = 6
        doc.layers.new("TEST_PATH")
        m = doc.modelspace()
        layer = {"layer": "TEST_PATH"}
        m.add_line((0, 0), (3, 4), dxfattribs=layer)
        m.add_lwpolyline([(0, 0), (3, 0), (3, 4)], dxfattribs=layer)
        m.add_lwpolyline([(0, 0), (3, 0), (3, 4)], close=True, dxfattribs=layer)
        m.add_polyline2d([(0, 0), (3, 4)], dxfattribs=layer)
        m.add_polyline3d([(0, 0, 0), (3, 4, 12)], dxfattribs=layer)
        m.add_arc((10, 0), 2, 0, 90, dxfattribs=layer)
        m.add_circle((0, 0), 1)
        m.add_text("Тест DN 150")
        m.add_mtext("Условная сеть\\PТолько тест")
        block = doc.blocks.new("TEST_NODE")
        block.add_circle((0, 0), 1)
        insert = m.add_blockref("TEST_NODE", (2, 2))
        insert.add_attrib("ID", "TEST-01")
        m.add_lwpolyline([(0, 0, 1), (2, 0, 0)], format="xyb", dxfattribs=layer)
        m.add_point((1, 1))
        doc.saveas(path)
        before = digest(path)
        report = analyze(path)
        rows = report["entities"]
        checks = {
            "objects": report["objects"] == 12,
            "units": report["insunits"] == 6,
            "lengths": len([r for r in rows if "length" in r]) == 6 and all(
                math.isclose(r["length"], expected, rel_tol=1e-12)
                for r, expected in zip([r for r in rows if "length" in r], [5, 7, 12, 5, 13, math.pi])),
            "layer_total": math.isclose(report["length_by_layer"]["TEST_PATH"], 42 + math.pi),
            "circle": math.isclose(rows[6]["circumference"], 2 * math.pi),
            "text": rows[7]["text"] == "Тест DN 150" and rows[8]["text"] == "Условная сеть\nТолько тест",
            "block": rows[9]["name"] == "TEST_NODE" and rows[9]["attributes"] == [{"tag": "ID", "text": "TEST-01"}],
            "exclusions": report["not_measured_by_type"] == {"INSERT": 1, "LWPOLYLINE": 1, "POINT": 1},
            "unchanged": report["source_unchanged"] and digest(path) == before,
        }
        json.dumps(report, allow_nan=False)
        for name, passed in checks.items():
            print(f"{name}: {'PASS' if passed else 'FAIL'}")
        print(f"TEST_PATH LENGTH: {report['length_by_layer']['TEST_PATH']:.6f}")
        print("SELF-TEST PASSED" if all(checks.values()) else "SELF-TEST FAILED")
        return 0 if all(checks.values()) else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=VERSION)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--self-test", action="store_true")
    mode.add_argument("--inspect", type=Path)
    args = parser.parse_args()
    try:
        if args.self_test:
            return self_test()
        print(json.dumps(analyze(args.inspect), indent=2, ensure_ascii=True, allow_nan=False))
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

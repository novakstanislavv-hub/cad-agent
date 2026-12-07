"""Experimental 0.2.0 read-only DXF analyzer; legacy report stays intact."""
import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import tempfile

import ezdxf
from ezdxf.math import Matrix44, arc_angle_span_deg
from ezdxf.xclip import XClip
from dxf_analyzer import analyze as legacy_analyze, digest, length_of_points, self_test as legacy_test

VERSION = "0.2.0"
MAX_DEPTH = 32
MAX_VISITS = 100_000


def analyze(path, meters_per_unit=None, unit_evidence=None):
    if (meters_per_unit is None) != (unit_evidence is None):
        raise ValueError("Supply both a confirmed unit factor and its evidence, or neither.")
    if meters_per_unit is not None and (not math.isfinite(meters_per_unit) or meters_per_unit <= 0 or not unit_evidence.strip()):
        raise ValueError("Invalid unit confirmation.")
    path = Path(path).resolve(strict=True)
    report = legacy_analyze(path)
    before = report["source_sha256"]
    doc = ezdxf.readfile(path)
    definitions = []
    for block in doc.blocks:
        if block.name.lower().startswith(("*model_space", "*paper_space")):
            continue
        definitions.append({"name": block.name, "xref": bool(block.block.dxf.flags & 12),
                            "types": dict(Counter(e.dxftype() for e in block))})
    rows, instances, exclusions = [], [], []
    totals = defaultdict(list)
    visits = 0
    limit_hit = False

    def exclude(e, trail, reason):
        exclusions.append({"type": e.dxftype(), "handle": e.dxf.handle,
                           "path": trail, "reason": reason})

    def walk(e, matrix, inherited, trail, active):
        nonlocal visits, limit_hit
        if visits >= MAX_VISITS:
            if not limit_hit:
                exclude(e, trail, "visit limit reached; remaining geometry omitted")
                limit_hit = True
            return
        visits += 1
        kind = e.dxftype()
        layer = inherited if e.dxf.layer == "0" else e.dxf.layer
        if kind == "INSERT":
            name = e.dxf.name
            block = e.block()
            if block is None:
                exclude(e, trail, "missing block definition")
                return
            if block.block.dxf.flags & 12:
                exclude(e, trail, "external reference not followed")
                return
            if name.casefold() in active or len(active) >= MAX_DEPTH:
                exclude(e, trail, "cycle or depth limit")
                return
            if XClip(e).has_clipping_path:
                exclude(e, trail, "clipped block not expanded")
                return
            count = e.dxf.row_count * e.dxf.column_count
            if count < 1 or count > MAX_VISITS - visits:
                exclude(e, trail, "invalid or excessive insertion array")
                return
            for index, ref in enumerate(e.multi_insert() if count > 1 else (e,)):
                if visits >= MAX_VISITS:
                    exclude(e, trail, "visit limit reached during insertion array")
                    limit_hit = True
                    break
                visits += 1
                branch = trail + [{"insert_handle": e.dxf.handle, "block": name, "index": index}]
                transform = ref.matrix44() * matrix
                instances.append({"path": branch, "layer": layer,
                                  "insert": list(matrix.transform(ref.ocs().to_wcs(ref.dxf.insert))),
                                  "attributes": [{"tag": a.dxf.tag, "text": a.dxf.text} for a in ref.attribs]})
                for child in block:
                    walk(child, transform, layer, branch, active + (name.casefold(),))
                    if limit_hit:
                        break
                if limit_hit:
                    break
            return
        row = {"type": kind, "handle": e.dxf.handle, "layer": layer,
               "source_layer": e.dxf.layer, "path": trail}

        def point(p):
            return list(matrix.transform(p))

        if kind == "LINE":
            row.update(start=point(e.dxf.start), end=point(e.dxf.end))
            row["length"] = math.dist(row["start"], row["end"])
        elif kind == "POINT":
            row["point"] = point(e.dxf.location)
        elif kind in {"LWPOLYLINE", "POLYLINE"}:
            if kind == "LWPOLYLINE":
                vertices, closed = e.vertices_in_wcs(), e.closed
                curved = any(p[0] for p in e.get_points("b"))
            elif (e.is_2d_polyline or e.is_3d_polyline) and not e.dxf.flags & 6:
                vertices, closed = e.points_in_wcs(), e.is_closed
                curved = any(v.dxf.get("bulge", 0) for v in e.vertices)
            else:
                exclude(e, trail, "mesh or fitted polyline")
                return
            row.update(vertices=[point(p) for p in vertices], closed=closed)
            if curved:
                exclude(e, trail, "curved polyline length not supported")
            else:
                row["length"] = length_of_points(row["vertices"], closed)
        elif kind in {"CIRCLE", "ARC"}:
            ocs = e.ocs()
            u = matrix.transform_direction(ocs.ux)
            v = matrix.transform_direction(ocs.uy)
            su, sv = u.magnitude, v.magnitude
            if min(su, sv) <= 0 or not math.isclose(su, sv, rel_tol=1e-10) or abs(u.dot(v)) > 1e-10 * su * sv:
                exclude(e, trail, "non-circular transformed curve")
                return
            radius = e.dxf.radius * su
            if radius <= 0 or not math.isfinite(radius):
                raise ValueError("Invalid transformed radius.")
            row.update(center=point(ocs.to_wcs(e.dxf.center)), radius=radius,
                       diameter=2 * radius, axis_u=list(u.normalize()), axis_v=list(v.normalize()))
            if kind == "ARC":
                row.update(start_angle_ocs=e.dxf.start_angle, end_angle_ocs=e.dxf.end_angle,
                           length=radius * math.radians(arc_angle_span_deg(e.dxf.start_angle, e.dxf.end_angle)))
            else:
                row["circumference"] = 2 * math.pi * radius
        elif kind in {"TEXT", "MTEXT", "ATTDEF"}:
            row.update(text=e.plain_text() if kind == "MTEXT" else e.dxf.text,
                       insert=point(e.dxf.insert if kind == "MTEXT" else e.ocs().to_wcs(e.dxf.insert)))
            if kind == "ATTDEF":
                row["tag"] = e.dxf.tag
        else:
            exclude(e, trail, "unsupported entity")
            return
        rows.append(row)
        if "length" in row:
            totals[layer].append(row["length"])

    for e in doc.modelspace():
        walk(e, Matrix44(), "0", [], ())
        if limit_hit:
            break
    if digest(path) != before:
        raise RuntimeError("Source changed during extended analysis.")
    report["analyzer_version"] = VERSION
    report["legacy_inventory_version"] = "0.1.0"
    report["units_confirmation"] = {"declared_insunits": report["insunits"],
        "status": "unconfirmed" if meters_per_unit is None else "user_confirmed",
        "meters_per_drawing_unit": meters_per_unit, "evidence": unit_evidence}
    report["expanded"] = {"scope": "modelspace instances only; no paper space or xrefs",
        "definitions": definitions, "instances": instances, "entities": rows,
        "objects": len(rows), "types": dict(Counter(r["type"] for r in rows)),
        "layers": dict(Counter(r["layer"] for r in rows)),
        "length_by_layer": {k: math.fsum(v) for k, v in sorted(totals.items())},
        "exclusions": exclusions, "exclusions_by_reason": dict(Counter(r["reason"] for r in exclusions)),
        "limit_hit": limit_hit, "length_unit": "drawing units (not converted)",
        "limitations": ["No engineering classification; no paper space; no external references.",
                        "Text insertion only, not rendered text extents; attributes are metadata.",
                        "Clipped blocks, unsupported entities and curved polylines excluded as indicated.",
                        "Expanded and legacy totals are alternative views; never add them."]}
    json.dumps(report, allow_nan=False)
    return report


def self_test():
    if legacy_test() != 0:
        return 1
    with tempfile.TemporaryDirectory(prefix="cad-v020-test-", dir=Path.home()) as folder:
        path = Path(folder) / "fixture.dxf"
        doc = ezdxf.new("R2018")
        doc.units = 4
        doc.layers.new("NETWORK")
        doc.layers.new("OTHER")
        inner = doc.blocks.new("INNER", base_point=(1, 0))
        inner.add_line((1, 0), (4, 0))
        inner.add_point((1, 2))
        inner.add_circle((1, 0), 1, dxfattribs={"layer": "OTHER"})
        outer = doc.blocks.new("OUTER")
        outer.add_blockref("INNER", (2, 0), dxfattribs={"rotation": 90})
        m = doc.modelspace()
        ref = m.add_blockref("OUTER", (10, 0), dxfattribs={"layer": "NETWORK", "xscale": 2, "yscale": 2, "zscale": 2})
        ref.add_attrib("ID", "TEST")
        m.add_blockref("INNER", (20, 0), dxfattribs={"column_count": 2, "column_spacing": 10})
        m.add_blockref("INNER", (40, 0), dxfattribs={"xscale": 2})
        m.add_point((0, 0, 3))
        m.add_lwpolyline([(0, 0, 1), (2, 0, 0)], format="xyb")
        external = doc.blocks.new("EXTERNAL", dxfattribs={"flags": 4, "xref_path": "missing.dwg"})
        external.add_line((0, 0), (100, 0))
        m.add_blockref("EXTERNAL", (0, 0))
        unused = doc.blocks.new("UNUSED")
        unused.add_line((0, 0), (1000, 0))
        cycle = doc.blocks.new("CYCLE")
        cycle.add_blockref("CYCLE", (0, 0))
        m.add_blockref("CYCLE", (0, 0))
        doc.saveas(path)
        baseline = legacy_analyze(path)
        report = analyze(path, 1.0, "synthetic control")
        expanded = report["expanded"]
        lines = [r for r in expanded["entities"] if r["type"] == "LINE"]
        points = [r for r in expanded["entities"] if r["type"] == "POINT"]
        near = lambda a, b: math.dist(a, b) < 1e-9
        checks = {
            "legacy_inventory": all(report[k] == v for k, v in baseline.items() if k != "analyzer_version"),
            "nested_transform": len(lines) == 4 and near(lines[0]["start"], (14, 0, 0)) and near(lines[0]["end"], (14, 6, 0)),
            "layer_inheritance": lines[0]["layer"] == "NETWORK" and expanded["length_by_layer"]["NETWORK"] == 6,
            "array_and_nonuniform_line": near(lines[1]["start"], (20, 0, 0)) and near(lines[2]["start"], (30, 0, 0)) and math.isclose(lines[3]["length"], 6),
            "points": len(points) == 5 and near(points[0]["point"], (10, 0, 0)),
            "attribute": expanded["instances"][0]["attributes"] == [{"tag": "ID", "text": "TEST"}],
            "exclusions": expanded["exclusions_by_reason"] == {"non-circular transformed curve": 1, "curved polyline length not supported": 1, "external reference not followed": 1, "cycle or depth limit": 1},
            "units": report["insunits"] == 4 and report["units_confirmation"]["meters_per_drawing_unit"] == 1 and analyze(path)["units_confirmation"]["status"] == "unconfirmed",
            "unchanged": digest(path) == baseline["source_sha256"],
        }
        for name, passed in checks.items():
            print(f"{name}: {'PASS' if passed else 'FAIL'}")
        print("V020 SELF-TEST PASSED" if all(checks.values()) else "V020 SELF-TEST FAILED")
        return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--self-test", action="store_true")
    mode.add_argument("--inspect", type=Path)
    parser.add_argument("--meters-per-unit", type=float)
    parser.add_argument("--unit-evidence")
    args = parser.parse_args()
    if args.self_test:
        raise SystemExit(self_test())
    print(json.dumps(analyze(args.inspect, args.meters_per_unit, args.unit_evidence), ensure_ascii=True, indent=2, allow_nan=False))

"""Read-only DXF inventory 0.3.0, extending the verified 0.2.0 report."""
import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path

import ezdxf
from ezdxf.math import Matrix44
from dxf_analyzer import digest
from dxf_analyzer_v020 import analyze as analyze_v020
from dxf_geometry_v030 import polyline_geometry, mline_geometry, hatch_geometry

VERSION = "0.3.0"


def path_key(path):
    return tuple((p["insert_handle"], p["block"], p["index"]) for p in path)


def entity_key(row):
    return row["handle"], path_key(row["path"])


def catalog(doc, expanded):
    entities, instances = expanded["entities"], expanded["instances"]
    layer_stats = defaultdict(Counter)
    measured = Counter()
    for row in entities:
        name = row["layer"].casefold()
        layer_stats[name][row["type"]] += 1
        if "length" in row:
            measured[name] += 1
    layers = []
    seen = set()
    for layer in doc.layers:
        name = layer.dxf.name
        key = name.casefold()
        seen.add(key)
        layers.append({"name": name, "defined": True, "color_aci": layer.color,
                       "linetype": layer.dxf.linetype, "lineweight": layer.dxf.lineweight,
                       "off": layer.is_off(), "frozen": layer.is_frozen(), "locked": layer.is_locked(),
                       "plot": bool(layer.dxf.plot), "types": dict(layer_stats[key]),
                       "objects": sum(layer_stats[key].values()), "measured": measured[key]})
    for name in sorted(set(layer_stats) - seen):
        layers.append({"name": name, "defined": False, "types": dict(layer_stats[name]),
                       "objects": sum(layer_stats[name].values()), "measured": measured[name]})
    block_counts = Counter(row["path"][-1]["block"].casefold() for row in instances)
    blocks = []
    for definition in expanded["definitions"]:
        block = doc.blocks.get(definition["name"])
        row = dict(definition)
        row.update(base_point=list(block.block.dxf.base_point), flags=block.block.dxf.flags,
                   definition_layers=dict(Counter(e.dxf.layer for e in block)),
                   expanded_instance_count=block_counts[block.name.casefold()],
                   nested_references=dict(Counter(e.dxf.name for e in block if e.dxftype() == "INSERT")),
                   attribute_tags=dict(Counter(e.dxf.tag for e in block if e.dxftype() == "ATTDEF")))
        blocks.append(row)
    texts = [{"entity_index": i, "type": row["type"], "layer": row["layer"],
              "text": row["text"], "insert": row["insert"], **({"tag": row["tag"]} if "tag" in row else {})}
             for i, row in enumerate(entities) if row["type"] in {"TEXT", "MTEXT", "ATTDEF"}]
    attributes = [{"instance_index": i, "tag": a["tag"], "text": a["text"]}
                  for i, instance in enumerate(instances) for a in instance["attributes"]]
    return {"layers": layers, "blocks": blocks, "texts": texts, "attributes": attributes,
            "limitations": ["Catalog indices reference expanded entities/instances; no network classification.",
                            "ATTDEF is a definition, not an actual instance attribute.",
                            "Layer properties are table properties, not resolved rendering visibility.",
                            "Definitions and instances must not be added to geometry counts."]}


def summarize(report):
    expanded = report["expanded"]
    data = report["catalog"]
    return {"analyzer_version": report["analyzer_version"], "top_level_objects": report["objects"],
            "expanded_objects": expanded["objects"], "types": expanded["types"],
            "measured_objects": sum("length" in row for row in expanded["entities"]),
            "curved_polylines_measured": sum("length" in row and any(s["kind"] == "arc" for s in row.get("segments", [])) for row in expanded["entities"]),
            "block_definitions": len(expanded["definitions"]), "block_instances": len(expanded["instances"]),
            "used_layers": sum(row["objects"] > 0 for row in data["layers"]),
            "defined_layers": sum(row["defined"] for row in data["layers"]),
            "text_records": len(data["texts"]), "attribute_records": len(data["attributes"]),
            "exclusions_by_reason": expanded["exclusions_by_reason"], "limit_hit": expanded["limit_hit"],
            "units_status": report["units_confirmation"]["status"], "source_unchanged": report["source_unchanged"]}


def analyze(path, meters_per_unit=None, unit_evidence=None):
    path = Path(path).resolve(strict=True)
    report = analyze_v020(path, meters_per_unit, unit_evidence)
    before = report["source_sha256"]
    doc = ezdxf.readfile(path)
    expanded = report["expanded"]
    rows = expanded["entities"]
    by_key = {entity_key(row): row for row in rows}
    if len(by_key) != len(rows):
        raise RuntimeError("Duplicate entity provenance in baseline report.")
    instances = {path_key(row["path"]): row for row in expanded["instances"]}
    if len(instances) != len(expanded["instances"]):
        raise RuntimeError("Duplicate instance provenance in baseline report.")
    matrices = {(): Matrix44()}
    arrays = {}

    def entity(handle, kind):
        e = doc.entitydb.get(handle)
        if e is None or e.dxftype() != kind:
            raise RuntimeError("Cannot verify entity provenance.")
        return e

    def transform(key):
        if key in matrices:
            return matrices[key]
        if key not in instances:
            raise RuntimeError("Cannot verify block instance provenance.")
        handle, block, index = key[-1]
        ref = entity(handle, "INSERT")
        if ref.dxf.name != block:
            raise RuntimeError("Block definition mismatch.")
        if ref.dxf.row_count * ref.dxf.column_count > 1:
            if handle not in arrays:
                arrays[handle] = list(ref.multi_insert())
            ref = arrays[handle][index]
        elif index != 0:
            raise RuntimeError("Unexpected block instance index.")
        matrices[key] = ref.matrix44() * transform(key[:-1])
        return matrices[key]

    remaining = []
    for exclusion in expanded["exclusions"]:
        kind, reason = exclusion["type"], exclusion["reason"]
        key = path_key(exclusion["path"])
        if reason == "curved polyline length not supported" and kind in {"LWPOLYLINE", "POLYLINE"}:
            row = by_key[entity_key(exclusion)]
            e = entity(exclusion["handle"], kind)
            geometry, reason = polyline_geometry(e, transform(key))
            if geometry is None or row["vertices"] != geometry["vertices"] or row["closed"] != geometry["closed"]:
                raise RuntimeError("Polyline provenance or transformation mismatch.")
            row.update(geometry)
            if reason is None:
                continue
            exclusion = dict(exclusion, reason=reason)
        elif reason == "unsupported entity" and kind in {"MLINE", "HATCH"}:
            e = entity(exclusion["handle"], kind)
            layer = instances[key]["layer"] if key and e.dxf.layer == "0" else e.dxf.layer
            row = {"type": kind, "handle": e.dxf.handle, "layer": layer,
                   "source_layer": e.dxf.layer, "path": exclusion["path"]}
            if kind == "MLINE":
                row.update(mline_geometry(e, transform(key)))
                reason = "MLINE reference geometry only"
            else:
                row.update(hatch_geometry(e, transform(key)))
                reason = "HATCH boundary inventory only"
            rows.append(row)
            exclusion = dict(exclusion, reason=reason)
        remaining.append(exclusion)
    lengths = defaultdict(list)
    for row in rows:
        if "length" in row:
            lengths[row["layer"]].append(row["length"])
    expanded.update(objects=len(rows), types=dict(Counter(row["type"] for row in rows)),
                    layers=dict(Counter(row["layer"] for row in rows)),
                    length_by_layer={k: math.fsum(v) for k, v in sorted(lengths.items())},
                    exclusions=remaining, exclusions_by_reason=dict(Counter(r["reason"] for r in remaining)),
                    baseline_version="0.2.0")
    expanded["limitations"] = ["No engineering classification; no paper space or external references.",
        "Text insertion only, not rendered text extents; attributes are metadata.",
        "Curved polylines measured only for circular-preserving transformations; other exclusions explicit.",
        "MLINE reference length and HATCH boundary algebraic areas are separate, not included in common lengths.",
        "Expanded and legacy totals are alternative views; never add them."]
    report["catalog"] = catalog(doc, expanded)
    report["analyzer_version"] = VERSION
    report["summary"] = summarize(report)
    if digest(path) != before:
        raise RuntimeError("Source changed during extended analysis.")
    json.dumps(report, allow_nan=False)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inspect", type=Path, required=True)
    parser.add_argument("--meters-per-unit", type=float)
    parser.add_argument("--unit-evidence")
    parser.add_argument("--summary-only", action="store_true")
    args = parser.parse_args()
    report = analyze(args.inspect, args.meters_per_unit, args.unit_evidence)
    print(json.dumps(report["summary"] if args.summary_only else report, ensure_ascii=True, indent=2, allow_nan=False))

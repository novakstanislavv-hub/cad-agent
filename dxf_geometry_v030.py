"""Read-only DXF geometry helpers. All lengths are drawing units, not quantities."""
import math
from collections import Counter

from ezdxf.math import Vec3
from ezdxf.entities.boundary_paths import PolylinePath, EdgePath


def polyline_geometry(e, matrix):
    """Return (geometry, reason); no partial length if an active segment is unsupported."""
    kind = e.dxftype()
    if kind == "LWPOLYLINE":
        points = list(e.vertices_in_wcs())
        bulges = [p[0] for p in e.get_points("b")]
        closed = e.closed
    elif kind == "POLYLINE" and (e.is_2d_polyline or e.is_3d_polyline) and not e.dxf.flags & 6:
        points = list(e.points_in_wcs())
        bulges = [v.dxf.get("bulge", 0) for v in e.vertices]
        closed = e.is_closed
    else:
        return None, "mesh or fitted polyline"
    world = [matrix.transform(p) for p in points]
    result = {"vertices": [list(p) for p in world], "closed": closed,
              "source_bulges": [float(b) for b in bulges]}
    count = len(points) if closed and len(points) > 1 else max(0, len(points) - 1)
    if not all(math.isfinite(b) for b in bulges):
        return result, "non-finite bulge"
    curved = any(bulges[:count])
    if curved:
        if kind == "POLYLINE" and not e.is_2d_polyline:
            return result, "bulge in non-planar polyline"
        ocs = e.ocs()
        u = matrix.transform_direction(ocs.ux)
        v = matrix.transform_direction(ocs.uy)
        su, sv = u.magnitude, v.magnitude
        if min(su, sv) <= 0 or not math.isclose(su, sv, rel_tol=1e-10) or abs(u.dot(v)) > 1e-10 * su * sv:
            return result, "non-circular transformed bulge"
        result["curve_plane_axes"] = [list(u.normalize()), list(v.normalize())]
    lengths, segments = [], []
    for i in range(count):
        j = (i + 1) % len(points)
        chord = math.dist(world[i], world[j])
        b = abs(float(bulges[i]))
        if b:
            if chord == 0:
                return result, "zero chord with nonzero bulge"
            # theta = 4 atan(b); arc/chord = (1+b*b)*atan(b)/b.
            # Two equivalent forms avoid avoidable under/overflow for small/large b.
            ratio = (math.atan(b) / b) * (1 + b*b) if b <= 1 else math.atan(b) * (b + 1/b)
            length = chord * ratio
            segments.append({"start_index": i, "end_index": j, "kind": "arc",
                             "source_bulge": float(bulges[i]), "length": length})
        else:
            length = chord
            segments.append({"start_index": i, "end_index": j, "kind": "line", "length": length})
        if not math.isfinite(length):
            return result, "non-finite segment length"
        lengths.append(length)
    result.update(length=math.fsum(lengths), segments=segments)
    return result, None


def mline_geometry(e, matrix):
    """Reference line only, never included in the common geometric length totals."""
    points = [matrix.transform(p) for p in e.get_locations()]
    pairs = list(zip(points, points[1:]))
    if e.is_closed and len(points) > 1:
        pairs.append((points[-1], points[0]))
    return {"reference_vertices": [list(p) for p in points], "closed": e.is_closed,
            "style_name": e.dxf.style_name, "source_scale": e.dxf.scale_factor,
            "justification": e.dxf.justification,
            "reference_length": math.fsum(math.dist(a, b) for a, b in pairs),
            "measurement_scope": "reference line only; not a verified network axis or width"}


def hatch_geometry(e, matrix):
    """Inventory each boundary; do not infer filled/net area or engineering quantities."""
    ocs = e.ocs()
    elevation = e.dxf.elevation.z

    def point(p):
        return matrix.transform(ocs.to_wcs(Vec3(p[0], p[1], elevation)))

    boundaries = []
    for path in e.paths:
        row = {"flags": path.path_type_flags}
        if isinstance(path, PolylinePath):
            points = [point(v) for v in path.vertices]
            bulges = [float(v[2]) for v in path.vertices]
            row.update(kind="polyline", closed=path.is_closed, vertices=[list(p) for p in points],
                       source_bulges=bulges)
            if path.is_closed and len(points) >= 3 and not any(bulges):
                # Area vector of a planar polygon, including cancellation for self-intersection.
                # No subtraction of islands/holes or validation of filled region.
                base = points[0]
                cross = [(a-base).cross(b-base) for a, b in zip(points, points[1:] + points[:1])]
                area_vector = Vec3(*(math.fsum(v[i] for v in cross) / 2 for i in range(3)))
                row["boundary_algebraic_area_magnitude"] = area_vector.magnitude
        elif isinstance(path, EdgePath):
            row.update(kind="edges", edge_types=dict(Counter(type(edge).__name__ for edge in path.edges)))
            # Endpoints aid identification but do not describe the full curve or guarantee closure.
            row["edges"] = [{"kind": type(edge).__name__,
                             "start": list(point(edge.real_start_point)),
                             "end": list(point(edge.real_end_point))} for edge in path.edges]
        else:
            row["kind"] = "unsupported boundary"
        boundaries.append(row)
    return {"pattern_name": e.dxf.pattern_name, "solid_fill": bool(e.dxf.solid_fill),
            "hatch_style": e.dxf.hatch_style, "associative": bool(e.dxf.associative),
            "boundaries": boundaries,
            "measurement_scope": "boundary inventory; algebraic areas are not filled/net area"}

"""Architectural builders (trixel.construction.v1): floors, platforms, stairs, ramps, causeways, walls, enclosures.

Pure metric geometry, no domain. The caller supplies declared parts in metres (y up, north = -z, compass
rotation: 0 faces north, 90 east) and the limits to hold them to; Trixel answers with oriented solid boxes
(centre, size, rotation rows, the same convention as trixel.placement.v1) and everything it checked.

Conventions (the caller's, carried unchanged):
  surface `at`   centre of the start edge, on the top face; the part runs `depth` forward from it
  volume `at`    centre of the box
  entrance `at`  bottom centre of the opening; `facing_deg` is the way through it

Surfaces (each {id, kind, at, rotation_y_deg, size_m {width, depth, thickness}, support, from?, to?}):
  floor, platform,  one level slab, top at `at`
  terrace
  ramp, causeway    one inclined slab whose top runs from `at` to `at + forward*depth + (0, rise_m, 0)`
  stairs            `steps` level treads; tread i's top is `at.y + rise_m*(i+1)/steps`, so the last tread meets
                    whatever the flight arrives at
Volumes (each {id, kind, at, size_m {width, depth, height}, rotation_y_deg?}):
  wall              one box
  enclosure         four walls and a ceiling inside the box (`wall_thickness_m`), cut by entrances on a wall
  void              no solid; ground-supported surfaces must stay out of it
Entrances on an enclosure wall cut an opening (pieces left, right, above and below it); any other entrance is
a portal: its frame is reported and nothing is cut.

Checked (each a violation, never silently fixed):
  - every `from` / `to` joint: the part's start (end) edge centre lies on the boundary of that part's top
  - slopes and steps against max_walk_slope_deg, max_riser_m and min_tread_m
  - no two solids interpenetrate, except parts joined by from/to, walls meeting walls, and an opening's pieces
  - ground-supported surfaces and walls stay out of voids
  - with a ground (terrain scenes): walls and ground-supported surfaces stand on it (no gap under them)
"""
from __future__ import annotations

import math
from typing import Any

from trixel.placement.placement_v1 import Ground, PlacementError, _yaw_basis

CONTRACT = "trixel.construction.v1"
SURFACE_KINDS = {"floor", "platform", "terrace", "stairs", "ramp", "causeway"}
VOLUME_KINDS = {"wall", "enclosure", "void"}
PARAM_KEYS = {"wall_thickness_m", "max_walk_slope_deg", "max_riser_m", "min_tread_m", "joint_tolerance_m"}


class ConstructionError(ValueError):
    pass


# ── small linear algebra (rows matrices, as placement_v1) ───────────────────

def _matmul(a, b):
    return tuple(tuple(sum(a[r][k] * b[k][c] for k in range(3)) for c in range(3)) for r in range(3))


def _col(m, j):
    return (m[0][j], m[1][j], m[2][j])


def _add(*vs):
    return tuple(sum(v[i] for v in vs) for i in range(3))


def _scale(v, s):
    return tuple(x * s for x in v)


def _sub(a, b):
    return tuple(a[i] - b[i] for i in range(3))


def _dot(a, b):
    return sum(a[i] * b[i] for i in range(3))


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _pitch(angle_rad: float):
    """Rotation about local +x: a positive angle tilts forward (-z) upward."""
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    return ((1.0, 0.0, 0.0), (0.0, c, -s), (0.0, s, c))


def _frame(yaw_deg: float):
    """Forward and right unit vectors for a compass yaw (forward 0 = north = -z)."""
    t = math.radians(yaw_deg)
    forward = (math.sin(t), 0.0, -math.cos(t))
    return forward, (-forward[2], 0.0, forward[0])


def _round(v, n=9):
    return [round(x, n) for x in v]


def _solid(sid: str, part: str, role: str, centre, size, basis, *, walkable: bool, slope_deg: float = 0.0):
    return {"id": sid, "part_of": part, "role": role, "center": _round(centre, 6), "size_m": _round(size, 6),
            "basis_rows": [_round(r) for r in basis], "walkable": walkable, "top_slope_deg": round(slope_deg, 4)}


# ── oriented-box overlap (separating axis theorem) ──────────────────────────

def _penetration(a: dict, b: dict) -> float:
    """Smallest overlap along any separating axis; <= 0 means apart or only touching."""
    ca, cb = a["center"], b["center"]
    ha, hb = _scale(a["size_m"], 0.5), _scale(b["size_m"], 0.5)
    ax = [_col(a["basis_rows"], j) for j in range(3)]
    bx = [_col(b["basis_rows"], j) for j in range(3)]
    axes = ax + bx + [_cross(u, v) for u in ax for v in bx]
    d = _sub(cb, ca)
    best = math.inf
    for axis in axes:
        n = math.sqrt(_dot(axis, axis))
        if n < 1e-9:
            continue
        axis = _scale(axis, 1.0 / n)
        ra = sum(ha[j] * abs(_dot(ax[j], axis)) for j in range(3))
        rb = sum(hb[j] * abs(_dot(bx[j], axis)) for j in range(3))
        best = min(best, ra + rb - abs(_dot(d, axis)))
        if best <= 0:
            return best
    return best


# ── parts ────────────────────────────────────────────────────────────────────

def _num(v: Any, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ConstructionError(f"{what} must be a finite number")
    return float(v)


def _vec3(v: Any, what: str):
    if not isinstance(v, (list, tuple)) or len(v) != 3:
        raise ConstructionError(f"{what} must be [x, y, z]")
    return tuple(_num(x, what) for x in v)


def _top_polygon(s: dict):
    """The part's top as four corners: start edge (left, right), far edge (right, left)."""
    f, r = _frame(s["yaw"])
    hw = s["width"] / 2
    start, end = s["at"], s["end"]
    return [_add(start, _scale(r, -hw)), _add(start, _scale(r, hw)), _add(end, _scale(r, hw)), _add(end, _scale(r, -hw))]


def _segment_distance(p, a, b) -> float:
    ab, ap = _sub(b, a), _sub(p, a)
    t = max(0.0, min(1.0, _dot(ap, ab) / max(_dot(ab, ab), 1e-18)))
    q = _add(a, _scale(ab, t))
    return math.sqrt(_dot(_sub(p, q), _sub(p, q)))


def _distance_to_top(p, polygon) -> float:
    """Distance from p to a planar quad (corners in loop order): 0 anywhere on it, edges included."""
    a, b, d = polygon[0], polygon[1], polygon[3]
    u, v = _sub(b, a), _sub(d, a)
    n = _cross(u, v)
    n = _scale(n, 1.0 / math.sqrt(_dot(n, n)))
    rel = _sub(p, a)
    su, sv = _dot(rel, u) / _dot(u, u), _dot(rel, v) / _dot(v, v)  # u and v are perpendicular (a rectangle)
    if -1e-12 <= su <= 1 + 1e-12 and -1e-12 <= sv <= 1 + 1e-12:
        return abs(_dot(rel, n))
    return min(_segment_distance(p, polygon[i], polygon[(i + 1) % 4]) for i in range(4))


def _surface(raw: dict, params: dict, violations: list) -> tuple[dict, list]:
    sid, kind = raw.get("id"), raw.get("kind")
    if not isinstance(sid, str) or not sid or kind not in SURFACE_KINDS:
        raise ConstructionError(f"surface {sid!r}: needs an id and a kind in {sorted(SURFACE_KINDS)}")
    size = raw.get("size_m") or {}
    w, d, t = (_num(size.get(k), f"{sid}.size_m.{k}") for k in ("width", "depth", "thickness"))
    if min(w, d, t) <= 0:
        raise ConstructionError(f"{sid}: width, depth and thickness must be positive")
    at, yaw = _vec3(raw.get("at"), f"{sid}.at"), _num(raw.get("rotation_y_deg", 0), f"{sid}.rotation_y_deg")
    rise = _num(raw.get("rise_m", 0), f"{sid}.rise_m") if kind in ("stairs", "ramp", "causeway") else 0.0
    f, _r = _frame(yaw)
    yaw_basis = _yaw_basis(yaw)
    end = _add(at, _scale(f, d), (0.0, rise, 0.0))
    part = {"id": sid, "kind": kind, "at": at, "end": end, "yaw": yaw, "width": w, "depth": d, "thickness": t,
            "rise": rise, "support": raw.get("support"), "from": raw.get("from"), "to": raw.get("to")}
    solids = []
    if kind in ("floor", "platform", "terrace"):
        centre = _add(at, _scale(f, d / 2), (0.0, -t / 2, 0.0))
        solids.append(_solid(f"{sid}:slab", sid, kind, centre, (w, t, d), yaw_basis, walkable=True))
    elif kind in ("ramp", "causeway"):
        angle = math.atan2(rise, d)
        basis = _matmul(yaw_basis, _pitch(angle))
        length = math.hypot(d, rise)
        up = _col(basis, 1)
        centre = _add(_scale(_add(at, end), 0.5), _scale(up, -t / 2))
        slope = abs(math.degrees(angle))
        solids.append(_solid(f"{sid}:slab", sid, kind, centre, (w, t, length), basis, walkable=True, slope_deg=slope))
        if slope > params["max_walk_slope_deg"] + 1e-9:
            violations.append(f"{sid}: slopes {slope:.2f} deg, over the {params['max_walk_slope_deg']} deg walk limit")
    else:  # stairs
        steps = raw.get("steps")
        # A JSON number: 30 and 30.0 are the same count (requests pass through engines that parse numbers as floats).
        if isinstance(steps, bool) or not isinstance(steps, (int, float)) or not float(steps).is_integer() or steps < 1:
            raise ConstructionError(f"{sid}: stairs need a positive integer step count")
        steps = int(steps)
        tread, riser = d / steps, abs(rise) / steps
        for i in range(steps):
            top = at[1] + rise * (i + 1) / steps
            centre = _add((at[0], top - t / 2, at[2]), _scale(f, tread * (i + 0.5)))
            solids.append(_solid(f"{sid}:step{i:03d}", sid, "step", centre, (w, t, tread), yaw_basis, walkable=True))
        part["riser_m"], part["tread_m"] = round(riser, 6), round(tread, 6)
        if riser > params["max_riser_m"] + 1e-9:
            violations.append(f"{sid}: riser {riser:.3f} m is over the {params['max_riser_m']} m limit")
        if tread < params["min_tread_m"] - 1e-9:
            violations.append(f"{sid}: tread {tread:.3f} m is under the {params['min_tread_m']} m minimum")
    return part, solids


def _wall_pieces(vid: str, face: str, centre, length: float, height: float, thick: float, basis_rows,
                 along, cuts: list) -> list:
    """One wall face as boxes, leaving each cut [(offset_along, bottom_above_base, width, height)] open."""
    if not cuts:
        return [_solid(f"{vid}:{face}", vid, "wall", centre, (length, height, thick), basis_rows, walkable=False)]
    pieces = []
    (off, bottom, w, h), = cuts  # one opening per face (more would need an ordered partition)
    left_len, right_len = (length / 2 + off - w / 2), (length / 2 - off - w / 2)
    if left_len < -1e-9 or right_len < -1e-9 or bottom + h > height + 1e-9 or bottom < -1e-9:
        raise ConstructionError(f"{vid}: opening on its {face} wall does not fit the wall")
    if left_len > 1e-9:
        c = _add(centre, _scale(along, -length / 2 + left_len / 2))
        pieces.append(_solid(f"{vid}:{face}:left", vid, "wall", c, (left_len, height, thick), basis_rows, walkable=False))
    if right_len > 1e-9:
        c = _add(centre, _scale(along, length / 2 - right_len / 2))
        pieces.append(_solid(f"{vid}:{face}:right", vid, "wall", c, (right_len, height, thick), basis_rows, walkable=False))
    above = height - bottom - h
    if above > 1e-9:
        c = _add(_add(centre, _scale(along, off)), (0.0, -height / 2 + bottom + h + above / 2, 0.0))
        pieces.append(_solid(f"{vid}:{face}:lintel", vid, "lintel", c, (w, above, thick), basis_rows, walkable=False))
    if bottom > 1e-9:
        c = _add(_add(centre, _scale(along, off)), (0.0, -height / 2 + bottom / 2, 0.0))
        pieces.append(_solid(f"{vid}:{face}:sill", vid, "sill", c, (w, bottom, thick), basis_rows, walkable=False))
    return pieces


def _volume(raw: dict, entrances: list, params: dict, openings: list) -> tuple[dict, list]:
    vid, kind = raw.get("id"), raw.get("kind")
    if not isinstance(vid, str) or not vid or kind not in VOLUME_KINDS:
        raise ConstructionError(f"volume {vid!r}: needs an id and a kind in {sorted(VOLUME_KINDS)}")
    size = raw.get("size_m") or {}
    w, d, h = (_num(size.get(k), f"{vid}.size_m.{k}") for k in ("width", "depth", "height"))
    if min(w, d, h) <= 0:
        raise ConstructionError(f"{vid}: width, depth and height must be positive")
    at, yaw = _vec3(raw.get("at"), f"{vid}.at"), _num(raw.get("rotation_y_deg", 0), f"{vid}.rotation_y_deg")
    basis = _yaw_basis(yaw)
    part = {"id": vid, "kind": kind, "at": at, "yaw": yaw, "size": (w, h, d)}
    if kind == "void":
        part["box"] = _solid(f"{vid}:space", vid, "void", at, (w, h, d), basis, walkable=False)
        return part, []
    if kind == "wall":
        # Entrances on the wall's mid-plane (its local x-y plane) cut it like an enclosure face: an archway.
        normal, along = _col(basis, 2), _col(basis, 0)
        cuts = []
        for e in entrances:
            rel = _sub(e["at"], at)
            if abs(_dot(rel, normal)) <= d / 2 + params["joint_tolerance_m"] and abs(_dot(rel, along)) <= w / 2 + 1e-9:
                off, bottom = _dot(rel, along), e["at"][1] - (at[1] - h / 2)
                cuts.append((off, bottom, e["width"], e["height"]))
                openings.append({"entrance": e["id"], "volume": vid, "face": "wall", "offset_m": round(off, 6),
                                 "bottom_m": round(bottom, 6), "width_m": e["width"], "height_m": e["height"]})
                e["cut"] = True
        if len(cuts) > 1:
            raise ConstructionError(f"{vid}: more than one opening in a wall is not supported yet")
        pieces = _wall_pieces(vid, "wall", at, w, h, d, basis, along, cuts)
        if not cuts:
            pieces[0]["id"] = f"{vid}:wall"
        return part, pieces
    t = params["wall_thickness_m"]
    if 2 * t >= min(w, d) or t >= h:
        raise ConstructionError(f"{vid}: wall thickness {t} m does not fit a {w} x {d} x {h} m enclosure")
    f, r = _frame(yaw)  # forward = the enclosure's north face direction for yaw 0
    wall_h = h - t
    wall_y = at[1] - h / 2 + wall_h / 2
    faces = {  # name: (outward normal, centre on the wall's mid-plane, run direction, length)
        "front": (f, _add((at[0], wall_y, at[2]), _scale(f, d / 2 - t / 2)), r, w),
        "back": (_scale(f, -1), _add((at[0], wall_y, at[2]), _scale(f, -(d / 2 - t / 2))), r, w),
        "right": (r, _add((at[0], wall_y, at[2]), _scale(r, w / 2 - t / 2)), f, d - 2 * t),
        "left": (_scale(r, -1), _add((at[0], wall_y, at[2]), _scale(r, -(w / 2 - t / 2))), f, d - 2 * t),
    }
    solids = []
    for name, (normal, centre, along, length) in faces.items():
        # Rows that put a wall's local x along its run, local z along its normal.
        yaw_face = math.degrees(math.atan2(normal[0], -normal[2]))
        rows = _yaw_basis(yaw_face)
        cuts = []
        for e in entrances:
            rel = _sub(e["at"], centre)
            if abs(_dot(rel, normal)) <= t / 2 + params["joint_tolerance_m"] \
                    and abs(_dot(rel, along)) <= length / 2 + 1e-9:
                # Offset along the wall in the face's own local x (rows put local x on `right of normal`).
                local_x = _col(rows, 0)
                off = _dot(rel, local_x)
                bottom = e["at"][1] - (at[1] - h / 2)
                cuts.append((off, bottom, e["width"], e["height"]))
                openings.append({"entrance": e["id"], "volume": vid, "face": name, "offset_m": round(off, 6),
                                 "bottom_m": round(bottom, 6), "width_m": e["width"], "height_m": e["height"]})
                e["cut"] = True
        if len(cuts) > 1:
            raise ConstructionError(f"{vid}: more than one opening on its {name} wall is not supported yet")
        solids += _wall_pieces(vid, name, centre, length, wall_h, t, rows, _col(rows, 0), cuts)
    ceiling = (at[0], at[1] + h / 2 - t / 2, at[2])
    solids.append(_solid(f"{vid}:ceiling", vid, "ceiling", ceiling, (w, t, d), basis, walkable=False))
    return part, solids


def build(request: dict[str, Any], ground: Ground | None = None) -> dict[str, Any]:
    """Build every declared part. Raises ConstructionError on malformed input; returns violations otherwise."""
    params = request.get("params") or {}
    if set(params) != PARAM_KEYS:
        raise ConstructionError(f"params must be exactly {sorted(PARAM_KEYS)} (no limits are assumed)")
    params = {k: _num(v, f"params.{k}") for k, v in params.items()}
    violations: list[str] = []
    entrances = []
    for e in request.get("entrances") or []:
        eid = e.get("id")
        if not isinstance(eid, str) or not eid:
            raise ConstructionError("every entrance needs an id")
        entrances.append({"id": eid, "at": _vec3(e.get("at"), f"{eid}.at"),
                          "facing_deg": _num(e.get("facing_deg", 0), f"{eid}.facing_deg"),
                          "width": _num(e.get("width_m"), f"{eid}.width_m"),
                          "height": _num(e.get("height_m"), f"{eid}.height_m")})
    parts: dict[str, dict] = {}
    solids: list[dict] = []
    for raw in request.get("surfaces") or []:
        part, built = _surface(raw, params, violations)
        if part["id"] in parts:
            raise ConstructionError(f"{part['id']}: declared twice")
        parts[part["id"]], solids = part, solids + built
    openings: list[dict] = []
    voids = []
    for raw in request.get("volumes") or []:
        part, built = _volume(raw, entrances, params, openings)
        if part["id"] in parts:
            raise ConstructionError(f"{part['id']}: declared twice")
        parts[part["id"]], solids = part, solids + built
        if part["kind"] == "void":
            voids.append(part)
    if len({s["id"] for s in solids}) != len(solids):
        raise ConstructionError("two solids share an id")

    tol = params["joint_tolerance_m"]
    joints, joined = [], set()
    for p in parts.values():
        for end_key, point_key in (("from", "at"), ("to", "end")):
            other = p.get(end_key)
            if other is None:
                continue
            q = parts.get(other)
            if q is None or q["kind"] not in SURFACE_KINDS:
                violations.append(f"{p['id']}: {end_key} {other!r} is not a declared surface")
                continue
            gap = _distance_to_top(p[point_key], _top_polygon(q))
            joints.append({"part": p["id"], "end": end_key, "other": other, "gap_m": round(gap, 9)})
            joined.add(frozenset((p["id"], other)))
            if gap > tol:
                violations.append(f"{p['id']}: its {'start' if end_key == 'from' else 'end'} edge is {gap:.3f} m "
                                  f"from {other}'s top")

    for i, a in enumerate(solids):
        for b in solids[i + 1:]:
            if a["part_of"] == b["part_of"] or frozenset((a["part_of"], b["part_of"])) in joined:
                continue
            if parts[a["part_of"]]["kind"] == parts[b["part_of"]]["kind"] == "wall":
                continue  # free-standing walls meet at their corners
            depth = _penetration(a, b)
            if depth > tol:
                violations.append(f"{a['id']} and {b['id']} interpenetrate by {depth:.3f} m")

    for v in voids:
        for s in solids:
            part = parts[s["part_of"]]
            grounded = part["kind"] == "wall" or (part["kind"] in SURFACE_KINDS and part.get("support") == "ground")
            if grounded and _penetration(v["box"], s) > tol:
                violations.append(f"{s['id']} stands in the void {v['id']}")

    supports = []
    if ground is not None:
        for p in parts.values():
            if not (p["kind"] == "wall" or (p["kind"] in SURFACE_KINDS and p.get("support") == "ground")):
                continue
            if p["kind"] == "wall":
                w, h, d = p["size"]
                bottom, (f, r), centre_xz = p["at"][1] - h / 2, _frame(p["yaw"]), (p["at"][0], p["at"][2])
                corners = [(centre_xz[0] + sx * w / 2 * r[0] + sd * d / 2 * f[0],
                            centre_xz[1] + sx * w / 2 * r[2] + sd * d / 2 * f[2])
                           for sx, sd in ((-1, -1), (1, -1), (1, 1), (-1, 1))]  # loop order
            else:
                bottom = min(p["at"][1], p["end"][1]) - p["thickness"]
                corners = [(c[0], c[2]) for c in _top_polygon(p)]
            centre = ((corners[0][0] + corners[2][0]) / 2, (corners[0][1] + corners[2][1]) / 2)
            heights = [ground.height_at(x, z) for x, z in [*_densify(corners, ground.cell), centre]]
            supports.append({"part": p["id"], "bottom_m": round(bottom, 6), "ground_min_m": round(min(heights), 6),
                             "ground_max_m": round(max(heights), 6)})
            if bottom - min(heights) > tol:
                violations.append(f"{p['id']}: its base is {bottom - min(heights):.3f} m above the ground in places")

    portals = [{"entrance": e["id"], "at": _round(e["at"], 6), "facing_deg": e["facing_deg"],
                "width_m": e["width"], "height_m": e["height"]} for e in entrances if not e.get("cut")]
    return {"contract": CONTRACT, "ok": not violations, "solids": solids, "joints": joints, "openings": openings,
            "portals": portals, "supports": supports, "violations": violations,
            "parts": {k: {"kind": v["kind"], **({"riser_m": v["riser_m"], "tread_m": v["tread_m"]}
                                               if "riser_m" in v else {})} for k, v in parts.items()}}


def _densify(corners: list, cell: float):
    """Points along a footprint's edges (corners in loop order) no more than half a cell apart."""
    for i in range(len(corners)):
        (ax, az), (bx, bz) = corners[i], corners[(i + 1) % len(corners)]
        n = max(1, math.ceil(math.dist((ax, az), (bx, bz)) / (cell / 2)))
        for k in range(n):
            yield (ax + (bx - ax) * k / n, az + (bz - az) * k / n)


def top_height(solid: dict, x: float, z: float) -> float | None:
    """Height of a solid's top face (its local +y face) over world (x, z), or None when (x, z) is off that face.

    GodotSim answers the same question from the same record (tier2/godotsim/kernels/collision_shapes.py
    surface_height), so what stands on a built surface here stands on it in the simulation."""
    rows, c, size = solid["basis_rows"], solid["center"], solid["size_m"]
    ax = [(rows[0][j], rows[1][j], rows[2][j]) for j in range(3)]
    up = ax[1]
    if up[1] <= 1e-9:
        return None
    tc = _add(c, _scale(up, size[1] / 2))
    y = tc[1] - (up[0] * (x - tc[0]) + up[2] * (z - tc[2])) / up[1]
    rel = (x - tc[0], y - tc[1], z - tc[2])
    if abs(_dot(rel, ax[0])) > size[0] / 2 + 1e-9 or abs(_dot(rel, ax[2])) > size[2] / 2 + 1e-9:
        return None
    return y


class SurfaceGround:
    """A built surface (one part's walkable solids) as a placement ground: the Ground interface placement_v1 reads
    (height_at, normal_at, cell). Heights are the solids' top faces; where several cover a point, the highest."""

    def __init__(self, part: str, solids: list[dict]):
        self.part = part
        self.solids = [s for s in solids if s.get("walkable")]
        if not self.solids:
            raise PlacementError(f"surface {part!r} has no walkable solid")
        # Footprints are sampled at half the smallest top-face side (a stair tread is sampled, never skipped).
        self.cell = min(0.5, min(min(s["size_m"][0], s["size_m"][2]) for s in self.solids) / 2)

    def _top(self, x: float, z: float):
        best = None
        for s in self.solids:
            h = top_height(s, x, z)
            if h is not None and (best is None or h > best[0]):
                best = (h, s)
        if best is None:
            raise PlacementError(f"({x:.3f}, {z:.3f}) is off the surface {self.part!r}")
        return best

    def height_at(self, x: float, z: float) -> float:
        return self._top(x, z)[0]

    def normal_at(self, x: float, z: float):
        rows = self._top(x, z)[1]["basis_rows"]
        return (rows[0][1], rows[1][1], rows[2][1])


def surface_grounds(solids: list[dict]) -> dict[str, SurfaceGround]:
    """Every built surface part with a walkable solid, as a placement ground keyed by its part id."""
    parts: dict[str, list[dict]] = {}
    for s in solids:
        if s.get("walkable"):
            parts.setdefault(s["part_of"], []).append(s)
    return {part: SurfaceGround(part, group) for part, group in parts.items()}


def object_conflicts(solids: list[dict], placements: list[dict], tolerance_m: float = 1e-3) -> list[str]:
    """Placed colliders (trixel.placement.v1 results) that cut into built solids. An object may touch the surface
    it stands on, and an embedded object may sink into it; nothing else may overlap architecture."""
    out = []
    for p in placements:
        c = p.get("collision") or {}
        if c.get("shape", "none") == "none":
            continue
        box = {"center": c["center"], "size_m": c["size_m"], "basis_rows": c["basis_rows"]}
        support = p.get("support") or {}
        own = support.get("on") if support.get("kind") == "surface" else None
        for s in solids:
            if s["part_of"] == own and (p["mode"] == "embedded" or _penetration(box, s) <= tolerance_m):
                continue
            depth = _penetration(box, s)
            if depth > tolerance_m:
                out.append(f"{p['id']}: its collider cuts {depth:.3f} m into {s['id']}")
    return out

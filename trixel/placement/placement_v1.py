"""Placement mathematics v1: how an object sits on Trixel-built ground (contract trixel.placement.v1).

Cartographer/Codex decide WHERE (position, yaw, dimensions, mode); this module calculates HOW it sits. GodotSim
keeps physical state and Godot presents the result. Pure and deterministic. It builds no geometry and authorises
nothing.

Ground: Trixel's canonical top. A cell's corners are nw (x, z), ne (x+1, z), sw (x, z+1) and se (x+1, z+1). Its
triangles are (nw, ne, sw) and (ne, se, sw), split ne-sw, exactly as global_sample.patch_v1.compile_canonical_top
draws them. Metres come from the field's metric:
    world = origin + (sample_x * cell_size_m, elevation * height_scale_m, sample_z * cell_size_m)
That is the transform EngAInOS authorises for the field and the one GodotSim's ground query uses.

Per object it calculates:
  - metric scaling of the supplied asset to the declared dimensions (2D sprite in pixels, or 3D mesh AABB in mesh
    units);
  - the anchor transform (Y = H(X, Z) + anchor offset);
  - the rotation: upright (yaw only), or surface-aligned (up = the footprint's mean surface normal);
  - footprint support: ground min/max under the footprint, foundation depth, buried depth, steepest slope;
  - object-on-object stacking: top of the supporter, footprint inside it;
  - overlap and clearance between footprints;
  - the visual transform (a billboard faces the camera about Y, so it has no yaw), kept separate from the
    physical collision transform, which keeps the placement yaw.
"""
from __future__ import annotations

import math
from typing import Any, Iterable

from ..global_sample.patch_v1 import CELL_COUNT, global_sample_address, sample_index

CONTRACT = "trixel.placement.v1"
MODES = {"upright", "surface_aligned", "embedded", "fixed"}
ANCHORS = {"bottom_center", "center"}
_EPS = 1e-9


class PlacementError(ValueError):
    """An input cannot be placed as declared; the message says why."""


# ── vectors ──────────────────────────────────────────────────────────────────

def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _norm(a):
    n = math.sqrt(_dot(a, a))
    if n < _EPS:
        raise PlacementError("degenerate vector")
    return (a[0] / n, a[1] / n, a[2] / n)


def _mat_vec(m, v):
    return tuple(m[r][0] * v[0] + m[r][1] * v[1] + m[r][2] * v[2] for r in range(3))


def _yaw_basis(yaw_deg: float):
    """Rotation about +Y. Compass yaw: 0 faces north (-z), 90 faces east (+x). Rows of a 3x3 matrix."""
    t = math.radians(-yaw_deg)  # compass is clockwise seen from above; a +Y rotation is counter-clockwise
    c, s = math.cos(t), math.sin(t)
    return ((c, 0.0, s), (0.0, 1.0, 0.0), (-s, 0.0, c))


def _aligned_basis(up, yaw_deg: float):
    """Columns: right, up, back. Forward (-back) is the compass yaw projected onto the plane normal to `up`."""
    t = math.radians(yaw_deg)
    forward = (math.sin(t), 0.0, -math.cos(t))
    forward = _norm(_sub(forward, tuple(up[i] * _dot(forward, up) for i in range(3))))
    back = (-forward[0], -forward[1], -forward[2])
    right = _norm(_cross(up, back))
    return tuple((right[r], up[r], back[r]) for r in range(3))


# ── ground ───────────────────────────────────────────────────────────────────

class Ground:
    """Trixel's canonical top in metres. `samples` are row-major z-then-x elevations (0..1 or any float)."""

    def __init__(self, samples: list[float], sample_dims: tuple[int, int], *, cell_size_m: float,
                 height_scale_m: float, origin: Iterable[float]):
        sx, sz = sample_dims
        if sx < 2 or sz < 2 or len(samples) != sx * sz:
            raise PlacementError("ground needs at least 2x2 samples, row-major z then x")
        if cell_size_m <= 0 or height_scale_m <= 0:
            raise PlacementError("cell_size_m and height_scale_m must be positive")
        self.samples, self.sx, self.sz = [float(v) for v in samples], sx, sz
        self.cell, self.scale = float(cell_size_m), float(height_scale_m)
        self.origin = tuple(float(v) for v in origin)

    @classmethod
    def from_built_field(cls, document: dict[str, Any], *, cell_size_m: float, height_scale_m: float,
                         origin: Iterable[float]) -> "Ground":
        """From a trixel.recipe_patch_field_build.v1 document: its patches' seam-checked elevation samples."""
        field = document["field"]
        (pw, ph), (ox, oz) = field["field_patch_dimensions"], field["field_patch_origin"]
        sx, sz = pw * CELL_COUNT + 1, ph * CELL_COUNT + 1
        grid: list[float | None] = [None] * (sx * sz)
        for patch in document["patches"]:
            for lz in range(CELL_COUNT + 1):
                for lx in range(CELL_COUNT + 1):
                    gx, gz = global_sample_address(patch["patch_address"], lx, lz)
                    grid[(gz - oz * CELL_COUNT) * sx + gx - ox * CELL_COUNT] = patch["elevation_samples"][sample_index(lx, lz)]
        if any(v is None for v in grid):
            raise PlacementError("built field does not cover its declared rectangle")
        return cls(grid, (sx, sz), cell_size_m=cell_size_m, height_scale_m=height_scale_m, origin=origin)

    def _corner(self, i: int, j: int):
        return (self.origin[0] + i * self.cell, self.origin[1] + self.samples[j * self.sx + i] * self.scale,
                self.origin[2] + j * self.cell)

    def triangle_at(self, x: float, z: float):
        """The canonical triangle under (x, z): three corners in metres."""
        u, v = (x - self.origin[0]) / self.cell, (z - self.origin[2]) / self.cell
        if not (0 <= u <= self.sx - 1 and 0 <= v <= self.sz - 1):
            raise PlacementError(f"({x:.3f}, {z:.3f}) is outside the ground")
        i, j = min(int(u), self.sx - 2), min(int(v), self.sz - 2)
        nw, ne, sw, se = self._corner(i, j), self._corner(i + 1, j), self._corner(i, j + 1), self._corner(i + 1, j + 1)
        return (nw, ne, sw) if (u - i) + (v - j) <= 1.0 else (ne, se, sw)

    def height_at(self, x: float, z: float) -> float:
        a, b, c = self.triangle_at(x, z)
        n = _cross(_sub(b, a), _sub(c, a))  # plane through the triangle: n . (p - a) = 0
        if abs(n[1]) < _EPS:
            raise PlacementError("vertical triangle")
        return a[1] - (n[0] * (x - a[0]) + n[2] * (z - a[2])) / n[1]

    def normal_at(self, x: float, z: float):
        """Unit upward normal N = normalize((B - A) x (C - A)) of the triangle under (x, z)."""
        a, b, c = self.triangle_at(x, z)
        n = _norm(_cross(_sub(c, a), _sub(b, a)))  # (sw - nw) x (ne - nw) points up for a y-up, z-south grid
        return n if n[1] > 0 else (-n[0], -n[1], -n[2])


# ── assets and footprints ────────────────────────────────────────────────────

FITS = {"uniform", "stretch"}


def asset_frame(asset: dict[str, Any] | None, dims: tuple[float, float, float],
                presentation: dict[str, Any] | None = None) -> dict[str, Any]:
    """Scale and local anchor points for an external asset, in its own units.

    sprite_2d: {"kind": "sprite_2d", "pixel_size": [w, h]}: a quad, origin at its centre, y up, one unit per pixel.
    mesh_3d:   {"kind": "mesh_3d", "aabb_min": [x, y, z], "aabb_max": [x, y, z]} in mesh units.
    None:      a unit box sized by the declared dimensions (no external asset yet).

    Visual size is independent of the physical dimensions (which size the collider and footprint only):
      presentation.fit "uniform" (default): one scale on every axis, so the artwork keeps its proportions; the
          visual is presentation.height_m tall, or the physical height when that is not given.
      presentation.fit "stretch": each axis fitted to the physical dimensions (non-uniform). Explicit only.
    visual_size_m is what is drawn, in metres; aspect_error is how far the artwork is distorted (0 when uniform).
    """
    w, h, d = dims
    pres = presentation or {}
    fit, height_m = pres.get("fit", "uniform"), pres.get("height_m")
    if fit not in FITS:
        raise PlacementError(f"presentation.fit must be one of {sorted(FITS)}, not {fit!r}")
    if height_m is not None and (fit != "uniform" or isinstance(height_m, bool)
                                 or not isinstance(height_m, (int, float)) or height_m <= 0):
        raise PlacementError("presentation.height_m must be a positive number, and only with fit uniform")
    if asset is None:
        return {"kind": "box", "scale": (1.0, 1.0, 1.0), "lo": (-w / 2, 0.0, -d / 2), "hi": (w / 2, h, d / 2),
                "aspect_error": 0.0, "visual_size_m": (w, h, d)}
    if asset.get("kind") == "sprite_2d":
        pw, ph = asset.get("pixel_size") or (0, 0)
        if pw <= 0 or ph <= 0:
            raise PlacementError("sprite_2d needs a positive pixel_size [w, h]")
        k = float(height_m or h) / ph
        scale = (w / pw, h / ph, 1.0) if fit == "stretch" else (k, k, 1.0)
        return {"kind": "sprite_2d", "scale": scale, "lo": (-pw / 2, -ph / 2, 0.0), "hi": (pw / 2, ph / 2, 0.0),
                "aspect_error": (scale[0] / scale[1]) - 1.0, "visual_size_m": (pw * scale[0], ph * scale[1], 0.0)}
    if asset.get("kind") == "mesh_3d":
        lo, hi = tuple(asset.get("aabb_min") or ()), tuple(asset.get("aabb_max") or ())
        if len(lo) != 3 or len(hi) != 3 or any(hi[i] - lo[i] <= 0 for i in range(3)):
            raise PlacementError("mesh_3d needs aabb_min < aabb_max on every axis")
        k = float(height_m or h) / (hi[1] - lo[1])
        scale = tuple(dims[i] / (hi[i] - lo[i]) for i in (0, 1, 2)) if fit == "stretch" else (k, k, k)
        return {"kind": "mesh_3d", "scale": scale, "lo": lo, "hi": hi,
                "aspect_error": max(scale) / min(scale) - 1.0,
                "visual_size_m": tuple((hi[i] - lo[i]) * scale[i] for i in (0, 1, 2))}
    raise PlacementError(f"asset kind must be sprite_2d or mesh_3d, not {asset.get('kind')!r}")


def _anchor_local(frame: dict[str, Any], anchor: str):
    lo, hi = frame["lo"], frame["hi"]
    cx, cz = (lo[0] + hi[0]) / 2, (lo[2] + hi[2]) / 2
    return (cx, lo[1], cz) if anchor == "bottom_center" else (cx, (lo[1] + hi[1]) / 2, cz)


def footprint(position_xz, width: float, depth: float, yaw_deg: float):
    """The four footprint corners (x, z), counter-clockwise from the front-left, for a compass yaw."""
    t = math.radians(yaw_deg)
    fx, fz = math.sin(t), -math.cos(t)  # forward
    rx, rz = -fz, fx                    # right of forward (east when facing north)
    x, z = position_xz
    hw, hd = width / 2, depth / 2
    return [(x + sx * hw * rx + sd * hd * fx, z + sx * hw * rz + sd * hd * fz)
            for sx, sd in ((-1, 1), (1, 1), (1, -1), (-1, -1))]


def _footprint_samples(corners, cell: float):
    """Points covering the footprint at no more than half a cell apart (edges and interior)."""
    (ax, az), (bx, bz), _, (dx, dz) = corners
    nu = max(1, math.ceil(math.dist((ax, az), (bx, bz)) / (cell / 2)))
    nv = max(1, math.ceil(math.dist((ax, az), (dx, dz)) / (cell / 2)))
    return [(ax + (bx - ax) * i / nu + (dx - ax) * j / nv, az + (bz - az) * i / nu + (dz - az) * j / nv)
            for j in range(nv + 1) for i in range(nu + 1)]


def _polygons_intersect(p, q) -> bool:
    """Separating-axis test for two convex polygons."""
    for poly in (p, q):
        for k in range(len(poly)):
            (x1, z1), (x2, z2) = poly[k], poly[(k + 1) % len(poly)]
            ax, az = z2 - z1, x1 - x2
            pa = [ax * x + az * z for x, z in p]
            qa = [ax * x + az * z for x, z in q]
            if max(pa) < min(qa) - _EPS or max(qa) < min(pa) - _EPS:
                return False
    return True


def _segment_distance(p, a, b) -> float:
    (px, pz), (ax, az), (bx, bz) = p, a, b
    vx, vz = bx - ax, bz - az
    t = max(0.0, min(1.0, ((px - ax) * vx + (pz - az) * vz) / (vx * vx + vz * vz or 1.0)))
    return math.dist((px, pz), (ax + t * vx, az + t * vz))


def _polygon_distance(p, q) -> float:
    if _polygons_intersect(p, q):
        return 0.0
    return min(min(_segment_distance(v, poly[k], poly[(k + 1) % len(poly)]) for v in other for k in range(len(poly)))
               for poly, other in ((p, q), (q, p)))


def _inside(point, poly) -> bool:
    x, z = point
    sign = None
    for k in range(len(poly)):
        (x1, z1), (x2, z2) = poly[k], poly[(k + 1) % len(poly)]
        c = (x2 - x1) * (z - z1) - (z2 - z1) * (x - x1)
        if abs(c) < 1e-9:
            continue
        if sign is None:
            sign = c > 0
        elif (c > 0) != sign:
            return False
    return True


# ── placement ────────────────────────────────────────────────────────────────

def place(ground: Ground | None, objects: list[dict[str, Any]], *, support_tolerance_m: float = 0.05,
          surfaces: dict[str, Any] | None = None) -> dict[str, Any]:
    """Place every object. Each object:
        {"id", "dimensions_m": {width, height, depth}, "anchor", "position_xz",
         "placement": {mode, rotation_y_deg, ground_snap, max_slope_deg, clearance_m, on_object?, on?},
         "presentation": {type: billboard|mesh}, "collision": {shape}, "asset": <asset_frame input or None>}
    Objects resting on another object must come after it. Returns per-object results and every violation.
    `surfaces` maps built surface ids to their grounds (trixel.construction.builders_v1.SurfaceGround): an object
    whose placement.on names one stands on that surface; every other ground-snapped object on `ground`.
    """
    surfaces = surfaces or {}
    placed: dict[str, dict[str, Any]] = {}
    violations: list[str] = []
    for o in objects:
        oid, p = o["id"], o["placement"]
        if oid in placed:
            raise PlacementError(f"{oid}: placed twice")
        mode, anchor = p["mode"], o["anchor"]
        if mode not in MODES or anchor not in ANCHORS:
            raise PlacementError(f"{oid}: mode must be one of {sorted(MODES)}, anchor one of {sorted(ANCHORS)}")
        dims = tuple(float(o["dimensions_m"][k]) for k in ("width", "height", "depth"))
        yaw = float(p["rotation_y_deg"])
        corners = footprint(o["position_xz"], dims[0], dims[2], yaw)
        frame = asset_frame(o.get("asset"), dims, o.get("presentation"))
        x, z = map(float, o["position_xz"])
        result: dict[str, Any] = {"id": oid, "mode": mode, "footprint_xz": [list(c) for c in corners],
                                  "asset_kind": frame["kind"], "scale": list(frame["scale"]),
                                  "aspect_error": round(frame["aspect_error"], 6),
                                  "visual_size_m": [round(v, 6) for v in frame["visual_size_m"]], "violations": []}
        bad = result["violations"].append
        under = p.get("on_object")
        if under is not None:
            if under not in placed:
                raise PlacementError(f"{oid}: rests on {under!r}, which is not placed before it")
            top = placed[under]
            y = top["anchor_position"][1] + top["dimensions_m"][1]
            if not all(_inside(c, top["footprint_xz"]) for c in corners):
                bad(f"footprint overhangs {under}")
            up, basis = (0.0, 1.0, 0.0), _yaw_basis(yaw)
            result["support"] = {"kind": "object", "on": under, "top_y_m": round(y, 6)}
        elif p.get("ground_snap"):
            on = p.get("on")
            g = surfaces[on] if on in surfaces else ground
            if g is None:
                raise PlacementError(f"{oid}: stands on {on!r}, which is neither a given surface nor terrain")
            pts = _footprint_samples(corners, g.cell)
            hs = [g.height_at(px, pz) for px, pz in pts]
            normals = [g.normal_at(px, pz) for px, pz in pts]
            centre = g.height_at(x, z)
            steepest = max(math.degrees(math.acos(max(-1.0, min(1.0, n[1])))) for n in normals)
            lo_h, hi_h = min(hs), max(hs)
            y = lo_h if mode == "embedded" else centre  # owner formula Y = H(X, Z) + anchor offset; embedded sits lowest
            if mode == "surface_aligned":
                up = _norm(tuple(sum(n[i] for n in normals) for i in range(3)))
                basis = _aligned_basis(up, yaw)
            else:
                up, basis = (0.0, 1.0, 0.0), _yaw_basis(yaw)
            foundation = 0.0 if mode == "surface_aligned" else y - lo_h
            buried = 0.0 if mode == "surface_aligned" else hi_h - y
            result["support"] = {"kind": "surface" if on in surfaces else "ground",
                                 **({"on": on} if on in surfaces else {}), "centre_height_m": round(centre, 6), "min_height_m": round(lo_h, 6),
                                 "max_height_m": round(hi_h, 6), "samples": len(pts),
                                 "foundation_depth_m": round(foundation, 6), "buried_depth_m": round(buried, 6),
                                 "steepest_slope_deg": round(steepest, 4),
                                 "surface_normal": [round(v, 6) for v in up]}
            if mode != "fixed" and steepest > float(p["max_slope_deg"]) + 1e-9:
                bad(f"ground under it slopes {steepest:.1f} deg, over its {p['max_slope_deg']} deg limit")
            if mode == "upright" and foundation > support_tolerance_m:
                bad(f"needs a {foundation:.2f} m foundation (ground falls away under its footprint)")
        else:
            raise PlacementError(f"{oid}: neither ground_snap nor on_object gives it a height")

        # The support point (x, y, z) is where the object's bottom meets what holds it up.
        # Anchor offset: bottom_center sits on it; center sits half the height above it, along `up`.
        lift = dims[1] / 2 if anchor == "center" else 0.0
        anchor_world = tuple((x, y, z)[i] + up[i] * lift for i in range(3))
        s = frame["scale"]
        al = _anchor_local(frame, anchor)
        scaled_anchor = (al[0] * s[0], al[1] * s[1], al[2] * s[2])
        offset = _mat_vec(basis, scaled_anchor)
        origin = tuple(anchor_world[i] - offset[i] for i in range(3))  # origin + R*S*anchor_local == anchor point
        # The object's physical orientation (rows), whatever its visual or collider: yaw, or yaw tilted to the ground.
        result.update(anchor_position=[round(v, 6) for v in anchor_world], dimensions_m=list(dims),
                      basis_rows=[[round(v, 9) for v in row] for row in basis])
        if (o.get("presentation") or {}).get("type", "mesh") == "billboard":
            # A billboard turns to the camera about Y when drawn: its visual never takes the placement yaw or tilt.
            # Only the anchor fixes it; the physical collider below keeps the placement rotation.
            result["visual"] = {"type": "billboard", "axis": "y", "scale": list(s),
                                "origin": [round(anchor_world[i] - scaled_anchor[i], 6) for i in range(3)]}
        else:
            result["visual"] = {"type": "mesh", "origin": [round(v, 6) for v in origin], "scale": list(s),
                                "basis_rows": [[round(v, 9) for v in row] for row in basis]}
        shape = (o.get("collision") or {}).get("shape", "box")
        centre = tuple((x, y, z)[i] + up[i] * dims[1] / 2 for i in range(3))
        result["collision"] = {"shape": shape} if shape == "none" else {
            "shape": shape, "size_m": list(dims), "center": [round(v, 6) for v in centre],
            "basis_rows": [[round(v, 9) for v in row] for row in basis]}
        placed[oid] = result

    ids = list(placed)
    for a_i, a in enumerate(ids):
        for b in ids[a_i + 1:]:
            pa, pb = placed[a], placed[b]
            stacked = {(pa.get("support") or {}).get("on"), (pb.get("support") or {}).get("on")} & {a, b}
            if stacked:
                continue
            gap = _polygon_distance(pa["footprint_xz"], pb["footprint_xz"])
            need = max(float(next(o for o in objects if o["id"] == k)["placement"]["clearance_m"]) for k in (a, b))
            if gap == 0.0:
                pa["violations"].append(f"overlaps {b}")
                pb["violations"].append(f"overlaps {a}")
            elif gap < need - 1e-9:
                pa["violations"].append(f"{gap:.2f} m from {b}, needs {need} m clearance")
                pb["violations"].append(f"{gap:.2f} m from {a}, needs {need} m clearance")
    for r in placed.values():
        violations += [f"{r['id']}: {v}" for v in r["violations"]]
    return {"contract": CONTRACT, "ok": not violations, "placements": [placed[k] for k in ids], "violations": violations}

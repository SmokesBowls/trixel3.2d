from __future__ import annotations

import math
import random
import unittest

from tools.build_recipe_patch_field_v1 import build
from trixel.global_sample.patch_v1 import compile_canonical_top
from trixel.placement.placement_v1 import Ground, PlacementError, asset_frame, footprint, place


def plane(slope_x: float = 0.0, size: int = 17, scale: float = 1.0) -> Ground:
    """Elevation rises slope_x per sample eastward; 1 m cells."""
    return Ground([slope_x * i for j in range(size) for i in range(size)], (size, size), cell_size_m=1.0,
                  height_scale_m=scale, origin=(-8.0, 0.0, -8.0))


def obj(id, pos=(0.0, 0.0), dims=(1.0, 2.0, 1.0), mode="upright", **kw):
    placement = {"mode": mode, "rotation_y_deg": kw.pop("yaw", 0.0), "ground_snap": kw.pop("snap", True),
                 "max_slope_deg": kw.pop("max_slope", 10.0), "clearance_m": kw.pop("clearance", 0.0)}
    if "on_object" in kw:
        placement.update(on_object=kw.pop("on_object"), ground_snap=False)
    return {"id": id, "dimensions_m": dict(zip(("width", "height", "depth"), dims)), "anchor": kw.pop("anchor", "bottom_center"),
            "position_xz": list(pos), "placement": placement, "presentation": {"type": kw.pop("presentation", "mesh")},
            "collision": {"shape": kw.pop("shape", "box")}, "asset": kw.pop("asset", None)}


class GroundMatchesTheCanonicalTop(unittest.TestCase):
    def test_heights_and_normals_are_the_drawn_triangles(self):
        rng = random.Random(7)
        samples = [round(rng.random(), 4) for _ in range(33 * 17)]
        request = {"request_id": "t32dreq_0123456789abcdef", "field_patch_origin": [0, 0],
                   "field_patch_dimensions": [2, 1], "elevation_algorithm_id": "test.noise", "global_samples": samples,
                   "patch_recipes": ["desert.arid_flats"] * 2, "atlas_recipes": ["desert.arid_flats"],
                   "cell_recipes": ["desert.arid_flats"] * (32 * 16), "tile_px": 16}
        document, _ = build(request)
        cell, scale, origin = 2.0, 10.0, (-30.0, 5.0, 4.0)
        ground = Ground.from_built_field(document, cell_size_m=cell, height_scale_m=scale, origin=origin)
        self.assertEqual(ground.samples, samples)
        # Independent reference: barycentric interpolation inside compile_canonical_top's own triangles.
        tris = []
        for patch in document["patches"]:
            top = compile_canonical_top(patch)
            gx = patch["patch_address"][0] * 16
            pts = [(origin[0] + (gx + p[0]) * cell, origin[1] + p[1] * scale, origin[2] + p[2] * cell) for p in top["positions"]]
            tris += [tuple(pts[i] for i in top["indices"][k:k + 3]) for k in range(0, len(top["indices"]), 3)]
        for _ in range(500):
            x, z = origin[0] + rng.random() * 64, origin[2] + rng.random() * 32
            for a, b, c in tris:
                det = (b[2] - c[2]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[2] - c[2])
                l1 = ((b[2] - c[2]) * (x - c[0]) + (c[0] - b[0]) * (z - c[2])) / det
                l2 = ((c[2] - a[2]) * (x - c[0]) + (a[0] - c[0]) * (z - c[2])) / det
                if min(l1, l2, 1 - l1 - l2) >= -1e-12:
                    self.assertAlmostEqual(ground.height_at(x, z), l1 * a[1] + l2 * b[1] + (1 - l1 - l2) * c[1], places=9)
                    n = ground.normal_at(x, z)
                    self.assertGreater(n[1], 0)
                    for edge in ((b[0] - a[0], b[1] - a[1], b[2] - a[2]), (c[0] - a[0], c[1] - a[1], c[2] - a[2])):
                        self.assertAlmostEqual(sum(n[i] * edge[i] for i in range(3)), 0.0, places=9)
                    break
            else:
                self.fail(f"no triangle under {(x, z)}")


class Placement(unittest.TestCase):
    def one(self, ground, o, **kw):
        result = place(ground, [o], **kw)
        return result, result["placements"][0]

    def test_upright_on_flat_ground_box_sprite_and_mesh(self):
        _, p = self.one(plane(), obj("box"))
        self.assertEqual(p["anchor_position"], [0.0, 0.0, 0.0])
        self.assertEqual(p["collision"]["center"], [0.0, 1.0, 0.0])
        sprite = {"kind": "sprite_2d", "pixel_size": [16, 32]}
        _, p = self.one(plane(), obj("sprite", dims=(1.0, 2.0, 0.2), presentation="billboard", asset=sprite))
        self.assertEqual(p["scale"], [1 / 16, 1 / 16, 1.0])  # metric scaling: 16 px -> 1 m, 32 px -> 2 m
        self.assertEqual(p["aspect_error"], 0.0)
        self.assertEqual(p["visual"]["origin"], [0.0, 1.0, 0.0])  # quad centred on its origin: lifted half its height
        mesh = {"kind": "mesh_3d", "aabb_min": [-2, -1, -2], "aabb_max": [2, 3, 2]}
        _, p = self.one(plane(), obj("mesh", dims=(2.0, 2.0, 2.0), asset=mesh))
        self.assertEqual(p["scale"], [0.5, 0.5, 0.5])
        self.assertEqual(p["visual"]["origin"], [0.0, 0.5, 0.0])  # mesh bottom (y = -1 units = -0.5 m) on the ground

    def test_center_anchor_sits_half_its_height_up(self):
        _, p = self.one(plane(), obj("c", anchor="center"))
        self.assertEqual(p["anchor_position"], [0.0, 1.0, 0.0])  # the declared centre point
        self.assertEqual(p["visual"]["origin"], [0.0, 0.0, 0.0])  # a declared box's own origin is its bottom
        self.assertEqual(p["collision"]["center"], [0.0, 1.0, 0.0])

    def test_slope_upright_embedded_and_surface_aligned(self):
        g = plane(slope_x=0.1)  # 0.1 m per metre eastward: 5.71 deg
        res, p = self.one(g, obj("u", pos=(0.5, 0.5), dims=(2.0, 1.0, 2.0), max_slope=10))
        s = p["support"]
        self.assertAlmostEqual(s["centre_height_m"], 0.85)
        self.assertAlmostEqual(s["min_height_m"], 0.75)
        self.assertAlmostEqual(s["foundation_depth_m"], 0.1)
        self.assertAlmostEqual(s["buried_depth_m"], 0.1)
        self.assertAlmostEqual(s["steepest_slope_deg"], math.degrees(math.atan(0.1)), places=3)
        self.assertFalse(res["ok"])  # 0.1 m foundation is over the 0.05 m tolerance
        self.assertIn("foundation", res["violations"][0])
        self.assertTrue(place(g, [obj("u", pos=(0.5, 0.5), dims=(2.0, 1.0, 2.0))], support_tolerance_m=0.2)["ok"])
        res, _ = self.one(g, obj("steep", max_slope=5))
        self.assertTrue(any("slopes 5.7" in v for v in res["violations"]))
        _, p = self.one(g, obj("e", pos=(0.5, 0.5), dims=(2.0, 1.0, 2.0), mode="embedded", max_slope=10))
        self.assertAlmostEqual(p["anchor_position"][1], 0.75)  # lowest ground under it: no gap anywhere
        _, p = self.one(g, obj("a", pos=(0.5, 0.5), dims=(2.0, 1.0, 2.0), mode="surface_aligned", max_slope=10))
        up = [row[1] for row in p["collision"]["basis_rows"]]
        expected = [-0.1 / math.sqrt(1.01), 1 / math.sqrt(1.01), 0.0]
        for got, want in zip(up, expected):
            self.assertAlmostEqual(got, want, places=6)
        self.assertEqual(p["support"]["foundation_depth_m"], 0.0)

    def test_billboard_visual_is_independent_of_collision_rotation(self):
        _, p = self.one(plane(), obj("b", dims=(2.0, 1.0, 0.5), yaw=90, presentation="billboard"))
        self.assertNotIn("basis_rows", p["visual"])
        basis = p["collision"]["basis_rows"]
        self.assertAlmostEqual(basis[0][0], 0.0, places=9)  # the collider turned 90 deg about Y
        xs = sorted(c[0] for c in p["footprint_xz"])
        self.assertAlmostEqual(xs[-1] - xs[0], 0.5)  # facing east: its 0.5 m depth runs along x

    def test_footprint_yaw_convention(self):
        north = footprint((0, 0), 2, 4, 0)
        self.assertEqual(sorted(round(z, 9) for _, z in north), [-2, -2, 2, 2])
        east = footprint((0, 0), 2, 4, 90)
        self.assertEqual(sorted(round(x, 9) for x, _ in east), [-2, -2, 2, 2])
        self.assertAlmostEqual(max(east, key=lambda c: c[0])[0], 2.0)

    def test_object_on_object(self):
        table = obj("table", dims=(4.0, 1.0, 2.0), clearance=1.0)
        maps = obj("maps", pos=(0.5, 0.0), dims=(0.5, 0.05, 0.5), on_object="table", presentation="billboard", clearance=1.0)
        res = place(plane(), [table, maps])
        self.assertTrue(res["ok"], res["violations"])  # stacked: no clearance claim between table and maps
        self.assertEqual(res["placements"][1]["anchor_position"], [0.5, 1.0, 0.0])
        res = place(plane(), [table, obj("edge", pos=(1.9, 0.0), dims=(0.5, 0.1, 0.5), on_object="table")])
        self.assertIn("edge: footprint overhangs table", res["violations"])
        with self.assertRaisesRegex(PlacementError, "not placed before it"):
            place(plane(), [maps, table])

    def test_overlap_and_clearance(self):
        res = place(plane(), [obj("a", pos=(0, 0), clearance=0.5), obj("b", pos=(0.5, 0), clearance=0.2)])
        self.assertIn("a: overlaps b", res["violations"])
        res = place(plane(), [obj("a", pos=(0, 0), clearance=0.5), obj("b", pos=(1.3, 0), clearance=0.2)])
        self.assertEqual(res["violations"], ["a: 0.30 m from b, needs 0.5 m clearance", "b: 0.30 m from a, needs 0.5 m clearance"])
        self.assertTrue(place(plane(), [obj("a", pos=(0, 0), clearance=0.5), obj("b", pos=(1.6, 0))])["ok"])
        rotated = place(plane(), [obj("a", dims=(4, 1, 0.4), yaw=45), obj("b", pos=(1.2, 1.2), dims=(0.4, 1, 0.4))])
        self.assertIn("a: overlaps b", rotated["violations"])  # the 45-deg plank crosses b's square

    def test_refusals_and_asset_checks(self):
        with self.assertRaisesRegex(PlacementError, "height"):
            place(plane(), [obj("float", snap=False)])
        with self.assertRaisesRegex(PlacementError, "outside the ground"):
            place(plane(), [obj("far", pos=(20, 0))])
        with self.assertRaisesRegex(PlacementError, "pixel_size"):
            asset_frame({"kind": "sprite_2d", "pixel_size": [0, 4]}, (1, 1, 1))
        stretch = {"fit": "stretch"}
        self.assertAlmostEqual(asset_frame({"kind": "sprite_2d", "pixel_size": [32, 32]}, (1, 2, 1), stretch)["aspect_error"], -0.5)
        self.assertAlmostEqual(asset_frame({"kind": "mesh_3d", "aabb_min": [0, 0, 0], "aabb_max": [1, 1, 2]},
                                           (1, 1, 1), stretch)["aspect_error"], 1.0)
        for bad in ({"fit": "squash"}, {"height_m": 0}, {"height_m": True}, {"fit": "stretch", "height_m": 2}):
            with self.assertRaisesRegex(PlacementError, "presentation"):
                asset_frame({"kind": "sprite_2d", "pixel_size": [8, 8]}, (1, 1, 1), bad)

    def test_artwork_keeps_its_proportions_unless_stretch_is_asked_for(self):
        square = {"kind": "sprite_2d", "pixel_size": [84, 84]}
        tall_collider = (2.6, 6.2, 2.6)
        f = asset_frame(square, tall_collider)                            # default: uniform, physical height
        self.assertEqual((f["scale"][0], f["aspect_error"]), (f["scale"][1], 0.0))
        self.assertAlmostEqual(f["visual_size_m"][0], 6.2)
        self.assertAlmostEqual(f["visual_size_m"][1], 6.2)
        f = asset_frame(square, tall_collider, {"height_m": 3.0})        # its own visual height
        self.assertEqual([round(v, 9) for v in f["visual_size_m"]], [3.0, 3.0, 0.0])
        f = asset_frame(square, tall_collider, {"fit": "stretch"})       # explicit: the old fit-to-collider
        self.assertEqual([round(v, 9) for v in f["visual_size_m"]], [2.6, 6.2, 0.0])
        mesh = {"kind": "mesh_3d", "aabb_min": [-1, 0, -1], "aabb_max": [1, 4, 1]}
        f = asset_frame(mesh, (3.0, 2.0, 3.0))
        self.assertEqual([round(v, 9) for v in f["visual_size_m"]], [1.0, 2.0, 1.0])
        # the collider and footprint stay the physical dimensions; the visual still stands on the ground
        _, p = self.one(plane(), obj("s", dims=tall_collider, presentation="billboard", asset=square))
        self.assertEqual(p["collision"]["size_m"], list(tall_collider))
        self.assertAlmostEqual(p["visual"]["origin"][1], 3.1)            # quad centre: half of 6.2 m drawn height


if __name__ == "__main__":
    unittest.main()


class PlaceObjectsTool(unittest.TestCase):
    """tools/place_objects_v1.py: the file-drop entry EngAInOS calls."""

    def request(self, **over):
        req = {"contract": "trixel.placement_request.v1", "request_id": "place_test",
               "ground": {"field_patch_dimensions": [1, 1], "global_samples": [0.1 * i for j in range(17) for i in range(17)],
                          "cell_size_m": 1.0, "height_scale_m": 1.0, "origin": [-8.0, 0.0, -8.0]},
               "surfaces": {}, "objects": [obj("crate", (1.0, 0.0), max_slope=10.0)]}
        req.update(over)
        return req

    def test_places_and_echoes_the_request(self):
        import json, tempfile
        from pathlib import Path
        from tools.place_objects_v1 import OUTPUT_FILENAME, main, request_sha256
        req = self.request()
        with tempfile.TemporaryDirectory() as d:
            Path(d, "req.json").write_text(json.dumps(req))
            self.assertEqual(main([str(Path(d, "req.json")), "--out-dir", d]), 0)
            out = json.loads(Path(d, OUTPUT_FILENAME).read_text())
        self.assertEqual(out["request_id"], "place_test")
        self.assertEqual(out["request_sha256"], request_sha256(req))
        self.assertTrue(out["ok"])
        # 0.1 m per 1 m cell eastward: the crate stands at x = 1 -> sample 9 -> 0.9 m.
        self.assertAlmostEqual(out["placements"][0]["anchor_position"][1], 0.9, places=9)

    def test_refuses_malformed_requests_without_writing(self):
        import json, tempfile
        from pathlib import Path
        from tools.place_objects_v1 import main, run
        bad = [self.request(contract="x"), self.request(extra=1), self.request(objects=[]),
               self.request(ground={**self.request()["ground"], "global_samples": [0.0] * 10}),
               self.request(ground={**self.request()["ground"], "cell_size_m": float("nan")})]
        for req in bad:
            with self.assertRaises((ValueError, PlacementError)):
                run(req)
        with tempfile.TemporaryDirectory() as d:
            Path(d, "req.json").write_text(json.dumps(bad[0]))
            self.assertEqual(main([str(Path(d, "req.json")), "--out-dir", str(Path(d, "out"))]), 2)
            self.assertFalse(Path(d, "out").exists())

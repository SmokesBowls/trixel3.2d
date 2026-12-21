from __future__ import annotations

import math
import unittest

from trixel.construction.builders_v1 import ConstructionError, _penetration, build
from trixel.placement.placement_v1 import Ground

LIMITS = {"wall_thickness_m": 0.5, "max_walk_slope_deg": 30.0, "max_riser_m": 0.35, "min_tread_m": 0.25,
          "joint_tolerance_m": 0.01}


def surface(id, kind, at, yaw, w, d, t, **kw):
    return {"id": id, "kind": kind, "at": list(at), "rotation_y_deg": yaw,
            "size_m": {"width": w, "depth": d, "thickness": t}, **kw}


def volume(id, kind, at, w, d, h, **kw):
    return {"id": id, "kind": kind, "at": list(at), "size_m": {"width": w, "depth": d, "height": h}, **kw}


def solids_of(result, part):
    return [s for s in result["solids"] if s["part_of"] == part]


def corners(s):
    """The eight world corners of a solid."""
    rows, c, h = s["basis_rows"], s["center"], [x / 2 for x in s["size_m"]]
    out = []
    for sx in (-1, 1):
        for sy in (-1, 1):
            for sz in (-1, 1):
                local = (sx * h[0], sy * h[1], sz * h[2])
                out.append(tuple(c[r] + sum(rows[r][k] * local[k] for k in range(3)) for r in range(3)))
    return out


class EnclosedRoom(unittest.TestCase):
    """A 16 x 12 x 4 room on a floor, a door in its south wall (the command center's shape)."""

    def setUp(self):
        self.req = {"params": LIMITS,
                    "surfaces": [surface("floor", "floor", (0, 0, 6), 0, 16, 12, 0.3, support="ground")],
                    "volumes": [volume("room", "enclosure", (0, 2, 0), 16, 12, 4)],
                    "entrances": [{"id": "door", "at": [0, 0, 6], "facing_deg": 180, "width_m": 1.6, "height_m": 2.4}]}
        self.r = build(self.req)

    def test_builds_without_violations(self):
        self.assertTrue(self.r["ok"], self.r["violations"])

    def test_floor_top_is_the_declared_level_over_the_declared_area(self):
        slab, = solids_of(self.r, "floor")
        ys = [p[1] for p in corners(slab)]
        self.assertAlmostEqual(max(ys), 0.0, places=9)
        self.assertAlmostEqual(min(ys), -0.3, places=9)
        zs = [p[2] for p in corners(slab)]
        self.assertAlmostEqual(min(zs), -6.0, places=9)
        self.assertAlmostEqual(max(zs), 6.0, places=9)

    def test_walls_and_ceiling_fill_the_box_and_leave_the_door_open(self):
        room = solids_of(self.r, "room")
        pts = [p for s in room for p in corners(s)]
        for axis, lo, hi in ((0, -8, 8), (1, 0, 4), (2, -6, 6)):
            self.assertAlmostEqual(min(p[axis] for p in pts), lo, places=9)
            self.assertAlmostEqual(max(p[axis] for p in pts), hi, places=9)
        opening, = self.r["openings"]
        self.assertEqual((opening["face"], opening["width_m"], opening["height_m"]), ("back", 1.6, 2.4))
        self.assertAlmostEqual(opening["bottom_m"], 0.0)
        # A body walking through the doorway meets nothing.
        doorway = {"center": [0.0, 1.2, 6.0 - 0.25], "size_m": [1.58, 2.38, 0.6],
                   "basis_rows": [[1, 0, 0], [0, 1, 0], [0, 0, 1]]}
        self.assertTrue(all(_penetration(doorway, s) <= 0 for s in room), "the doorway is blocked")
        # The rest of the south wall is closed: the pieces beside and above the opening exist.
        roles = sorted(s["id"].split(":", 1)[1] for s in room if s["id"].startswith("room:back"))
        self.assertEqual(roles, ["back:left", "back:lintel", "back:right"])
        self.assertEqual(self.r["portals"], [])

    def test_room_pieces_do_not_overlap_each_other(self):
        room = solids_of(self.r, "room")
        for i, a in enumerate(room):
            for b in room[i + 1:]:
                self.assertLessEqual(_penetration(a, b), 1e-9, (a["id"], b["id"]))

    def test_an_opening_wider_than_its_wall_is_refused(self):
        self.req["entrances"][0]["width_m"] = 17
        with self.assertRaises(ConstructionError):
            build(self.req)


class CausewayOverAChasm(unittest.TestCase):
    """Landing, a 40 m causeway dropping 20 m over a void, a cavern floor (Heartpeak's shape)."""

    def request(self, rise=-20.0, floor_at=(0, -20, -4)):
        return {"params": LIMITS, "surfaces": [
            surface("landing", "platform", (0, 0, 42), 0, 12, 6, 2, support="ground"),
            surface("causeway", "causeway", (0, 0, 36), 0, 2.5, 40, 1, support="span", rise_m=rise,
                    **{"from": "landing", "to": "cavern_floor"}),
            surface("cavern_floor", "floor", floor_at, 0, 50, 40, 3, support="ground")],
            "volumes": [volume("chasm", "void", (0, -45, 16), 40, 40, 48)]}

    def test_the_causeway_top_runs_edge_to_edge(self):
        r = build(self.request())
        self.assertTrue(r["ok"], r["violations"])
        slab, = solids_of(r, "causeway")
        self.assertAlmostEqual(slab["top_slope_deg"], math.degrees(math.atan2(20, 40)), places=3)
        self.assertAlmostEqual(slab["size_m"][2], math.hypot(40, 20), places=6)
        # The top face's four corners: y 0 at the landing edge (z 36), y -20 at the cavern floor's edge (z -4).
        top = [corners(slab)[i] for i in (2, 3, 6, 7)]  # local +y corners
        self.assertEqual(sorted((round(p[2], 6), round(p[1], 6)) for p in top),
                         [(-4.0, -20.0), (-4.0, -20.0), (36.0, 0.0), (36.0, 0.0)])
        self.assertEqual({j["gap_m"] for j in r["joints"]}, {0.0})

    def test_a_broken_joint_and_a_steep_slope_are_reported(self):
        r = build(self.request(rise=-30.0))
        self.assertFalse(r["ok"])
        text = " ".join(r["violations"])
        self.assertIn("causeway: slopes", text)
        self.assertIn("causeway: its end edge is 10.000 m from cavern_floor's top", text)

    def test_ground_surfaces_may_not_stand_in_the_void(self):
        r = build(self.request(floor_at=(0, -20, 30)))
        self.assertIn("cavern_floor:slab stands in the void chasm", " ".join(r["violations"]))


class FloatingStairs(unittest.TestCase):
    """Landing, 30 steps down 9 m, a turn landing, a flight west (the obsidian stairwell's shape)."""

    def request(self, steps=30):
        return {"params": LIMITS, "surfaces": [
            surface("top", "platform", (0, 0, 25), 0, 6, 4, 1, support="floating"),
            surface("upper", "stairs", (0, 0, 21), 0, 3, 18, 0.6, support="floating", rise_m=-9, steps=steps,
                    **{"from": "top", "to": "turn"}),
            surface("turn", "platform", (0, -9, 3), 0, 6, 6, 1, support="floating"),
            surface("lower", "stairs", (-3, -9, 0), 270, 3, 14, 0.6, support="floating", rise_m=-7, steps=23,
                    **{"from": "turn"})],
            "volumes": [volume("space", "void", (0, -10, 0), 50, 60, 40)]}

    def test_treads_descend_evenly_and_meet_both_landings(self):
        r = build(self.request())
        self.assertTrue(r["ok"], r["violations"])
        treads = solids_of(r, "upper")
        self.assertEqual(len(treads), 30)
        tops = [max(p[1] for p in corners(s)) for s in treads]
        for i, top in enumerate(tops):
            self.assertAlmostEqual(top, -9 * (i + 1) / 30, places=6)
        self.assertEqual(r["parts"]["upper"], {"kind": "stairs", "riser_m": 0.3, "tread_m": 0.6})
        far = max(p[2] for p in corners(treads[0]))
        near = min(p[2] for p in corners(treads[-1]))
        self.assertAlmostEqual(far, 21.0, places=6)
        self.assertAlmostEqual(near, 3.0, places=6)

    def test_a_turned_flight_runs_its_compass_direction(self):
        lower = solids_of(build(self.request()), "lower")
        xs = [p[0] for s in lower for p in corners(s)]
        self.assertAlmostEqual(max(xs), -3.0, places=6)
        self.assertAlmostEqual(min(xs), -17.0, places=6)

    def test_a_step_count_is_a_json_number(self):
        # 30.0 is 30 (engines that parse JSON numbers as floats pass it on so); 29.5 is no count.
        self.assertEqual(build(self.request(steps=30.0))["solids"], build(self.request())["solids"])
        for bad in (29.5, True, 0):
            with self.assertRaises(ConstructionError, msg=bad):
                build(self.request(steps=bad))

    def test_too_few_steps_breaks_the_riser_limit(self):
        r = build(self.request(steps=20))
        self.assertIn("upper: riser 0.450 m is over the 0.35 m limit", r["violations"])

    def test_floating_parts_may_hang_in_a_void(self):
        self.assertTrue(build(self.request())["ok"])


class OnTerrain(unittest.TestCase):
    def ground(self):
        # Rises 0.1 m per metre eastward; 1 m cells.
        return Ground([0.1 * i for j in range(41) for i in range(41)], (41, 41), cell_size_m=1.0,
                      height_scale_m=1.0, origin=(-20.0, 0.0, -20.0))

    def test_a_wall_must_reach_the_lowest_ground_under_it(self):
        g = self.ground()
        low = g.height_at(-2, 0)
        hovering = {"params": LIMITS, "volumes": [volume("w", "wall", (0, low + 1.5 + 0.2, 0), 4, 0.5, 3)]}
        r = build(hovering, g)
        self.assertIn("w: its base is 0.200 m above the ground in places", r["violations"])
        sunk = {"params": LIMITS, "volumes": [volume("w", "wall", (0, low + 1.5, 0), 4, 0.5, 3)]}
        r = build(sunk, g)
        self.assertTrue(r["ok"], r["violations"])
        self.assertAlmostEqual(r["supports"][0]["ground_min_m"], low, places=6)


class Refusals(unittest.TestCase):
    def test_limits_are_never_assumed(self):
        with self.assertRaises(ConstructionError):
            build({"params": {}, "surfaces": []})

    def test_malformed_parts_are_refused(self):
        for bad in (surface("a", "slide", (0, 0, 0), 0, 1, 1, 1), surface("a", "floor", (0, 0), 0, 1, 1, 1),
                    surface("a", "floor", (0, 0, 0), 0, 1, -1, 1), surface("a", "stairs", (0, 0, 0), 0, 1, 1, 1)):
            with self.assertRaises(ConstructionError, msg=bad):
                build({"params": LIMITS, "surfaces": [bad]})
        with self.assertRaises(ConstructionError):
            build({"params": LIMITS, "surfaces": [surface("a", "floor", (0, 0, 0), 0, 1, 1, 1)] * 2})

    def test_overlapping_unjoined_parts_are_reported(self):
        r = build({"params": LIMITS, "surfaces": [surface("a", "floor", (0, 0, 5), 0, 10, 10, 1),
                                                   surface("b", "platform", (0, 0.5, 2), 0, 2, 2, 1)]})
        self.assertIn("a:slab and b:slab interpenetrate", " ".join(r["violations"]))


if __name__ == "__main__":
    unittest.main()


class BuildConstructionTool(unittest.TestCase):
    """tools/build_construction_v1.py: the file-drop entry EngAInOS and the compiler call."""

    def request(self, **over):
        req = {"contract": "trixel.construction_request.v1", "request_id": "build_test", "ground": None,
               "params": LIMITS, "surfaces": [surface("floor", "floor", (0, 0, 6), 0, 16, 12, 0.3)],
               "volumes": [volume("room", "enclosure", (0, 2, 0), 16, 12, 4)], "entrances": []}
        req.update(over)
        return req

    def test_builds_and_echoes_the_request(self):
        import json, tempfile
        from pathlib import Path
        from tools.build_construction_v1 import OUTPUT_FILENAME, main, request_sha256
        req = self.request()
        with tempfile.TemporaryDirectory() as d:
            Path(d, "req.json").write_text(json.dumps(req))
            self.assertEqual(main([str(Path(d, "req.json")), "--out-dir", d]), 0)
            out = json.loads(Path(d, OUTPUT_FILENAME).read_text())
        self.assertEqual((out["request_id"], out["request_sha256"], out["ok"]),
                         ("build_test", request_sha256(req), True))
        self.assertEqual(len(out["solids"]), 1 + 5)

    def test_refuses_malformed_requests_without_writing(self):
        import json, tempfile
        from pathlib import Path
        from tools.build_construction_v1 import main, run
        for req in (self.request(contract="x"), self.request(extra=1), self.request(surfaces=[], volumes=[]),
                    self.request(params={}), self.request(ground={"global_samples": []})):
            with self.assertRaises(ValueError, msg=req):
                run(req)
        with tempfile.TemporaryDirectory() as d:
            Path(d, "req.json").write_text(json.dumps(self.request(params={})))
            self.assertEqual(main([str(Path(d, "req.json")), "--out-dir", str(Path(d, "out"))]), 2)
            self.assertFalse(Path(d, "out").exists())


class PlacingOnBuiltSurfaces(unittest.TestCase):
    """Objects stand on a built surface's top faces (SurfaceGround), the same faces GodotSim stands walkers on."""

    def built(self):
        return build({"params": LIMITS, "surfaces": [
            surface("floor", "floor", (0, 0, 6), 0, 16, 12, 0.3, support="ground"),
            surface("ramp", "ramp", (0, 0, -6), 0, 3, 8, 0.5, support="span", rise_m=2.0, **{"from": "floor"})],
            "volumes": [volume("room", "enclosure", (0, 2, 0), 16, 12, 4)]})

    def test_objects_stand_on_their_named_surface(self):
        from trixel.construction.builders_v1 import surface_grounds
        from trixel.placement.placement_v1 import place
        from tests.test_placement_v1 import obj
        grounds = surface_grounds(self.built()["solids"])
        self.assertEqual(set(grounds), {"floor", "ramp"})  # the room's walls and ceiling are not walkable
        table = obj("table", (0.0, -1.0), dims=(4.0, 1.0, 2.0))
        table["placement"]["on"] = "floor"
        lamp = obj("lamp", (0.0, -10.0), dims=(0.5, 0.5, 0.5), mode="surface_aligned", max_slope=20.0)
        lamp["placement"]["on"] = "ramp"
        r = place(None, [table, lamp], surfaces=grounds)
        self.assertTrue(r["ok"], r["violations"])
        t, l = r["placements"]
        self.assertEqual(t["support"]["kind"], "surface")
        self.assertEqual(t["support"]["on"], "floor")
        self.assertAlmostEqual(t["anchor_position"][1], 0.0, places=9)
        # Halfway up the 8 m ramp rising 2 m: 1 m, tilted to its slope.
        self.assertAlmostEqual(l["anchor_position"][1], 1.0, places=6)
        self.assertAlmostEqual(l["support"]["steepest_slope_deg"], math.degrees(math.atan2(2, 8)), places=3)

    def test_off_the_surface_and_no_ground_are_refused(self):
        from trixel.construction.builders_v1 import surface_grounds
        from trixel.placement.placement_v1 import PlacementError, place
        from tests.test_placement_v1 import obj
        grounds = surface_grounds(self.built()["solids"])
        off = obj("crate", (20.0, 0.0))
        off["placement"]["on"] = "floor"
        with self.assertRaises(PlacementError):
            place(None, [off], surfaces=grounds)
        loose = obj("crate", (0.0, 0.0))
        with self.assertRaises(PlacementError):
            place(None, [loose], surfaces=grounds)

    def test_the_tool_takes_surfaces_and_no_terrain(self):
        from tools.place_objects_v1 import run
        from tests.test_placement_v1 import obj
        solids = self.built()["solids"]
        table = obj("table", (0.0, -1.0), dims=(4.0, 1.0, 2.0))
        table["placement"]["on"] = "floor"
        req = {"contract": "trixel.placement_request.v1", "request_id": "surface_test", "ground": None,
               "surfaces": {"floor": [s for s in solids if s["part_of"] == "floor"]}, "objects": [table]}
        self.assertTrue(run(req)["ok"])
        bad = {**req, "surfaces": {"floor": [{**solids[0], "part_of": "ramp"}]}}
        with self.assertRaises(ValueError):
            run(bad)


class Archways(unittest.TestCase):
    def test_an_entrance_on_a_free_standing_wall_cuts_an_arch(self):
        r = build({"params": LIMITS, "volumes": [volume("arch", "wall", (0, 7, 40.5), 10, 3, 14)],
                   "entrances": [{"id": "gate", "at": [0, 0, 40.5], "facing_deg": 0, "width_m": 8, "height_m": 12}]})
        self.assertTrue(r["ok"], r["violations"])
        self.assertEqual([o["entrance"] for o in r["openings"]], ["gate"])
        self.assertEqual(sorted(s["id"] for s in r["solids"]), ["arch:wall:left", "arch:wall:lintel", "arch:wall:right"])
        walker = {"center": [0.0, 1.0, 40.5], "size_m": [7.9, 1.9, 4.0], "basis_rows": [[1, 0, 0], [0, 1, 0], [0, 0, 1]]}
        self.assertTrue(all(_penetration(walker, s) <= 0 for s in r["solids"]))


class ObjectsAgainstArchitecture(unittest.TestCase):
    def test_a_collider_inside_a_wall_is_reported_and_one_on_its_floor_is_not(self):
        from trixel.construction.builders_v1 import object_conflicts, surface_grounds
        from trixel.placement.placement_v1 import place
        from tests.test_placement_v1 import obj
        built = build({"params": LIMITS, "surfaces": [surface("floor", "floor", (0, 0, 6), 0, 16, 12, 0.3)],
                       "volumes": [volume("room", "enclosure", (0, 2, 0), 16, 12, 4)]})
        pillar = obj("pillar", (-7.0, -5.0), dims=(1.2, 3.2, 1.2))   # 0.1 m into the west and north walls
        table = obj("table", (0.0, -1.0), dims=(4.0, 1.0, 2.0))
        for o in (pillar, table):
            o["placement"]["on"] = "floor"
        r = place(None, [pillar, table], surfaces=surface_grounds(built["solids"]))
        conflicts = object_conflicts(built["solids"], r["placements"])
        self.assertEqual(conflicts, ["pillar: its collider cuts 0.100 m into room:front",
                                     "pillar: its collider cuts 0.100 m into room:left"])

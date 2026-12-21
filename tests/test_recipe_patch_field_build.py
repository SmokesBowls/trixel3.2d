from __future__ import annotations

import copy
import unittest

from tools.build_recipe_patch_field_v1 import build, resolve_recipe


def _request() -> dict:
    width, height = 2, 1
    samples_x, samples_z = width * 16 + 1, height * 16 + 1
    return {
        "request_id": "t32dreq_0123456789abcdef",
        "field_patch_origin": [0, 0],
        "field_patch_dimensions": [width, height],
        "elevation_algorithm_id": "test.ramp",
        "global_samples": [(x + 2 * z) / 100.0 for z in range(samples_z) for x in range(samples_x)],
        "patch_recipes": ["desert.arid_flats", "mountain.rocky_ridge"],
        "atlas_recipes": ["desert.arid_flats", "mountain.rocky_ridge", "cliff_edge"],
        "cell_recipes": ["desert.arid_flats"] * (32 * 16 - 1) + ["cliff_edge"],
        "tile_px": 16,
    }


class RecipePatchFieldBuild(unittest.TestCase):
    def test_builds_seamless_field_and_atlas(self):
        document, png = build(_request())
        field = document["field"]
        self.assertEqual(field["canonical_field_topology"]["unique_global_sample_count"], 33 * 17)
        self.assertEqual([p["terrain_recipe"] for p in document["patches"]],
                         ["desert.arid_flats", "mountain.rocky_ridge"])
        # the shared edge: west patch's last column == east patch's first column
        west, east = document["patches"]
        for z in range(17):
            self.assertEqual(west["elevation_samples"][z * 17 + 16], east["elevation_samples"][z * 17])
        atlas = document["recipe_atlas"]
        self.assertEqual(atlas["pixel_dimensions"], [48, 16])
        self.assertEqual(atlas["tiles"]["cliff_edge"]["pixel_origin"], [32, 0])
        self.assertEqual(atlas["tiles"]["cliff_edge"]["recipe_file"], "recipes/transitions/cliff_edge.json")
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertEqual(document["request_id"], "t32dreq_0123456789abcdef")
        self.assertEqual(document["cell_recipes"][-1], "cliff_edge")

    def test_deterministic(self):
        first, png1 = build(_request())
        second, png2 = build(_request())
        self.assertEqual(first, second)
        self.assertEqual(png1, png2)

    def test_refusals(self):
        cases = {
            "short samples": lambda r: r["global_samples"].pop(),
            "nan sample": lambda r: r["global_samples"].__setitem__(5, float("nan")),
            "bool sample": lambda r: r["global_samples"].__setitem__(5, True),
            "unknown recipe": lambda r: r["atlas_recipes"].append("desert.glass_sea"),
            "path in recipe id": lambda r: r["atlas_recipes"].append("../terrain/desert.arid_flats"),
            "patch recipe not drawn": lambda r: r["atlas_recipes"].remove("mountain.rocky_ridge"),
            "patch count": lambda r: r["patch_recipes"].pop(),
            "duplicate atlas recipe": lambda r: r["atlas_recipes"].append("cliff_edge"),
            "no algorithm id": lambda r: r.update(elevation_algorithm_id=""),
            "tile size": lambda r: r.update(tile_px=0),
            "no request id": lambda r: r.update(request_id=""),
            "cell recipe count": lambda r: r["cell_recipes"].pop(),
            "cell recipe not drawn": lambda r: r["cell_recipes"].__setitem__(0, "ocean.deep_current"),
        }
        for name, mutate in cases.items():
            request = copy.deepcopy(_request())
            mutate(request)
            with self.subTest(name), self.assertRaises(ValueError):
                build(request)

    def test_recipe_ids_resolve_to_one_file(self):
        self.assertEqual(resolve_recipe("desert.arid_flats").parent.name, "terrain")
        self.assertEqual(resolve_recipe("cliff_edge").parent.name, "transitions")


if __name__ == "__main__":
    unittest.main()

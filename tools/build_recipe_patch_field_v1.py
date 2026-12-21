"""Build a validated global-sample patch field plus a recipe tile atlas.

Neutral Trixel tool: it knows patches, seams and recipes, never a domain.
The caller (a domain consumer such as EngAIn WorldField) supplies:

    {
      "request_id": "<caller's id for this build, echoed back>",
      "field_patch_origin": [0, 0],
      "field_patch_dimensions": [w, h],
      "elevation_algorithm_id": "<who produced the samples>",
      "global_samples": [... (w*16+1)*(h*16+1) floats, Z rows then X ...],
      "patch_recipes": [... w*h recipe ids, Z rows then X ...],
      "atlas_recipes": [... every recipe id the caller will draw ...],
      "cell_recipes": [... (w*16)*(h*16) recipe ids, Z rows then X, each an atlas recipe ...],
      "tile_px": 16
    }

and gets, in --out-dir:

    recipe_atlas.png         one tile_px square per atlas recipe, left to right
    recipe_patch_field.json  {"field", "patches", "recipe_atlas"}

Everything is checked with the global_sample schemas, the field registry
rules and the shared-address seam law before anything is written. Recipe
tiles come from the unmodified RecipeRenderer (via recipe_pixel_atlas_v1).
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import sys
from pathlib import Path
from typing import Any

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.recipe_pixel_atlas_v1 import canvas_to_image, render_recipe_canvas  # noqa: E402
from trixel.global_sample import (  # noqa: E402
    CELL_COUNT,
    assemble_field_packet,
    generate_field_patch_packets,
    validate_field_packet,
    validate_field_patch_set,
    validate_patch_packet,
)

SCHEMA_DIR = REPO_ROOT / "trixel" / "global_sample" / "schemas"
RECIPE_DIRS = (REPO_ROOT / "recipes" / "terrain", REPO_ROOT / "recipes" / "transitions")
ATLAS_FILENAME = "recipe_atlas.png"
FIELD_FILENAME = "recipe_patch_field.json"
TOOL_CONTRACT = "trixel.recipe_patch_field_build.v1"


def resolve_recipe(recipe_id: str) -> Path:
    """A recipe id is a file stem in recipes/terrain or recipes/transitions, exactly one."""
    if not isinstance(recipe_id, str) or not recipe_id or "/" in recipe_id or recipe_id.startswith("."):
        raise ValueError(f"invalid recipe id {recipe_id!r}")
    found = [d / f"{recipe_id}.json" for d in RECIPE_DIRS if (d / f"{recipe_id}.json").is_file()]
    if len(found) != 1:
        raise ValueError(f"recipe {recipe_id!r} must exist in exactly one recipe folder, found {len(found)}")
    return found[0]


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build(request: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
    """Return (recipe_patch_field document, atlas PNG bytes). Raises on any violation."""
    width, height = request.get("field_patch_dimensions", [0, 0])
    tile_px = request.get("tile_px")
    if isinstance(tile_px, bool) or not isinstance(tile_px, int) or not 1 <= tile_px <= 256:
        raise ValueError("tile_px must be an integer in [1, 256]")
    samples = request.get("global_samples")
    samples_x = width * CELL_COUNT + 1 if isinstance(width, int) else 0
    samples_z = height * CELL_COUNT + 1 if isinstance(height, int) else 0
    if not isinstance(samples, list) or len(samples) != samples_x * samples_z or not samples:
        raise ValueError("global_samples must hold (w*16+1)*(h*16+1) values")
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in samples):
        raise ValueError("global_samples must be finite numbers")
    patch_recipes = request.get("patch_recipes")
    if not isinstance(patch_recipes, list) or len(patch_recipes) != width * height:
        raise ValueError("patch_recipes must hold one recipe id per patch")
    atlas_recipes = request.get("atlas_recipes")
    if not isinstance(atlas_recipes, list) or not atlas_recipes or len(set(atlas_recipes)) != len(atlas_recipes):
        raise ValueError("atlas_recipes must be a non-empty list of distinct recipe ids")
    if not set(patch_recipes) <= set(atlas_recipes):
        raise ValueError("every patch recipe must also be an atlas recipe")
    recipe_paths = {rid: resolve_recipe(rid) for rid in atlas_recipes}
    request_id = request.get("request_id")
    if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
        raise ValueError("request_id must be a string of 1-128 characters")
    cell_recipes = request.get("cell_recipes")
    if not isinstance(cell_recipes, list) or len(cell_recipes) != width * height * CELL_COUNT * CELL_COUNT:
        raise ValueError("cell_recipes must hold one recipe id per field cell")
    if not set(cell_recipes) <= set(atlas_recipes):
        raise ValueError("every cell recipe must be an atlas recipe")

    origin_x, origin_z = request.get("field_patch_origin", [None, None])

    def elevation_at(global_x: int, global_z: int) -> float:
        lx, lz = global_x - origin_x * CELL_COUNT, global_z - origin_z * CELL_COUNT
        if not (0 <= lx < samples_x and 0 <= lz < samples_z):
            raise ValueError(f"global sample {(global_x, global_z)} outside the supplied field")
        return float(samples[lz * samples_x + lx])

    # One material per recipe; all share the atlas image as their texture.
    field = assemble_field_packet(
        [width, height], [origin_x, origin_z],
        request.get("elevation_algorithm_id"), atlas_recipes[0], ATLAS_FILENAME,
    )
    field["materials"] = {
        rid: {"texture_path": ATLAS_FILENAME, "logical_art_dimensions": [CELL_COUNT, CELL_COUNT]}
        for rid in atlas_recipes
    }
    for record, recipe_id in zip(field["patches"], patch_recipes):
        record["material_id"] = recipe_id
    field_schema = json.loads((SCHEMA_DIR / "global_sample_field_packet_v1.schema.json").read_text())
    patch_schema = json.loads((SCHEMA_DIR / "global_sample_patch_packet_v1.schema.json").read_text())
    validate_field_packet(field, field_schema)

    patches = generate_field_patch_packets(field, elevation_at)
    for packet in patches:
        validate_patch_packet(packet, patch_schema)
    unique = validate_field_patch_set(field, patches)
    for (gx, gz), value in unique.items():  # seams resolved to exactly the supplied numbers
        if value != elevation_at(gx, gz):
            raise ValueError(f"patch sample at {(gx, gz)} differs from the supplied field")

    atlas = Image.new("RGB", (tile_px * len(atlas_recipes), tile_px))
    tiles = {}
    for index, rid in enumerate(atlas_recipes):
        atlas.paste(canvas_to_image(render_recipe_canvas(recipe_paths[rid], tile_px=tile_px)), (index * tile_px, 0))
        tiles[rid] = {
            "index": index,
            "pixel_origin": [index * tile_px, 0],
            "pixel_dimensions": [tile_px, tile_px],
            "recipe_file": str(recipe_paths[rid].relative_to(REPO_ROOT)),
            "recipe_sha256": _sha256(recipe_paths[rid].read_bytes()),
        }
    buffer = io.BytesIO()
    atlas.save(buffer, format="PNG", optimize=False)
    png = buffer.getvalue()

    document = {
        "contract_id": TOOL_CONTRACT,
        "request_id": request_id,
        "field": field,
        "patches": patches,
        "recipe_atlas": {
            "texture_path": ATLAS_FILENAME,
            "png_sha256": _sha256(png),
            "pixel_dimensions": [atlas.width, atlas.height],
            "tile_px": tile_px,
            "tiles": tiles,
        },
        "cell_order": "row_major_z_then_x",
        "cell_recipes": list(cell_recipes),
    }
    return document, png


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("request", help="request JSON (see module docstring)")
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args(argv)
    try:
        document, png = build(json.loads(Path(args.request).read_text(encoding="utf-8")))
    except (ValueError, KeyError, TypeError) as exc:
        print(f"[recipe_patch_field] REFUSED: {exc}", file=sys.stderr)
        return 2
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / ATLAS_FILENAME).write_bytes(png)
    (out / FIELD_FILENAME).write_text(json.dumps(document), encoding="utf-8")
    topology = document["field"]["canonical_field_topology"]
    print(f"[recipe_patch_field] OK {topology['chunk_count']} patches, "
          f"{topology['unique_global_sample_count']} samples, atlas {document['recipe_atlas']['png_sha256'][:12]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Place objects on a global-sample ground with Trixel's placement maths (trixel.placement.v1).

Neutral Trixel tool: it knows ground samples, footprints and assets, never a domain.
The caller (EngAInOS, the Codex construction compiler, or Foundry through them) supplies:

    {
      "contract": "trixel.placement_request.v1",
      "request_id": "<caller's id, echoed back>",
      "ground": {
        "field_patch_dimensions": [w, h],
        "global_samples": [... (w*16+1)*(h*16+1) elevations, Z rows then X ...],
        "cell_size_m": <metres per cell>,
        "height_scale_m": <metres per elevation unit>,
        "origin": [x, y, z]          # world position of sample (0, 0)
      } | null,                      # null: no terrain (objects stand only on surfaces)
      "surfaces": {<part id>: [solids]},   # built surfaces (trixel.construction.v1 solids, as the runtime holds
                                           # them); an object whose placement.on names one stands on it
      "objects": [... placement_v1.place objects, supporters before what rests on them ...]
    }

and gets, in --out-dir, placement.json: place()'s result plus the echoed request_id and the
SHA-256 of the canonical request it answered. Exit 2 and nothing written on any refusal.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from trixel.global_sample import CELL_COUNT  # noqa: E402
from trixel.construction.builders_v1 import SurfaceGround  # noqa: E402
from trixel.placement.placement_v1 import Ground, PlacementError, place  # noqa: E402

REQUEST_CONTRACT = "trixel.placement_request.v1"
OUTPUT_FILENAME = "placement.json"
_REQUEST_KEYS = {"contract", "request_id", "ground", "surfaces", "objects"}
_GROUND_KEYS = {"field_patch_dimensions", "global_samples", "cell_size_m", "height_scale_m", "origin"}


def request_sha256(request: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(request, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()


def _finite(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{what} must be a finite number")
    return float(value)


def run(request: dict[str, Any]) -> dict[str, Any]:
    """Validate the request and place its objects. Raises ValueError (or PlacementError) on refusal."""
    if not isinstance(request, dict) or set(request) != _REQUEST_KEYS:
        raise ValueError(f"request must have exactly {sorted(_REQUEST_KEYS)}")
    if request["contract"] != REQUEST_CONTRACT:
        raise ValueError(f"contract must be {REQUEST_CONTRACT}")
    if not isinstance(request["request_id"], str) or not request["request_id"]:
        raise ValueError("request_id must be a non-empty string")
    ground = None if request["ground"] is None else parse_ground(request["ground"])
    surfaces = request["surfaces"]
    if not isinstance(surfaces, dict) or not all(isinstance(v, list) for v in surfaces.values()):
        raise ValueError("surfaces must map part ids to solid lists")
    for part, solids in surfaces.items():
        for s in solids:
            if not isinstance(s, dict) or s.get("part_of") != part:
                raise ValueError(f"surfaces.{part}: every solid must name it as part_of")
            _shape_numbers(s)
    if not isinstance(request["objects"], list) or not request["objects"]:
        raise ValueError("objects must be a non-empty list")
    result = place(ground, request["objects"], surfaces={p: SurfaceGround(p, v) for p, v in surfaces.items()})
    return {**result, "request_id": request["request_id"], "request_sha256": request_sha256(request)}


def _shape_numbers(solid: dict[str, Any]) -> None:
    """A solid's geometry must be finite numbers of the right arity before any maths reads it."""
    for key, n in (("center", 3), ("size_m", 3)):
        v = solid.get(key)
        if not isinstance(v, list) or len(v) != n:
            raise ValueError(f"solid {solid.get('id')!r}: {key} must be {n} numbers")
        [_finite(x, key) for x in v]
    rows = solid.get("basis_rows")
    if not isinstance(rows, list) or len(rows) != 3 or not all(isinstance(r, list) and len(r) == 3 for r in rows):
        raise ValueError(f"solid {solid.get('id')!r}: basis_rows must be 3 x 3")
    [_finite(x, "basis_rows") for r in rows for x in r]
    if not isinstance(solid.get("walkable"), bool):
        raise ValueError(f"solid {solid.get('id')!r}: walkable must be true or false")


def parse_ground(g: Any) -> Ground:
    """The request's `ground` block as a Ground (shared with tools/build_construction_v1.py)."""
    if not isinstance(g, dict) or set(g) != _GROUND_KEYS:
        raise ValueError(f"ground must have exactly {sorted(_GROUND_KEYS)}")
    dims = g["field_patch_dimensions"]
    if not (isinstance(dims, list) and len(dims) == 2 and all(isinstance(v, int) and not isinstance(v, bool)
                                                              and v > 0 for v in dims)):
        raise ValueError("field_patch_dimensions must be two positive integers")
    sx, sz = dims[0] * CELL_COUNT + 1, dims[1] * CELL_COUNT + 1
    samples = g["global_samples"]
    if not isinstance(samples, list) or len(samples) != sx * sz:
        raise ValueError(f"global_samples must hold {sx * sz} values for {dims} patches")
    samples = [_finite(v, "global sample") for v in samples]
    origin = g["origin"]
    if not isinstance(origin, list) or len(origin) != 3:
        raise ValueError("origin must be [x, y, z]")
    return Ground(samples, (sx, sz), cell_size_m=_finite(g["cell_size_m"], "cell_size_m"),
                  height_scale_m=_finite(g["height_scale_m"], "height_scale_m"),
                  origin=[_finite(v, "origin") for v in origin])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("request", help="request JSON (see module docstring)")
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args(argv)
    try:
        result = run(json.loads(Path(args.request).read_text(encoding="utf-8")))
    except (ValueError, KeyError, TypeError, PlacementError) as exc:
        print(f"[place_objects] REFUSED: {exc}", file=sys.stderr)
        return 2
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / OUTPUT_FILENAME).write_text(json.dumps(result, sort_keys=True), encoding="utf-8")
    print(f"[place_objects] {'OK' if result['ok'] else 'VIOLATIONS'} {len(result['placements'])} placed, "
          f"{len(result['violations'])} violations")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

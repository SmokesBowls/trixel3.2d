"""Build declared architecture with Trixel's builders (trixel.construction.v1).

Neutral Trixel tool: it knows surfaces, volumes, openings and limits, never a domain. The caller (EngAInOS, the
Codex construction compiler, or Foundry through them) supplies:

    {
      "contract": "trixel.construction_request.v1",
      "request_id": "<caller's id, echoed back>",
      "ground": null | {... the same block as trixel.placement_request.v1 ...},   # null: no terrain under it
      "params": {wall_thickness_m, max_walk_slope_deg, max_riser_m, min_tread_m, joint_tolerance_m},
      "surfaces": [...], "volumes": [...], "entrances": [...]      # see trixel/construction/builders_v1.py
    }

and gets, in --out-dir, construction.json: build()'s result plus the echoed request_id and the SHA-256 of the
canonical request it answered. Exit 2 and nothing written on any refusal.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.place_objects_v1 import parse_ground, request_sha256  # noqa: E402
from trixel.construction.builders_v1 import ConstructionError, build  # noqa: E402

REQUEST_CONTRACT = "trixel.construction_request.v1"
OUTPUT_FILENAME = "construction.json"
_REQUEST_KEYS = {"contract", "request_id", "ground", "params", "surfaces", "volumes", "entrances"}


def run(request: dict[str, Any]) -> dict[str, Any]:
    """Validate the request and build it. Raises ValueError (ConstructionError is one) on refusal."""
    if not isinstance(request, dict) or set(request) != _REQUEST_KEYS:
        raise ValueError(f"request must have exactly {sorted(_REQUEST_KEYS)}")
    if request["contract"] != REQUEST_CONTRACT:
        raise ValueError(f"contract must be {REQUEST_CONTRACT}")
    if not isinstance(request["request_id"], str) or not request["request_id"]:
        raise ValueError("request_id must be a non-empty string")
    for key in ("surfaces", "volumes", "entrances"):
        if not isinstance(request[key], list):
            raise ValueError(f"{key} must be a list")
    if not request["surfaces"] and not request["volumes"]:
        raise ValueError("nothing to build: surfaces and volumes are both empty")
    ground = None if request["ground"] is None else parse_ground(request["ground"])
    result = build(request, ground)
    return {**result, "request_id": request["request_id"], "request_sha256": request_sha256(request)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("request", help="request JSON (see module docstring)")
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args(argv)
    try:
        result = run(json.loads(Path(args.request).read_text(encoding="utf-8")))
    except (ValueError, KeyError, TypeError) as exc:
        print(f"[build_construction] REFUSED: {exc}", file=sys.stderr)
        return 2
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / OUTPUT_FILENAME).write_text(json.dumps(result, sort_keys=True, allow_nan=False), encoding="utf-8")
    print(f"[build_construction] {'OK' if result['ok'] else 'VIOLATIONS'} {len(result['solids'])} solids, "
          f"{len(result['violations'])} violations")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

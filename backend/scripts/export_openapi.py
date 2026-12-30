"""Export the live Kraken / RoaringLion OpenAPI 3.1 schema to a standalone JSON file.

Usage:
    python backend/scripts/export_openapi.py --out docs/openapi.json

Buyers and internal engineering teams can feed the exported schema directly into
`openapi-python-client`, `openapi-typescript`, Postman, or corporate API gateways.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description="Export Kraken / RoaringLion OpenAPI 3.1 schema JSON.")
    parser.add_argument(
        "--out",
        default="docs/openapi.json",
        help="Destination path for the OpenAPI JSON file (default: docs/openapi.json).",
    )
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[2]
    backend_dir = repo_root / "backend"
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))

    # Ensure OpenAPI docs are enabled during export regardless of host env
    os.environ.pop("KRAKEN_DISABLE_OPENAPI_DOCS", None)

    from app.main import app

    schema = app.openapi()
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = repo_root / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(schema, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    print(f"Exported OpenAPI {schema.get('openapi', '3.1.0')} ({len(schema.get('paths', {}))} paths) -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

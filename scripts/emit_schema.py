"""One-shot helper: emit data/master_cv.schema.json from the Pydantic model.

Run:  python scripts/emit_schema.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.schema import MasterCV  # noqa: E402


def main() -> None:
    schema = MasterCV.model_json_schema()
    out = ROOT / "data" / "master_cv.schema.json"
    out.write_text(json.dumps(schema, indent=2), encoding="utf-8")
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()

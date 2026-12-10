"""Export the shortener's OpenAPI contract to docs/openapi.json (the reviewable API schema)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from shortener.app import create_app  # noqa: E402
from shortener.config import Settings  # noqa: E402

spec = create_app(Settings(database_url="sqlite://")).openapi()
out = ROOT / "docs" / "openapi.json"
out.write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
print(f"wrote {out.relative_to(ROOT)} ({len(spec['paths'])} paths)")

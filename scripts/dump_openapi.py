#!/usr/bin/env python3
"""Dump the FastAPI OpenAPI schema to frontend/src/api/openapi.json."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from harness_asset_manager.api.app import create_app  # noqa: E402
from harness_asset_manager.application import build_backend_container  # noqa: E402
from harness_asset_manager.application.skills.marketplace import (
    MarketplaceCatalog,  # noqa: E402
)


def main() -> int:
    catalog = MarketplaceCatalog(warm_on_init=False)
    with TemporaryDirectory(prefix="harnessam-openapi-") as tempdir:
        tempdir = str(Path(tempdir).resolve())
        env = {
            "HOME": tempdir,
            "XDG_CONFIG_HOME": tempdir,
            "XDG_DATA_HOME": tempdir,
            "XDG_STATE_HOME": tempdir,
        }
        container = build_backend_container(env, marketplace_catalog=catalog)
        # Include opt-in project routes in the generated client contract.
        app = create_app(
            container, enable_project_transfers=True, enable_project_user_imports=True,
            enable_project_preference_copies=True,
        )
        schema = app.openapi()
    output_path = Path(__file__).resolve().parent.parent / "frontend" / "src" / "api" / "openapi.json"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {output_path.relative_to(Path.cwd()) if output_path.is_relative_to(Path.cwd()) else output_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = REPO_ROOT / "packaging" / "homebrew" / "harness-asset-manager.rb.tmpl"

TARGETS: tuple[str, ...] = ("darwin-arm64", "darwin-x64", "linux-x64", "linux-arm64")


def placeholder(target: str, field: str) -> str:
    return f"__{target.replace('-', '_').upper()}_{field.upper()}__"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render the Homebrew formula from the template.")
    parser.add_argument("--version", required=True)
    for target in TARGETS:
        parser.add_argument(f"--{target}-url", required=True)
        parser.add_argument(f"--{target}-sha256", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)

    content = TEMPLATE.read_text(encoding="utf-8")
    content = content.replace("__VERSION__", args.version)
    for target in TARGETS:
        dest = target.replace("-", "_")
        values = {
            "URL": getattr(args, f"{dest}_url"),
            "SHA256": getattr(args, f"{dest}_sha256"),
        }
        for field, value in values.items():
            content = content.replace(placeholder(target, field), value)
    Path(args.output).write_text(content, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

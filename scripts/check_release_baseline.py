#!/usr/bin/env python3
"""Refuse to build x86-64 release bundles with a Python compiled for a newer CPU.

A PyInstaller bundle carries its interpreter. CPython built with ``-march=x86-64-v3`` (or
``-mavx2``) contains AVX2 instructions that run unconditionally, so the bundle dies with
SIGILL on CPUs without AVX2 (for example Ivy Bridge Xeons). This check reads the build
interpreter's compiler flags and fails on any target above baseline x86-64.

usage: python scripts/check_release_baseline.py   (exit 0 = safe, 1 = unsafe)
"""
from __future__ import annotations

import platform
import re
import sys
import sysconfig

# Targets the release bundle may use: the generic x86-64 ISA with no extensions.
_ALLOWED_MARCH = frozenset({"x86-64", "x86-64-v1", "generic", "k8"})
_MARCH = re.compile(r"(?<!\S)-m(?:arch|cpu)=(\S+)")
_EXTENSION = re.compile(r"(?<!\S)(-m(?:avx|sse4|fma|bmi|f16c|popcnt)\S*)")


def baseline_violations(cflags: str) -> list[str]:
    """Flags in ``cflags`` that raise the x86-64 baseline. Empty when the build is safe."""
    violations = [match.group(0) for match in _MARCH.finditer(cflags) if match.group(1) not in _ALLOWED_MARCH]
    violations += [match.group(1) for match in _EXTENSION.finditer(cflags)]
    return violations


def main() -> int:
    if platform.machine().lower() not in ("x86_64", "amd64"):
        print(f"baseline check skipped: not an x86-64 build ({platform.machine()})")
        return 0
    cflags = " ".join(
        str(sysconfig.get_config_var(name) or "") for name in ("CFLAGS", "CCSHARED", "PY_CFLAGS")
    )
    violations = baseline_violations(cflags)
    if violations:
        print(
            f"error: {sys.executable} was compiled for a newer CPU than baseline x86-64: "
            f"{', '.join(sorted(set(violations)))}.\n"
            "Its PyInstaller bundle would crash with SIGILL on older CPUs. Build the release "
            "with a baseline Python (uv python install 3.11, then `uv python find --managed-python 3.11`).",
            file=sys.stderr,
        )
        return 1
    print(f"baseline check ok: {sys.executable} targets generic x86-64")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

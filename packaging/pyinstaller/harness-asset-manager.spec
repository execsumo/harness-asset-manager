# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

REPO_ROOT = Path(SPECPATH).resolve().parents[1]
datas = [
    (str(REPO_ROOT / "frontend" / "dist"), "frontend_dist"),
    (str(REPO_ROOT / "harness_asset_manager" / "VERSION"), "harness_asset_manager"),
] + collect_data_files("certifi")
hiddenimports = sorted(set(
    collect_submodules("uvicorn")
    + collect_submodules("fastapi")
    + collect_submodules("starlette")
    + collect_submodules("certifi")
))

a = Analysis(
    [str(REPO_ROOT / "harness_asset_manager" / "__main__.py")],
    pathex=[str(REPO_ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
# libgcc_s comes from the build host. The GitHub Ubuntu runner's copy carries AVX2/BMI2 code that
# runs at start-up, so the bundle died with SIGILL on older CPUs (0.7.8, Xeon E5-2680 v2). Every
# glibc system ships libgcc_s.so.1, so the bundle uses the target's own copy instead.
a.binaries = [entry for entry in a.binaries if not Path(entry[0]).name.startswith("libgcc_s")]
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    name="harness-asset-manager",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    exclude_binaries=True,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="harness-asset-manager",
)

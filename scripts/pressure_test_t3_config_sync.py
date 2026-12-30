#!/usr/bin/env python3
"""Pressure test for T3 Code config sync between two devices, over the HTTP API.

Two fake machines change, publish and restore T3 preferences at random, and a
hand-off of ``manifest.json`` stands in for git or Syncthing. After every round the
devices must agree, and nothing device-local or secret may have moved.
"""

from __future__ import annotations

import json
import os
import random
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

VENV_PYTHON = REPO_ROOT / ".venv" / "bin" / "python3"
if VENV_PYTHON.exists() and Path(sys.prefix) != VENV_PYTHON.parent.parent:
    os.execv(str(VENV_PYTHON), [str(VENV_PYTHON), *sys.argv])

from tests.support.app_harness import AppTestHarness

ROUNDS = 150
PORTABLE = ("defaultAutoPull", "threadGroupsEnabled", "workflowsEnabled", "keybindingPreset", "newThreadMode")
SECRET = "pressure-test-secret-value"


class Device:
    def __init__(self, app: AppTestHarness, name: str) -> None:
        self.app = app
        self.name = name
        self.settings = app.spec.home / ".t3" / "userdata" / "settings.json"
        self.keybindings = self.settings.with_name("keybindings.json")
        self.write({"environmentName": name, "worktreesDirectory": f"/work/{name}"})

    def read(self) -> dict:
        return json.loads(self.settings.read_text(encoding="utf-8"))

    def write(self, data: dict) -> None:
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        self.settings.write_text(json.dumps(data), encoding="utf-8")

    def row(self) -> dict:
        return self.app.get_json("/api/configs/")["t3"]

    def manifest(self) -> Path:
        return self.app.container.configs_queries.service.store.path

    def shared_view(self) -> tuple[dict, object]:
        data = self.read()
        keys = None
        if self.keybindings.is_file():
            keys = json.loads(self.keybindings.read_text(encoding="utf-8"))
        return {k: data[k] for k in PORTABLE if k in data}, keys


def hand_over(source: Device, target: Device) -> None:
    target.manifest().parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(source.manifest(), target.manifest())


def change(device: Device, rng: random.Random) -> None:
    data = device.read()
    key = rng.choice(PORTABLE)
    if key in data and rng.random() < 0.3:
        del data[key]  # reset to default
    else:
        data[key] = rng.choice([True, False, "a", "b", 3])
    if rng.random() < 0.15:
        data["providerInstances"] = {
            "claude": {"environment": [{"name": "ANTHROPIC_AUTH_TOKEN", "value": SECRET, "sensitive": False}]}
        }
    device.write(data)
    if rng.random() < 0.2:
        bindings = [{"key": f"mod+{rng.choice('jkl')}", "command": "terminal.toggle"}]
        device.keybindings.write_text(json.dumps(bindings), encoding="utf-8")


def run_pressure_test() -> None:
    rng = random.Random(7)
    with AppTestHarness() as app_a, AppTestHarness() as app_b:
        a, b = Device(app_a, "a"), Device(app_b, "b")
        change(a, rng)
        a.app.post_json("/api/configs/t3/enable")
        hand_over(a, b)
        b.app.post_json("/api/configs/t3/restore")

        for number in range(ROUNDS):
            source, target = (a, b) if rng.random() < 0.5 else (b, a)
            for _ in range(rng.randint(1, 3)):
                change(source, rng)
            local_only = {k: v for k, v in target.read().items() if k not in PORTABLE}
            bulk = rng.random() < 0.5 and source.row()["direction"] == "outgoing"
            source.app.post_json("/api/configs/capture?explicit=true" + ("" if bulk else "&harness=t3"))
            hand_over(source, target)
            assert SECRET not in source.manifest().read_text(encoding="utf-8"), f"round {number}: secret synced"

            if source.shared_view() != target.shared_view():
                assert target.row()["direction"] == "incoming", f"round {number}: {target.row()['direction']}"
                # A bulk capture on the stale device must not revert the incoming change.
                before = target.manifest().read_text(encoding="utf-8")
                target.app.post_json("/api/configs/capture?explicit=true")
                assert target.manifest().read_text(encoding="utf-8") == before, f"round {number}: reverted"
            target.app.post_json("/api/configs/t3/restore")
            target.app.post_json("/api/configs/t3/restore")

            assert source.shared_view() == target.shared_view(), (
                f"round {number}: {source.shared_view()} != {target.shared_view()}"
            )
            after = {k: v for k, v in target.read().items() if k not in PORTABLE}
            assert after == local_only, f"round {number}: device-local keys moved"
            assert target.row()["driftState"] == "—", f"round {number}: still drifted"
        print(f"✓ {ROUNDS} publish/restore rounds converged")

        paths = ["/api/configs/capture?explicit=true&harness=t3", "/api/configs/t3/restore"] * 40
        with ThreadPoolExecutor(max_workers=16) as pool:
            list(pool.map(a.app.post_json, paths))
        a.read()
        assert a.row()["driftState"] == "—"
        assert SECRET not in a.manifest().read_text(encoding="utf-8")
        print(f"✓ {len(paths)} concurrent capture/restore requests left consistent files")


if __name__ == "__main__":
    run_pressure_test()
    print("PASS")

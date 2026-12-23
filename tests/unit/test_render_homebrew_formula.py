from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.render_homebrew_formula import main

URLS = {
    "darwin-arm64": "https://example.test/ham-darwin-arm64.tar.gz",
    "darwin-x64": "https://example.test/ham-darwin-x64.tar.gz",
    "linux-x64": "https://example.test/ham-linux-x64.tar.gz",
    "linux-arm64": "https://example.test/ham-linux-arm64.tar.gz",
}


def render(version: str = "1.2.3") -> str:
    argv = ["--version", version]
    for target, url in URLS.items():
        argv.extend([f"--{target}-url", url, f"--{target}-sha256", f"{target}-sha"])
    with TemporaryDirectory() as tmp:
        output = Path(tmp) / "harness-asset-manager.rb"
        argv.extend(["--output", str(output)])
        assert main(argv) == 0
        return output.read_text(encoding="utf-8")


class RenderHomebrewFormulaTests(unittest.TestCase):
    def test_renders_each_os_and_arch_with_its_own_artifact(self) -> None:
        content = render()

        self.assertNotIn("__", content)
        for target, url in URLS.items():
            self.assertEqual(content.count(url), 1, target)
            self.assertIn(f'sha256 "{target}-sha"', content)

    def test_darwin_artifacts_stay_in_the_macos_blocks(self) -> None:
        content = render()

        macos_block = content[content.index("on_macos do") : content.index("on_linux do")]
        linux_block = content[content.index("on_linux do") : content.index("def install")]
        self.assertIn(URLS["darwin-arm64"], macos_block)
        self.assertIn(URLS["darwin-x64"], macos_block)
        self.assertNotIn("linux", macos_block)
        self.assertIn(URLS["linux-x64"], linux_block)
        self.assertIn(URLS["linux-arm64"], linux_block)
        self.assertNotIn("darwin", linux_block)

    def test_keeps_formula_name_aliases_and_test_block(self) -> None:
        content = render()

        self.assertTrue(content.startswith("class HarnessAssetManager < Formula"))
        self.assertIn('bin.install_symlink libexec/"harness-asset-manager" => "ham"', content)
        self.assertIn('bin.install_symlink libexec/"harness-asset-manager" => "harnessam"', content)
        self.assertIn('assert_match "1.2.3", output', content)


if __name__ == "__main__":
    unittest.main()

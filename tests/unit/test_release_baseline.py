from __future__ import annotations

import unittest

from scripts.check_release_baseline import baseline_violations


class ReleaseBaselineTests(unittest.TestCase):
    def test_flags_that_raise_the_cpu_baseline_are_reported(self) -> None:
        # The CFLAGS of the Python 3.11 that crashed 0.7.x bundles on AVX-only CPUs.
        self.assertEqual(
            baseline_violations("-mtune=generic -march=x86-64-v3 -g -O3"),
            ["-march=x86-64-v3"],
        )
        self.assertEqual(baseline_violations("-O2 -mavx2 -fPIC"), ["-mavx2"])
        self.assertEqual(baseline_violations("-march=native"), ["-march=native"])

    def test_generic_x86_64_builds_are_allowed(self) -> None:
        self.assertEqual(baseline_violations("-O2 -march=x86-64 -mtune=generic"), [])
        self.assertEqual(baseline_violations("-O2 -fPIC -march=x86-64-v1"), [])
        self.assertEqual(baseline_violations(""), [])

    def test_flags_inside_other_words_are_not_matched(self) -> None:
        # A word such as "-Wmarch=..." or a path must not trip the check.
        self.assertEqual(baseline_violations("-DFOO=-march=x86-64-v3-not-a-flag"), [])


if __name__ == "__main__":
    unittest.main()

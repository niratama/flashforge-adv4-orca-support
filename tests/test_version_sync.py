"""Ensure version strings stay synchronized across all project files."""

from __future__ import annotations

from pathlib import Path
import shutil
import tempfile
import unittest

from scripts.bump_version import VERSION_TARGETS, bump_versions, read_versions, repo_root


class TestVersionSync(unittest.TestCase):
    def test_all_tracked_versions_match(self) -> None:
        versions = read_versions()
        self.assertEqual(len(versions), len(VERSION_TARGETS))
        unique = set(versions.values())
        self.assertEqual(
            len(unique),
            1,
            f"Version mismatch across project files: {versions}",
        )

    def test_bump_versions_updates_all_targets_in_temp_copy(self) -> None:
        src_root = repo_root()
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            for target in VERSION_TARGETS:
                dst = tmp_root / target.rel_path
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_root / target.rel_path, dst)

            bump_versions("9.8.7", root=tmp_root)
            updated = read_versions(root=tmp_root)
            self.assertEqual(set(updated.values()), {"9.8.7"})

            with self.assertRaises(ValueError):
                bump_versions("not-a-version", root=tmp_root)


if __name__ == "__main__":
    unittest.main()

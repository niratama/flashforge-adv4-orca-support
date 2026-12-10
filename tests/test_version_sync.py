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
            with self.assertRaises(ValueError):
                bump_versions("1.2.3-alpha+001", root=tmp_root)

    def test_temperature_bounds_match_between_root_and_ha_addon(self) -> None:
        import sys

        from bridge_services import TEMP_MAX_C as svc_max, TEMP_MIN_C as svc_min
        from flashforge_client import TEMP_MAX_C as root_max, TEMP_MIN_C as root_min

        self.assertEqual((svc_min, svc_max), (root_min, root_max))

        addon_root = str(repo_root() / "ha_addon" / "adventurer4_bridge")
        sys.path.insert(0, addon_root)
        try:
            from proxy.core.protocol import TEMP_MAX_C as ha_max, TEMP_MIN_C as ha_min

            self.assertEqual((ha_min, ha_max), (root_min, root_max))
        finally:
            if sys.path and sys.path[0] == addon_root:
                sys.path.pop(0)


if __name__ == "__main__":
    unittest.main()

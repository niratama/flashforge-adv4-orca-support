#!/usr/bin/env python3
"""Synchronize and verify version strings across the repository.

Usage:
    python3 scripts/bump_version.py --check
    python3 scripts/bump_version.py 0.4.1
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import re
import sys

SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")


@dataclass(frozen=True)
class VersionTarget:
    rel_path: str
    pattern: re.Pattern[str]
    template: str


VERSION_TARGETS: tuple[VersionTarget, ...] = (
    VersionTarget(
        rel_path="pyproject.toml",
        pattern=re.compile(r'^(version\s*=\s*")([^"]+)(")', re.MULTILINE),
        template=r"\g<1>{version}\g<3>",
    ),
    VersionTarget(
        rel_path="orca_plugin/orca-plugin.json",
        pattern=re.compile(r'^(\s*"version"\s*:\s*")([^"]+)(")', re.MULTILINE),
        template=r"\g<1>{version}\g<3>",
    ),
    VersionTarget(
        rel_path="orca_plugin/plugin.py",
        pattern=re.compile(r'^(#\s*version\s*=\s*")([^"]+)(")', re.MULTILINE),
        template=r"\g<1>{version}\g<3>",
    ),
    VersionTarget(
        rel_path="orca_plugin/printer_agent.py",
        pattern=re.compile(r'^(AGENT_VERSION\s*=\s*")([^"]+)(")', re.MULTILINE),
        template=r"\g<1>{version}\g<3>",
    ),
    VersionTarget(
        rel_path="ha_addon/adventurer4_bridge/pyproject.toml",
        pattern=re.compile(r'^(version\s*=\s*")([^"]+)(")', re.MULTILINE),
        template=r"\g<1>{version}\g<3>",
    ),
    VersionTarget(
        rel_path="ha_addon/adventurer4_bridge/config.yaml",
        pattern=re.compile(r'^(version:\s*")([^"]+)(")', re.MULTILINE),
        template=r"\g<1>{version}\g<3>",
    ),
    VersionTarget(
        rel_path="ha_addon/adventurer4_bridge/proxy/main.py",
        pattern=re.compile(r'^(\s*version=")([^"]+)(")', re.MULTILINE),
        template=r"\g<1>{version}\g<3>",
    ),
)


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def read_versions(root: Path | None = None) -> dict[str, str]:
    base = root or repo_root()
    found: dict[str, str] = {}
    for target in VERSION_TARGETS:
        path = base / target.rel_path
        text = path.read_text(encoding="utf-8")
        matches = list(target.pattern.finditer(text))
        if len(matches) != 1:
            raise ValueError(
                f"Expected exactly 1 version match in {target.rel_path}, found {len(matches)}"
            )
        found[target.rel_path] = matches[0].group(2)
    return found


def bump_versions(new_version: str, root: Path | None = None) -> dict[str, str]:
    if not SEMVER_RE.match(new_version):
        raise ValueError(f"Invalid version string: {new_version!r} (expected X.Y.Z)")
    base = root or repo_root()
    updated: dict[str, str] = {}
    for target in VERSION_TARGETS:
        path = base / target.rel_path
        text = path.read_text(encoding="utf-8")
        matches = list(target.pattern.finditer(text))
        if len(matches) != 1:
            raise ValueError(
                f"Expected exactly 1 version match in {target.rel_path}, found {len(matches)}"
            )
        replacement = target.template.format(version=new_version)
        new_text, count = target.pattern.subn(replacement, text, count=1)
        if count != 1:
            raise RuntimeError(f"Failed to update version in {target.rel_path}")
        if new_text != text:
            path.write_text(new_text, encoding="utf-8")
        updated[target.rel_path] = new_version
    return updated


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Synchronize or verify version strings across all project files."
    )
    parser.add_argument(
        "version",
        nargs="?",
        help="New version to write (e.g. 0.4.1). Omit when using --check.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify all tracked files share the same version string.",
    )
    args = parser.parse_args(argv)

    if args.check:
        versions = read_versions()
        unique = set(versions.values())
        if len(unique) != 1:
            print("Version mismatch detected:", file=sys.stderr)
            for rel, ver in versions.items():
                print(f"  {rel}: {ver}", file=sys.stderr)
            return 1
        print(f"All {len(versions)} files match version {next(iter(unique))}")
        return 0

    if not args.version:
        parser.error("Provide a version (e.g. 0.4.1) or use --check")

    try:
        bump_versions(args.version)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    versions = read_versions()
    print(f"Updated {len(versions)} files to version {args.version}:")
    for rel in versions:
        print(f"  {rel}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

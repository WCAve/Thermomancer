"""Work out the release for the current commit, for the Release workflow.

Reads the version from manifest.json, checks that pyproject.toml has the same
one, and writes that version's CHANGELOG section to a notes file. Fails when
the versions differ or the CHANGELOG has no section for the version, so a
release is never published with the wrong number or without notes.

Usage: python release_info.py <notes-file>
Prints the version on stdout.
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "custom_components" / "thermomancer" / "manifest.json"
PYPROJECT = ROOT / "pyproject.toml"
CHANGELOG = ROOT / "CHANGELOG.md"


def changelog_section(text: str, version: str) -> str:
    """Return the body of the `## [version]` section, without its heading."""
    heading = re.compile(rf"^## \[{re.escape(version)}\](?:\s|$)")
    lines: list[str] = []
    inside = False
    for line in text.splitlines():
        if line.startswith("## "):
            if inside:
                break
            inside = bool(heading.match(line))
            continue
        if inside:
            lines.append(line)
    return "\n".join(lines).strip()


def main(notes_path: str) -> int:
    version = json.loads(MANIFEST.read_text())["version"]
    project = tomllib.loads(PYPROJECT.read_text())["project"]["version"]
    if project != version:
        print(
            f"manifest.json has {version} but pyproject.toml has {project}",
            file=sys.stderr,
        )
        return 1
    notes = changelog_section(CHANGELOG.read_text(), version)
    if not notes:
        print(f"CHANGELOG.md has no section for {version}", file=sys.stderr)
        return 1
    Path(notes_path).write_text(notes + "\n")
    print(version)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))

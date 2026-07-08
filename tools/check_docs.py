"""Structural check for the docs skeleton.

Run: py -3 tools/check_docs.py
Exits non-zero if the skeleton has drifted. Stdlib only.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

REQUIRED_FILES = [
    "AGENTS.md",
    "CLAUDE.md",
    "docs/doc_index.md",
    "docs/status/active_work.md",
    "tools/check_docs.py",
]

REQUIRED_AGENTS_SECTIONS = [
    "## Working in this repo",
    "Change gate",
]

REGISTRY_ENTRY = re.compile(r"^- \d{4}-\d{2}-\d{2} \| \S+ \| .+")


def check_required_files(errors: list[str]) -> None:
    for rel in REQUIRED_FILES:
        if not (REPO / rel).is_file():
            errors.append(f"missing required file: {rel}")


def check_index_covers_docs(errors: list[str]) -> None:
    index_path = REPO / "docs" / "doc_index.md"
    if not index_path.is_file():
        return
    index_text = index_path.read_text(encoding="utf-8")
    for doc in sorted((REPO / "docs").rglob("*.md")):
        rel = doc.relative_to(REPO).as_posix()
        if rel not in index_text:
            errors.append(f"doc not listed in docs/doc_index.md: {rel}")


def check_agents_sections(errors: list[str]) -> None:
    agents_path = REPO / "AGENTS.md"
    if not agents_path.is_file():
        return
    text = agents_path.read_text(encoding="utf-8")
    for needle in REQUIRED_AGENTS_SECTIONS:
        if needle not in text:
            errors.append(f"AGENTS.md missing expected section/text: {needle!r}")


def check_registry_format(errors: list[str]) -> None:
    registry_path = REPO / "docs" / "status" / "active_work.md"
    if not registry_path.is_file():
        return
    lines = registry_path.read_text(encoding="utf-8").splitlines()
    in_flight = False
    for lineno, line in enumerate(lines, start=1):
        if line.startswith("## "):
            in_flight = line.strip() == "## In flight"
            continue
        if in_flight and line.startswith("- ") and not REGISTRY_ENTRY.match(line):
            errors.append(
                f"active_work.md line {lineno} malformed "
                f"(want '- YYYY-MM-DD | owner | description'): {line.strip()}"
            )


def main() -> int:
    errors: list[str] = []
    check_required_files(errors)
    check_index_covers_docs(errors)
    check_agents_sections(errors)
    check_registry_format(errors)
    if errors:
        for err in errors:
            print(f"FAIL: {err}")
        return 1
    print("docs skeleton OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())

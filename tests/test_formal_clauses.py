"""Verify Lean single-source workflow export and formal clause alignment."""

from __future__ import annotations

import re
import subprocess
import sys
import unittest
from pathlib import Path

from shiftboss.hooks import context_refresh


REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_DOC = REPO_ROOT / "src" / "shiftboss" / "docs" / "README.md"
OPERATIONS_DOC = REPO_ROOT / "src" / "shiftboss" / "docs" / "OPERATIONS.md"
FORMAL_DIR = REPO_ROOT / "tools" / "formal"
RULES_LEAN = FORMAL_DIR / "Rules.lean"
DEPENDENCY_SEARCH_LEAN = FORMAL_DIR / "DependencySearch.lean"
EXPORT_SCRIPT = FORMAL_DIR / "export_markdown.py"

HEADING_RE = re.compile(r"^#{2,4}\s+([0-9]+(?:\.[0-9]+[a-z]?)?)\b")
ITEM_RE = re.compile(r"^([0-9]+)\.\s+(.*)$")
CLAUSE_RE = re.compile(r"^/-!\s*@clause\s+([^\s|]+)(?:\s*\|\s*(.+?))?\s*$")


def parse_workflow_sections(markdown: str) -> dict[str, list[tuple[str, str]]]:
    sections: dict[str, list[tuple[str, str]]] = {}
    current: str | None = None
    for raw_line in markdown.splitlines():
        line = raw_line.rstrip()
        heading = HEADING_RE.match(line)
        if heading:
            current = heading.group(1)
            sections.setdefault(current, [])
            continue
        if current is None:
            continue
        item = ITEM_RE.match(line)
        if item:
            sections[current].append((item.group(1), line))
    return sections


def parse_clause_markers(lean_source: str) -> list[tuple[int, str, str | None]]:
    markers: list[tuple[int, str, str | None]] = []
    for lineno, raw_line in enumerate(lean_source.splitlines(), 1):
        match = CLAUSE_RE.match(raw_line.rstrip())
        if match:
            markers.append((lineno, match.group(1), match.group(2)))
    return markers


class FormalWorkflowSingleSourceTests(unittest.TestCase):
    def test_exported_workflow_readme_matches_rules_lean(self) -> None:
        result = subprocess.run(
            [sys.executable, "-B", str(EXPORT_SCRIPT), "--check"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            result.returncode,
            0,
            f"export_markdown.py --check failed:\n{result.stdout}\n{result.stderr}",
        )

    def test_operational_sections_live_outside_rules_lean(self) -> None:
        workflow_sections = parse_workflow_sections(WORKFLOW_DOC.read_text(encoding="utf-8"))
        operations_sections = parse_workflow_sections(OPERATIONS_DOC.read_text(encoding="utf-8"))

        for section_id in ("0", "6", "7"):
            self.assertNotIn(
                section_id,
                workflow_sections,
                f"Section {section_id} should live in OPERATIONS.md rather than Rules.lean",
            )
            self.assertIn(
                section_id,
                operations_sections,
                f"Section {section_id} missing from OPERATIONS.md",
            )

        for section_id in ("1", "2", "3", "4", "5"):
            self.assertIn(
                section_id,
                workflow_sections,
                f"Core workflow section {section_id} missing from README.md",
            )

    def test_context_refresh_workflow_sections_exist_in_exported_readme(self) -> None:
        readme_text = WORKFLOW_DOC.read_text(encoding="utf-8")
        for number in context_refresh.WORKFLOW_SECTIONS:
            self.assertIsNotNone(
                context_refresh.section(readme_text, number),
                f"context_refresh expects section {number} in shiftboss/README.md",
            )

    def test_clause_markers_match_exported_workflow_readme(self) -> None:
        sections = parse_workflow_sections(WORKFLOW_DOC.read_text(encoding="utf-8"))
        markers = parse_clause_markers(RULES_LEAN.read_text(encoding="utf-8"))
        self.assertGreater(len(markers), 0, "Rules.lean should declare @clause anchors")

        for lineno, ref, prefix in markers:
            if ref in sections:
                self.assertIsNone(
                    prefix,
                    f"Rules.lean:{lineno}: section reference {ref!r} should not specify item prefix",
                )
                continue

            parts = ref.rsplit(".", 1)
            self.assertEqual(
                len(parts),
                2,
                f"Rules.lean:{lineno}: clause {ref!r} does not match any section in {WORKFLOW_DOC}",
            )
            section, item_num = parts
            self.assertIn(
                section,
                sections,
                f"Rules.lean:{lineno}: section {section!r} for @clause {ref} not found in {WORKFLOW_DOC}",
            )
            matching_items = [text for num, text in sections[section] if num == item_num]
            self.assertTrue(
                matching_items,
                f"Rules.lean:{lineno}: item {item_num} not found in section {section} of {WORKFLOW_DOC}",
            )
            if prefix is not None:
                self.assertTrue(
                    any(text.startswith(prefix) for text in matching_items),
                    f"Rules.lean:{lineno}: no item {item_num} in section {section} starts with {prefix!r}",
                )

    def test_formal_files_have_no_sorry_or_custom_axioms(self) -> None:
        for path in (RULES_LEAN, DEPENDENCY_SEARCH_LEAN):
            source = path.read_text(encoding="utf-8")
            self.assertIsNone(
                re.search(r"\bsorry\b", source),
                f"{path.name} must not contain sorry",
            )
            self.assertIsNone(
                re.search(r"^\s*axiom\s+", source, re.MULTILINE),
                f"{path.name} must not introduce custom axioms",
            )


if __name__ == "__main__":
    unittest.main()

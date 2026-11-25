#!/usr/bin/env python3
"""Copy the verbatim workflow rule blocks from Rules.lean into the packaged README view."""

import argparse
import re
from pathlib import Path


SOURCE = Path(__file__).resolve().with_name("Rules.lean")
VIEW = SOURCE.parents[2] / "src" / "shiftboss" / "docs" / "README.md"
BLOCK = re.compile(rb"^/-! @original [^\r\n]+\r?\n\r?\n(.*?)^-/\r?\n", re.MULTILINE | re.DOTALL)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare without writing")
    parser.add_argument("--output", type=Path, default=VIEW, help="Markdown view path")
    args = parser.parse_args()

    source = SOURCE.read_bytes()
    blocks = BLOCK.findall(source)
    openings = re.findall(rb"^/-! @original ", source, re.MULTILINE)
    if not blocks or len(blocks) != len(openings):
        parser.error("missing or incomplete @original document blocks in Rules.lean")
    markdown = b"".join(blocks)

    if args.check:
        if not args.output.is_file() or args.output.read_bytes() != markdown:
            parser.exit(1, f"{args.output}: generated Markdown differs from Rules.lean\n")
        return
    args.output.write_bytes(markdown)


if __name__ == "__main__":
    main()

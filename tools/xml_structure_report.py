"""Print what today's XML builder keeps of each module's steps and warnings.

    uv run python tools/xml_structure_report.py FILE.xml [FILE.xml ...]

Runs in memory on the files given: no store is read or written and no model
is called. Prints counts and a hash prefix of each file's name, never a file
name, an identifier or any document text.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

from doc_tools.utils.md_structure import StructureError
from doc_tools.utils.xml_structure_measure import OUTCOMES, measure

KINDS = ("step", "warning", "caution", "note")


def _line(tag: str, kind: str, held: int, row: dict) -> str:
    return (f"{tag}  {kind:<8} {held:>4} {row['own']:>4} {row['mistyped']:>9} "
            f"{row['folded']:>7} {row['lost']:>5} {row['empty']:>6}")


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    total = {kind: {"held": 0, **{key: 0 for key in OUTCOMES}} for kind in KINDS}
    refused = 0
    print("file      kind     held  own  mistyped  folded  lost  empty")
    for arg in argv:
        tag = hashlib.sha256(Path(arg).name.encode()).hexdigest()[:8]
        try:
            got = measure(Path(arg).read_bytes())
        except StructureError as exc:
            refused += 1
            print(f"{tag}  refused: {type(exc).__name__}")
            continue
        for kind in KINDS:
            row = got[kind]
            held = sum(row[key] for key in OUTCOMES)
            if not held:
                continue
            print(_line(tag, kind, held, row))
            for key in OUTCOMES:
                total[kind][key] += row[key]
            total[kind]["held"] += held
        if got["source"]["not_read_step"]:
            print(f"{tag}  fault-isolation steps not read: {got['source']['not_read_step']}")
    for kind in KINDS:
        print(_line("total   ", kind, total[kind]["held"], total[kind]))
    print(f"files: {len(argv)}, refused: {refused}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

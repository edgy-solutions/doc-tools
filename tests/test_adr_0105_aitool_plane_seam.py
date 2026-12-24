"""ADR-0105: the AITool binding plane travels as a unit.

Pins the set of ``doc_tools`` modules each of the plane's three files imports
(parsed with ``ast``, never imported). A new import widens the seam a splitter
must cut; the allowlist is meant to be edited deliberately, with the ADR.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PLANE_FILES = (
    "doc_tools/assets/aitool_linker.py",
    "doc_tools/assets/global_aitool_ingestion.py",
    "doc_tools/components/aitool_sensor.py",
)

ALLOWED = {
    "doc_tools/assets/aitool_linker.py": [
        "doc_tools.utils.collection_marker",
        "doc_tools.utils.dagster_resources",
        "doc_tools.utils.weaviate_client",
    ],
    "doc_tools/assets/global_aitool_ingestion.py": [
        "doc_tools.assets.aitool_linker",
    ],
    "doc_tools/components/aitool_sensor.py": [
        "doc_tools.assets.aitool_linker",
    ],
}


def collect_doc_tools_imports(source: str, rel_path: str) -> list[str]:
    """Sorted absolute names of every doc_tools module imported in ``source``."""
    package = rel_path.replace("\\", "/").rsplit("/", 1)[0].replace("/", ".")
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split(".")
                base = ".".join(parts[: len(parts) - (node.level - 1)])
                mod = f"{base}.{node.module}" if node.module else base
                if node.module:
                    names = [mod]
                else:
                    names = [f"{mod}.{a.name}" for a in node.names]
            else:
                names = [node.module or ""]
        else:
            continue
        for n in names:
            if n == "doc_tools" or n.startswith("doc_tools."):
                found.add(n)
    return sorted(found)


def test_allowlist_is_sorted_and_covers_the_three_files():
    assert sorted(ALLOWED) == sorted(PLANE_FILES)
    for mods in ALLOWED.values():
        assert mods == sorted(mods)


def test_plane_imports_match_the_pinned_allowlist():
    for rel in PLANE_FILES:
        src = (ROOT / rel).read_text(encoding="utf-8")
        assert collect_doc_tools_imports(src, rel) == ALLOWED[rel], rel


def test_collector_finds_absolute_and_relative_imports():
    src = (
        "import json\n"
        "import doc_tools.utils.plain\n"
        "from doc_tools.utils.extra import thing\n"
        "from ..utils.other import x\n"
        "from . import sibling\n"
    )
    got = collect_doc_tools_imports(src, "doc_tools/assets/fake.py")
    assert got == [
        "doc_tools.assets.sibling",
        "doc_tools.utils.extra",
        "doc_tools.utils.other",
        "doc_tools.utils.plain",
    ]

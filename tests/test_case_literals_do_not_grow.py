"""ADR-0177 ratchet: code may not compare against a case name more than it does today.

ADR-0177: "Code implements the mechanism; config names the case." A branch such
as ``if domain_type == "sustainment"`` is code naming a case: a new kind should
arrive as a registry row, not a branch. The ADR is a convention with no test.
This file is that test, as a ratchet: it does not demand the existing branches go
(several are being retired by the declared-passes work, ADR-0104), only that no
new one appears.

WHAT IS COUNTED. Every comparison (``==``, ``!=``, ``in``, ``not in``) in
``doc_tools/`` (the generated ``baml_client`` excluded) with a string literal,
or a tuple, list or set holding one, that is a CASE NAME: a ``KIND_MAPPING`` key
or a ``domain_type`` of one of its rows, read from the registry at test time, so a
new row is covered with no edit here. Each literal counts once per comparison. A
mixed collection counts its string elements (``k in ("pcn", None)`` counts
``pcn``). A ``match`` statement is a comparison too: each ``case "pcn":`` value
pattern counts once, including each arm of ``case "pcn" | "pdn":``.

WHAT IS NOT COUNTED. A case name the source builds rather than writes
(``"p" + "cn"``, an f-string, a name read from a variable or a constant defined
elsewhere), and a comparison through a method (``k.startswith("pcn")``,
``{"pcn": ...}.get(k)``). An AST census sees literals, not values; those forms
are left to review.

WHY PER LITERAL, NOT PER FILE. The declared-passes slices move this dispatch code
between modules. A per-file count would fail every such move; a package-wide
count per literal does not move when code does.

ONLY GROWTH FAILS. A count below its ceiling passes, so a PR that removes a
branch needs no edit here; lowering the ceiling afterwards is welcome, not
required. A literal over its ceiling fails with every site listed. If a new
comparison is right (rare: see the ADR's four tests), raise its ceiling in the
same PR and say why in the PR body.

Some counted sites are not a case at all: the word collides (``f.scope ==
"document"``, ``tag.lower() == "xml"``). They are in the ceilings as they stand;
a ratchet on a word, not on meaning, is the price of a check with no allow-list
to maintain.
"""
import ast
from pathlib import Path

from doc_tools.utils.content_kind import KIND_MAPPING

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "doc_tools"

# Measured at main 0b891421 (2026-12-24): 28 comparisons in 9 files.
# Re-measured at main d9d17b66 (2026-12-24): 31 in 9 files, every count
# at its ceiling.
CEILINGS = {
    "cad": 1,
    # 12 from #297 (2026-12-24): one more `f.scope == "document"` in
    # manufacturing_overlay, an overlay field scope and not a case.
    "document": 12,
    "maintenance": 1,
    "manufacturing": 2,
    "pcn": 2,
    "pdf": 1,
    "pdn": 2,
    "playbook": 2,
    "sustainment": 4,
    "training": 3,
    "xml": 1,
}


def case_names():
    keys = set(KIND_MAPPING)
    domains = {row.domain_type for row in KIND_MAPPING.values() if row.domain_type}
    return keys | domains


def _literals(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return [e.value for e in node.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return []


def sites(source, names):
    """(lineno, literal) for each case literal in each comparison of ``source``."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.MatchValue):
            found += [(node.lineno, name) for name in _literals(node.value) if name in names]
            continue
        if not isinstance(node, ast.Compare):
            continue
        if not all(isinstance(op, (ast.Eq, ast.NotEq, ast.In, ast.NotIn)) for op in node.ops):
            continue
        literals = {s for side in (node.left, *node.comparators) for s in _literals(side)}
        found += [(node.lineno, name) for name in sorted(literals & names)]
    return found


def census():
    names = case_names()
    by_literal = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        if "baml_client" in path.relative_to(PACKAGE).parts:
            continue
        rel = path.relative_to(ROOT).as_posix()
        for lineno, name in sites(path.read_text(encoding="utf-8"), names):
            by_literal.setdefault(name, []).append(f"{rel}:{lineno}")
    return by_literal


def test_no_case_name_is_compared_against_more_often_than_its_ceiling():
    over = {name: found for name, found in census().items()
            if len(found) > CEILINGS.get(name, 0)}
    assert over == {}, (
        "ADR-0177: new code compares against a case name. Make it a registry row "
        "or a declared pass instead, or raise the ceiling with a reason. Over: "
        + "; ".join(f"{n} {len(f)} > {CEILINGS.get(n, 0)} at {', '.join(f)}"
                    for n, f in sorted(over.items())))


def test_every_ceiling_names_a_case_the_registry_still_has():
    # A ceiling for a name that is no longer a case would count nothing for ever.
    assert set(CEILINGS) <= case_names()


def test_the_census_sees_the_known_sites():
    # Not vacuous: the walk reaches the package and counts what is there today.
    found = census()
    assert any(s.startswith("doc_tools/utils/sustainment_normalize.py:") for s in found["pcn"])
    assert sum(map(len, found.values())) > 0


def test_the_walker_counts_each_comparison_form_once_per_literal():
    names = {"pcn", "pdn", "training"}
    src = (
        'a = kind == "pcn"\n'
        'b = "training" != domain\n'
        'c = kind in ("pcn", "pdn")\n'
        'd = kind not in ["training"]\n'
        'e = kind == "other"\n'
        'f = x < "pcn"\n'
        'g = "pcn" == kind == "pcn"\n'
    )
    assert sites(src, names) == [(1, "pcn"), (2, "training"), (3, "pcn"), (3, "pdn"),
                                 (4, "training"), (7, "pcn")]


def test_the_walker_counts_a_mixed_collection_and_a_match_case():
    names = {"pcn", "pdn", "training"}
    src = (
        'a = kind in ("pcn", None)\n'
        'b = kind not in [0, "training", "other"]\n'
        'match kind:\n'
        '    case "pdn":\n'
        '        pass\n'
        '    case "pcn" | "training":\n'
        '        pass\n'
        '    case "other":\n'
        '        pass\n'
    )
    assert sorted(sites(src, names)) == [(1, "pcn"), (2, "training"), (4, "pdn"),
                                         (6, "pcn"), (6, "training")]


def test_the_walker_does_not_count_a_built_name_or_a_method_call():
    # The named limit, pinned so that a change to it is a deliberate one.
    names = {"pcn"}
    src = (
        'a = kind == "p" + "cn"\n'
        'b = kind == f"{p}cn"\n'
        'c = kind.startswith("pcn")\n'
    )
    assert sites(src, names) == []

"""ADR-0212, repo-wide: every dynamic Cypher site is found, and every name it
interpolates is accounted for.

ADR-0212 says Cypher may be built as a string only to carry a *label or
identifier* (Neo4j cannot parameterise those) and that every value is a
``$parameter``.  Until this file the rule was tested for one fragment
(``tests/test_provenance_invariant.py``).  This test parses every ``.py`` under
``doc_tools/`` (not ``baml_client/``, not tests) with ``ast`` and finds every
DYNAMIC CYPHER SITE, then holds an explicit table of what each one interpolates
and why that is bounded.

What is a site
--------------
A dynamic site is a string built at runtime from a literal plus something that
is not a literal, in one of four forms:

* ``fstring``  -- an ``ast.JoinedStr`` with at least one interpolation;
* ``format``   -- ``"...".format(...)``;
* ``percent``  -- ``"..." % operand``;
* ``concat``   -- a ``+`` chain with a string-literal operand and a non-literal one.

It is a CYPHER site when its literal text (the constant parts, interpolations
removed) passes ``is_cypher``:

1. it contains an upper-case Cypher keyword as a whole word -- MATCH, MERGE,
   CREATE, SET, DELETE, DETACH, UNWIND, WHERE, RETURN, CALL, WITH, REMOVE.
   Case-sensitive on purpose: prose and log text say "match"; and
2. it also contains Cypher *syntax* -- a node pattern ``(x:``/``(x {``, a
   relationship ``)-[`` / ``]->(``, a ``$param``, ``SET x:``, or a literal that is
   nothing but a keyword (``f"SET {clause} "``) -- because a log
   line such as "Neo4j MERGE failed for domain" carries the keyword and none of
   the syntax; and
3. it contains none of the SPARQL / SQL markers SELECT, CONSTRUCT, ASK,
   DESCRIBE, PREFIX, GRAPH, INSERT, UPDATE, FROM, nor a ``?variable``.  Cypher
   uses none of these, SPARQL always uses at least one.  This is where the line
   is drawn: a SPARQL string is out of scope (its splice rules are the
   ``upload_to_jena`` IRI/literal checks, not ADR-0212), and a Cypher string
   that contained one of those words would be missed -- the synthetic tests
   below pin the behaviour so a change is deliberate.

What must be true of each interpolated expression
-------------------------------------------------
Bounded (a): a module constant, a value from a closed registry/enum, or a name
the same function validated first; or (b) a fragment built only from those.  A
document, request or model value must be a ``$parameter``.

``BOUNDED`` is the table, one entry per (file, enclosing qualname, expression
source) -- never a line number.  Its ``kind`` says how the reason is checked:

* ``constant``  -- mechanical: a module-level literal of that name exists;
* ``validated`` -- mechanical: the named validator is called in the same
  function on that name before the first site that uses it;
* ``reviewed``  -- justifiable only by reading; the count is part of the
  assertion message so the number is visible.

``KNOWN_UNBOUNDED`` lists sites judged NOT bounded.  They are reported, not
fixed here (this change touches no behaviour); the test pins the table's exact
contents so it can only shrink deliberately.
"""
from __future__ import annotations

import ast
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PKG = REPO / "doc_tools"

CYPHER_KEYWORDS = (
    "MATCH", "MERGE", "CREATE", "SET", "DELETE", "DETACH", "UNWIND",
    "WHERE", "RETURN", "CALL", "WITH", "REMOVE",
)
_KEYWORD = re.compile(r"\b(?:" + "|".join(CYPHER_KEYWORDS) + r")\b")
_CYPHER_SYNTAX = re.compile(
    r"\(\s*\w*\s*[:{]"          # node pattern: (n:  (:  (n {  ({
    r"|\)\s*-\s*\["             # )-[
    r"|\]\s*-\s*>?\s*\("        # ]->(  ]-(
    r"|\$[A-Za-z_]\w*"          # $param
    r"|\bSET\s+\w+\s*:"         # SET n:Label
    r"|^\s*(?:" + "|".join(CYPHER_KEYWORDS) + r")\s*$"  # bare leader: f"SET {x} "
)
_NOT_CYPHER = re.compile(
    r"\b(?:SELECT|CONSTRUCT|ASK|DESCRIBE|PREFIX|GRAPH|INSERT|UPDATE|FROM)\b|\?\w"
)


def is_cypher(literal: str) -> bool:
    return bool(
        _KEYWORD.search(literal)
        and _CYPHER_SYNTAX.search(literal)
        and not _NOT_CYPHER.search(literal)
    )


@dataclass(frozen=True)
class Site:
    form: str      # fstring | format | percent | concat
    file: str      # path relative to doc_tools/, posix
    func: str      # enclosing qualname, "<module>" at module level
    expr: str      # source of ONE interpolated expression
    line: int      # informational only; never part of a key

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.file, self.func, self.expr)


def _str_const(n: ast.AST) -> str | None:
    if isinstance(n, ast.Constant) and isinstance(n.value, str):
        return n.value
    return None


def _flatten_add(n: ast.AST) -> list[ast.AST]:
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
        return _flatten_add(n.left) + _flatten_add(n.right)
    return [n]


def _percent_operands(right: ast.AST) -> list[ast.AST]:
    if isinstance(right, ast.Tuple):
        return list(right.elts)
    if isinstance(right, ast.Dict):
        return [v for v in right.values if v is not None]
    return [right]


def _site_parts(node: ast.AST):
    """(form, literal_text, [interpolated expression nodes]) or None."""
    if isinstance(node, ast.JoinedStr):
        lit = "".join(
            v.value for v in node.values
            if isinstance(v, ast.Constant) and isinstance(v.value, str)
        )
        exprs = [v.value for v in node.values if isinstance(v, ast.FormattedValue)]
        return ("fstring", lit, exprs) if exprs else None
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
        and _str_const(node.func.value) is not None
    ):
        exprs = list(node.args) + [k.value for k in node.keywords]
        return ("format", _str_const(node.func.value), exprs) if exprs else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        lit = _str_const(node.left)
        if lit is not None:
            return ("percent", lit, _percent_operands(node.right))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        parts = _flatten_add(node)
        lits = [_str_const(p) for p in parts]
        dyn = [p for p, s in zip(parts, lits) if s is None]
        if dyn and any(s is not None for s in lits):
            return ("concat", "".join(s for s in lits if s is not None), dyn)
    return None


def find_sites(source: str, relpath: str) -> list[Site]:
    """Every dynamic Cypher site in ``source``, one Site per interpolated
    expression of each site."""
    tree = ast.parse(source)
    found: list[Site] = []

    def visit(node: ast.AST, stack: tuple[str, ...], in_concat: bool) -> None:
        for child in ast.iter_child_nodes(node):
            s = stack
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                s = stack + (child.name,)
            is_add = isinstance(child, ast.BinOp) and isinstance(child.op, ast.Add)
            # a ``+`` chain is ONE site, judged at its root only
            if not (is_add and in_concat):
                parts = _site_parts(child)
                if parts and is_cypher(parts[1]):
                    form, _lit, exprs = parts
                    for e in exprs:
                        found.append(
                            Site(form, relpath, ".".join(s) or "<module>",
                                 ast.unparse(e), getattr(child, "lineno", 0))
                        )
            visit(child, s, is_add)

    visit(tree, (), False)
    return found


def scan(root: Path) -> list[Site]:
    out: list[Site] = []
    for p in sorted(root.rglob("*.py")):
        rel = p.relative_to(root)
        if "baml_client" in rel.parts:
            continue
        out.extend(find_sites(p.read_text(encoding="utf-8"), rel.as_posix()))
    return out


def repo_sites() -> list[Site]:
    return scan(PKG)


# --------------------------------------------------------------------------- #
# The tables.  Key = (file under doc_tools/, enclosing qualname, expression
# source).  Never a line number: the key survives edits above the site.
# --------------------------------------------------------------------------- #
Key = tuple[str, str, str]


@dataclass(frozen=True)
class Entry:
    kind: str    # constant | config_field | validated | local_literal | reviewed
    arg: str     # the validator's name, for kind == "validated"
    reason: str  # one line: WHY this name is bounded


BOUNDED: dict[Key, Entry] = {
    ("assets/ontology_assets.py", "sync_jena_ontologies_to_neo4j", "UNIVERSAL_REFERENT_PROPERTY"):
        Entry("constant", "",
              "module constant: a string literal assigned at module level"),
    ("assets/playbook_ingestion.py", "plan_playbook", "label"):
        Entry("reviewed", "",
              "plugin.domain_label for a plugin built from KIND_MAPPING[\"playbook\"].domain_type, a registered row (a literal), not from the manifest"),
    ("assets/semantic_assets.py", "_apply_post_sync_domain_labels", "domain_label"):
        Entry("reviewed", "",
              "its only caller passes the literal \"MAINTENANCE\""),
    ("assets/semantic_assets.py", "_build_knowledge_graph_impl", "child_extra"):
        Entry("validated", "overlay_for",
              "derived from the closed GRAPH_OVERLAYS registry via overlay_for(), which rejects any name that is not a plain identifier"),
    ("assets/semantic_assets.py", "_build_knowledge_graph_impl", "child_label"):
        Entry("config_field", "",
              "a declared IngestionConfig label field with a literal default (ADR-0212 decision); local names are bound once from it or from a literal"),
    ("assets/semantic_assets.py", "_build_knowledge_graph_impl", "node_label"):
        Entry("config_field", "",
              "a declared IngestionConfig label field with a literal default (ADR-0212 decision); local names are bound once from it or from a literal"),
    ("assets/semantic_assets.py", "_build_knowledge_graph_impl", "overlay.edge"):
        Entry("validated", "overlay_for",
              "derived from the closed GRAPH_OVERLAYS registry via overlay_for(), which rejects any name that is not a plain identifier"),
    ("assets/semantic_assets.py", "_build_knowledge_graph_impl", "overlay.parent_label"):
        Entry("validated", "overlay_for",
              "derived from the closed GRAPH_OVERLAYS registry via overlay_for(), which rejects any name that is not a plain identifier"),
    ("assets/semantic_assets.py", "_build_knowledge_graph_impl", "overlay_edge"):
        Entry("validated", "overlay_for",
              "derived from the closed GRAPH_OVERLAYS registry via overlay_for(), which rejects any name that is not a plain identifier"),
    ("assets/semantic_assets.py", "_build_knowledge_graph_impl", "set_clause"):
        Entry("reviewed", "",
              "a literal SET list plus overlay.parent_label (overlay_for-validated) plus provenance_set_fragment(), whose parts are module constants (tests/test_provenance_invariant.py)"),
    ("assets/semantic_assets.py", "_count_doc_to_doc_links_globally", "union"):
        Entry("validated", "_cypher_rel_type",
              "relationship types from the DOC_TO_DOC_PREDICATES constant, each passed through _cypher_rel_type() (backtick-quotes, refuses a backtick)"),
    ("assets/semantic_assets.py", "_restore_inbound_cross_document_edges", "_cypher_rel_type(rel_type)"):
        Entry("validated", "_cypher_rel_type",
              "relationship types from the DOC_TO_DOC_PREDICATES constant, each passed through _cypher_rel_type() (backtick-quotes, refuses a backtick)"),
    ("passes/concepts.py", "apply_plan", "SOURCE"):
        Entry("constant", "",
              "module constant: a string literal assigned at module level"),
    ("passes/concepts.py", "apply_plan", "d"):
        Entry("validated", "_label",
              "bound from concepts._label(), which fullmatches ^[A-Za-z_][A-Za-z0-9_]*$ and raises otherwise"),
    ("passes/concepts.py", "apply_plan", "no_rels"):
        Entry("local_literal", "",
              "a literal Cypher predicate or the empty string, chosen by a boolean argument"),
    ("passes/concepts.py", "load_existing", "d"):
        Entry("validated", "_label",
              "bound from concepts._label(), which fullmatches ^[A-Za-z_][A-Za-z0-9_]*$ and raises otherwise"),
    ("passes/concepts.py", "load_records", "cl"):
        Entry("validated", "_label",
              "bound from concepts._label(), which fullmatches ^[A-Za-z_][A-Za-z0-9_]*$ and raises otherwise"),
    ("passes/concepts.py", "load_records", "d"):
        Entry("validated", "_label",
              "bound from concepts._label(), which fullmatches ^[A-Za-z_][A-Za-z0-9_]*$ and raises otherwise"),
    ("passes/concepts.py", "load_records", "sl"):
        Entry("validated", "_label",
              "bound from concepts._label(), which fullmatches ^[A-Za-z_][A-Za-z0-9_]*$ and raises otherwise"),
    ("plugins/compliance.py", "CompliancePlugin.to_graph_queries", "config.graph_child_label"):
        Entry("config_field", "",
              "a declared IngestionConfig label field with a literal default (ADR-0212 decision); local names are bound once from it or from a literal"),
    ("plugins/document.py", "DocumentPlugin.to_graph_queries", "child_label"):
        Entry("config_field", "",
              "a declared IngestionConfig label field with a literal default (ADR-0212 decision); local names are bound once from it or from a literal"),
    ("plugins/document.py", "DocumentPlugin.to_graph_queries", "parent_label"):
        Entry("config_field", "",
              "a declared IngestionConfig label field with a literal default (ADR-0212 decision); local names are bound once from it or from a literal"),
    ("plugins/maintenance.py", "MaintenancePlugin.to_graph_queries", "config.graph_child_label"):
        Entry("config_field", "",
              "a declared IngestionConfig label field with a literal default (ADR-0212 decision); local names are bound once from it or from a literal"),
    ("plugins/manufacturing.py", "ManufacturingPlugin.to_graph_queries", "config.graph_child_label"):
        Entry("config_field", "",
              "a declared IngestionConfig label field with a literal default (ADR-0212 decision); local names are bound once from it or from a literal"),
    ("plugins/sustainment.py", "SustainmentPlugin.to_graph_queries", "config.graph_node_label"):
        Entry("config_field", "",
              "a declared IngestionConfig label field with a literal default (ADR-0212 decision); local names are bound once from it or from a literal"),
    ("plugins/training.py", "TrainingPlugin.execute_pass2_rollup", "config.graph_child_label"):
        Entry("config_field", "",
              "a declared IngestionConfig label field with a literal default (ADR-0212 decision); local names are bound once from it or from a literal"),
    ("plugins/training.py", "TrainingPlugin.execute_pass2_rollup", "config.graph_node_label"):
        Entry("config_field", "",
              "a declared IngestionConfig label field with a literal default (ADR-0212 decision); local names are bound once from it or from a literal"),
    ("plugins/training.py", "TrainingPlugin.execute_pass2_rollup", "slide_edge"):
        Entry("validated", "overlay_for",
              "derived from the closed GRAPH_OVERLAYS registry via overlay_for(), which rejects any name that is not a plain identifier"),
    ("plugins/training.py", "TrainingPlugin.to_graph_queries", "config.graph_child_label"):
        Entry("config_field", "",
              "a declared IngestionConfig label field with a literal default (ADR-0212 decision); local names are bound once from it or from a literal"),
    ("plugins/training.py", "TrainingPlugin.to_graph_queries", "config.graph_node_label"):
        Entry("config_field", "",
              "a declared IngestionConfig label field with a literal default (ADR-0212 decision); local names are bound once from it or from a literal"),
    ("utils/concept_identity.py", "<module>", "CONCEPT_ID_CONSTRAINT"):
        Entry("constant", "",
              "module constant: a string literal assigned at module level"),
}

KNOWN_UNBOUNDED: dict[Key, str] = {
    ("assets/semantic_assets.py", "_build_knowledge_graph_impl", "domain_label"):
        "domain_label is domain_type upper-cased with spaces and hyphens turned to underscores; domain_type is a plugin constructor argument (registered kind row, else the manifest's declared domain); no allow-list or pattern check (ADR-0212 Consequences)",
    ("plugins/compliance.py", "CompliancePlugin.to_graph_queries", "self.domain_label"):
        "domain_label is domain_type upper-cased with spaces and hyphens turned to underscores; domain_type is a plugin constructor argument (registered kind row, else the manifest's declared domain); no allow-list or pattern check (ADR-0212 Consequences)",
    ("plugins/document.py", "DocumentPlugin.to_graph_queries", "self.domain_label"):
        "domain_label is domain_type upper-cased with spaces and hyphens turned to underscores; domain_type is a plugin constructor argument (registered kind row, else the manifest's declared domain); no allow-list or pattern check (ADR-0212 Consequences)",
    ("plugins/maintenance.py", "MaintenancePlugin.to_graph_queries", "self.domain_label"):
        "domain_label is domain_type upper-cased with spaces and hyphens turned to underscores; domain_type is a plugin constructor argument (registered kind row, else the manifest's declared domain); no allow-list or pattern check (ADR-0212 Consequences)",
    ("plugins/manufacturing.py", "ManufacturingPlugin.to_graph_queries", "dom"):
        "domain_label is domain_type upper-cased with spaces and hyphens turned to underscores; domain_type is a plugin constructor argument (registered kind row, else the manifest's declared domain); no allow-list or pattern check (ADR-0212 Consequences)",
    ("plugins/manufacturing.py", "ManufacturingPlugin.to_graph_queries", "set_clause"):
        "derived from an overlay field/node name loaded from the MANUFACTURING_OVERLAY_SPEC JSON (an operator-supplied deployment file); no validator is applied, so a name with a space, quote or brace reaches the query text. Not document data.",
    ("plugins/manufacturing_overlay.py", "render_object_blocks", "f.name"):
        "derived from an overlay field/node name loaded from the MANUFACTURING_OVERLAY_SPEC JSON (an operator-supplied deployment file); no validator is applied, so a name with a space, quote or brace reaches the query text. Not document data.",
    ("plugins/manufacturing_overlay.py", "render_object_blocks", "id_expr"):
        "derived from an overlay field/node name loaded from the MANUFACTURING_OVERLAY_SPEC JSON (an operator-supplied deployment file); no validator is applied, so a name with a space, quote or brace reaches the query text. Not document data.",
    ("plugins/manufacturing_overlay.py", "render_object_blocks", "on.label"):
        "derived from an overlay field/node name loaded from the MANUFACTURING_OVERLAY_SPEC JSON (an operator-supplied deployment file); no validator is applied, so a name with a space, quote or brace reaches the query text. Not document data.",
    ("plugins/manufacturing_overlay.py", "render_object_blocks", "on.rel_type"):
        "derived from an overlay field/node name loaded from the MANUFACTURING_OVERLAY_SPEC JSON (an operator-supplied deployment file); no validator is applied, so a name with a space, quote or brace reaches the query text. Not document data.",
    ("plugins/manufacturing_overlay.py", "render_object_blocks", "param"):
        "derived from an overlay field/node name loaded from the MANUFACTURING_OVERLAY_SPEC JSON (an operator-supplied deployment file); no validator is applied, so a name with a space, quote or brace reaches the query text. Not document data.",
    ("plugins/manufacturing_overlay.py", "render_object_blocks", "set_expr"):
        "derived from an overlay field/node name loaded from the MANUFACTURING_OVERLAY_SPEC JSON (an operator-supplied deployment file); no validator is applied, so a name with a space, quote or brace reaches the query text. Not document data.",
    ("plugins/manufacturing_overlay.py", "render_related_blocks", "id_param"):
        "derived from an overlay field/node name loaded from the MANUFACTURING_OVERLAY_SPEC JSON (an operator-supplied deployment file); no validator is applied, so a name with a space, quote or brace reaches the query text. Not document data.",
    ("plugins/manufacturing_overlay.py", "render_related_blocks", "param"):
        "derived from an overlay field/node name loaded from the MANUFACTURING_OVERLAY_SPEC JSON (an operator-supplied deployment file); no validator is applied, so a name with a space, quote or brace reaches the query text. Not document data.",
    ("plugins/manufacturing_overlay.py", "render_related_blocks", "r.id_prefix"):
        "derived from an overlay field/node name loaded from the MANUFACTURING_OVERLAY_SPEC JSON (an operator-supplied deployment file); no validator is applied, so a name with a space, quote or brace reaches the query text. Not document data.",
    ("plugins/manufacturing_overlay.py", "render_related_blocks", "r.label"):
        "derived from an overlay field/node name loaded from the MANUFACTURING_OVERLAY_SPEC JSON (an operator-supplied deployment file); no validator is applied, so a name with a space, quote or brace reaches the query text. Not document data.",
    ("plugins/manufacturing_overlay.py", "render_related_blocks", "r.rel_type"):
        "derived from an overlay field/node name loaded from the MANUFACTURING_OVERLAY_SPEC JSON (an operator-supplied deployment file); no validator is applied, so a name with a space, quote or brace reaches the query text. Not document data.",
    ("plugins/manufacturing_overlay.py", "render_related_blocks", "r.value_prop"):
        "derived from an overlay field/node name loaded from the MANUFACTURING_OVERLAY_SPEC JSON (an operator-supplied deployment file); no validator is applied, so a name with a space, quote or brace reaches the query text. Not document data.",
    ("plugins/manufacturing_overlay.py", "render_related_blocks", "val_param"):
        "derived from an overlay field/node name loaded from the MANUFACTURING_OVERLAY_SPEC JSON (an operator-supplied deployment file); no validator is applied, so a name with a space, quote or brace reaches the query text. Not document data.",
    ("plugins/playbook.py", "PlaybookPlugin.to_graph_queries", "label"):
        "domain_label is domain_type upper-cased with spaces and hyphens turned to underscores; domain_type is a plugin constructor argument (registered kind row, else the manifest's declared domain); no allow-list or pattern check (ADR-0212 Consequences)",
    ("plugins/sustainment.py", "SustainmentPlugin.to_graph_queries", "self.domain_label"):
        "domain_label is domain_type upper-cased with spaces and hyphens turned to underscores; domain_type is a plugin constructor argument (registered kind row, else the manifest's declared domain); no allow-list or pattern check (ADR-0212 Consequences)",
    ("plugins/training.py", "TrainingPlugin.execute_pass2_rollup", "self.domain_label"):
        "domain_label is domain_type upper-cased with spaces and hyphens turned to underscores; domain_type is a plugin constructor argument (registered kind row, else the manifest's declared domain); no allow-list or pattern check (ADR-0212 Consequences)",
    ("plugins/training.py", "TrainingPlugin.to_graph_queries", "label"):
        "domain_label is domain_type upper-cased with spaces and hyphens turned to underscores; domain_type is a plugin constructor argument (registered kind row, else the manifest's declared domain); no allow-list or pattern check (ADR-0212 Consequences)",
    ("plugins/training.py", "TrainingPlugin.to_graph_queries", "self.domain_label"):
        "domain_label is domain_type upper-cased with spaces and hyphens turned to underscores; domain_type is a plugin constructor argument (registered kind row, else the manifest's declared domain); no allow-list or pattern check (ADR-0212 Consequences)",
}

MECHANICAL = {"constant", "config_field", "validated", "local_literal"}

# The counts ADR-0212 quotes.  Changing a table means changing these on purpose.
BOUNDED_N, MECHANICAL_N, REVIEWED_N = 31, 28, 3
KNOWN_UNBOUNDED_N = 24
FORM_COUNTS = {"fstring": 149, "percent": 1}  # no .format or + site exists today


# --------------------------------------------------------------------------- #
# Mechanical verification of an entry's reason
# --------------------------------------------------------------------------- #
def _tree(relfile: str) -> ast.Module:
    return ast.parse((PKG / relfile).read_text(encoding="utf-8"))


def _function(tree: ast.Module, qualname: str) -> ast.AST:
    node: ast.AST = tree
    for part in qualname.split("."):
        node = next(
            n for n in ast.walk(node)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and n.name == part
        )
    return node


def _module_literals(tree: ast.Module) -> set[str]:
    out = set()
    for n in tree.body:
        if isinstance(n, ast.Assign) and _str_const(n.value) is not None:
            out.update(t.id for t in n.targets if isinstance(t, ast.Name))
        if isinstance(n, ast.AnnAssign) and n.value is not None and _str_const(n.value) is not None:
            if isinstance(n.target, ast.Name):
                out.add(n.target.id)
    return out


def _config_fields() -> set[str]:
    """Fields of IngestionConfig that carry a literal str default."""
    tree = _tree("config.py")
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "IngestionConfig")
    return {
        n.target.id for n in cls.body
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
        and n.value is not None and _str_const(n.value) is not None
    }


def _assignments(func: ast.AST, name: str) -> list[tuple[int, ast.AST]]:
    """(lineno, rhs) of every plain assignment to ``name`` inside ``func``;
    ``a, b = x, y`` is paired element-wise."""
    found = []
    for n in ast.walk(func):
        if not isinstance(n, ast.Assign):
            continue
        for tgt in n.targets:
            if isinstance(tgt, ast.Name) and tgt.id == name:
                found.append((n.lineno, n.value))
            elif (
                isinstance(tgt, ast.Tuple) and isinstance(n.value, ast.Tuple)
                and len(tgt.elts) == len(n.value.elts)
            ):
                for t, v in zip(tgt.elts, n.value.elts):
                    if isinstance(t, ast.Name) and t.id == name:
                        found.append((n.lineno, v))
    return found


def _calls(node: ast.AST, fname: str) -> bool:
    return any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == fname
        for n in ast.walk(node)
    )


def _validated(func: ast.AST, name: str, validator: str, before: int, depth: int = 3) -> bool:
    """``name`` is bound, before line ``before``, from a call to ``validator``,
    directly or through other local names that are."""
    rows = [(ln, rhs) for ln, rhs in _assignments(func, name) if ln < before]
    if not rows or depth == 0:
        return False
    for ln, rhs in rows:
        if _calls(rhs, validator):
            continue
        deps = {
            n.id for n in ast.walk(rhs)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
        } - {name}
        if not any(_validated(func, d, validator, ln, depth - 1) for d in deps):
            return False
    return True


def _config_bound(rhs: ast.AST, fields: set[str]) -> bool:
    if _str_const(rhs) is not None:
        return True
    if (
        isinstance(rhs, ast.Attribute) and isinstance(rhs.value, ast.Name)
        and rhs.value.id == "config" and rhs.attr in fields
    ):
        return True
    return (  # getattr(config, "<field>", "<literal>")
        isinstance(rhs, ast.Call) and isinstance(rhs.func, ast.Name) and rhs.func.id == "getattr"
        and len(rhs.args) == 3 and isinstance(rhs.args[0], ast.Name) and rhs.args[0].id == "config"
        and _str_const(rhs.args[1]) in fields and _str_const(rhs.args[2]) is not None
    )


def _literal_or_choice(rhs: ast.AST) -> bool:
    if _str_const(rhs) is not None:
        return True
    return isinstance(rhs, ast.IfExp) and _literal_or_choice(rhs.body) and _literal_or_choice(rhs.orelse)


def verify(key: Key, entry: Entry, first_line: int) -> str | None:
    """None when the entry's reason holds mechanically, else why not."""
    relfile, qual, expr = key
    tree = _tree(relfile)
    func = tree if qual == "<module>" else _function(tree, qual)
    if entry.kind == "constant":
        return None if expr in _module_literals(tree) else f"{expr} is not a module-level string literal in {relfile}"
    root = expr.split(".")[0].split("(")[0]
    if entry.kind == "config_field":
        fields = _config_fields()
        if _config_bound(ast.parse(expr, mode="eval").body, fields) and expr.startswith("config."):
            return None
        rows = _assignments(func, expr)
        ok = bool(rows) and all(_config_bound(r, fields) for _, r in rows)
        return None if ok else f"{expr} is not bound only from IngestionConfig label fields or literals in {qual}"
    if entry.kind == "validated":
        body = ast.parse(expr, mode="eval").body
        if isinstance(body, ast.Call) and isinstance(body.func, ast.Name) and body.func.id == entry.arg:
            return None
        ok = _validated(func, root, entry.arg, first_line)
        return None if ok else f"{root} is not bound from {entry.arg}() before its first use in {qual}"
    if entry.kind == "local_literal":
        rows = _assignments(func, expr)
        ok = bool(rows) and all(_literal_or_choice(r) for _, r in rows)
        return None if ok else f"{expr} is not assigned only string literals in {qual}"
    return f"unknown kind {entry.kind!r}"


# --------------------------------------------------------------------------- #
# The tests
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def sites() -> list[Site]:
    return repo_sites()


def _by_key(sites: list[Site]) -> dict[Key, list[Site]]:
    out: dict[Key, list[Site]] = {}
    for s in sites:
        out.setdefault(s.key, []).append(s)
    return out


def test_the_scan_sees_the_tree(sites):
    """Guard against a finder that silently finds nothing."""
    assert len(sites) > 100, f"only {len(sites)} dynamic Cypher interpolations found"
    assert {s.file for s in sites} >= {
        "assets/semantic_assets.py", "plugins/training.py", "passes/concepts.py"
    }


def test_every_dynamic_cypher_site_has_an_entry(sites):
    known = set(BOUNDED) | set(KNOWN_UNBOUNDED)
    missing = sorted(
        (k, v[0].line) for k, v in _by_key(sites).items() if k not in known
    )
    assert not missing, (
        "dynamic Cypher site(s) with no entry. Parameterise the value (a "
        "$param), or, if it is a label/identifier from a bounded source, add "
        "an entry to BOUNDED with a one-line reason (ADR-0212). Never "
        "interpolate a document, request or model value.\n"
        + "\n".join(f"  {k}  (line {ln})" for k, ln in missing)
    )


def test_no_entry_is_stale(sites):
    live = set(_by_key(sites))
    stale = sorted((set(BOUNDED) | set(KNOWN_UNBOUNDED)) - live)
    assert not stale, "entries matching no site in the tree (remove them):\n" + "\n".join(
        f"  {k}" for k in stale
    )


def test_a_site_is_in_exactly_one_table():
    both = sorted(set(BOUNDED) & set(KNOWN_UNBOUNDED))
    assert not both, f"in both BOUNDED and KNOWN_UNBOUNDED: {both}"


def test_every_entry_carries_a_reason():
    for k, e in BOUNDED.items():
        assert e.kind in MECHANICAL | {"reviewed"}, k
        assert e.reason.strip(), k
        assert (e.kind == "validated") == bool(e.arg), k
    for k, r in KNOWN_UNBOUNDED.items():
        assert r.strip(), k


def test_mechanical_reasons_hold_and_reviewed_ones_are_counted(sites):
    by_key = _by_key(sites)
    failures = []
    for key, entry in BOUNDED.items():
        if entry.kind in MECHANICAL and key in by_key:
            why = verify(key, entry, min(s.line for s in by_key[key]))
            if why:
                failures.append(f"{key}: {why}")
    reviewed = sorted(k for k, e in BOUNDED.items() if e.kind == "reviewed")
    mech = len(BOUNDED) - len(reviewed)
    assert not failures, "\n".join(failures)
    # The numbers ADR-0212 quotes.  A change here is a deliberate edit of both.
    assert (len(BOUNDED), mech, len(reviewed)) == (BOUNDED_N, MECHANICAL_N, REVIEWED_N), (
        f"{len(BOUNDED)} bounded entries: {mech} verified mechanically, "
        f"{len(reviewed)} reviewed only: {reviewed}"
    )


def test_known_unbounded_is_pinned_and_only_shrinks_deliberately():
    """These sites interpolate a name no validator or allow-list bounds.  They
    are reported, not fixed here.  Fixing one removes its entry AND lowers the
    count below; adding one is refused."""
    assert len(KNOWN_UNBOUNDED) == KNOWN_UNBOUNDED_N, (
        f"KNOWN_UNBOUNDED has {len(KNOWN_UNBOUNDED)} entries, pinned at "
        f"{KNOWN_UNBOUNDED_N}; a new unbounded site is a defect to fix, not an entry to add"
    )
    assert {k[2] for k in KNOWN_UNBOUNDED if k[0] != "plugins/manufacturing_overlay.py"} == {
        "domain_label", "self.domain_label", "dom", "label", "set_clause"
    }


def test_the_site_count_by_form(sites):
    forms = Counter(s.form for s in sites)
    assert dict(forms) == FORM_COUNTS, dict(forms)
    assert len(_by_key(sites)) == len(BOUNDED) + len(KNOWN_UNBOUNDED)


# --------------------------------------------------------------------------- #
# The finder itself, on synthetic source
# --------------------------------------------------------------------------- #
def _write(tmp_path: Path, name: str, body: str) -> list[Site]:
    (tmp_path / name).write_text(body, encoding="utf-8")
    return scan(tmp_path)


def test_finder_sees_an_fstring(tmp_path):
    out = _write(tmp_path, "m.py", 'def f(label):\n    return f"MATCH (n:{label}) RETURN n"\n')
    assert [(s.form, s.func, s.expr) for s in out] == [("fstring", "f", "label")]


def test_finder_sees_format(tmp_path):
    out = _write(tmp_path, "m.py", 'def f(label):\n    return "MATCH (n:{}) RETURN n".format(label)\n')
    assert [(s.form, s.expr) for s in out] == [("format", "label")]


def test_finder_sees_a_keyword_argument_to_format(tmp_path):
    out = _write(tmp_path, "m.py", 'def f(x):\n    return "MATCH (n:{l}) RETURN n".format(l=x)\n')
    assert [(s.form, s.expr) for s in out] == [("format", "x")]


def test_finder_sees_percent(tmp_path):
    out = _write(tmp_path, "m.py", 'def f(a, b):\n    return "MATCH (n:%s {k: $k}) RETURN n.%s" % (a, b)\n')
    assert [(s.form, s.expr) for s in out] == [("percent", "a"), ("percent", "b")]


def test_finder_sees_concatenation_once(tmp_path):
    out = _write(
        tmp_path, "m.py",
        'def f(a, b):\n    return "MATCH (n:" + a + ") WHERE n.x = $x " + "RETURN " + b\n',
    )
    assert [(s.form, s.expr) for s in out] == [("concat", "a"), ("concat", "b")]


def test_finder_sees_a_multiline_triple_quoted_fstring(tmp_path):
    src = (
        "def f(label):\n"
        '    return f"""\n'
        "        MATCH (a:{label} {{id: $id}})\n"
        "        WHERE a.x = $x\n"
        "        RETURN a\n"
        '    """\n'
    )
    out = _write(tmp_path, "m.py", src)
    assert [(s.form, s.expr) for s in out] == [("fstring", "label")]


def test_finder_sees_a_nested_fstring_inside_a_join(tmp_path):
    src = (
        "def f(props):\n"
        '    return f"MATCH (n:T) SET {\', \'.join(f\'n.{p} = ${p}\' for p in props)}"\n'
    )
    out = _write(tmp_path, "m.py", src)
    assert [(s.form, s.func) for s in out] == [("fstring", "f")]
    assert "join" in out[0].expr and "props" in out[0].expr


def test_finder_names_the_enclosing_qualname(tmp_path):
    src = (
        "class K:\n"
        "    def m(self):\n"
        '        return f"MERGE (n:{self.label} {{id: $id}})"\n'
        '_Q = f"MERGE (n:{LABEL} {{id: $id}})"\n'
    )
    out = _write(tmp_path, "m.py", src)
    assert sorted((s.func, s.expr) for s in out) == [("<module>", "LABEL"), ("K.m", "self.label")]


@pytest.mark.parametrize("body", [
    'Q = "MATCH (n:Thing {id: $id}) RETURN n"\n',                       # plain literal Cypher
    'def f(g):\n    return f"""\nPREFIX a: <urn:a>\nSELECT ?s WHERE {{ GRAPH <{g}> {{ ?s ?p ?o }} }}\n"""\n',
    'def f(g):\n    return f"DELETE {{ GRAPH <{g}> {{ ?s ?p ?o }} }} WHERE {{ ?s ?p ?o }}"\n',
    'def f(n):\n    log.info(f"did not match {n} rows")\n',                # prose, lower case
    'def f(n):\n    log.warning(f"Neo4j MERGE failed for {n} (see log):")\n',  # keyword, no syntax
    'def f(n):\n    return f"WHERE the thing is {n}"\n',                    # keyword in prose
])
def test_finder_ignores_what_is_not_dynamic_cypher(tmp_path, body):
    assert _write(tmp_path, "m.py", body) == []


def test_the_scan_skips_baml_client(tmp_path):
    (tmp_path / "baml_client").mkdir()
    (tmp_path / "baml_client" / "x.py").write_text('def f(l):\n    return f"MATCH (n:{l}) RETURN n"\n')
    assert scan(tmp_path) == []


# --------------------------------------------------------------------------- #
# The mechanical checkers, on synthetic source
# --------------------------------------------------------------------------- #
def test_validated_requires_the_validator_before_the_use():
    good = ast.parse("def f(x):\n    d = check(x)\n    return d\n").body[0]
    late = ast.parse("def f(x):\n    d = x\n    d = check(d)\n    return d\n").body[0]
    never = ast.parse("def f(x):\n    d = x\n    return d\n").body[0]
    via = ast.parse("def f(x):\n    o = check(x)\n    e = ':' + o.edge\n    return e\n").body[0]
    assert _validated(good, "d", "check", 99)
    assert not _validated(late, "d", "check", 3)       # the unvalidated bind is first
    assert not _validated(never, "d", "check", 99)
    assert _validated(via, "e", "check", 99)           # derived from a validated name

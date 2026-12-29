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
is not a literal, in one of these forms:

* ``fstring``  -- an ``ast.JoinedStr`` with at least one interpolation;
* ``format``   -- ``"...".format(...)``, the template a literal or a Name bound
  by a plain assignment to a literal in the same function or at module level;
* ``percent``  -- ``"..." % operand``, the template likewise;
* ``join``     -- ``"sep".join([...])`` of a list/tuple mixing literals and
  non-literals;
* ``concat``   -- a ``+`` chain with a string-literal operand and a non-literal one;
* ``augassign``-- ``name += ...`` where ``name`` is bound to a string literal.

NOT FOUND (a site of these shapes passes unseen): a node pattern or label built
in a separate fragment whose own literal has no Cypher keyword (``lbl = ":" + x``
then ``f"MATCH (c{lbl})"``; ``pat = f"(c:T:{x})"`` then ``"MATCH " + pat``); a
template reached other than by a plain assignment (parameter, attribute, import,
call result); ``join`` over a generator; a ``+`` chain whose literal part sits in
a Name.  Closing these soundly needs data flow, and a heuristic would flood the
tree with false positives.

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
* ``validated`` -- mechanical: EVERY binding of the name in the function is the
  named validator's call, an attribute of it, a literal, or built only from
  such (an IfExp, f-string, ``+``, or such names); one other binding fails;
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


def _name_templates(scope: ast.AST, name: str) -> str | None:
    """The literal text bound to ``name`` in ``scope`` (every plain assignment
    of a string literal, joined), or None when no binding is a string literal.
    This is how a template held in a name is seen at its ``.format`` / ``%``."""
    texts = []
    for n in ast.walk(scope):
        if isinstance(n, ast.Assign) and _str_const(n.value) is not None:
            if any(isinstance(t, ast.Name) and t.id == name for t in n.targets):
                texts.append(_str_const(n.value))
    return " ".join(texts) if texts else None


def _template(node: ast.AST, scope: ast.AST, module: ast.AST) -> str | None:
    """A string literal, or a Name bound to one in ``scope`` or at module level."""
    if _str_const(node) is not None:
        return _str_const(node)
    if isinstance(node, ast.Name):
        got = _name_templates(scope, node.id)
        return got if got is not None else _name_templates(module, node.id)
    return None


def _site_parts(node: ast.AST, scope: ast.AST, module: ast.AST):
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
        and _template(node.func.value, scope, module) is not None
    ):
        exprs = list(node.args) + [k.value for k in node.keywords]
        return ("format", _template(node.func.value, scope, module), exprs) if exprs else None
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "join"
        and _str_const(node.func.value) is not None
        and len(node.args) == 1
        and isinstance(node.args[0], (ast.List, ast.Tuple))
    ):
        elts = node.args[0].elts
        lits = [_str_const(e) for e in elts]
        dyn = [e for e, t in zip(elts, lits) if t is None and not isinstance(e, ast.JoinedStr)]
        if dyn and any(t is not None for t in lits):
            sep = _str_const(node.func.value)
            return ("join", sep.join(t for t in lits if t is not None), dyn)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        lit = _template(node.left, scope, module)
        if lit is not None:
            return ("percent", lit, _percent_operands(node.right))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        parts = _flatten_add(node)
        lits = [_str_const(p) for p in parts]
        dyn = [p for p, s in zip(parts, lits) if s is None]
        if dyn and any(s is not None for s in lits):
            return ("concat", "".join(s for s in lits if s is not None), dyn)
    if (
        isinstance(node, ast.AugAssign)
        and isinstance(node.op, ast.Add)
        and isinstance(node.target, ast.Name)
    ):
        # ``t = "MATCH ..."`` then ``t += x``: the literal text is every string
        # literal bound to ``t`` plus the literals on the right of the ``+=``.
        base = _name_templates(scope, node.target.id)
        if base is None:
            base = _name_templates(module, node.target.id)
        parts = _flatten_add(node.value)
        lits = [_str_const(p) for p in parts]
        dyn = [p for p, t in zip(parts, lits) if t is None]
        if dyn and (base is not None or any(t is not None for t in lits)):
            text = " ".join([base or ""] + [t for t in lits if t is not None])
            return ("augassign", text, dyn)
    return None


def find_sites(source: str, relpath: str) -> list[Site]:
    """Every dynamic Cypher site in ``source``, one Site per interpolated
    expression of each site."""
    tree = ast.parse(source)
    found: list[Site] = []

    def visit(node: ast.AST, stack: tuple[str, ...], in_concat: bool, scope: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            s = stack
            sc = scope
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                s = stack + (child.name,)
                if not isinstance(child, ast.ClassDef):
                    sc = child
            is_add = isinstance(child, ast.BinOp) and isinstance(child.op, ast.Add)
            # a ``+`` chain is ONE site, judged at its root only
            if not (is_add and in_concat):
                parts = _site_parts(child, sc, tree)
                if parts and is_cypher(parts[1]):
                    form, _lit, exprs = parts
                    for e in exprs:
                        found.append(
                            Site(form, relpath, ".".join(s) or "<module>",
                                 ast.unparse(e), getattr(child, "lineno", 0))
                        )
            visit(child, s, is_add, sc)

    visit(tree, (), False, tree)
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
              "plugin.domain_label for a plugin built from KIND_MAPPING[\"playbook\"].domain_type, a registered row of doc_tools/kinds/playbook.yaml (pinned by tests/test_kind_files.py), not from the manifest"),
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
    ("assets/semantic_assets.py", "_build_knowledge_graph_impl", "provenance_set_fragment('n')"):
        Entry("reviewed", "",
              "the right-hand side of a set_clause += : provenance_set_fragment() joins fields from the PROVENANCE_FIELDS module constant with a literal alias \"n\" and the PARAM_PREFIX constant (tests/test_provenance_invariant.py)"),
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
    ("utils/piece_writer.py", "_create_in_transaction", "label"):
        Entry("validated", "_domain_label",
              "bound from piece_writer._domain_label(), which matches ^[A-Z][A-Z0-9_]*$ and raises otherwise"),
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
BOUNDED_N, MECHANICAL_N, REVIEWED_N = 33, 29, 4
KNOWN_UNBOUNDED_N = 24
FORM_COUNTS = {"fstring": 150, "percent": 1, "augassign": 1}  # no .format, join or + site exists today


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


def _bindings(func: ast.AST, name: str) -> list[ast.AST | None]:
    """Every binding of ``name`` inside ``func``, wherever it sits: the rhs of
    an assignment (element-wise for tuple unpacking), or None for a binding
    whose value cannot be read (``+=``, ``for``, ``with``, walrus, a parameter,
    unpacking of a non-tuple).  None never counts as validated."""
    out: list[ast.AST | None] = [r for _, r in _assignments(func, name)]
    plain = {id(r) for r in out}
    for n in ast.walk(func):
        targets: list[ast.AST] = []
        if isinstance(n, ast.Assign):
            targets = list(n.targets)
        elif isinstance(n, ast.AnnAssign):
            targets = [n.target]
            if isinstance(n.target, ast.Name) and n.target.id == name and n.value is not None:
                out.append(n.value)
                continue
        elif isinstance(n, (ast.AugAssign, ast.NamedExpr)):
            targets = [n.target]
        elif isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)):
            targets = [n.target]
        elif isinstance(n, ast.withitem) and n.optional_vars is not None:
            targets = [n.optional_vars]
        elif isinstance(n, ast.arg) and n.arg == name:
            out.append(None)
        for t in targets:
            for sub in ast.walk(t):
                if isinstance(sub, ast.Name) and sub.id == name and isinstance(sub.ctx, ast.Store):
                    # a plain / paired assignment was counted above with its rhs
                    if isinstance(n, ast.Assign) and any(
                        isinstance(tt, ast.Name) and tt.id == name
                        or isinstance(tt, ast.Tuple) and isinstance(n.value, ast.Tuple)
                        and len(tt.elts) == len(n.value.elts)
                        for tt in n.targets
                    ):
                        continue
                    out.append(None)
    return out


def _validated_value(func: ast.AST, rhs: ast.AST, validator: str, depth: int) -> bool:
    """``rhs`` IS the validator's result, or is built only from it, literals and
    names that are: a call to the validator, an attribute of such a value, a
    string literal, an IfExp / f-string / ``+`` / ``"sep".join(generator)`` whose
    parts are.  Anything else -- ``validator(x) or y``, a call to some other
    function -- is not."""
    def ok(n: ast.AST) -> bool:
        if _str_const(n) is not None:
            return True
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == validator:
            return True
        if isinstance(n, ast.Attribute):
            return ok(n.value)
        if isinstance(n, ast.IfExp):
            return ok(n.body) and ok(n.orelse)
        if isinstance(n, ast.JoinedStr):
            return all(ok(v.value) if isinstance(v, ast.FormattedValue) else True for v in n.values)
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
            return ok(n.left) and ok(n.right)
        if (
            isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == "join" and _str_const(n.func.value) is not None
            and len(n.args) == 1 and isinstance(n.args[0], ast.GeneratorExp)
        ):
            return ok(n.args[0].elt)
        if isinstance(n, ast.Name):
            return depth > 0 and _validated(func, n.id, validator, depth - 1)
        return False

    return ok(rhs)


def _validated(func: ast.AST, name: str, validator: str, depth: int = 3) -> bool:
    """EVERY binding of ``name`` in ``func`` is the validator's result (see
    :func:`_validated_value`), wherever it sits relative to the use."""
    rows = _bindings(func, name)
    if not rows:
        return False
    return all(r is not None and _validated_value(func, r, validator, depth) for r in rows)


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


def verify(key: Key, entry: Entry) -> str | None:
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
        ok = _validated(func, root, entry.arg)
        return None if ok else f"{root} is not bound only from {entry.arg}() in {qual}"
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
            why = verify(key, entry)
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
def _fn(src: str) -> ast.AST:
    return ast.parse(src).body[0]


def test_validated_requires_every_binding_to_be_the_validator():
    good = _fn("def f(x):\n    d = check(x)\n    return d\n")
    late = _fn("def f(x):\n    d = x\n    d = check(d)\n    return d\n")
    never = _fn("def f(x):\n    d = x\n    return d\n")
    via = _fn("def f(x):\n    o = check(x)\n    e = ':' + o.edge\n    return e\n")
    assert _validated(good, "d", "check")
    assert not _validated(late, "d", "check")      # the unvalidated bind is first
    assert not _validated(never, "d", "check")
    assert _validated(via, "e", "check")           # built from a validated name


def test_d13_a_rebinding_after_the_first_use_fails_validated():
    """D13: a rebinding between two uses used to go unseen."""
    src = (
        "def f(x, y):\n"
        "    d = check(x)\n"
        "    use(d)\n"
        "    d = y\n"
        "    use(d)\n"
    )
    assert not _validated(_fn(src), "d", "check")
    assert _validated(_fn(src.replace("d = y", "d = check(y)")), "d", "check")


@pytest.mark.parametrize("rhs", [
    "check(x) or y",            # D15: merely CONTAINS the call
    "check(x) + y",
    "other(check(x))",
    "[check(x)][0]",
    # rev-a's binding-checker faults, one negative each (y is an unvalidated
    # parameter, z is bound nowhere):
    "check(x) if x else y",     # B4: only one IfExp arm validated
    "y if x else check(x)",     # B4, the other arm
    "y.edge",                   # B6: an attribute of an unvalidated name
    "f':{y}'",                  # B10: an f-string part unvalidated
    "''.join(p for p in y)",    # B9: a join over an unvalidated generator
    "check(x) + z",             # B8: a name with no binding at all
])
def test_d15_a_value_that_only_contains_the_validator_call_fails(rhs):
    assert not _validated(_fn(f"def f(x, y):\n    d = {rhs}\n    return d\n"), "d", "check")


@pytest.mark.parametrize("rhs", [
    "check(x)", "check(x).edge", "check(x) if x else ''", "'a' if x else check(x)",
    "':' + check(x).edge", "f':{check(x).label}' if x else ''",
])
def test_the_validator_call_or_an_ifexp_of_it_and_literals_passes(rhs):
    assert _validated(_fn(f"def f(x):\n    d = {rhs}\n    return d\n"), "d", "check")


@pytest.mark.parametrize("extra", [
    "d += y", "for d in y: pass", "(d := y)",
    "with y as d: pass",        # B7
])
def test_a_binding_form_other_than_assignment_fails_validated(extra):
    src = f"def f(x, y):\n    d = check(x)\n    {extra}\n    return d\n"
    assert not _validated(_fn(src), "d", "check")


def test_b3_a_parameter_is_a_binding_whose_value_is_not_validated():
    assert not _validated(_fn("def f(x, d):\n    d = check(x)\n    return d\n"), "d", "check")
    assert not _validated(_fn("def f(d):\n    return d\n"), "d", "check")


def test_b8_a_name_bound_nowhere_is_not_validated():
    assert not _validated(_fn("def f(x):\n    return z\n"), "z", "check")


# --------------------------------------------------------------------------- #
# The extended finder: a template in a name, join, +=  (D2, D3, D4, D6)
# --------------------------------------------------------------------------- #
def test_d2_finder_sees_format_on_a_template_held_in_a_name(tmp_path):
    src = ('def f(domain):\n    _t = "MATCH (c:Concept:{lbl}) RETURN c"\n'
           '    return q(_t.format(lbl=domain))\n')
    assert [(s.form, s.expr) for s in _write(tmp_path, "m.py", src)] == [("format", "domain")]


def test_d2_a_module_level_template_is_resolved_too(tmp_path):
    src = ('_T = "MATCH (c:Concept:{}) RETURN c"\ndef f(domain):\n    return q(_T.format(domain))\n')
    assert [(s.form, s.func, s.expr) for s in _write(tmp_path, "m.py", src)] == [("format", "f", "domain")]


def test_d3_finder_sees_percent_on_a_template_held_in_a_name(tmp_path):
    src = ('def f(domain):\n    _t = "MATCH (c:Concept:%s) RETURN c"\n    return q(_t % domain)\n')
    assert [(s.form, s.expr) for s in _write(tmp_path, "m.py", src)] == [("percent", "domain")]


def test_d4_finder_sees_a_join_of_literals_and_a_name(tmp_path):
    src = 'def f(domain):\n    return q("".join(["MATCH (c:Concept:", domain, ") RETURN c"]))\n'
    assert [(s.form, s.expr) for s in _write(tmp_path, "m.py", src)] == [("join", "domain")]


def test_d6_finder_sees_augmented_assignment_on_a_string(tmp_path):
    src = ('def f(domain):\n    _t = "MATCH (c:Concept:"\n    _t += domain\n'
           '    return q(_t + ") RETURN c")\n')
    assert [(s.form, s.expr) for s in _write(tmp_path, "m.py", src)] == [("augassign", "domain")]


@pytest.mark.parametrize("body", [
    'def f(rows):\n    t = "{} rows"\n    return t.format(len(rows))\n',         # not Cypher
    'def f(xs):\n    return ", ".join([str(x) for x in xs])\n',                   # no literal element
    'def f(n):\n    s = "did not match"\n    s += n\n    return s\n',              # prose
    'def f(g, xs):\n    return ", ".join(f"n.{x} = ${x}" for x in xs)\n',         # generator
])
def test_the_extended_finder_does_not_flag_non_cypher(tmp_path, body):
    assert _write(tmp_path, "m.py", body) == []


@pytest.mark.parametrize("body", [
    # D5: the label fragment has no keyword; the query has no node-pattern syntax
    'def f(domain):\n    lbl = ":" + domain\n    return q(f"MATCH (c{lbl}) RETURN c")\n',
    # D14: the pattern fragment has no keyword; the query holds only a keyword
    'def f(domain):\n    pat = f"(c:Concept:{domain})"\n    return q("MATCH " + pat + " RETURN c")\n',
])
def test_d5_d14_fragment_forms_are_a_documented_gap(tmp_path, body):
    """Pins the ADR's 'not found' list: a change here is a deliberate edit of
    the ADR's Consequences section and this file's docstring."""
    assert _write(tmp_path, "m.py", body) == []

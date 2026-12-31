"""The warning count, written at ingest so a reader can refuse a lost warning.

Two writers carry it:

* the S1000D parser (`doc_tools/parsers/s1000d_rdf.py`), whose graph is synced
  whole into Neo4j, writes `mil:hasWarningCount` on the data module: the number
  of warning nodes it wrote. The root `mil:hasWarning` literal cannot do this,
  because the store keeps one value of several and two warnings with the same
  text are one literal even in rdflib;
* the piece writer (`doc_tools/utils/piece_writer.py`) writes `warning_count` on
  every procedure and section node.

A document whose count cannot be computed is refused, never written with a
guess. All module text here is synthetic, derived from the mock fixture.
"""
import pathlib
import re

import pytest
from rdflib import Literal, Namespace, URIRef
from rdflib.namespace import XSD

from doc_tools.parsers.s1000d_rdf import S1000dGraphBuilder, WarningCountError
from doc_tools.utils import piece_writer as pw
from doc_tools.utils.md_structure import extract_structure, stamp

MIL = Namespace("http://edgy-solutions.com/ontology/mil#")
FIXTURE = next((pathlib.Path(__file__).parent / "fixtures" / "s1000d" / "mrad")
               .glob("*-520A-A_001-*.xml")).read_bytes()
_REQ_SAFETY = re.compile(rb"<reqSafety>.*?</reqSafety>", re.S)


def _module(*warnings: str, safety: bool = True) -> bytes:
    assert len(_REQ_SAFETY.findall(FIXTURE)) == 1
    if not safety:
        return _REQ_SAFETY.sub(b"", FIXTURE)
    body = b"".join(b"<warning><warningAndCautionPara>" + w.encode()
                    + b"</warningAndCautionPara></warning>" for w in warnings)
    return _REQ_SAFETY.sub(b"<reqSafety>" + body + b"</reqSafety>", FIXTURE)


def _parse(raw: bytes, builder=None):
    b = builder or S1000dGraphBuilder(doc_id="d")
    root = URIRef(b.parse_data_module(raw))
    return b, root


def _counts(b, root):
    return list(b.graph.objects(root, MIL.hasWarningCount))


# --------------------------------------------------------------------------- #
# The S1000D parser: the path that feeds today's graph
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("warnings", [
    ("Alpha hazard.",),
    ("Alpha hazard.", "Bravo hazard.", "Charlie hazard."),
])
def test_the_module_count_equals_the_warnings_extracted(warnings):
    b, root = _parse(_module(*warnings))
    nodes = set(b.graph.objects(root, MIL.hasWarningNode))
    assert len(nodes) == len(warnings)
    assert _counts(b, root) == [Literal(len(warnings), datatype=XSD.integer)]


def test_three_warnings_with_one_text_are_counted_three_times_not_once():
    """The literal keeps one value; the count and the nodes keep three."""
    b, root = _parse(_module("Same hazard.", "Same hazard.", "Same hazard."))
    assert len(set(b.graph.objects(root, MIL.hasWarning))) == 1
    assert len(set(b.graph.objects(root, MIL.hasWarningNode))) == 3
    assert _counts(b, root) == [Literal(3, datatype=XSD.integer)]


@pytest.mark.parametrize("raw", [_module(), _module(safety=False)],
                         ids=["empty-reqSafety", "no-reqSafety"])
def test_a_module_with_no_warning_states_zero_and_is_not_left_without_a_count(raw):
    b, root = _parse(raw)
    assert not list(b.graph.objects(root, MIL.hasWarningNode))
    assert _counts(b, root) == [Literal(0, datatype=XSD.integer)]


def test_a_warning_with_no_text_refuses_the_module():
    with pytest.raises(WarningCountError) as e:
        _parse(_module("Alpha hazard.", "   "))
    assert "no text" in e.value.reason
    assert "Alpha" not in str(e.value)


def test_a_second_module_with_the_same_code_and_another_count_is_refused():
    b, _ = _parse(_module("Alpha hazard.", "Bravo hazard."))
    with pytest.raises(WarningCountError):
        _parse(_module("Alpha hazard."), builder=b)


def test_another_documents_warnings_at_the_same_count_are_refused():
    """Same module code, same count, other warning nodes: only the node check sees it."""
    raw = _module("Alpha hazard.", "Bravo hazard.")
    first, root = _parse(raw)
    other = S1000dGraphBuilder(doc_id="e")
    other.graph = first.graph
    assert other.doc_slug != first.doc_slug
    with pytest.raises(WarningCountError) as e:
        _parse(raw, builder=other)
    assert "4 warning nodes and 1 counts" in e.value.reason
    assert _counts(first, root) == [Literal(2, datatype=XSD.integer)]


def test_a_foreign_warning_node_beside_an_equal_count_is_refused():
    raw = _module("Alpha hazard.", "Bravo hazard.")
    b, root = _parse(raw)
    b.graph.add((root, MIL.hasWarningNode, MIL["warning-foreign-1"]))
    b.graph.add((root, MIL.hasWarningCount, Literal(2, datatype=XSD.integer)))
    with pytest.raises(WarningCountError) as e:
        _parse(raw, builder=b)
    assert "3 warning nodes and 1 counts" in e.value.reason


def test_parsing_the_same_bytes_twice_keeps_one_count():
    b, root = _parse(_module("Alpha hazard.", "Bravo hazard."))
    before = len(b.graph)
    _parse(_module("Alpha hazard.", "Bravo hazard."), builder=b)
    assert len(b.graph) == before
    assert _counts(b, root) == [Literal(2, datatype=XSD.integer)]


def test_the_count_serializes_as_an_integer_so_the_sync_stores_a_number():
    b, _ = _parse(_module("Alpha hazard.", "Bravo hazard."))
    ttl = b.serialize()
    assert re.search(r"hasWarningCount\s+2\s*[;.]", ttl), "an integer, not a string"


def test_the_count_adds_no_chunk():
    from doc_tools.utils.xml_chunks import extract_chunks_from_graph
    b, root = _parse(_module("Alpha hazard.", "Bravo hazard."))
    chunks = extract_chunks_from_graph(b.graph, str(root), "MAINTENANCE")
    assert not [c for c in chunks if "WarningCount" in c["section"]]


def test_the_ingest_does_not_swallow_the_refusal():
    """The XML asset calls the parser outside any try, so a refusal fails the run."""
    src = (pathlib.Path(__file__).parents[1] / "doc_tools" / "assets"
           / "xml_ingestion.py").read_text()
    line = "    root_uri = builder.parse_data_module(xml_bytes)\n"
    assert src.count(line) == 1
    before = src[:src.index(line)].rsplit("\n\n", 1)[-1]
    assert "try:" not in before


# --------------------------------------------------------------------------- #
# The piece writer
# --------------------------------------------------------------------------- #
DOC = "ops.restart"
TEXTS = {
    "step-and-procedure": "# Restart\n\n## Steps\n\n1. Stop.\n   > [!WARNING]\n   > Drain first.\n"
                          "2. Start.\n\n> [!NOTE]\n> After the steps.\n",
    "section-only": "# Top\n\n> [!NOTE]\n> Read first.\n\n## Steps\n\n1. one\n2. two\n",
    "none": "# Top\n\n## Steps\n\n1. one\n2. two\n",
    "two-procedures": "# Top\n\n## A\n\n1. a1\n   > [!CAUTION]\n   > Hot.\n2. a2\n\n"
                      "## B\n\n1. b1\n   > [!WARNING]\n   > Sharp.\n   > [!NOTE]\n   > Gloves.\n2. b2\n",
}


def _rows(text):
    return stamp(extract_structure(text, DOC, title="t"), doc_id=DOC,
                 source="https://git.example/ops/playbooks.git", path="runbooks/r.md",
                 revision="a" * 40, access_scope="ops-internal")


def _owner(row, by_id):
    """Worked out here independently: the section a warning sits on, or its procedure."""
    node = by_id[row["parent_id"]]
    if node["kind"] == "section":
        return node["piece_id"]
    while node["kind"] != "procedure":
        node = by_id[node["parent_id"]]
    return node["piece_id"]


@pytest.mark.parametrize("name", sorted(TEXTS))
def test_each_count_equals_the_warnings_extracted_and_every_warning_is_counted_once(name):
    rows = _rows(TEXTS[name])
    by_id = {r["piece_id"]: r for r in rows}
    expected = {r["piece_id"]: 0 for r in rows if r["kind"] in ("procedure", "section")}
    for r in rows:
        if r["kind"] == "warning":
            expected[_owner(r, by_id)] += 1
    nodes = pw.node_rows(rows, DOC)
    got = {n["piece_id"]: n[pw.WARNING_COUNT] for n in nodes if pw.WARNING_COUNT in n}
    assert got == expected
    assert sum(got.values()) == sum(1 for r in rows if r["kind"] == "warning")
    assert all(pw.WARNING_COUNT not in n for n in nodes
               if n["kind"] not in ("procedure", "section"))


def test_the_counts_on_the_known_shapes():
    nodes = pw.node_rows(_rows(TEXTS["two-procedures"]), DOC)
    assert sorted(n[pw.WARNING_COUNT] for n in nodes if n["kind"] == "procedure") == [1, 2]
    nodes = pw.node_rows(_rows(TEXTS["section-only"]), DOC)
    assert [n[pw.WARNING_COUNT] for n in nodes if n["kind"] == "procedure"] == [0]
    assert sum(n[pw.WARNING_COUNT] for n in nodes if n["kind"] == "section") == 1


def test_a_count_supplied_in_a_row_is_refused_not_trusted():
    rows = _rows(TEXTS["step-and-procedure"])
    next(r for r in rows if r["kind"] == "procedure")[pw.WARNING_COUNT] = 0
    with pytest.raises(pw.PieceWriteError) as e:
        pw.node_rows(rows, DOC)
    assert e.value.checks == ["warning_count_supplied"]


@pytest.mark.parametrize("parent_kind", ["term", "warning"])
def test_a_warning_that_no_count_can_hold_refuses_the_document(parent_kind):
    text = TEXTS["two-procedures"] + "\n## Glossary\n\n**Drain**: move traffic away.\n"
    rows = _rows(text)
    target = next(r for r in rows if r["kind"] == parent_kind)
    warning = next(r for r in rows if r["kind"] == "warning" and r is not target)
    warning["parent_id"] = target["piece_id"]
    with pytest.raises(pw.PieceWriteError) as e:
        pw.node_rows(rows, DOC)
    assert e.value.checks == ["warning_count"]


def test_a_refused_count_writes_nothing_anywhere():
    from tests.test_piece_writer import FakeNeo4j, FakeWeaviate, _embed
    rows = _rows(TEXTS["two-procedures"] + "\n## Glossary\n\n**Drain**: move away.\n")
    term = next(r for r in rows if r["kind"] == "term")
    next(r for r in rows if r["kind"] == "warning")["parent_id"] = term["piece_id"]
    neo, wv = FakeNeo4j(), FakeWeaviate()
    with pytest.raises(pw.PieceWriteError):
        pw.write_new_document(neo, wv, rows, doc_id=DOC, domain="playbook",
                              domain_label="PLAYBOOK", ingest_id="run-1", embed=_embed)
    assert neo.nodes == [] and wv.coll.objects == {}


def test_the_stored_procedure_and_section_nodes_carry_the_count():
    from tests.test_piece_writer import FakeNeo4j, FakeWeaviate, _embed
    neo, wv = FakeNeo4j(), FakeWeaviate()
    pw.write_new_document(neo, wv, _rows(TEXTS["two-procedures"]), doc_id=DOC,
                          domain="playbook", domain_label="PLAYBOOK", ingest_id="run-1",
                          embed=_embed)
    stored = {n["kind"]: [] for n in neo.nodes}
    for n in neo.nodes:
        stored[n["kind"]].append(n.get(pw.WARNING_COUNT))
    assert sorted(stored["procedure"]) == [1, 2]
    assert all(isinstance(c, int) for c in stored["section"])
    assert set(stored["step"]) == {None} and set(stored["warning"]) == {None}

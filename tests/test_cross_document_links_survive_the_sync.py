"""A link between two documents must exist in Neo4j after both are ingested.

THE DEFECT THIS PINS (measured 2026-12-01, six-module S1000D sample):
`mil:refersToDataModule` reached Jena 7 times out of 7 and Neo4j 0 times out of
54 relations, identical before and after a clean re-ingest. `sync_jena_to_neo4j`
deep-wipes a document's nodes with DETACH DELETE before re-importing them, and
DETACH takes the INBOUND cross-reference from the document that pointed AT it —
a fact asserted in the referring document's named graph, which this run does not
re-import, so nothing puts it back. Ingesting B destroyed A -> B.

WHY A NEW TEST MODULE. The sync fakes in tests/test_semantic_assets.py assert on
query TEXT (`any("DETACH DELETE" in q ...)`), which this defect satisfies
perfectly — the wipe ran, the fetch ran, the labels were applied, and the link
was gone. Catching it needs a store that actually loses the edge, so these tests
run against a small in-memory Cypher subset that honours DETACH DELETE, MERGE
and the n10s import, over a fake Jena holding named graphs of triples.

AND WHAT IT IS NOT ENOUGH TO SAY. A node that is not a subject of this document
is not automatically another document's: it may be a subject the PREVIOUS
revision of this document asserted and the new one dropped. Carrying that edge
would put a triple in Neo4j that no Jena graph holds. So the carry asks Jena who
OWNS the start node, and `test_a_dropped_subjects_inbound_edge_is_not_resurrected`
is that case (gov's probe P1 on 7ee9ce0, which this fix's first version failed).

WHAT THE FAKE IS AND IS NOT. It models the handful of query shapes this asset
sends and n10s's observed behaviour — in particular that n10s creates a node for
an object IRI it does not import as a subject, which the store's own surviving
`rest -> nil` relations prove. It is NOT Neo4j and NOT n10s. End-to-end
confirmation is a re-ingest, which these tests deliberately cannot do. And
because the fake INTERPRETS the Cypher rather than executing it, these tests
cannot distinguish a wrong query from a fake that models the wrong query the
same way: they pin the asset's behaviour, not its SQL-level correctness.
"""
import re
import urllib.parse

import pytest
from dagster import build_asset_context

from doc_tools.assets.semantic_assets import (
    DOC_TO_DOC_PREDICATES,
    sync_jena_to_neo4j,
)

MIL = "http://edgy-solutions.com/ontology/mil#"
REFERS = f"{MIL}refersToDataModule"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"

# Two modules of the sample manual, as the canonicalizer mints them, plus the
# isolation-answer subject position (s1000d_rdf.py:726) that a fix keyed on
# "the subject is a data module" would miss.
A = f"{MIL}dmc-MRAD-A-00-00-00-00A-421A-D"
B = f"{MIL}dmc-MRAD-A-00-00-00-00A-520A-D"
A_ANSWER = f"{MIL}isoanswer-MRAD-A-00-00-00-00A-421A-D-q1-a2"

# A live relation type that is NOT in the doc-to-doc registry (Lane 1 read all
# 14 types present in the store; this is one of them). It is here because the
# carry must not be keyed on the registry: a predicate another document asserts
# across a document boundary is carried whether or not it is registered, and a
# predicate this document's dropped revision asserts is not carried even if it
# is.
HAS_NEXT_STEP = f"{MIL}hasNextStep"
A_STEP = f"{MIL}step-MRAD-A-00-00-00-00A-421A-D-s3"
B_STEP_Q9 = f"{MIL}step-MRAD-A-00-00-00-00A-520A-D-q9"

A_KEY = "s1000d/mrad/DMC-MRAD-A-00-00-00-00A-421A-D_000-01_EN-US.XML"
B_KEY = "s1000d/mrad/DMC-MRAD-A-00-00-00-00A-520A-D_000-01_EN-US.XML"


def _graph_in(query: str) -> str:
    m = re.search(r"GRAPH <([^>]+)>", query)
    assert m, f"no named graph in query: {query}"
    return m.group(1)


class FakeJena:
    """Named graphs of (s, p, o) triples, answering the SPARQL shapes the asset
    sends: the subject list, the document-to-document link count, and the
    ownership question (is this node a subject of some OTHER document?)."""

    url = "http://jena:3030/"
    dataset = "ds"

    def __init__(self):
        self.graphs = {}

    def get_client(self):
        return self

    def _subjects_of(self, graph):
        return {s for (s, _p, _o) in self.graphs.get(graph, [])}

    def execute_query(self, query):
        if "VALUES ?s" in query:
            # The ownership query: of these nodes, which are subjects of some
            # other urn:doc: graph? A node that is not is this document's own
            # deleted history, not another document's fact.
            asked = set(
                re.findall(r"<([^>]+)>", re.search(r"VALUES \?s \{([^}]*)\}", query).group(1))
            )
            excluded = re.search(r"FILTER\(\?g != <([^>]+)>\)", query).group(1)
            owned = {
                s
                for g in self.graphs
                if g != excluded and g.startswith("urn:doc:")
                for s in self._subjects_of(g)
            }
            return {
                "results": {
                    "bindings": [{"s": {"value": s}} for s in sorted(asked & owned)]
                }
            }
        if "COUNT(*)" in query:
            if "GRAPH ?g" in query:
                triples = [
                    t
                    for g, ts in self.graphs.items()
                    if g.startswith("urn:doc:")
                    for t in ts
                ]
            else:
                triples = self.graphs.get(_graph_in(query), [])
            n = sum(1 for (_s, p, _o) in triples if p in DOC_TO_DOC_PREDICATES)
            return {"results": {"bindings": [{"c": {"value": str(n)}}]}}
        if "SELECT DISTINCT ?s" in query:
            subjects = []
            for (s, _p, _o) in self.graphs.get(_graph_in(query), []):
                if s not in subjects:
                    subjects.append(s)
            return {"results": {"bindings": [{"s": {"value": s}} for s in subjects]}}
        raise AssertionError(f"FakeJena got an unmodelled query: {query}")


class FakeNeo4j:
    """An in-memory Cypher subset: nodes keyed by uri, relationships as triples.

    `drop_on_import` simulates the competing explanation for the same symptom —
    an importer that never writes the relationship at all — so the read-back
    gate can be tested without the carry being involved.
    """

    def __init__(self, jena, drop_on_import=(), on_query=None):
        self.jena = jena
        self.drop_on_import = set(drop_on_import)
        # on_query(store, query) runs before each query is served: how a
        # CONCURRENT partition is modelled, since it is another run reaching the
        # same store between two of this run's own queries.
        self.on_query = on_query
        self.nodes = {}
        self.rels = []

    def get_client(self):
        return self

    # -- store helpers ----------------------------------------------------- #
    def _node(self, uri):
        self.nodes.setdefault(uri, {"Resource"})

    def _merge_rel(self, start, rel_type, end, props):
        for r in self.rels:
            if r["start"] == start and r["type"] == rel_type and r["end"] == end:
                r["props"].update(props)
                return
        self.rels.append(
            {"start": start, "type": rel_type, "end": end, "props": dict(props)}
        )

    def detach_delete(self, uris):
        """The deep wipe: nodes go, and every relationship at either end."""
        doomed = set(uris)
        for uri in doomed:
            self.nodes.pop(uri, None)
        self.rels = [
            r for r in self.rels if r["start"] not in doomed and r["end"] not in doomed
        ]

    def rel_exists(self, start, rel_type, end):
        return any(
            r["start"] == start and r["type"] == rel_type and r["end"] == end
            for r in self.rels
        )

    def _import(self, url):
        """n10s.rdf.import.fetch over the CONSTRUCT the asset encoded into the URL."""
        graph = _graph_in(urllib.parse.unquote(url))
        triples = self.jena.graphs.get(graph, [])
        for (s, p, o) in triples:
            self._node(s)
            if p == RDF_TYPE:
                self.nodes[s].add(o.rsplit("#", 1)[-1])
                continue
            if p in self.drop_on_import:
                continue
            # n10s creates the object's node even when it imports no triple
            # about it — the store's surviving `rest -> nil` edges prove it.
            self._node(o)
            self._merge_rel(s, p.rsplit("#", 1)[-1], o, {})
        return [
            {"triplesLoaded": len(triples), "terminationStatus": "OK", "extraInfo": ""}
        ]

    # -- the client interface the asset uses ------------------------------- #
    def execute_query(self, query, parameters=None, db=None):
        p = parameters or {}
        if self.on_query:
            self.on_query(self, query)
        if "DETACH DELETE" in query:
            self.detach_delete(p["uri_list"])
            return []
        if "MATCH (other)-[r]->(n {uri: u})" in query:
            doc = set(p["uri_list"])
            return [
                {
                    "start_uri": r["start"],
                    "rel_type": r["type"],
                    "rel_props": dict(r["props"]),
                    "end_uri": r["end"],
                }
                for r in self.rels
                if r["end"] in doc and r["start"] not in doc and r["start"] in self.nodes
            ]
        if "n10s.rdf.import.fetch" in query:
            return self._import(p["url"])
        if "MERGE (a)-[r:" in query:
            rel_type = re.search(r"MERGE \(a\)-\[r:`([^`]+)`\]", query).group(1)
            rows = 0
            for e in p["edges"]:
                # Both MATCHes must bind or the row never reaches the MERGE.
                if e["start_uri"] not in self.nodes or e["end_uri"] not in self.nodes:
                    continue
                self._merge_rel(e["start_uri"], rel_type, e["end_uri"], e["rel_props"])
                rows += 1
            return [{"c": rows}]
        if "SET n:" in query:
            label = query.split("SET n:")[1].strip()
            for uri in p["uri_list"]:
                if uri in self.nodes:
                    self.nodes[uri].add(label)
            return []
        if "type(r) IN $rel_types" in query:
            doc, types = set(p["uri_list"]), set(p["rel_types"])
            return [
                {
                    "c": sum(
                        1
                        for r in self.rels
                        if r["start"] in doc
                        and r["type"] in types
                        and r["end"] in self.nodes
                    )
                }
            ]
        if "MATCH (a)-[r:" in query:  # store-wide type-union count
            types = set(re.findall(r"`([^`]+)`", query))
            return [{"c": sum(1 for r in self.rels if r["type"] in types)}]
        raise AssertionError(f"FakeNeo4j got an unmodelled query: {query}")


def _module_graph(subject, key, refs=()):
    """A module's named graph: it types itself and may refer to other modules.

    The referenced module is deliberately NOT typed here — it types itself when
    it is ingested, which is exactly why its node is a bare stub until then.
    """
    triples = [(subject, RDF_TYPE, f"{MIL}DataModule")]
    for ref_subject, target in refs:
        triples.append((ref_subject, REFERS, target))
    return f"urn:doc:{key}", triples


def _ingest(jena, neo4j, subject, key):
    return sync_jena_to_neo4j(
        build_asset_context(),
        upload_to_jena={"root_uri": subject, "s3_key": key},
        jena=jena,
        neo4j=neo4j,
    )


@pytest.mark.parametrize(
    "order",
    [("A", "B"), ("B", "A")],
    ids=["referrer_first", "target_first"],
)
def test_a_cross_document_link_survives_both_ingest_orders(order):
    """The link must be in Neo4j whichever module is ingested first.

    ASCENDING order is the one that failed: the edge is created when A is
    imported, and B's own ingest then DETACH DELETEs B and takes the edge with
    it. Five of the sample manual's seven links are of exactly this shape —
    they point at a module whose run started after the referrer's had finished.
    DESCENDING order already worked and must keep working.
    """
    jena = FakeJena()
    for subject, key, refs in [
        (A, A_KEY, [(A, B)]),
        (B, B_KEY, []),
    ]:
        g, triples = _module_graph(subject, key, refs)
        jena.graphs[g] = triples
    neo4j = FakeNeo4j(jena)

    plan = {"A": (A, A_KEY), "B": (B, B_KEY)}
    for name in order:
        subject, key = plan[name]
        _ingest(jena, neo4j, subject, key)

    assert neo4j.rel_exists(A, "refersToDataModule", B), (
        f"the A -> B link is missing from Neo4j after ingest order {order}; "
        "Jena holds it and the walk cannot leave the first document without it"
    )
    assert "MAINTENANCE" in neo4j.nodes[B], "the re-imported target lost its domain label"


def test_the_isolation_answer_subject_position_survives_too():
    """The second subject position, which a module-scoped fix would miss.

    `refersToDataModule` is asserted both from the module (s1000d_rdf.py:271)
    and from an isolation answer (s1000d_rdf.py:726). In the sample manual 2 of
    the 7 links are answer-rooted, and those two are the ones a fault walk's
    options arm needs. A carry keyed on the subject being a data module leaves
    this edge destroyed; a carry keyed on DIRECTION keeps it.
    """
    jena = FakeJena()
    g_a, triples_a = _module_graph(A, A_KEY, refs=[(A, B), (A_ANSWER, B)])
    jena.graphs[g_a] = triples_a
    g_b, triples_b = _module_graph(B, B_KEY)
    jena.graphs[g_b] = triples_b
    neo4j = FakeNeo4j(jena)

    _ingest(jena, neo4j, A, A_KEY)
    _ingest(jena, neo4j, B, B_KEY)

    assert neo4j.rel_exists(A, "refersToDataModule", B)
    assert neo4j.rel_exists(A_ANSWER, "refersToDataModule", B), (
        "the isolation-answer link was destroyed by the target's own ingest — "
        "this is the half of the defect a module-scoped fix leaves behind"
    )


def test_the_read_back_raises_when_a_link_reaches_jena_and_not_neo4j():
    """Step 4's gate, tested against the OTHER possible cause.

    Here the carry is irrelevant: the importer simply never writes the
    relationship. Jena holds 1 link for this document, Neo4j has 0, and the run
    must fail loudly rather than report success over a document the graph side
    cannot walk out of.
    """
    jena = FakeJena()
    g_a, triples_a = _module_graph(A, A_KEY, refs=[(A, B)])
    jena.graphs[g_a] = triples_a
    neo4j = FakeNeo4j(jena, drop_on_import=[REFERS])

    with pytest.raises(RuntimeError, match="read-back FAILED"):
        _ingest(jena, neo4j, A, A_KEY)


def test_the_carry_gate_raises_when_a_captured_edge_is_not_restored(monkeypatch):
    """The second gate: nothing captured before the wipe may go missing after it.

    This is the inverse of the defect, so it fires on the very run that would
    destroy another document's fact rather than on some later read. The restore
    is stubbed to drop everything it was handed — a stand-in for any future
    change that breaks the carry.
    """
    jena = FakeJena()
    g_a, triples_a = _module_graph(A, A_KEY, refs=[(A, B)])
    jena.graphs[g_a] = triples_a
    g_b, triples_b = _module_graph(B, B_KEY)
    jena.graphs[g_b] = triples_b
    neo4j = FakeNeo4j(jena)

    _ingest(jena, neo4j, A, A_KEY)

    monkeypatch.setattr(
        "doc_tools.assets.semantic_assets._restore_inbound_cross_document_edges",
        lambda *a, **k: 0,
    )
    with pytest.raises(RuntimeError, match="carry FAILED"):
        _ingest(jena, neo4j, B, B_KEY)


def test_a_dropped_subjects_inbound_edge_is_not_resurrected():
    """gov's probe P1 on 7ee9ce0, which the carry failed: a REMOVED subject.

    "A node outside this document's subjects" is two different things, and the
    first version of this fix treated them alike. One is another document's
    node — a cross-reference. The other is a subject the PREVIOUS revision of
    THIS document asserted and the new revision dropped: here revision 1 of B
    has a step `q9` pointing into B, and revision 2 removes `q9` entirely.

    Carrying that edge would leave Neo4j holding a triple that NO Jena graph
    holds, and a walk back along it would reach a step the procedure no longer
    has. Ownership is what tells the two apart: `q9` is a subject of no other
    document's graph, so the wipe takes it, which is what the wipe is for.
    """
    jena = FakeJena()
    g_b = f"urn:doc:{B_KEY}"
    jena.graphs[g_b] = [
        (B, RDF_TYPE, f"{MIL}DataModule"),
        (B_STEP_Q9, HAS_NEXT_STEP, B),
    ]
    neo4j = FakeNeo4j(jena)

    _ingest(jena, neo4j, B, B_KEY)
    assert neo4j.rel_exists(B_STEP_Q9, "hasNextStep", B), "revision 1 did not import"

    # Revision 2 of the same document drops the step.
    jena.graphs[g_b] = [(B, RDF_TYPE, f"{MIL}DataModule")]
    result = _ingest(jena, neo4j, B, B_KEY)

    assert not neo4j.rel_exists(B_STEP_Q9, "hasNextStep", B), (
        "the removed step's inbound edge was restored across the wipe — Neo4j "
        "now holds a triple that no Jena graph holds, and the revision has not "
        "really been replaced"
    )
    assert result.metadata["cross_document_edges_carried"] == 0
    assert result.metadata["cross_document_edges_dropped_as_unowned"] == 1


def test_a_link_type_outside_the_registry_is_still_carried():
    """gov's probe P4: ownership decides, NOT a list of link types.

    A surviving mutant of the first version was "carry only the registered
    predicates' relationship types". It passes every other test here. It is
    wrong in both directions: it drops a cross-document edge the day a writer
    adds a predicate to the ontology and not to the registry, and it still
    resurrects a dropped subject whose edge happens to be registered.

    `hasNextStep` is live in the store and is not registered. Asserted from
    ANOTHER document's graph, it must cross the wipe.
    """
    jena = FakeJena()
    jena.graphs[f"urn:doc:{A_KEY}"] = [
        (A, RDF_TYPE, f"{MIL}DataModule"),
        (A_STEP, HAS_NEXT_STEP, B),
    ]
    jena.graphs[f"urn:doc:{B_KEY}"] = [(B, RDF_TYPE, f"{MIL}DataModule")]
    neo4j = FakeNeo4j(jena)

    _ingest(jena, neo4j, A, A_KEY)
    result = _ingest(jena, neo4j, B, B_KEY)

    assert neo4j.rel_exists(A_STEP, "hasNextStep", B), (
        "an unregistered predicate asserted across a document boundary was "
        "destroyed by the target's own ingest"
    )
    assert result.metadata["cross_document_edges_carried"] == 1
    # Not a doc-to-doc link by the registry's reckoning, so it is not counted
    # by either read-back leg — the carry is wider than the count, deliberately.
    assert result.metadata["doc_to_doc_links_jena"] == 0


def test_a_concurrent_wipe_of_the_referrer_trips_the_carry_gate():
    """What a concurrent partition actually does to gate 2 — it trips it.

    gov's probe P2. The per-document scope is the narrowest that still catches
    the defect; it is NOT a scope that cannot be raced. Here A's own partition
    wipes A between B's capture and B's restore, so the restore's MATCH does not
    bind and the carry gate raises. Nothing is lost: A's run re-asserts what A
    owns, and a failed partition can be re-run. Failing a raced run is the trade
    taken here, against an asset that used to report success over a destroyed
    cross-reference.
    """
    jena = FakeJena()
    jena.graphs[f"urn:doc:{A_KEY}"] = [
        (A, RDF_TYPE, f"{MIL}DataModule"),
        (A, REFERS, B),
    ]
    jena.graphs[f"urn:doc:{B_KEY}"] = [(B, RDF_TYPE, f"{MIL}DataModule")]

    def a_partition_wipes_a_during_bs_import(store, query):
        if "n10s.rdf.import.fetch" in query:
            store.detach_delete([A])

    neo4j = FakeNeo4j(jena)
    _ingest(jena, neo4j, A, A_KEY)
    neo4j.on_query = a_partition_wipes_a_during_bs_import

    with pytest.raises(RuntimeError, match="carry FAILED"):
        _ingest(jena, neo4j, B, B_KEY)


def test_a_concurrent_wipe_of_the_target_trips_the_link_gate():
    """gov's probe P3, the other side of the same race — gate 1 raises.

    B's partition wipes B after A's import and before A's read-back, so A's link
    count in Neo4j is short of Jena's and the run fails. Again no fact is lost:
    B's run carries A's edge across its own wipe, and A can be re-run.
    """
    jena = FakeJena()
    jena.graphs[f"urn:doc:{A_KEY}"] = [
        (A, RDF_TYPE, f"{MIL}DataModule"),
        (A, REFERS, B),
    ]
    jena.graphs[f"urn:doc:{B_KEY}"] = [(B, RDF_TYPE, f"{MIL}DataModule")]

    def bs_partition_wipes_b_before_the_read_back(store, query):
        if "SET n:" in query:
            store.detach_delete([B])

    neo4j = FakeNeo4j(jena, on_query=bs_partition_wipes_b_before_the_read_back)

    with pytest.raises(RuntimeError, match="read-back FAILED"):
        _ingest(jena, neo4j, A, A_KEY)


def test_the_counts_are_reported_in_the_asset_metadata():
    """The numbers an operator reads, including the store-wide advisory pair."""
    jena = FakeJena()
    g_a, triples_a = _module_graph(A, A_KEY, refs=[(A, B)])
    jena.graphs[g_a] = triples_a
    g_b, triples_b = _module_graph(B, B_KEY)
    jena.graphs[g_b] = triples_b
    neo4j = FakeNeo4j(jena)

    _ingest(jena, neo4j, A, A_KEY)
    result = _ingest(jena, neo4j, B, B_KEY)

    md = result.metadata
    assert md["doc_to_doc_links_jena"] == 0  # B asserts none of its own
    assert md["doc_to_doc_links_neo4j"] == 0
    assert md["cross_document_edges_inbound"] == 1
    assert md["cross_document_edges_carried"] == 1  # A -> B, carried across the wipe
    assert md["cross_document_edges_restored"] == 1
    assert md["cross_document_edges_dropped_as_unowned"] == 0
    assert md["doc_to_doc_links_jena_store_wide"] == 1
    assert md["doc_to_doc_links_neo4j_store_wide"] == 1

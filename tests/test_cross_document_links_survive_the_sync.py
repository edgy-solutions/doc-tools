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

AND ONE MORE DOOR INTO THE SAME HOLE. "Another urn:doc: graph" is not the same
as "another document": a superseded ISSUE of this document is its own named
graph and it owns every subject the new issue removed, so ownership by graph URI
alone resurrects the same stale edge
(`test_a_superseded_issues_graph_does_not_own_the_dropped_subject`, gov's probe
P6 on c88ae12). Nor does every graph own a node — a vocabulary graph does not
(`test_a_graph_outside_urn_doc_does_not_make_a_dropped_subject_owned`). Since
the ownership query is a GET with a bounded request size, the start nodes are
chunked, and `test_the_start_nodes_are_asked_about_in_more_than_one_chunk` pins
that the chunking is real rather than a first-chunk-only question.

THE FAKE JENA HONOURS ONLY THE FILTERS A QUERY CARRIES. It reads each one out of
the query text and applies it only when it is there, so deleting a filter from
the asset fails a test here instead of being re-applied by the double.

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

# THE SAME DOCUMENT AT A LATER ISSUE. The named graph is built from the s3 key
# (`urn:doc:<key>`) and the key carries the issue, so issue 000-02 arrives as
# its OWN graph while the 000-01 graph stays in Jena — nothing in doc_tools
# DROPs or CLEARs a graph. Measured: doc_id is the filename stem
# (xml_ingestion.py:232) and doc_slug is derived from it (s1000d_rdf.py:122),
# so the subject IRIs are issue-scoped too; the ROOT, mil:dmc-<DMC>
# (s1000d_rdf.py:230), is NOT — it is the same IRI at every issue, which is
# what makes the superseded graph identifiable as this document.
B_KEY_ISSUE_2 = "s1000d/mrad/DMC-MRAD-A-00-00-00-00A-520A-D_000-02_EN-US.XML"

# A graph that is not a document: no urn:doc: prefix, so nothing in it owns a
# node for carry purposes.
VOCAB_GRAPH = "urn:vocab:mil"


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

    def __init__(self, fail_ownership=False):
        self.graphs = {}
        # Every ownership query's VALUES block, in order: one entry per chunk,
        # which is how the request-size bound is observable at all.
        self.ownership_chunks = []
        self.fail_ownership = fail_ownership

    def get_client(self):
        return self

    def _subjects_of(self, graph):
        return {s for (s, _p, _o) in self.graphs.get(graph, [])}

    def execute_query(self, query):
        if "VALUES ?s" in query:
            # The ownership query: of these nodes, which are subjects of some
            # other urn:doc: graph? A node that is not is this document's own
            # deleted history, not another document's fact.
            asked = frozenset(
                re.findall(r"<([^>]+)>", re.search(r"VALUES \?s \{([^}]*)\}", query).group(1))
            )
            self.ownership_chunks.append(asked)
            if self.fail_ownership:
                raise RuntimeError("Jena is unreachable")
            # HONOUR ONLY THE FILTERS THE QUERY ACTUALLY CARRIES. A fake that
            # applies a filter the asset forgot to send would pass a mutant
            # that drops it, and gov's review found exactly that hole: each
            # filter is read out of the query text and applied only when it is
            # there, so deleting one from the asset fails a test.
            candidates = set(self.graphs)
            m = re.search(r"FILTER\(\?g != <([^>]+)>\)", query)
            if m:
                candidates -= {m.group(1)}
            if re.search(r'FILTER\(STRSTARTS\(STR\(\?g\), "urn:doc:"\)\)', query):
                candidates = {g for g in candidates if g.startswith("urn:doc:")}
            m = re.search(
                r"FILTER NOT EXISTS \{ GRAPH \?g \{ <([^>]+)> \?\w+ \?\w+ \} \}", query
            )
            if m:
                # NOT EXISTS is evaluated with ?g bound, so it removes the
                # GRAPH, not the solution: a graph holding this document's root
                # as a subject is the same document under another issue.
                root = m.group(1)
                candidates = {g for g in candidates if root not in self._subjects_of(g)}
            owned = {s for g in candidates for s in self._subjects_of(g)}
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
        # Every query served, so "the store was never touched" is observable
        # rather than inferred from the surviving data.
        self.queries = []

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

    # ELEMENT IDS. This store holds at most one node per uri, so the uri IS the
    # element id here and the two are interchangeable. That is a property of the
    # fake, not of Neo4j: the case where a uri carries TWO nodes is the whole
    # subject of tests/test_the_wipe_deletes_only_what_doc_tools_owns.py, which
    # brings its own identity-aware store because this one cannot express it.
    def _element_id(self, uri):
        return uri

    def _node_props(self, uri):
        """Property KEYS of a node. n10s writes `uri` and nothing else here."""
        return ["uri"]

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
        self.queries.append(query)
        if self.on_query:
            self.on_query(self, query)
        if "OPTIONAL MATCH (n)-[c:CITES]-()" in query:
            # The wipe plan: one row per NODE behind each uri, with the facts
            # the refusal arms read. This store has no :Source nodes and no
            # CITES edges, so every row clears — which is the point: the plan
            # must not change what this module's cases already pin.
            return [
                {
                    "node_id": self._element_id(u),
                    "labels": sorted(self.nodes[u]),
                    "keys": self._node_props(u),
                    "cites": sum(
                        1
                        for r in self.rels
                        if r["type"] == "CITES" and u in (r["start"], r["end"])
                    ),
                }
                for u in p["uri_list"]
                if u in self.nodes
            ]
        if "DETACH DELETE" in query:
            self.detach_delete(p["node_ids"])
            return []
        if "RETURN count(n) AS c" in query and "elementId(n) = nid" in query:
            # The guard's read-back: how many of these nodes are still here.
            return [{"c": sum(1 for nid in p["node_ids"] if nid in self.nodes)}]
        if "MATCH (other)-[r]->(n)" in query:
            doomed = set(p["node_ids"])
            return [
                {
                    "start_id": self._element_id(r["start"]),
                    "start_uri": r["start"],
                    "start_labels": sorted(self.nodes.get(r["start"], ())),
                    "rel_type": r["type"],
                    "rel_props": dict(r["props"]),
                    "end_uri": r["end"],
                }
                for r in self.rels
                if r["end"] in doomed
                and r["start"] not in doomed
                and r["start"] in self.nodes
            ]
        if "n10s.rdf.import.fetch" in query:
            return self._import(p["url"])
        if "MERGE (a)-[r:" in query:
            rel_type = re.search(r"MERGE \(a\)-\[r:`([^`]+)`\]", query).group(1)
            refused = set(p.get("refused_ids") or ())
            rows = 0
            for e in p["edges"]:
                # Both MATCHes must bind or the row never reaches the MERGE. The
                # start node is bound by element id, the end node by uri with
                # every refused node excluded.
                if e["start_id"] not in self.nodes or e["end_uri"] not in self.nodes:
                    continue
                if self._element_id(e["end_uri"]) in refused:
                    continue
                self._merge_rel(e["start_id"], rel_type, e["end_uri"], e["rel_props"])
                rows += 1
            return [{"c": rows}]
        if "SET n:" in query:
            label = query.split("SET n:")[1].strip()
            refused = set(p.get("refused_ids") or ())
            for uri in p["uri_list"]:
                if uri in self.nodes and self._element_id(uri) not in refused:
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


def test_a_superseded_issues_graph_does_not_own_the_dropped_subject():
    """gov's probe P6 on c88ae12: "another urn:doc: graph" is not "another document".

    Issue 000-02 of B arrives as its own named graph and the 000-01 graph stays
    in Jena. By URI alone the old issue IS some other urn:doc: graph, and it
    owns every subject the new issue removed — so ownership-by-URI brings the
    stale edge straight back, which is the very defect P1 closed.

    The reachable shape is this one rather than the shared-step-IRI one gov
    sketched: the step IRIs are issue-scoped (the slug carries the issue), so
    what the old graph shares with the new one is the DMC-based ROOT. One filter
    tells them apart — a graph holding this document's root as a subject is this
    document. A genuinely different document's link is carried in the same run,
    so the filter narrows what counts as another document without narrowing the
    carry.
    """
    jena = FakeJena()
    jena.graphs[f"urn:doc:{A_KEY}"] = [
        (A, RDF_TYPE, f"{MIL}DataModule"),
        (A, REFERS, B),
    ]
    jena.graphs[f"urn:doc:{B_KEY}"] = [
        (B, RDF_TYPE, f"{MIL}DataModule"),
        (B_STEP_Q9, HAS_NEXT_STEP, B),
    ]
    neo4j = FakeNeo4j(jena)

    _ingest(jena, neo4j, B, B_KEY)
    _ingest(jena, neo4j, A, A_KEY)
    assert neo4j.rel_exists(B_STEP_Q9, "hasNextStep", B), "issue 000-01 did not import"

    # Issue 000-02 drops the step. The 000-01 graph is untouched.
    jena.graphs[f"urn:doc:{B_KEY_ISSUE_2}"] = [(B, RDF_TYPE, f"{MIL}DataModule")]
    result = _ingest(jena, neo4j, B, B_KEY_ISSUE_2)

    assert not neo4j.rel_exists(B_STEP_Q9, "hasNextStep", B), (
        "a subject of the SUPERSEDED ISSUE of this same document was taken for "
        "another document's, so the dropped step's inbound edge came back"
    )
    assert neo4j.rel_exists(A, "refersToDataModule", B), (
        "the other document's cross-reference was dropped too — the filter has "
        "narrowed the carry instead of narrowing what counts as a document"
    )
    assert result.metadata["cross_document_edges_carried"] == 1
    assert result.metadata["cross_document_edges_dropped_as_unowned"] == 1


def test_a_failed_ownership_query_sends_no_wipe_and_leaves_the_link():
    """A run that cannot establish ownership must stop BEFORE the wipe.

    This kills two mutants at once. "Carry nothing when the ownership query
    fails" is the original defect, and "decide ownership after the wipe" throws
    the answer away — the start nodes are already gone by then. Both leave the
    store changed; the asset must leave it untouched, because carrying
    everything fabricates a triple no graph holds and carrying nothing destroys
    another document's fact.
    """
    jena = FakeJena()
    jena.graphs[f"urn:doc:{A_KEY}"] = [
        (A, RDF_TYPE, f"{MIL}DataModule"),
        (A, REFERS, B),
    ]
    jena.graphs[f"urn:doc:{B_KEY}"] = [(B, RDF_TYPE, f"{MIL}DataModule")]
    neo4j = FakeNeo4j(jena)

    _ingest(jena, neo4j, A, A_KEY)
    assert neo4j.rel_exists(A, "refersToDataModule", B)

    jena.fail_ownership = True
    mark = len(neo4j.queries)
    with pytest.raises(RuntimeError, match="cannot establish cross-document edge ownership"):
        _ingest(jena, neo4j, B, B_KEY)

    assert not any("DETACH DELETE" in q for q in neo4j.queries[mark:]), (
        "the deep wipe was sent even though ownership could not be established"
    )
    assert neo4j.rel_exists(A, "refersToDataModule", B), (
        "the link is gone after a run that was supposed to leave the store "
        "untouched"
    )


@pytest.mark.parametrize(
    "bad_root",
    [None, "", "dmc-MRAD-A-00-00-00-00A-520A-D"],
    ids=["none", "empty", "relative"],
)
def test_a_root_that_is_not_an_absolute_iri_refuses_before_the_wipe(bad_root):
    """The issue filter must not be able to fail OPEN.

    `FILTER NOT EXISTS { GRAPH ?g { <root_uri> ?rp ?ro } }` is what tells a
    superseded issue of this document from another document. Splice a falsy or
    relative root into it and `<>`, `<None>` and `<dmc-...>` are all legal
    RELATIVE IRIs: Jena accepts the query, resolves them against the base,
    matches nothing, and every superseded issue owns the subjects the new issue
    dropped again. That is P6 with no error anywhere — the one failure mode the
    guard exists to make loud. The repo does treat the root as possibly falsy
    (`semantic_assets.py:1837`, `xml_chunks.py:120`), though no wired parser can
    produce one today, so this pins a total guard rather than an observed bug.
    """
    jena = FakeJena()
    jena.graphs[f"urn:doc:{A_KEY}"] = [
        (A, RDF_TYPE, f"{MIL}DataModule"),
        (A, REFERS, B),
    ]
    jena.graphs[f"urn:doc:{B_KEY}"] = [(B, RDF_TYPE, f"{MIL}DataModule")]
    neo4j = FakeNeo4j(jena)

    _ingest(jena, neo4j, A, A_KEY)
    assert neo4j.rel_exists(A, "refersToDataModule", B)

    mark = len(neo4j.queries)
    with pytest.raises(RuntimeError, match="cannot be written as an absolute IRI"):
        _ingest(jena, neo4j, bad_root, B_KEY)

    assert not any("DETACH DELETE" in q for q in neo4j.queries[mark:]), (
        "the deep wipe was sent with a root that cannot carry the issue filter"
    )
    assert neo4j.rel_exists(A, "refersToDataModule", B)


def test_the_start_nodes_are_asked_about_in_more_than_one_chunk():
    """The ownership query is a GET, so its size is bounded — measurably.

    JenaClient.execute_query sets no HTTP method, so SPARQLWrapper sends a GET
    and the whole encoded query counts against Jetty's default 8 KiB
    request-header ceiling. Measured on the live IRI shapes, a 500-node chunk
    encodes to 62,067 bytes and the largest chunk that fits is 61, so the
    original 500 turned any document with more than ~60 inbound edges into a
    failed ingest — the raise is unconditional. This pins that the chunking is
    real and that every start node is still asked about exactly once.
    """
    from doc_tools.assets.semantic_assets import _OWNERSHIP_CHUNK

    steps = [f"{MIL}step-MRAD-A-00-00-00-00A-421A-D-s{i:03d}" for i in range(60)]
    jena = FakeJena()
    jena.graphs[f"urn:doc:{A_KEY}"] = [(A, RDF_TYPE, f"{MIL}DataModule")] + [
        (s, REFERS, B) for s in steps
    ]
    jena.graphs[f"urn:doc:{B_KEY}"] = [(B, RDF_TYPE, f"{MIL}DataModule")]
    neo4j = FakeNeo4j(jena)

    _ingest(jena, neo4j, A, A_KEY)
    result = _ingest(jena, neo4j, B, B_KEY)

    assert len(jena.ownership_chunks) > 1, (
        f"{len(steps)} start nodes went into {len(jena.ownership_chunks)} "
        "query(ies) — they are not being chunked, so the GET exceeds the "
        "request-header ceiling and the run raises"
    )
    assert max(len(c) for c in jena.ownership_chunks) <= _OWNERSHIP_CHUNK
    assert set().union(*jena.ownership_chunks) == set(steps), (
        "the chunks do not cover exactly the captured start nodes"
    )
    assert result.metadata["cross_document_edges_carried"] == len(steps)
    assert all(neo4j.rel_exists(s, "refersToDataModule", B) for s in steps)


def test_a_graph_outside_urn_doc_does_not_make_a_dropped_subject_owned():
    """Only a DOCUMENT's graph owns a node. A vocabulary graph does not.

    The store holds graphs that are not documents, and a dropped subject may
    well be typed in one of them. If any graph counted, ownership would be
    satisfied by a vocabulary entry and the removed step's inbound edge would be
    restored — P1 all over again, through a different door.
    """
    jena = FakeJena()
    g_b = f"urn:doc:{B_KEY}"
    jena.graphs[g_b] = [
        (B, RDF_TYPE, f"{MIL}DataModule"),
        (B_STEP_Q9, HAS_NEXT_STEP, B),
    ]
    # The dropped subject is a subject here too — but this is not a document.
    jena.graphs[VOCAB_GRAPH] = [(B_STEP_Q9, RDF_TYPE, f"{MIL}ProcedureStep")]
    neo4j = FakeNeo4j(jena)

    _ingest(jena, neo4j, B, B_KEY)
    assert neo4j.rel_exists(B_STEP_Q9, "hasNextStep", B)

    jena.graphs[g_b] = [(B, RDF_TYPE, f"{MIL}DataModule")]
    result = _ingest(jena, neo4j, B, B_KEY)

    assert not neo4j.rel_exists(B_STEP_Q9, "hasNextStep", B), (
        "a non-document graph was allowed to own the start node, so this "
        "document's own deleted history was carried across its wipe"
    )
    assert result.metadata["cross_document_edges_dropped_as_unowned"] == 1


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

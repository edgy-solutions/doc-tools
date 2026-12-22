"""The deep wipe must delete doc-tools' nodes and nothing else.

THE DEFECT THIS PINS (measured 2026-12-10 on the sandbox store). The wipe was
`MATCH (n {uri: deleted_uri}) DETACH DELETE n` with no label constraint, and a
uri is not an ownership claim: 1,328 of 8,062 nodes carry one, and exactly 3
uris are carried by TWO nodes each — a doc-tools node AND a bare `:Source` node
the answer store wrote. `n10s_unique_uri` is scoped to `:Resource`, so the
constraint never saw the collision. A re-ingest therefore deleted another
service's node and, because the delete is DETACH, its inbound `CITES` edges
with it. Four citations were lost on 2026-12-10 and are not restorable: the edge
carried the only record of itself (`snippet` on 217 of 228 live edges,
`relevance` on 104, `open_url` on 39) and nothing upstream in Neo4j kept a copy.
At the time of writing, three documents still have live twins holding 6
citations between them.

WHY A NEW TEST MODULE. The store in tests/test_cross_document_links_survive_the
_sync.py is keyed by uri — `self.nodes[uri]` — so the case cannot be written
there at all: a twin is two nodes under one uri, and that store can hold one.
A fake that cannot express the defect cannot witness the fix. This module's
store has node identity, which is also what the fix itself now turns on.

AND WHY THE FIX IS REFUSAL RATHER THAN A STAMP. doc-tools cannot list the labels
it owns — `grep -rn ":Source\b" doc_tools/` returns zero matches, so it provably
never writes that one, but there is no enumeration of the ones it does. So the
wipe is told what it must NOT delete, by three arms that are each sufficient
alone, and each one is tested alone here: a fixture that satisfies two tests
neither. An ownership STAMP is ruled in direction but is a separate change; this
module pins the behaviour that holds with no stamp in the store, which is also
the behaviour on the 8,062 nodes that have no stamp today.

WHAT THIS STORE IS AND IS NOT. It interprets the handful of Cypher shapes the
asset sends; it is not Neo4j, and in general it cannot tell a wrong query from a
fake that models the wrong query the same way. For the two clauses
that carry the refusal forward -- the exclusions in the domain stamp and in
the edge restore -- it now reads the statement rather than the parameter, so
deleting either clause from the asset fails a test instead of passing one
(`_refused_from`); that gap was found by mutating them and is closed. What it does model faithfully is the thing
that mattered: two nodes can share a uri, and DETACH DELETE takes a node's
inbound edges. End-to-end confirmation is a re-ingest, which is frozen until
this fix is merged and rolled.
"""
import logging
import re
import urllib.parse

import pytest
from dagster import build_asset_context

from doc_tools.assets.semantic_assets import (
    _wipe_refusal_reason,
    sync_jena_to_neo4j,
)

MIL = "http://edgy-solutions.com/ontology/mil#"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
REFERS = f"{MIL}refersToDataModule"

# The document under re-ingest, and one of its component IRIs. All 30 uris the
# 2026-12-10 wipes deleted were component IRIs of this shape, not `urn:doc:`
# document roots — the shared namespace is where the collision lives.
DOC = f"{MIL}dmc-MRAD-A-00-00-00-00A-421A-D"
DOC_STEP = f"{MIL}step-MRAD-A-00-00-00-00A-421A-D-s3"
DOC_KEY = "s1000d/mrad/DMC-MRAD-A-00-00-00-00A-421A-D_000-01_EN-US.XML"

# The step must appear as a SUBJECT, because the wipe list is this document's
# subjects: an IRI that occurs only as an OBJECT is never a wipe target at all.
# Two tests in an earlier draft of this module passed for exactly that reason,
# having put the twin somewhere the wipe would never have reached it.
DOC_HAS_STEP = (
    (DOC, REFERS, DOC_STEP),
    (DOC_STEP, RDF_TYPE, f"{MIL}ProcedureStep"),
)

# Another document, so an ordinary cross-document carry still has something to
# be owned by.
OTHER = f"{MIL}dmc-MRAD-A-00-00-00-00A-520A-D"
OTHER_KEY = "s1000d/mrad/DMC-MRAD-A-00-00-00-00A-520A-D_000-01_EN-US.XML"


class FakeJena:
    """Named graphs of triples, answering the three SPARQL shapes the asset
    sends: this document's subjects, the ownership question, and the link
    count."""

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
            asked = set(
                re.findall(
                    r"<([^>]+)>",
                    re.search(r"VALUES \?s \{([^}]*)\}", query).group(1),
                )
            )
            this_graph = re.search(r"FILTER\(\?g != <([^>]+)>\)", query).group(1)
            root = re.search(
                r"FILTER NOT EXISTS \{ GRAPH \?g \{ <([^>]+)> \?\w+ \?\w+ \} \}",
                query,
            ).group(1)
            candidates = {
                g
                for g in self.graphs
                if g != this_graph
                and g.startswith("urn:doc:")
                and root not in self._subjects_of(g)
            }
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
                graph = re.search(r"GRAPH <([^>]+)>", query).group(1)
                triples = self.graphs.get(graph, [])
            n = sum(1 for (_s, p, _o) in triples if p == REFERS)
            return {"results": {"bindings": [{"c": {"value": str(n)}}]}}
        if "SELECT DISTINCT ?s" in query:
            graph = re.search(r"GRAPH <([^>]+)>", query).group(1)
            subjects = []
            for (s, _p, _o) in self.graphs.get(graph, []):
                if s not in subjects:
                    subjects.append(s)
            return {"results": {"bindings": [{"s": {"value": s}} for s in subjects]}}
        raise AssertionError(f"FakeJena got an unmodelled query: {query}")


class Store:
    """An in-memory Cypher subset WITH NODE IDENTITY.

    A node is {"id", "labels", "props"}; two nodes may carry the same `uri`,
    which is the whole point. `over_delete` models a store that deletes more
    than it was asked to, so the count guard can be tested as an instrument
    rather than assumed to be one.
    """

    def __init__(self, jena, over_delete=(), under_delete=(), fail_plan=False):
        self.jena = jena
        self.over_delete = set(over_delete)
        self.under_delete = set(under_delete)
        self.fail_plan = fail_plan
        self.nodes = {}
        self.rels = []
        self.queries = []
        self._next = 0

    def get_client(self):
        return self

    # -- construction ------------------------------------------------------ #
    def add_node(self, uri, labels, props=None):
        self._next += 1
        nid = f"n{self._next}"
        self.nodes[nid] = {
            "id": nid,
            "labels": set(labels),
            "props": dict(props if props is not None else {"uri": uri}),
        }
        if uri is not None:
            self.nodes[nid]["props"].setdefault("uri", uri)
        return nid

    def add_rel(self, start_id, rel_type, end_id, props=None):
        self.rels.append(
            {
                "start": start_id,
                "type": rel_type,
                "end": end_id,
                "props": dict(props or {}),
            }
        )

    # -- queries ----------------------------------------------------------- #
    def _by_uri(self, uri):
        return [n for n in self.nodes.values() if n["props"].get("uri") == uri]

    def _n10s_node(self, uri):
        found = [n for n in self._by_uri(uri) if "Resource" in n["labels"]]
        if found:
            return found[0]["id"]
        return self.add_node(uri, {"Resource"})

    def _cites_at(self, nid):
        return sum(
            1 for r in self.rels if r["type"] == "CITES" and nid in (r["start"], r["end"])
        )

    def _refused_from(self, query, parameters, variable):
        """Honour the STATEMENT, not merely the parameter.

        A fake that applies `$refused_ids` whenever it is passed behaves
        identically when the WHERE clause is deleted from the production
        Cypher -- so the clause is untested and a mutant that removes it
        survives. Measured at both call sites 2026-12-10. Neo4j's own
        behaviour is the statement's: no clause, no exclusion, and a clause
        naming a parameter that was never supplied is an error rather than
        an empty set.
        """
        clause = f"WHERE NOT elementId({variable}) IN $refused_ids"
        if clause not in query:
            return set()
        if "refused_ids" not in parameters:
            raise AssertionError(
                "the statement excludes $refused_ids but none was passed: "
                f"{query}"
            )
        return set(parameters["refused_ids"] or ())

    def _detach_delete(self, ids):
        # `under_delete` models a store that silently leaves a planned node
        # behind, which is the other direction of the same count guard.
        doomed = (set(ids) - self.under_delete) | {
            i for i in self.over_delete if i in self.nodes
        }
        for nid in doomed:
            self.nodes.pop(nid, None)
        self.rels = [
            r for r in self.rels if r["start"] not in doomed and r["end"] not in doomed
        ]

    def _import(self, url):
        graph = re.search(r"GRAPH <([^>]+)>", urllib.parse.unquote(url)).group(1)
        triples = self.jena.graphs.get(graph, [])
        for (s, p, o) in triples:
            sid = self._n10s_node(s)
            if p == RDF_TYPE:
                self.nodes[sid]["labels"].add(o.rsplit("#", 1)[-1])
                continue
            oid = self._n10s_node(o)
            self.add_rel(sid, p.rsplit("#", 1)[-1], oid)
        return [
            {"triplesLoaded": len(triples), "terminationStatus": "OK", "extraInfo": ""}
        ]

    def execute_query(self, query, parameters=None, db=None):
        p = parameters or {}
        self.queries.append(query)
        if "OPTIONAL MATCH (n)-[c:CITES]-()" in query:
            if self.fail_plan:
                raise RuntimeError("Neo4j is unreachable")
            return [
                {
                    "node_id": n["id"],
                    "labels": sorted(n["labels"]),
                    "keys": sorted(n["props"]),
                    "cites": self._cites_at(n["id"]),
                }
                for u in p["uri_list"]
                for n in self._by_uri(u)
            ]
        if "DETACH DELETE" in query:
            self._detach_delete(p["node_ids"])
            return []
        if "RETURN count(n) AS c" in query and "elementId(n) = nid" in query:
            return [{"c": sum(1 for nid in p["node_ids"] if nid in self.nodes)}]
        if "MATCH (other)-[r]->(n)" in query:
            doomed = set(p["node_ids"])
            return [
                {
                    "start_id": r["start"],
                    "start_uri": self.nodes[r["start"]]["props"].get("uri"),
                    "start_labels": sorted(self.nodes[r["start"]]["labels"]),
                    "rel_type": r["type"],
                    "rel_props": dict(r["props"]),
                    "end_uri": self.nodes[r["end"]]["props"].get("uri"),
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
            refused = self._refused_from(query, p, "b")
            rows = 0
            for e in p["edges"]:
                if e["start_id"] not in self.nodes:
                    continue
                ends = [
                    n["id"]
                    for n in self._by_uri(e["end_uri"])
                    if n["id"] not in refused
                ]
                for end_id in ends:
                    self.add_rel(e["start_id"], rel_type, end_id, e["rel_props"])
                    rows += 1
            return [{"c": rows}]
        if "SET n:" in query:
            label = query.split("SET n:")[1].strip()
            refused = self._refused_from(query, p, "n")
            for u in p["uri_list"]:
                for n in self._by_uri(u):
                    if "Resource" in n["labels"] and n["id"] not in refused:
                        n["labels"].add(label)
            return []
        if "type(r) IN $rel_types" in query:
            doomed = {n["id"] for u in p["uri_list"] for n in self._by_uri(u)}
            types = set(p["rel_types"])
            return [
                {
                    "c": sum(
                        1
                        for r in self.rels
                        if r["start"] in doomed and r["type"] in types
                    )
                }
            ]
        if "MATCH (a)-[r:" in query:
            types = set(re.findall(r"`([^`]+)`", query))
            return [{"c": sum(1 for r in self.rels if r["type"] in types)}]
        raise AssertionError(f"Store got an unmodelled query: {query}")

    # -- assertions helpers ------------------------------------------------ #
    def labelled(self, label):
        return [n for n in self.nodes.values() if label in n["labels"]]

    def rel_count(self, rel_type):
        return sum(1 for r in self.rels if r["type"] == rel_type)


class CapturedLog:
    """A real Dagster context whose log lines are readable, since one of the
    two required tests is about what the log SAYS.

    The context must be a real one: the asset is decorated, so dagster refuses
    a stand-in object outright. And a `DagsterLogManager` is a `logging.Logger`
    that routes to its OWN handlers -- a handler on `logging.getLogger
    ("dagster")` never fires, and neither does one on the root logger, both
    measured. So the handler goes on the manager itself. Dagster prefixes every
    message with its origin (`system - `), which is stripped here so a test can
    assert the asset's own wording.
    """

    def __init__(self):
        self.context = build_asset_context()
        self.lines = {"info": [], "warning": [], "error": []}
        captured = self.lines

        class _Handler(logging.Handler):
            def emit(self, record):
                text = record.getMessage()
                prefix = "system - "
                if text.startswith(prefix):
                    text = text[len(prefix):]
                captured.setdefault(record.levelname.lower(), []).append(text)

        handler = _Handler()
        handler.setLevel(logging.DEBUG)
        self.context.log.addHandler(handler)

    def all_lines(self):
        return [line for lines in self.lines.values() for line in lines]


def _doc_graph(jena, key, subject, extra=()):
    triples = [(subject, RDF_TYPE, f"{MIL}DataModule")]
    triples.extend(extra)
    jena.graphs[f"urn:doc:{key}"] = triples
    return triples


def _ingest(jena, store, subject=DOC, key=DOC_KEY, context=None):
    return sync_jena_to_neo4j(
        context if context is not None else build_asset_context(),
        upload_to_jena={"root_uri": subject, "s3_key": key},
        jena=jena,
        neo4j=store,
    )


def _store_with_a_twin(jena, **kw):
    """The live shape: one component IRI, two nodes, a stored answer citing the
    one doc-tools does not own.

    Measured properties of the `:Source` side: key set exactly
    {label, type, uri} (all 70 of them), and the citing node is an
    `:AnswerArtifact` with NO uri at all (0 of 1,950 carry one).
    """
    store = Store(jena, **kw)
    ours = store.add_node(DOC_STEP, {"Resource", "DataModule"})
    theirs = store.add_node(
        DOC_STEP, {"Source"}, props={"label": "a step", "type": "doc", "uri": DOC_STEP}
    )
    answer = store.add_node(None, {"AnswerArtifact"}, props={"id": "answer-1"})
    store.add_rel(answer, "CITES", theirs, {"snippet": "...", "relevance": 0.9})
    return store, ours, theirs, answer


# --------------------------------------------------------------------------- #
# The two the architect asked for by name.
# --------------------------------------------------------------------------- #
def test_a_document_with_a_stored_answer_twin_keeps_the_twin_and_its_citations():
    """THE REQUIRED CASE. Re-ingest the document; the answer store's node and
    the citation pointing at it are both still there afterwards.

    Before the fix this deleted `theirs` — DETACH took the `CITES` edge with it,
    and its `snippet` and `relevance` went too. That is the exact shape of the
    four losses on 2026-12-10.
    """
    jena = FakeJena()
    _doc_graph(jena, DOC_KEY, DOC, extra=DOC_HAS_STEP)
    store, ours, theirs, answer = _store_with_a_twin(jena)

    _ingest(jena, store)

    assert theirs in store.nodes, (
        "the answer store's :Source node was deleted by a wipe that matched its "
        "uri; this is the defect, and nothing restores the node or the edge"
    )
    surviving = [
        r for r in store.rels
        if r["type"] == "CITES" and r["start"] == answer and r["end"] == theirs
    ]
    assert len(surviving) == 1, "the citation did not survive the re-ingest"
    assert surviving[0]["props"] == {"snippet": "...", "relevance": 0.9}, (
        "the citation survived but its properties did not; the edge carried the "
        "only copy of them"
    )
    assert ours not in store.nodes, (
        "doc-tools' own node was NOT wiped — the fix must still do its job, not "
        "refuse everything"
    )


def test_the_wipe_logs_the_count_of_nodes_it_actually_deleted():
    """THE REQUIRED CASE. The logged count is the nodes that are gone, not the
    uris that were asked about.

    Before the fix the line read `Wiping 11 Nodes from Neo4j` and the run
    deleted 12: N was `len(uri_list)`, a count of ADDRESSES. Here one uri
    carries two nodes and exactly one of them is ours, so a line quoting the uri
    count and a line quoting the node count differ — which is what makes this
    observable at all.
    """
    jena = FakeJena()
    _doc_graph(jena, DOC_KEY, DOC, extra=DOC_HAS_STEP)
    store, ours, theirs, _answer = _store_with_a_twin(jena)
    ctx = CapturedLog()

    _ingest(jena, store, context=ctx.context)

    wiped = [l for l in ctx.all_lines() if l.startswith("Wiped ")]
    assert len(wiped) == 1, f"expected one wipe-result line, got {wiped}"
    assert "Wiped 1 node(s); the plan was 1." == wiped[0], (
        f"the wipe's log must state what it deleted: {wiped[0]!r}"
    )
    plan = [l for l in ctx.all_lines() if l.startswith("Wipe plan over ")]
    assert len(plan) == 1 and "2 node(s) matched, 1 to delete, 1 refused" in plan[0], (
        f"the plan line must distinguish nodes from uris: {plan}"
    )
    refusal = [l for l in ctx.lines["warning"] if "Wipe refuses" in l]
    assert refusal and ":Source" in refusal[0], (
        f"a refusal must be warned about, naming what was refused: {refusal}"
    )


def test_the_guard_refuses_when_the_store_deletes_more_than_the_plan():
    """The count is an instrument only if a disagreement stops the run.

    `over_delete` is a store that takes the twin along with the planned node —
    which is what the old `MATCH (n {uri: ...})` effectively did. The guard
    must raise BEFORE the import, so the run fails honestly instead of
    reporting success over a store it cannot account for.
    """
    jena = FakeJena()
    _doc_graph(jena, DOC_KEY, DOC, extra=DOC_HAS_STEP)
    store, _ours, theirs, _answer = _store_with_a_twin(jena)
    store.over_delete = {theirs}

    with pytest.raises(RuntimeError, match="refused 1 node"):
        _ingest(jena, store)

    assert not any("n10s.rdf.import.fetch" in q for q in store.queries), (
        "the run imported on top of a store the wipe could not account for"
    )


# --------------------------------------------------------------------------- #
# The three refusal arms, each on its own. A fixture that satisfies two tests
# neither, so none of these cases carries a second signal.
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "labels, props, why",
    [
        pytest.param(
            {"Source"},
            {"uri": DOC_STEP, "note": "has an extra key and no citation"},
            "foreign label :Source",
            id="arm1_foreign_label_alone",
        ),
        pytest.param(
            {"Resource", "DataModule"},
            {"uri": DOC_STEP, "note": "ours by every other signal"},
            "1 CITES edge(s) at it",
            id="arm2_a_citation_alone",
        ),
        pytest.param(
            set(),
            {"label": "x", "type": "doc", "uri": DOC_STEP},
            "answer-store node shape {label, type, uri}",
            id="arm3_node_shape_alone",
        ),
    ],
)
def test_each_refusal_arm_refuses_on_its_own(labels, props, why):
    """Each arm is sufficient by itself, and the reason names which one fired.

    Arm 2 is the load-bearing one for the future: its node is labelled exactly
    as doc-tools labels its own, and it is refused anyway, because something
    else cites it. That is the arm that still works the day the answer store
    adds a label this code has never heard of.
    """
    jena = FakeJena()
    _doc_graph(jena, DOC_KEY, DOC, extra=DOC_HAS_STEP)
    store = Store(jena)
    ours = store.add_node(DOC_STEP, {"Resource", "DataModule"})
    theirs = store.add_node(DOC_STEP, labels, props=props)
    if why.endswith("at it"):
        answer = store.add_node(None, {"AnswerArtifact"}, props={"id": "a"})
        store.add_rel(answer, "CITES", theirs)
    ctx = CapturedLog()

    _ingest(jena, store, context=ctx.context)

    assert theirs in store.nodes, f"not refused on {why!r} alone"
    assert ours not in store.nodes, "doc-tools' own node should still be wiped"
    assert any(why in l for l in ctx.lines["warning"]), (
        f"the refusal reason {why!r} was not warned about: {ctx.lines['warning']}"
    )


def test_an_n10s_stub_node_is_still_deleted():
    """A bare stub is OURS, and a SUBSET test would have stranded every one.

    n10s creates a node for an object IRI it imports no triple about: key set
    `{uri}`, which is a subset of {label, type, uri}. The repo's surviving
    `rest -> nil` relations are stubs of exactly this shape. Arm 3 is therefore
    EQUALITY, and this is the case that makes the difference visible — a subset
    test passes every other test in this module and accumulates orphans for ever.
    """
    jena = FakeJena()
    _doc_graph(jena, DOC_KEY, DOC)
    store = Store(jena)
    stub = store.add_node(DOC, {"Resource"}, props={"uri": DOC})

    assert _wipe_refusal_reason(["Resource"], ["uri"], 0) is None, (
        "a bare n10s stub must not be refused"
    )
    _ingest(jena, store)
    assert stub not in store.nodes, "the stub survived a wipe that owns it"


def test_the_refused_twin_is_not_stamped_with_the_domain_label():
    """The post-sync SET matches by uri too, so it is the same hazard one step
    later: a write INTO another service's node rather than a delete of it."""
    jena = FakeJena()
    _doc_graph(jena, DOC_KEY, DOC, extra=DOC_HAS_STEP)
    store = Store(jena)
    store.add_node(DOC_STEP, {"Resource", "DataModule"})
    # A twin that n10s would match: it carries :Resource as well as :Source.
    theirs = store.add_node(
        DOC_STEP,
        {"Resource", "Source"},
        props={"label": "x", "type": "doc", "uri": DOC_STEP},
    )

    _ingest(jena, store)

    assert theirs in store.nodes, "the twin was deleted, so the stamp is moot"
    assert "MAINTENANCE" not in store.nodes[theirs]["labels"], (
        "the domain label was applied to a node this pipeline does not own"
    )


def test_the_restore_does_not_merge_an_edge_onto_the_refused_twin():
    """The end node is matched by uri because the import re-mints its id — so a
    twin sharing that uri must be excluded, or the carry invents a relationship
    between another document and a node nobody said anything about."""
    jena = FakeJena()
    _doc_graph(jena, DOC_KEY, DOC, extra=DOC_HAS_STEP)
    _doc_graph(jena, OTHER_KEY, OTHER, extra=[(OTHER, REFERS, DOC_STEP)])
    store = Store(jena)
    store.add_node(DOC_STEP, {"Resource", "DataModule"})
    theirs = store.add_node(
        DOC_STEP, {"Source"}, props={"label": "x", "type": "doc", "uri": DOC_STEP}
    )
    other = store.add_node(OTHER, {"Resource", "DataModule"})
    store.add_rel(other, "refersToDataModule", theirs)
    # The same edge into OUR node, which is the one the carry is actually for.
    store.add_rel(other, "refersToDataModule", store._by_uri(DOC_STEP)[0]["id"])

    _ingest(jena, store)

    onto_theirs = [
        r for r in store.rels
        if r["type"] == "refersToDataModule" and r["end"] == theirs
    ]
    assert len(onto_theirs) == 1, (
        "the carry MERGEd a second edge onto the refused twin: "
        f"{len(onto_theirs)} edges now point at it"
    )


# --------------------------------------------------------------------------- #
# Defect 2: the capture dropped every start node that has no address.
# --------------------------------------------------------------------------- #
def test_an_inbound_edge_from_a_node_with_no_uri_is_carried():
    """THE DEFECT. The clause was `WHERE other.uri IS NOT NULL AND NOT
    other.uri IN $uri_list`, and 0 of 1,950 `:AnswerArtifact` nodes carry a
    uri — so every stored answer's citation failed the first conjunct and was
    discarded at the capture, before the ownership filter saw it.

    Here the citation points at a node doc-tools DOES own, so the refusal arms
    do not save it and the carry is the only thing that can. The second
    conjunct would not have saved it either: `NOT null IN [...]` is null, which
    filters the row out just as quietly.
    """
    jena = FakeJena()
    _doc_graph(jena, DOC_KEY, DOC)
    store = Store(jena)
    ours = store.add_node(DOC, {"Resource", "DataModule"})
    answer = store.add_node(None, {"AnswerArtifact"}, props={"id": "answer-1"})
    store.add_rel(answer, "CITES", ours, {"snippet": "kept"})

    # Our node carries a CITES edge, so arm 2 refuses to delete it and the
    # citation is never at risk. Pin that first, then take the arm away to
    # reach the carry: a node of ours with no citation on it, pointed at by an
    # addressless node through an ordinary relation.
    _ingest(jena, store)
    assert ours in store.nodes and store.rel_count("CITES") == 1

    store2 = Store(jena)
    ours2 = store2.add_node(DOC, {"Resource", "DataModule"})
    nameless = store2.add_node(None, {"ReviewNote"}, props={"id": "note-1"})
    store2.add_rel(nameless, "annotates", ours2, {"by": "qa"})
    ctx = CapturedLog()

    _ingest(jena, store2, context=ctx.context)

    assert ours2 not in store2.nodes, "our node should have been wiped and re-imported"
    carried = [r for r in store2.rels if r["type"] == "annotates"]
    assert len(carried) == 1, (
        "the inbound edge from a node with no uri was destroyed by the wipe; "
        "nothing re-imports it, so it is gone for good"
    )
    assert carried[0]["props"] == {"by": "qa"}
    assert any("no uri" in l for l in ctx.all_lines()), (
        "an addressless start node is carried without an ownership query, and "
        "the log should say so"
    )


def test_a_failed_plan_stops_the_run_with_the_store_untouched():
    """The plan is read-only and runs before the wipe, so a store that cannot
    answer it must stop the run rather than fall back to deleting by uri."""
    jena = FakeJena()
    _doc_graph(jena, DOC_KEY, DOC)
    store = Store(jena, fail_plan=True)
    ours = store.add_node(DOC, {"Resource", "DataModule"})

    with pytest.raises(RuntimeError, match="cannot plan the wipe"):
        _ingest(jena, store)

    assert ours in store.nodes
    assert not any("DETACH DELETE" in q for q in store.queries), (
        "the run wiped without being able to tell its own nodes from another "
        "service's"
    )


def test_the_refusal_reason_is_pure_and_never_reads_the_uri():
    """Stated as a test because it is the ruling: "No arm identifies ownership
    by matching an address." The function is given labels, keys and a citation
    count, and there is no parameter for the uri to arrive in."""
    import inspect

    params = list(inspect.signature(_wipe_refusal_reason).parameters)
    assert params == ["labels", "keys", "cites"], (
        f"the refusal must not be able to see an address: {params}"
    )
    assert _wipe_refusal_reason(["Resource"], ["uri", "title"], 0) is None
    assert ":Source" in _wipe_refusal_reason(["Source"], ["uri"], 0)
    assert "CITES" in _wipe_refusal_reason(["Resource"], ["uri", "x"], 3)


# --------------------------------------------------------------------------- #
# The count guard, from the other side; and the two clauses as STATEMENTS.
#
# Found by mutation, 2026-12-10: ten of thirteen mutants died against the suite
# above, and the three survivors are all here. A guard that no test can turn off
# is not an instrument, and a clause the fake honours by parameter is a clause
# the asset is not tested for.
# --------------------------------------------------------------------------- #
def test_the_guard_refuses_when_the_store_deletes_less_than_the_plan():
    """The mirror of the over-delete case, and the one that keeps the count
    guard alive.

    `over_delete` proves the guard notices a store that takes too much. Nothing
    proved it notices a store that takes too little, so the `deleted !=
    len(delete_ids)` arm could be removed and the suite stayed green. A delete
    that silently leaves a planned node is the realistic shape of that: a
    partial wipe, after which an import would merge new triples on top of nodes
    the run believes are gone.
    """
    jena = FakeJena()
    _doc_graph(jena, DOC_KEY, DOC, extra=DOC_HAS_STEP)
    store, ours, _theirs, _answer = _store_with_a_twin(jena)
    store.under_delete = {ours}

    with pytest.raises(RuntimeError, match=r"deleted 0 node\(s\) but planned 1"):
        _ingest(jena, store)

    assert ours in store.nodes, "the fake was meant to leave the planned node"
    assert not any("n10s.rdf.import.fetch" in q for q in store.queries), (
        "the import ran on top of a partial wipe"
    )


def test_both_refusal_clauses_travel_in_the_statement_the_asset_sends():
    """Belt to `_refused_from`'s braces.

    The behavioural tests above now fail if either clause is deleted, because
    the fake reads the statement. This asserts the text directly as well, so the
    clauses stay pinned even if a later fake goes back to trusting the
    parameter. Both sites are exercised by one run: the stamp fires for every
    imported uri, and the restore fires because OTHER cites a node whose twin is
    refused.
    """
    jena = FakeJena()
    _doc_graph(jena, DOC_KEY, DOC, extra=DOC_HAS_STEP)
    _doc_graph(jena, OTHER_KEY, OTHER, extra=[(OTHER, REFERS, DOC_STEP)])
    store = Store(jena)
    store.add_node(DOC_STEP, {"Resource", "DataModule"})
    theirs = store.add_node(
        DOC_STEP, {"Source"}, props={"label": "x", "type": "doc", "uri": DOC_STEP}
    )
    other = store.add_node(OTHER, {"Resource", "DataModule"})
    store.add_rel(other, "refersToDataModule", theirs)
    store.add_rel(other, "refersToDataModule", store._by_uri(DOC_STEP)[0]["id"])

    _ingest(jena, store)

    stamps = [q for q in store.queries if "SET n:" in q]
    restores = [q for q in store.queries if "MERGE (a)-[r:" in q]
    assert stamps, "the domain stamp never ran, so its clause is unobserved here"
    assert restores, "the edge restore never ran, so its clause is unobserved here"
    for q in stamps:
        assert "WHERE NOT elementId(n) IN $refused_ids" in q, (
            f"the domain stamp may write into a node the wipe refused: {q}"
        )
    for q in restores:
        assert "WHERE NOT elementId(b) IN $refused_ids" in q, (
            f"the restore may MERGE an edge onto a node the wipe refused: {q}"
        )

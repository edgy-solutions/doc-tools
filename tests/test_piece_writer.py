"""The piece writer: create-only, and the replace with no caller
(doc_tools/utils/piece_writer.py).

Offline: Neo4j and Weaviate are doubles. The Neo4j double answers each of the
writer's statements from the rows it was given; it does not execute Cypher, so
the statements' own text is sealed separately below (no merge, one delete and
only in the replace, every match scoped to the document).
"""
import ast
import hashlib
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from doc_tools.utils import piece_writer as pw
from doc_tools.utils.md_structure import extract_structure, stamp

DOC = "ops.restart"
SCOPE = "ops-internal"
TEXT = """# Restart the service

Intro prose.

## Steps

1. Stop the service.
   > [!WARNING]
   > Drain traffic first.
2. Start the service.
   1. Check the log.

> [!NOTE]
> After the steps.

## Glossary

**Drain**: move traffic away.
"""


def _rows(text=TEXT, doc_id=DOC, scope=SCOPE):
    return stamp(extract_structure(text, doc_id, title="restart"), doc_id=doc_id,
                 source="https://git.example/ops/playbooks.git", path="runbooks/restart.md",
                 revision="a" * 40, access_scope=scope)


# --------------------------------------------------------------------------- #
# Doubles
# --------------------------------------------------------------------------- #
class FakeTx:
    """Answers the writer's statements from an in-memory node list.

    Each node carries an element id (``_id``) and its labels (``_labels``).
    Nodes created or deleted in the transaction are held as pending until the
    double commits them.
    """

    def __init__(self, store, lose_edge=False, foreign_appears=False, race=False,
                 crossing=0, lose_delete=False, lose_set=False, short_kind=None,
                 before_claim=None):
        self.store, self.lose_edge = store, lose_edge
        # Runs once, just before a name is claimed: what another transaction
        # commits while this one is open. A claim sees it, as a MERGE on a
        # unique name waits for and then sees the other's commit.
        self.before_claim = before_claim
        self.short_kind = short_kind
        self.foreign_appears, self.race = foreign_appears, race
        self.crossing, self.lose_delete, self.lose_set = crossing, lose_delete, lose_set
        self.statements = []

    def _live(self):
        gone, sets = set(self.store.pending_deleted), self.store.pending_set
        return [dict(x, review_status=sets[x["_id"]]) if x["_id"] in sets else x
                for x in self.store.nodes if x["_id"] not in gone] + self.store.pending

    def _names(self):
        if self.store.pending_names is None:
            self.store.pending_names = dict(self.store.names)
        return self.store.pending_names

    def _decided(self, params):
        live = self._live()
        for d in params["decisions"]:
            for x in live:
                if (x["doc_id"], x["piece_id"], x.get("text_sha256")) == (
                        params["doc_id"], d["piece_id"], d["text_sha256"]):
                    yield d, x

    def run(self, query, **params):
        self.statements.append((query, params))
        doc = params.get("doc_id")
        if query.startswith("UNWIND $decisions AS d MATCH") and "SET " not in query:
            return _Result([{"piece_id": x["piece_id"], "review_status": x["review_status"],
                             "written_by": x.get("written_by")}
                            for _, x in self._decided(params)])
        if query.startswith("UNWIND $decisions AS d MATCH"):
            hits = list(self._decided(params))
            if self.lose_set:
                hits = hits[1:]
            for d, x in hits:
                self.store.pending_set[x["_id"]] = d["review_status"]
            return _Result([{"n": len(hits)}])
        if query.startswith("MATCH (p:Piece {doc_id: $doc_id}) RETURN p.piece_id"):
            return _Result([{"piece_id": x["piece_id"], "review_status": x["review_status"]}
                            for x in self._live() if x["doc_id"] == doc])
        if query.startswith("MATCH (p:Piece {doc_id: $doc_id}) RETURN count"):
            n = len([x for x in self._live() if x["doc_id"] == doc]) + (1 if self.race else 0)
            return _Result([{"n": n}])
        if query.startswith("MATCH (p:Piece {doc_id: $doc_id}) RETURN elementId"):
            return _Result([{"id": x["_id"], "labels": list(x["_labels"]),
                             "written_by": x.get("written_by")}
                            for x in self._live() if x["doc_id"] == doc])
        if query.startswith("MATCH (p:Piece {doc_id: $doc_id})-[r]-(o)"):
            return _Result([{"n": self.crossing}])
        if query.startswith("MATCH (p:Piece {doc_id: $doc_id}) WHERE elementId(p) IN $ids"):
            hit = [x["_id"] for x in self.store.nodes
                   if x["_id"] in params["ids"] and x["doc_id"] == doc]
            if self.lose_delete:
                hit = hit[1:]
            self.store.pending_deleted = hit
            return _Result([{"n": len(hit)}])
        if query.startswith("MATCH (p:Piece {page_iri: $page_iri}) WHERE p.doc_id <> $doc_id"):
            return _Result([{"n": len([x for x in self._live() if x["doc_id"] != doc
                                       and x.get("page_iri") == params["page_iri"]])}])
        if query == pw._PAGE_TAKEN_ELSEWHERE:
            return _Result([{"n": len([x for x in self._live()
                                       if x["doc_id"] not in params["doc_ids"]
                                       and x.get("page_iri") == params["page_iri"]])}])
        if query == pw._CLAIM_NAME:
            if self.before_claim is not None:
                hook, self.before_claim = self.before_claim, None
                hook(self.store)
            names, name = self._names(), params["page_iri"]
            if name not in names and name in self.store.names:
                names[name] = self.store.names[name]        # committed meanwhile
            names.setdefault(name, doc)
            return _Result([{"owner": names[name]}])
        if query == pw._NAME_OWNER:
            names = self._names()
            return _Result([{"owner": names[params["page_iri"]]}]
                           if params["page_iri"] in names else [])
        if query == pw._RELEASE_NAMES:
            names = self._names()
            gone = [k for k, v in names.items() if v == doc
                    and (params["page_iri"] is None or k != params["page_iri"])]
            for k in gone:
                del names[k]
            return _Result([{"n": len(gone)}])
        if query == pw._HAND_OVER:
            names = self._names()
            if names.get(params["page_iri"]) != params["from_doc_id"]:
                return _Result([{"n": 0}])
            names[params["page_iri"]] = doc
            return _Result([{"n": 1}])
        if query.startswith("MATCH (p:Piece) WHERE p.doc_id <> $doc_id"):
            n = len([x for x in self._live() if x["doc_id"] != doc])
            if self.foreign_appears and self.store.pending:
                n += 1
            return _Result([{"n": n}])
        if query.startswith("UNWIND $rows AS r CREATE (p:Piece:"):
            label = re.search(r"CREATE \(p:Piece:(\w+)\)", query).group(1)
            self.store.pending = [dict(r, _labels=("Piece", label), _id=self.store.mint())
                                  for r in params["rows"]]
            by_kind = {}
            for r in params["rows"]:
                by_kind[r["kind"]] = by_kind.get(r["kind"], 0) + 1
            if self.short_kind:
                by_kind[self.short_kind] -= 1   # the store reports one fewer
            return _Result([{"kind": k, "n": n} for k, n in by_kind.items()])
        if "CREATE (c)-[:PART_OF]->(p)" in query:
            ids = {r["piece_id"] for r in self.store.pending}
            n = sum(1 for r in self.store.pending
                    if r["parent_id"] != doc and r["parent_id"] in ids)
            self.store.pending_edges = {doc: n}
            return _Result([{"n": n - (1 if self.lose_edge else 0)}])
        raise AssertionError(f"unexpected statement: {query[:60]}")


class _Result(list):
    def single(self):
        return self[0] if self else None


class FakeNeo4j:
    def __init__(self, nodes=None, names=None, **tx_knobs):
        self._next = 0
        self.names = dict(names or {})       # committed name records: page_iri -> doc_id
        self.nodes = []
        for n in nodes or []:
            n = dict(n)
            n.setdefault("_labels", ("Piece", "PLAYBOOK"))
            n.setdefault("_id", self.mint())
            self.nodes.append(n)
        self.edges_by_doc = {}
        self._reset()
        self.tx_knobs = tx_knobs
        self.queries, self.transactions = [], []

    def mint(self):
        self._next += 1
        return f"e:{self._next}"

    @property
    def edges(self):
        return sum(self.edges_by_doc.values())

    def _reset(self):
        self.pending, self.pending_edges, self.pending_deleted = [], {}, []
        self.pending_set = {}
        self.pending_names = None

    def execute_query(self, query, params=None):
        self.queries.append((query, params or {}))
        if query.startswith("MATCH (p:Piece {doc_id: $doc_id}) RETURN count"):
            return [{"n": len([x for x in self.nodes if x["doc_id"] == params["doc_id"]])}]
        if query in pw.PIECE_INDEXES or query == pw.PAGE_NAME_CONSTRAINT:
            return []
        if query == pw._NAME_OWNER:
            name = params["page_iri"]
            return [{"owner": self.names[name]}] if name in self.names else []
        if query == pw._PAGE_TAKEN_ELSEWHERE:
            return [{"n": len([x for x in self.nodes if x["doc_id"] not in params["doc_ids"]
                               and x.get("page_iri") == params["page_iri"]])}]
        if query.startswith("MATCH (p:Piece {page_iri: $page_iri}) WHERE p.doc_id <> $doc_id"):
            return [{"n": len([x for x in self.nodes if x["doc_id"] != params["doc_id"]
                               and x.get("page_iri") == params["page_iri"]])}]
        raise AssertionError(f"unexpected query: {query[:60]}")

    def execute_write(self, work):
        tx = FakeTx(self, **self.tx_knobs)
        self.transactions.append(tx)
        self._reset()
        try:
            result = work(tx)
        except BaseException:
            self._reset()                                # rolled back
            raise
        gone = set(self.pending_deleted)                 # committed
        for doc in {x["doc_id"] for x in self.nodes if x["_id"] in gone}:
            self.edges_by_doc.pop(doc, None)
        sets = self.pending_set
        self.nodes = [dict(x, review_status=sets[x["_id"]]) if x["_id"] in sets else x
                      for x in self.nodes if x["_id"] not in gone] + self.pending
        self.edges_by_doc.update(self.pending_edges)
        if self.pending_names is not None:
            self.names = self.pending_names
        self._reset()
        return result


def _matches(obj, flt):
    """Evaluate a Weaviate v4 filter (a value, or an and of values) on a row."""
    parts = getattr(flt, "filters", None)
    if parts is not None:
        assert type(flt).__name__ == "_FilterAnd", type(flt).__name__
        return all(_matches(obj, f) for f in parts)
    op = flt.operator.name
    assert op in ("EQUAL", "NOT_EQUAL"), op
    return (obj.get(flt.target) == flt.value) == (op == "EQUAL")


class FakeCollection:
    def __init__(self, props, objects, lose_insert=False, fail_cleanup=False,
                 cleanup_takes_new=None):
        self.props, self.objects, self.lose_insert = props, objects, lose_insert
        self.fail_cleanup = fail_cleanup
        self.cleanup_takes_new = cleanup_takes_new   # an ingest id: also take one of its rows
        self.deleted, self.deleted_many, self.updated = [], [], []
        self.fail_update = self.lose_update = self.strip_vector_on_update = False
        self.query = SimpleNamespace(fetch_objects=self._fetch)
        self.config = SimpleNamespace(get=lambda: SimpleNamespace(
            properties=[SimpleNamespace(name=p) for p in self.props]))
        self.data = SimpleNamespace(insert=self._insert, delete_by_id=self._delete,
                                    delete_many=self._delete_many, update=self._update)
        self.aggregate = SimpleNamespace(over_all=self._over_all)

    def _insert(self, uuid, properties, vector):
        assert vector, "every row is inserted with a vector"
        if uuid in self.objects:
            raise AssertionError("insert over an existing uuid")
        if not self.lose_insert:
            self.objects[uuid] = dict(properties, _vector=vector)

    def _delete(self, uuid):
        self.deleted.append(uuid)
        self.objects.pop(uuid, None)

    def _delete_many(self, where):
        self.deleted_many.append(where)
        if self.fail_cleanup:
            raise RuntimeError("cleanup down")
        for uuid in [u for u, o in self.objects.items() if _matches(o, where)]:
            del self.objects[uuid]
        if self.cleanup_takes_new:
            uuid = next(u for u, o in self.objects.items()
                        if o.get("ingest_id") == self.cleanup_takes_new)
            del self.objects[uuid]

    def _update(self, uuid, properties):
        """A PATCH: it merges properties into an existing object, never creates one."""
        uuid = str(uuid)
        if uuid not in self.objects:
            raise AssertionError("update of a missing object")
        if self.fail_update and self.updated:
            raise RuntimeError("update down")
        self.updated.append((uuid, dict(properties)))
        if self.lose_update:
            return
        self.objects[uuid].update(properties)
        if self.strip_vector_on_update:
            self.objects[uuid]["_vector"] = None

    def _fetch(self, filters, limit, return_properties, include_vector):
        hits = [(u, o) for u, o in self.objects.items() if _matches(o, filters)][:limit]
        return SimpleNamespace(objects=[SimpleNamespace(
            uuid=u, properties={k: o.get(k) for k in return_properties},
            vector={"default": o.get("_vector")} if include_vector and o.get("_vector") else {})
            for u, o in hits])

    def _over_all(self, filters, total_count):
        assert total_count
        return SimpleNamespace(total_count=sum(
            1 for o in self.objects.values() if _matches(o, filters)))


class FakeWeaviate:
    def __init__(self, exists=False, props=None, objects=None, lose_insert=False,
                 fail_cleanup=False):
        self.created = []
        self.coll = FakeCollection(
            props if props is not None else [p for p, _ in pw.PROPERTIES],
            dict(objects or {}), lose_insert, fail_cleanup)
        self._exists = exists
        self.collections = SimpleNamespace(exists=lambda n: self._exists,
                                           create=self._create, get=lambda n: self.coll)

    def _create(self, name, properties):
        self.created.append((name, [p.name for p in properties]))
        self._exists = True


def _embed(text):
    return [float(len(text)), 1.0]


def _write(neo=None, wv=None, rows=None, **kw):
    neo = neo if neo is not None else FakeNeo4j()
    wv = wv if wv is not None else FakeWeaviate()
    args = dict(doc_id=DOC, domain="playbook", domain_label="PLAYBOOK",
                ingest_id="run-1", embed=_embed)
    args.update(kw)
    out = pw.write_new_document(neo, wv, rows if rows is not None else _rows(), **args)
    return out, neo, wv


# --------------------------------------------------------------------------- #
# A new document
# --------------------------------------------------------------------------- #
def test_a_new_document_gets_every_piece_its_edges_and_its_vector_rows():
    out, neo, wv = _write()
    assert out["by_kind"] == {"section": 3, "procedure": 1, "step": 3, "warning": 2, "term": 1}
    assert out["pieces"] == 10 and out["edges"] == 9 and neo.edges == 9
    assert out["vector_rows"] == 2 and out["review"] == {pw.NOT_REQUIRED: 10}
    assert len(neo.nodes) == 10
    assert len(wv.coll.objects) == 2


def test_every_node_carries_scope_source_review_and_owner_and_no_uri():
    _, neo, _ = _write()
    for n in neo.nodes:
        assert n["_labels"] == ("Piece", "PLAYBOOK")
        assert n["access_scope"] == SCOPE and n["review_status"] == pw.NOT_REQUIRED
        assert n["written_by"] == pw.WRITTEN_BY
        assert n["source"] and n["path"] and n["revision"] and n["text_sha256"]
        assert n["piece_id"].startswith(DOC)
        assert "uri" not in n


def test_a_row_that_carries_a_uri_is_stored_with_none():
    # The XML sync wipe matches on `uri` with no label, so a piece holding one
    # could be taken by another document's ingest. The rows the extractor
    # makes carry none, so this feeds one on every row.
    rows = _rows()
    for i, r in enumerate(rows):
        r["uri"] = f"http://example.invalid/thing-{i}"
    assert all("uri" not in n for n in pw.node_rows(rows, DOC))
    _, neo, wv = _write(rows=rows)
    assert len(neo.nodes) == 10 and all("uri" not in n for n in neo.nodes)
    assert all("uri" not in o for o in wv.coll.objects.values())


def test_node_properties_are_storable_values():
    _, neo, _ = _write()
    for n in neo.nodes:
        for k, v in n.items():
            if k == "_labels":
                continue
            ok = v is None or isinstance(v, (str, int, float, bool)) or (
                isinstance(v, list) and len({type(x) for x in v}) <= 1)
            assert ok, k


def test_the_procedure_row_joins_steps_and_attached_warnings_in_line_order():
    _, _, wv = _write()
    rows = {o["kind"]: o for o in wv.coll.objects.values()}
    proc = rows["procedure"]
    nodes = {r["piece_id"]: r for r in _rows()}
    members = [nodes[i] for i in proc["piece_ids"][1:]]
    assert [m["kind"] for m in members] == ["step", "warning", "step", "step", "warning"]
    assert proc["text"] == "\n".join(m["text"] for m in members)
    assert proc["text_sha256"] == hashlib.sha256(proc["text"].encode()).hexdigest()
    assert rows["term"]["text"] == nodes[rows["term"]["piece_id"]]["text"]
    for o in wv.coll.objects.values():
        assert o["access_scope"] == SCOPE and o["review_status"] == pw.NOT_REQUIRED
        assert o["ingest_id"] == "run-1" and o["doc_id"] == DOC and o["domain"] == "playbook"


def test_a_section_warning_is_in_no_vector_row():
    text = "# Top\n\n> [!NOTE]\n> Read first.\n\n## Steps\n\n1. one\n2. two\n"
    rows = _rows(text)
    assert [r["kind"] for r in rows].count("warning") == 1
    _, _, wv = _write(rows=rows)
    assert [o["kind"] for o in wv.coll.objects.values()] == ["procedure"]
    proc = next(iter(wv.coll.objects.values()))
    assert all(not i.endswith("warning-001") for i in proc["piece_ids"])


def test_the_row_uuid_is_its_piece_its_text_and_its_ingest():
    _, _, wv = _write()
    for uuid, o in wv.coll.objects.items():
        assert uuid == pw.row_uuid(o)
    _, _, wv2 = _write(ingest_id="run-2")
    assert not set(wv.coll.objects) & set(wv2.coll.objects)


def test_the_collection_is_created_with_every_piece_property():
    _, _, wv = _write()
    assert wv.created == [(pw.COLLECTION, [p for p, _ in pw.PROPERTIES])]
    assert pw.COLLECTION != "DocumentChunk"


def test_an_existing_collection_missing_a_property_is_refused_not_repaired():
    neo = FakeNeo4j()
    wv = FakeWeaviate(exists=True, props=["text", "doc_id"])
    with pytest.raises(pw.PieceWriteError) as e:
        _write(neo, wv)
    assert e.value.checks == ["collection"]
    assert not wv.created and not wv.coll.objects and not neo.transactions


# --------------------------------------------------------------------------- #
# Create-only: a document that has pieces is refused
# --------------------------------------------------------------------------- #
def test_a_document_with_pieces_in_neo4j_is_refused_before_any_write():
    neo = FakeNeo4j(nodes=[{"doc_id": DOC, "piece_id": DOC + "_x", "kind": "section"}])
    wv = FakeWeaviate()
    with pytest.raises(pw.PiecesExistError) as e:
        _write(neo, wv)
    assert e.value.store == "neo4j" and e.value.checks == ["pieces_exist"]
    assert not wv.coll.objects and not neo.transactions and len(neo.nodes) == 1


def test_a_document_with_rows_in_weaviate_is_refused_before_any_write():
    neo = FakeNeo4j()
    wv = FakeWeaviate(exists=True, objects={"u": {"doc_id": DOC}})
    with pytest.raises(pw.PiecesExistError) as e:
        _write(neo, wv)
    assert e.value.store == "weaviate"
    assert list(wv.coll.objects) == ["u"] and not neo.transactions and not neo.nodes


def test_pieces_that_appear_before_the_transaction_are_refused_inside_it_and_undone():
    neo = FakeNeo4j(race=True)
    wv = FakeWeaviate(exists=True, objects={"other": {"doc_id": "ops.other"}})
    with pytest.raises(pw.PiecesExistError):
        _write(neo, wv)
    assert not neo.nodes and neo.edges == 0
    assert list(wv.coll.objects) == ["other"] and len(wv.coll.deleted) == 2


def test_another_document_is_never_counted_as_this_ones():
    other = [{"doc_id": "ops.other", "piece_id": "ops.other_x", "kind": "section"}]
    out, neo, _ = _write(FakeNeo4j(nodes=other))
    assert out["pieces"] == 10 and len(neo.nodes) == 11


# --------------------------------------------------------------------------- #
# Count checks roll back, and undo exactly what this call inserted
# --------------------------------------------------------------------------- #
def test_a_lost_edge_rolls_back_the_transaction_and_undoes_only_this_calls_rows():
    neo = FakeNeo4j(lose_edge=True)
    wv = FakeWeaviate(exists=True, objects={"other": {"doc_id": "ops.other"}})
    with pytest.raises(pw.PieceWriteError) as e:
        _write(neo, wv)
    assert e.value.checks == ["part_of_edges"]
    assert not neo.nodes and neo.edges == 0
    assert list(wv.coll.objects) == ["other"]
    assert "other" not in wv.coll.deleted and len(wv.coll.deleted) == 2


def test_a_kind_count_short_of_the_plan_rolls_back_and_undoes_this_calls_rows():
    neo = FakeNeo4j(short_kind="step")
    wv = FakeWeaviate(exists=True, objects={"other": {"doc_id": "ops.other"}})
    with pytest.raises(pw.PieceWriteError) as e:
        _write(neo, wv)
    assert e.value.checks == ["written_by_kind"]
    assert not neo.nodes and neo.edges == 0
    assert list(wv.coll.objects) == ["other"]
    assert "other" not in wv.coll.deleted and len(wv.coll.deleted) == 2


def test_a_change_to_another_documents_pieces_rolls_back():
    other = [{"doc_id": "ops.other", "piece_id": "ops.other_x", "kind": "section"}]
    neo = FakeNeo4j(nodes=other, foreign_appears=True)
    wv = FakeWeaviate()
    with pytest.raises(pw.PieceWriteError) as e:
        _write(neo, wv)
    assert e.value.checks == ["other_documents"]
    assert [n["piece_id"] for n in neo.nodes] == ["ops.other_x"] and not wv.coll.objects


def test_a_vector_row_that_was_not_stored_refuses_before_neo4j():
    neo = FakeNeo4j()
    wv = FakeWeaviate(lose_insert=True)
    with pytest.raises(pw.PieceWriteError) as e:
        _write(neo, wv)
    assert e.value.checks == ["vector_count"] and not neo.transactions


def test_a_failed_undo_is_reported_with_counts():
    neo = FakeNeo4j(lose_edge=True)
    wv = FakeWeaviate()

    def refuse(uuid):
        raise RuntimeError("down")

    wv.coll.data.delete_by_id = refuse
    with pytest.raises(pw.PieceWriteError) as e:
        _write(neo, wv)
    assert e.value.checks == ["part_of_edges", "undo"]
    assert "2 vector rows inserted, 0 deleted" in str(e.value)


def test_an_embedding_failure_writes_nothing_anywhere():
    neo, wv = FakeNeo4j(), FakeWeaviate()

    def down(text):
        raise ConnectionError("no gateway")

    with pytest.raises(pw.PieceWriteError) as e:
        _write(neo, wv, embed=down)
    assert e.value.checks == ["vector"]
    assert not wv.created and not wv.coll.objects and not neo.queries and not neo.transactions


def test_an_empty_vector_writes_nothing():
    neo, wv = FakeNeo4j(), FakeWeaviate()
    with pytest.raises(pw.PieceWriteError):
        _write(neo, wv, embed=lambda t: [])
    assert not wv.coll.objects and not neo.transactions


# --------------------------------------------------------------------------- #
# The write-side conservation checks
# --------------------------------------------------------------------------- #
def _broken(mutate):
    rows = _rows()
    mutate(rows)
    with pytest.raises(pw.PieceWriteError) as e:
        pw.node_rows(rows, DOC)
    return e.value.checks


def _step(rows):
    return next(r for r in rows if r["kind"] == "step")


def test_each_check_refuses_by_name():
    assert _broken(lambda r: r.clear()) == ["empty"]
    assert _broken(lambda r: r[1].update(doc_id="ops.other")) == ["doc_id"]
    assert _broken(lambda r: r[1].update(piece_id="elsewhere_x")) == ["piece_id_prefix", "parent"]
    assert _broken(lambda r: r.append(dict(r[-1]))) == ["piece_id_unique"]
    assert _broken(lambda r: _step(r).update(parent_id=DOC)) == ["parent"]
    assert _broken(lambda r: r[0].update(parent_id="nowhere")) == ["parent"]
    assert _broken(lambda r: r[1].update(kind="chapter")) == ["kind"]
    for field in ("source", "path", "revision"):
        assert _broken(lambda r, f=field: r[2].update({f: " "})) == ["stamp"]
    assert _broken(lambda r: r[2].update(access_scope=" ")) == ["stamp", "scope"]
    assert _broken(lambda r: r[2].update(text="changed")) == ["text_hash"]
    assert _broken(lambda r: r[2].update(access_scope="public")) == ["scope"]
    assert _broken(lambda r: _step(r).update(review_required=True)) == ["review"]


def test_a_document_whose_every_row_has_no_scope_writes_nothing():
    rows = _rows()
    for r in rows:
        r["access_scope"] = ""
    assert _broken(lambda r: [x.update(access_scope="") for x in r]) == ["stamp"]
    neo, wv = FakeNeo4j(), FakeWeaviate()
    with pytest.raises(pw.PieceWriteError) as e:
        _write(neo, wv, rows=rows)
    assert e.value.checks == ["stamp"]
    assert not wv.created and not wv.coll.objects and not neo.queries and not neo.transactions
    assert not neo.nodes and neo.edges == 0


def test_a_piece_id_equal_to_the_document_id_is_refused():
    assert "piece_id_prefix" in _broken(lambda r: r[0].update(piece_id=DOC))


def test_a_refused_document_writes_nothing():
    rows = _rows()
    rows[2]["access_scope"] = ""
    neo, wv = FakeNeo4j(), FakeWeaviate()
    with pytest.raises(pw.PieceWriteError):
        _write(neo, wv, rows=rows)
    assert not wv.created and not wv.coll.objects and not neo.queries and not neo.transactions


def test_an_empty_ingest_id_is_refused():
    with pytest.raises(pw.PieceWriteError) as e:
        _write(ingest_id=" ")
    assert e.value.checks == ["ingest_id"]


@pytest.mark.parametrize("label", ["playbook", "PLAY BOOK", "X) DETACH DELETE (n", "", None])
def test_a_label_that_is_not_an_upper_case_identifier_is_refused(label):
    neo, wv = FakeNeo4j(), FakeWeaviate()
    with pytest.raises(ValueError):
        _write(neo, wv, domain_label=label)
    assert not neo.queries and not wv.coll.objects


# --------------------------------------------------------------------------- #
# Review status
# --------------------------------------------------------------------------- #
def _reviewed(statuses):
    rows = _rows()
    steps = [r for r in rows if r["kind"] == "step"]
    for r, st in zip(steps, statuses):
        r.update(review_required=True, review_status=st)
    return rows


@pytest.mark.parametrize("statuses,expected", [
    (["approved"], "approved"),
    (["approved", "unreviewed"], "unreviewed"),
    (["unreviewed", "rejected", "approved"], "rejected"),
])
def test_a_vector_row_carries_the_least_reviewed_status_of_its_pieces(statuses, expected):
    out, neo, wv = _write(rows=_reviewed(statuses))
    proc = next(o for o in wv.coll.objects.values() if o["kind"] == "procedure")
    assert proc["review_status"] == expected
    term = next(o for o in wv.coll.objects.values() if o["kind"] == "term")
    assert term["review_status"] == pw.NOT_REQUIRED
    stored = {n["piece_id"]: n["review_status"] for n in neo.nodes if n["kind"] == "step"}
    assert sorted(stored.values()) == sorted(statuses + [pw.NOT_REQUIRED] * (3 - len(statuses)))
    assert sum(out["review"].values()) == 10


def test_an_unreviewed_piece_is_written_not_hidden():
    out, neo, _ = _write(rows=_reviewed(["unreviewed"] * 3))
    assert out["pieces"] == 10 and out["review"]["unreviewed"] == 3
    assert len([n for n in neo.nodes if n["review_status"] == "unreviewed"]) == 3


# --------------------------------------------------------------------------- #
# The statements themselves: create-only and scoped to one document
# --------------------------------------------------------------------------- #
def _docstrings(tree):
    """The docstring constants, which are prose, not statements."""
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                out.add(id(first.value))
    return out


def _cypher_strings():
    tree = ast.parse(Path(pw.__file__).read_text(encoding="utf-8"))
    prose = _docstrings(tree)
    out = []
    for node in ast.walk(tree):
        if id(node) in prose:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if re.search(r"\b(MATCH|CREATE|UNWIND|RETURN)\b", node.value):
                out.append(node.value)
    return out


def _is_cypher(value):
    return isinstance(value, str) and re.search(r"\b(MATCH|CREATE|UNWIND|RETURN)\b", value)


def _cypher_by_function():
    """Each function's Cypher: its own literals, and the module constants it names."""
    tree = ast.parse(Path(pw.__file__).read_text(encoding="utf-8"))
    prose = _docstrings(tree)
    named = {}
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)):
            value = node.value
            if isinstance(value, ast.Constant) and _is_cypher(value.value):
                named[node.targets[0].id] = value.value
    out = {}
    for fn in tree.body:
        if isinstance(fn, ast.FunctionDef):
            out[fn.name] = [n.value for n in ast.walk(fn)
                            if isinstance(n, ast.Constant) and _is_cypher(n.value)
                            and id(n) not in prose]
            names = dict.fromkeys(n.id for n in ast.walk(fn)
                                  if isinstance(n, ast.Name) and n.id in named)
            out[fn.name] += [named[name] for name in names]
    return out


# The name record's statements (saf, 2027-01-02), word for word. They are the
# only statements that reach a node that is not a :Piece, and the seals below
# allow them by these exact strings and no other.
_NAME_PINNED = {
    "_NAME_OWNER": "MATCH (n:PageName {page_iri: $page_iri}) RETURN n.doc_id AS owner",
    "_CLAIM_NAME": "MERGE (n:PageName {page_iri: $page_iri}) "
                   "ON CREATE SET n.doc_id = $doc_id RETURN n.doc_id AS owner",
    "_RELEASE_NAMES": "MATCH (n:PageName {doc_id: $doc_id}) "
                      "WHERE $page_iri IS NULL OR n.page_iri <> $page_iri "
                      "DELETE n RETURN count(*) AS n",
    "_HAND_OVER": "MATCH (n:PageName {page_iri: $page_iri, doc_id: $from_doc_id}) "
                  "SET n.doc_id = $doc_id RETURN count(n) AS n",
}


@pytest.mark.parametrize("name", sorted(_NAME_PINNED))
def test_each_name_record_statement_is_pinned_word_for_word(name):
    assert getattr(pw, name) == _NAME_PINNED[name]


def test_the_module_issues_no_merge_remove_call_or_set_of_labels():
    # The one MERGE is the name claim (saf, 2027-01-02). A MERGE on a piece
    # would update a node this call did not create; the claim's is the record.
    texts = _cypher_strings()
    cypher = " ".join(t for t in texts if t not in _NAME_PINNED.values())
    assert "CREATE" in cypher and "MATCH" in cypher
    for word in ("MERGE", "REMOVE", "CALL", "apoc"):
        assert not re.search(rf"\b{word}\b", cypher), word
    assert [t for t in texts if re.search(r"\bMERGE\b", t)] == [_NAME_PINNED["_CLAIM_NAME"]]
    assert not re.search(r"\b(REMOVE|CALL|apoc)\b", " ".join(texts))


def test_the_one_piece_delete_is_by_selected_element_ids_and_the_one_name_delete_a_release():
    release = _NAME_PINNED["_RELEASE_NAMES"]
    by_fn = _cypher_by_function()
    deletes = [(fn, t) for fn, texts in by_fn.items() for t in texts
               if re.search(r"\b(DELETE|DETACH)\b", t) and t != release]
    assert sorted(fn for fn, _ in deletes) == ["_move_in_transaction",
                                               "_replace_in_transaction"], deletes
    (text,) = {t for _, t in deletes}
    assert "MATCH (p:Piece {doc_id: $doc_id}) WHERE elementId(p) IN $ids" in text
    # Module-level strings (outside any function) carry no other delete.
    assert not [t for t in _cypher_strings() if re.search(r"\b(DELETE|DETACH)\b", t)
                and t not in (text, release)]
    assert sorted(fn for fn, texts in by_fn.items() if release in texts) == [
        "_move_in_transaction", "_replace_in_transaction"]


# Every statement of the replace transaction, word for word (rev-a R2, R3). A
# substring or a node pattern cannot see an OR that widens a WHERE.
_PINNED = {
    "_COUNT_DOCUMENT": "MATCH (p:Piece {doc_id: $doc_id}) RETURN count(p) AS n",
    "_SELECT_OLD": "MATCH (p:Piece {doc_id: $doc_id}) "
                   "RETURN elementId(p) AS id, labels(p) AS labels, p.written_by AS written_by",
    "_CROSSING_EDGES": "MATCH (p:Piece {doc_id: $doc_id})-[r]-(o) "
                       "WHERE NOT o:Piece OR o.doc_id <> $doc_id RETURN count(r) AS n",
    "_DELETE_SELECTED": "MATCH (p:Piece {doc_id: $doc_id}) WHERE elementId(p) IN $ids "
                        "DETACH DELETE p RETURN count(*) AS n",
    "_OTHER_DOCUMENTS": "MATCH (p:Piece) WHERE p.doc_id <> $doc_id RETURN count(p) AS n",
    "_PART_OF_EDGES": "MATCH (c:Piece {doc_id: $doc_id}) WHERE c.parent_id <> $doc_id "
                      "MATCH (p:Piece {doc_id: $doc_id, piece_id: c.parent_id}) "
                      "CREATE (c)-[:PART_OF]->(p) RETURN count(*) AS n",
}
_CREATE_NODES = re.compile(
    r"UNWIND \$rows AS r CREATE \(p:Piece:[A-Z][A-Z0-9_]*\) SET p = r "
    r"RETURN p\.kind AS kind, count\(p\) AS n")


@pytest.mark.parametrize("name", sorted(_PINNED))
def test_each_replace_statement_is_pinned_word_for_word(name):
    assert getattr(pw, name) == _PINNED[name]


def test_the_replace_transaction_names_its_statements_and_writes_no_other():
    fn = next(f for f in ast.parse(Path(pw.__file__).read_text(encoding="utf-8")).body
              if isinstance(f, ast.FunctionDef) and f.name == "_replace_in_transaction")
    assert not [n.value for n in ast.walk(fn) if isinstance(n, ast.Constant)
                and _is_cypher(n.value)], "an inline statement in the replace"
    neo, wv = _seeded()
    _replace(neo, wv)
    issued = [q for q, _ in neo.transactions[-1].statements]
    for q in issued:
        assert (q in _PINNED.values() or _CREATE_NODES.fullmatch(q)
                or q in (_NAME_PINNED["_CLAIM_NAME"], _NAME_PINNED["_RELEASE_NAMES"])), q
    assert set(_PINNED.values()) <= set(issued)


def test_the_create_path_has_no_delete_statement():
    by_fn = _cypher_by_function()
    for fn in ("_create_in_transaction", "_create_pieces", "write_new_document"):
        assert by_fn.get(fn) is not None, fn
        assert not any(re.search(r"\b(DELETE|DETACH)\b", t) for t in by_fn[fn]), fn


def test_every_match_of_a_piece_is_scoped_to_the_document():
    for text in _cypher_strings():
        for pattern in re.findall(r"\(\w+:Piece[^)]*\)", text):
            if ("MATCH" in text and "WHERE p.doc_id <> $doc_id" not in text
                    and "WHERE NOT p.doc_id IN $doc_ids" not in text):
                assert "doc_id: $doc_id" in pattern, pattern


_CLAUSE = r"\b(?:OPTIONAL MATCH|MATCH|WHERE|CREATE|RETURN|SET|UNWIND|WITH|MERGE|DELETE)\b"


def _match_clauses(text):
    """Each MATCH clause of a statement, up to the next clause keyword."""
    parts = re.split(f"({_CLAUSE})", text)
    out = []
    for i, word in enumerate(parts):
        if word in ("MATCH", "OPTIONAL MATCH"):
            nxt = parts[i + 2] if i + 2 < len(parts) else ""
            out.append((parts[i + 1], nxt, parts[i + 3] if nxt == "WHERE" else ""))
    return out


def test_every_node_pattern_after_a_match_is_a_piece_of_this_document():
    # A pattern with no label or no document would reach any node with a
    # matching property on a real store, uri-bearing ones included; the
    # double answers by substring and cannot tell. So every node pattern in
    # every MATCH carries :Piece and the document, or is the one stated
    # "every other document" count.
    # The one exception is the replace's crossing-edge probe: it must reach
    # the node at the far end of an edge from this document's pieces, and it
    # only counts, writing nothing. It is allowed by its exact form.
    probe = "(p:Piece {doc_id: $doc_id})-[r]-(o)"
    # The name record's statements are allowed by their pinned text only: they
    # reach a :PageName, never a :Piece.
    probes = 0
    seen = 0
    names = 0
    for text in _cypher_strings():
        if text in _NAME_PINNED.values():
            assert ":Piece" not in text, text
            names += 1
            continue
        assert text.count("MATCH") == len(_match_clauses(text)), text
        for body, nxt, where in _match_clauses(text):
            if body.strip() == probe and text == pw._CROSSING_EDGES:
                assert not re.search(r"\b(CREATE|DELETE|SET|MERGE|REMOVE)\b", text), text
                assert re.search(r"RETURN count\(r\) AS n$", text.strip()), text
                probes += 1
                continue
            nodes = re.findall(r"\(([^()]*)\)", body)
            assert nodes, text
            for node in nodes:
                seen += 1
                m = re.fullmatch(r"(\w+):Piece(?:\s*\{(.*)\})?", node.strip())
                assert m, f"not a :Piece pattern: ({node})"
                var, props = m.group(1), m.group(2) or ""
                stated_other = (where.strip().startswith(f"{var}.doc_id <> $doc_id")
                                or where.strip().startswith(f"NOT {var}.doc_id IN $doc_ids"))
                assert "doc_id: $doc_id" in props or stated_other, f"({node})"
    assert seen >= 8 and probes == 1 and names == len(_NAME_PINNED)


def test_no_statement_names_a_uri():
    assert not any("uri" in t for t in _cypher_strings())


# --------------------------------------------------------------------------- #
# The client's transaction
# --------------------------------------------------------------------------- #
def test_execute_write_runs_the_work_in_one_driver_write_transaction():
    from doc_tools.utils.neo4j_client import Neo4jClient

    seen = []

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute_write(self, work):
            seen.append("tx")
            return work("TX")

    client = Neo4jClient.__new__(Neo4jClient)
    client.driver = SimpleNamespace(session=lambda database=None: Session())
    assert client.execute_write(lambda tx: (tx, 7)) == ("TX", 7)
    assert seen == ["tx"]


# --------------------------------------------------------------------------- #
# The playbook asset: the writer is off by default and needs structure on
# --------------------------------------------------------------------------- #
from doc_tools.assets import playbook_ingestion as pi  # noqa: E402
from tests.test_playbook_ingestion import (  # noqa: E402  the same offline harness
    FakeNeo4jClient, _cfg, _make_repo, _playbook_env, _run, harness,  # noqa: F401
)

PROCEDURE = "# Fix\n\n> [!WARNING]\n> Careful.\n\n1. one\n2. two\n"


def _meta(res):
    return {k: getattr(v, "value", v) for k, v in res.metadata.items()}


def test_the_writer_is_off_by_default_and_never_called(tmp_path, harness, monkeypatch):
    assert pi.switched_on("piece_writer_enabled") is False
    monkeypatch.setattr(pi, "write_new_document",
                        lambda *a, **k: pytest.fail("the writer ran while off"))
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": PROCEDURE})
    res, _ = _run(_cfg(repo, structure_enabled=True, access_scope="ops-internal"))
    meta = _meta(res)
    assert meta["structure_pieces_written"] == 0 and meta["piece_vector_rows"] == 0


def test_the_writer_on_with_structure_off_is_refused_before_anything_is_read(
        tmp_path, harness, monkeypatch):
    repo = _make_repo(tmp_path)
    monkeypatch.setattr(pi, "clone_playbook_repo",
                        lambda *a, **k: pytest.fail("cloned with the writer and no structure"))
    n = FakeNeo4jClient()
    with pytest.raises(pi.PlaybookIngestError) as ei:
        _run(_cfg(repo, piece_writer_enabled=True), n)
    assert "structure" in str(ei.value) and n.writes() == []


def _on(repo):
    return _cfg(repo, structure_enabled=True, access_scope="ops-internal",
                piece_writer_enabled=True)


def test_the_writer_on_stores_each_written_files_stamped_pieces(tmp_path, harness, monkeypatch):
    calls = []

    def write(neo, wv, rows, **kw):
        calls.append((rows, kw))
        return {"pieces": len(rows), "vector_rows": 1}

    monkeypatch.setattr(pi, "write_new_document", write)
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": PROCEDURE})
    res, n = _run(_on(repo))
    meta = _meta(res)
    assert len(calls) == meta["documents_written"] == 3
    for rows, kw in calls:
        assert kw["domain"] == "playbook" and kw["domain_label"] == "PLAYBOOK"
        assert kw["ingest_id"] and {r["doc_id"] for r in rows} == {kw["doc_id"]}
        assert {r["access_scope"] for r in rows} == {"ops-internal"}
    assert meta["structure_pieces_written"] == sum(len(r) for r, _ in calls)
    assert meta["structure_pieces_written"] == meta["structure_pieces_planned"]
    assert meta["piece_vector_rows"] == 3 and meta["pieces_skipped_existing"] == 0


def test_a_document_that_has_pieces_is_skipped_and_counted_not_failed(
        tmp_path, harness, monkeypatch):
    def exists(neo, wv, rows, **kw):
        raise pw.PiecesExistError(kw["doc_id"], "neo4j")

    monkeypatch.setattr(pi, "write_new_document", exists)
    warned = []
    monkeypatch.setattr(pi.logger, "warning", lambda m, *a, **k: warned.append(str(m)))
    repo = _make_repo(tmp_path)
    res, _ = _run(_on(repo))
    meta = _meta(res)
    assert meta["pieces_skipped_existing"] == 2 and meta["failed"] == 0
    assert meta["structure_pieces_written"] == 0
    assert all("already in neo4j" in w for w in warned) and len(warned) == 2


def test_a_refused_document_fails_the_run_and_logs_check_names_only(
        tmp_path, harness, monkeypatch):
    def refuse(neo, wv, rows, **kw):
        if kw["doc_id"].endswith("fix"):
            raise pw.PieceWriteError(kw["doc_id"], ["text_hash"], "detail")
        return {"pieces": len(rows), "vector_rows": 0}

    monkeypatch.setattr(pi, "write_new_document", refuse)
    logged = []
    monkeypatch.setattr(pi.logger, "error", lambda m, *a, **k: logged.append(str(m)))
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": PROCEDURE})
    with pytest.raises(pi.PlaybookIngestError) as ei:
        _run(_on(repo))
    assert "1 failed" in str(ei.value)
    assert logged == ["playbook pieces failed: runbooks/fix.md: PieceWriteError (text_hash)"]


def test_the_writer_end_to_end_through_the_asset_with_doubles(tmp_path, harness, monkeypatch):
    neo, wv = FakeNeo4j(), FakeWeaviate()

    class Both(FakeNeo4jClient):
        def execute_write(self, work):
            return neo.execute_write(work)

        def execute_query(self, query, params=None):
            if ":Piece" in query:
                return neo.execute_query(query, params)
            return super().execute_query(query, params)

    monkeypatch.setattr("doc_tools.utils.embed.embed_document", _embed)
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": PROCEDURE})
    client = Both()
    res = pi.ingest_playbook_repo(
        pi_context(), _on(repo), _Res(client), _Res(wv))
    meta = _meta(res)
    assert meta["structure_pieces_written"] == len(neo.nodes) == meta["structure_pieces_planned"]
    assert meta["piece_vector_rows"] == len(wv.coll.objects) == 1
    assert {n["access_scope"] for n in neo.nodes} == {"ops-internal"}
    # The old tiers are written exactly as before, and the writer touches none of them.
    assert not any(":Piece" in q for q, _ in client.writes())


class _Res:
    def __init__(self, client):
        self.client = client

    def get_client(self):
        return self.client


def pi_context():
    from dagster import build_asset_context
    return build_asset_context()


# --------------------------------------------------------------------------- #
# Replace (no caller; tests only while the re-ingest freeze stands)
# --------------------------------------------------------------------------- #
TEXT2 = TEXT.replace("   1. Check the log.\n", "")
OTHER = "ops.other"


def _seeded():
    _, neo, wv = _write()
    return neo, wv


def _replace(neo, wv, rows=None, **kw):
    args = dict(doc_id=DOC, domain="playbook", domain_label="PLAYBOOK",
                ingest_id="run-2", embed=_embed)
    args.update(kw)
    return pw.replace_document(neo, wv, rows if rows is not None else _rows(TEXT2), **args)


def _doc_nodes(neo, doc=DOC):
    return [n for n in neo.nodes if n["doc_id"] == doc]


def _doc_rows(wv, doc=DOC):
    return {u: o for u, o in wv.coll.objects.items() if o["doc_id"] == doc}


def _deletes(neo):
    """The piece deletes issued (a name release is not one)."""
    return [(q, p) for tx in neo.transactions for q, p in tx.statements
            if "DELETE" in q and ":Piece" in q]


def test_a_replace_swaps_every_piece_edge_and_vector_row_in_one_write():
    neo, wv = _seeded()
    old_ids = {n["_id"] for n in neo.nodes}
    out = _replace(neo, wv)
    assert out["deleted"] == 10 and out["pieces"] == 9 and out["edges"] == 8
    assert out["by_kind"] == {"section": 3, "procedure": 1, "step": 2, "warning": 2, "term": 1}
    assert out["vector_rows"] == 2 and out["vector_rows_deleted"] == 2
    nodes = _doc_nodes(neo)
    assert len(nodes) == 9 and not old_ids & {n["_id"] for n in nodes}
    assert neo.edges == 8 and len(neo.transactions) == 2
    rows = _doc_rows(wv)
    assert len(rows) == 2 and {o["ingest_id"] for o in rows.values()} == {"run-2"}
    assert all("Check the log" not in o["text"] for o in rows.values())


def test_a_replace_leaves_another_documents_pieces_and_rows_alone():
    neo, wv = _seeded()
    _write(neo, wv, rows=_rows(doc_id=OTHER), doc_id=OTHER)
    other_nodes = [dict(n) for n in _doc_nodes(neo, OTHER)]
    other_rows = dict(_doc_rows(wv, OTHER))
    _replace(neo, wv)
    assert _doc_nodes(neo, OTHER) == other_nodes
    assert _doc_rows(wv, OTHER) == other_rows
    assert neo.edges == 8 + 9


def test_the_delete_names_exactly_the_pieces_just_selected():
    neo, wv = _seeded()
    old_ids = sorted(n["_id"] for n in neo.nodes)
    _replace(neo, wv)
    (query, params), = _deletes(neo)
    assert sorted(params["ids"]) == old_ids and params["doc_id"] == DOC


def _refused(neo, wv, check):
    before_nodes = [dict(n) for n in neo.nodes]
    before_rows = dict(wv.coll.objects)
    with pytest.raises(pw.PieceWriteError) as e:
        _replace(neo, wv)
    assert check in e.value.checks
    assert neo.nodes == before_nodes, "the old pieces are untouched"
    assert wv.coll.objects == before_rows, "the new rows are undone, the old kept"
    assert not wv.coll.deleted_many
    return e.value


def _mark_one(neo, **change):
    neo.nodes[3] = dict(neo.nodes[3], **change)


@pytest.mark.parametrize("check,arrange", [
    ("foreign_label", lambda neo: _mark_one(neo, _labels=("Piece", "PLAYBOOK", "Concept"))),
    ("foreign_label", lambda neo: _mark_one(neo, _labels=("Piece", "MANUAL"))),
    ("unowned", lambda neo: _mark_one(neo, written_by="someone-else")),
    ("unowned", lambda neo: _mark_one(neo, written_by=None)),
    ("crossing_edge", lambda neo: neo.tx_knobs.update(crossing=1)),
])
def test_a_piece_that_is_not_wholly_this_documents_refuses_before_any_delete(check, arrange):
    neo, wv = _seeded()
    arrange(neo)
    err = _refused(neo, wv, check)
    assert err.detail == "nothing is deleted"
    assert not _deletes(neo)


@pytest.mark.parametrize("check,knob,value", [
    ("part_of_edges", "lose_edge", True),
    ("deleted", "lose_delete", True),
    ("old_pieces_remain", "lose_delete", True),
    ("other_documents", "foreign_appears", True),
    ("written_by_kind", "short_kind", "step"),
])
def test_a_failed_count_check_rolls_the_replace_back(check, knob, value):
    neo, wv = _seeded()
    neo.tx_knobs[knob] = value
    err = _refused(neo, wv, check)
    assert err.detail == "the transaction is rolled back"
    assert neo.edges == 9


def test_a_reused_ingest_id_is_refused_before_any_write():
    neo, wv = _seeded()
    before = dict(wv.coll.objects)
    with pytest.raises(pw.PieceWriteError) as e:
        _replace(neo, wv, ingest_id="run-1")
    assert e.value.checks == ["ingest_id_reused"]
    assert len(neo.transactions) == 1 and wv.coll.objects == before


def test_an_embedding_failure_in_a_replace_writes_nothing():
    neo, wv = _seeded()
    before_nodes, before_rows = [dict(n) for n in neo.nodes], dict(wv.coll.objects)

    def down(text):
        raise ConnectionError("embedder down")

    with pytest.raises(pw.PieceWriteError) as e:
        _replace(neo, wv, embed=down)
    assert e.value.checks == ["vector"]
    assert neo.nodes == before_nodes and wv.coll.objects == before_rows
    assert len(neo.transactions) == 1


def test_a_refused_row_set_refuses_the_replace_before_any_write():
    neo, wv = _seeded()
    rows = _rows(TEXT2)
    rows[0] = dict(rows[0], access_scope="")
    before = dict(wv.coll.objects)
    with pytest.raises(pw.PieceWriteError):
        _replace(neo, wv, rows=rows)
    assert len(neo.transactions) == 1 and wv.coll.objects == before


def test_a_failed_cleanup_leaves_old_and_new_rows_never_a_gap():
    neo, wv = _seeded()
    wv.coll.fail_cleanup = True
    with pytest.raises(pw.PieceWriteError) as e:
        _replace(neo, wv)
    assert e.value.checks == ["vector_cleanup"]
    assert len(_doc_nodes(neo)) == 9                   # the pieces were replaced
    assert sorted(o["ingest_id"] for o in _doc_rows(wv).values()) == [
        "run-1", "run-1", "run-2", "run-2"]


def test_a_cleanup_that_takes_a_new_row_is_refused_with_the_counts():
    neo, wv = _seeded()
    wv.coll.cleanup_takes_new = "run-2"
    with pytest.raises(pw.PieceWriteError) as e:
        _replace(neo, wv)
    assert e.value.checks == ["vector_cleanup"]
    assert "0 older rows remain, 1 of 2 new" in str(e.value)


def test_the_cleanup_deletes_only_this_documents_other_ingests():
    neo, wv = _seeded()
    _replace(neo, wv)
    (where,) = wv.coll.deleted_many
    keep = {"doc_id": DOC, "ingest_id": "run-2"}
    assert not _matches({"doc_id": OTHER, "ingest_id": "run-1"}, where)
    assert not _matches(keep, where)
    assert _matches({"doc_id": DOC, "ingest_id": "run-1"}, where)


def test_a_replace_of_a_document_with_no_pieces_writes_it_whole():
    neo, wv = FakeNeo4j(), FakeWeaviate()
    out = _replace(neo, wv)
    assert out["deleted"] == 0 and out["vector_rows_deleted"] == 0
    assert len(_doc_nodes(neo)) == 9 and len(_doc_rows(wv)) == 2


def test_nothing_under_doc_tools_calls_the_replace():
    pkg = Path(pw.__file__).resolve().parents[1]
    callers = [str(p.relative_to(pkg)) for p in pkg.rglob("*.py")
               if p.name != "piece_writer.py"
               and "replace_document" in p.read_text(encoding="utf-8", errors="replace")]
    assert callers == []


# --------------------------------------------------------------------------- #
# Status-only update (no caller yet)
# --------------------------------------------------------------------------- #
def _review_seeded(term=False, neo=None, wv=None, doc_id=DOC):
    rows = _rows(doc_id=doc_id)
    for r in rows:
        if r["kind"] == "step" or (term and r["kind"] == "term"):
            r.update(review_required=True, review_status="unreviewed")
    _, neo, wv = _write(neo, wv, rows=rows, doc_id=doc_id)
    return neo, wv


def _decide(neo, kind, status, doc_id=DOC, **change):
    return [dict({"doc_id": doc_id, "piece_id": n["piece_id"],
                  "text_sha256": n["text_sha256"], "status": status,
                  "reviewer_role": "ops", "seq": 1}, **change)
            for n in neo.nodes if n["kind"] == kind and n["doc_id"] == doc_id]


def _update(neo, wv, decisions, **kw):
    return pw.update_review_status(neo, wv, decisions, doc_id=kw.pop("doc_id", DOC), **kw)


def _row(wv, kind, doc_id=DOC):
    return next(o for o in wv.coll.objects.values()
                if o["kind"] == kind and o["doc_id"] == doc_id)


def _snapshot(neo, wv):
    return [dict(n) for n in neo.nodes], {u: dict(o) for u, o in wv.coll.objects.items()}


def test_approving_every_step_reaches_the_pieces_and_the_procedure_row():
    neo, wv = _review_seeded()
    ids, uuids = [n["_id"] for n in neo.nodes], set(wv.coll.objects)
    assert _row(wv, "procedure")["review_status"] == "unreviewed"
    out = _update(neo, wv, _decide(neo, "step", "approved"))
    assert out == {"updated": 3, "vector_rows": 1, "vector_rows_changed": 1}
    assert {n["review_status"] for n in neo.nodes if n["kind"] == "step"} == {"approved"}
    assert _row(wv, "procedure")["review_status"] == "approved"
    assert _row(wv, "term")["review_status"] == pw.NOT_REQUIRED
    assert [n["_id"] for n in neo.nodes] == ids and set(wv.coll.objects) == uuids
    assert [list(p) for _, p in wv.coll.updated] == [["review_status"]]


def test_one_rejected_step_rejects_the_row():
    neo, wv = _review_seeded()
    _update(neo, wv, _decide(neo, "step", "rejected")[:1])
    assert _row(wv, "procedure")["review_status"] == "rejected"


def test_a_row_whose_roll_up_does_not_move_is_not_patched():
    neo, wv = _review_seeded()
    out = _update(neo, wv, _decide(neo, "step", "approved")[:1])
    assert out["vector_rows_changed"] == 0 and not wv.coll.updated
    assert _row(wv, "procedure")["review_status"] == "unreviewed"


def test_the_same_decisions_twice_change_nothing_the_second_time():
    neo, wv = _review_seeded()
    _update(neo, wv, _decide(neo, "step", "approved"))
    before = _snapshot(neo, wv)
    out = _update(neo, wv, _decide(neo, "step", "approved"))
    assert out["updated"] == 3 and out["vector_rows_changed"] == 0
    assert _snapshot(neo, wv) == before


def _refused_update(neo, wv, decisions, check, **kw):
    before = _snapshot(neo, wv)
    with pytest.raises(pw.PieceWriteError) as e:
        _update(neo, wv, decisions, **kw)
    assert check in e.value.checks
    assert _snapshot(neo, wv) == before and not wv.coll.updated
    return e.value


def test_a_decision_about_text_the_piece_no_longer_has_refuses_the_update():
    neo, wv = _review_seeded()
    decisions = _decide(neo, "step", "approved")
    decisions[1]["text_sha256"] = hashlib.sha256(b"older text").hexdigest()
    err = _refused_update(neo, wv, decisions, "unmatched")
    assert err.detail == "nothing is updated"


def test_a_piece_without_the_owner_stamp_refuses_the_update():
    neo, wv = _review_seeded()
    i = next(i for i, n in enumerate(neo.nodes) if n["kind"] == "step")
    neo.nodes[i] = dict(neo.nodes[i], written_by="someone-else")
    _refused_update(neo, wv, _decide(neo, "step", "approved"), "unowned")


def test_a_piece_that_needs_no_review_takes_no_decision():
    neo, wv = _review_seeded()
    _refused_update(neo, wv, _decide(neo, "warning", "approved"), "not_reviewable")


def test_a_lost_set_rolls_the_update_back():
    neo, wv = _review_seeded()
    neo.tx_knobs["lose_set"] = True
    err = _refused_update(neo, wv, _decide(neo, "step", "approved"), "updated")
    assert err.detail == "the transaction is rolled back"


def test_a_document_with_rows_from_two_ingests_is_refused_before_any_write():
    neo, wv = _review_seeded()
    wv.coll.objects["stale"] = dict(_row(wv, "term"), ingest_id="run-0", _vector=[1.0])
    _refused_update(neo, wv, _decide(neo, "step", "approved"), "mixed_ingests")
    assert len(neo.transactions) == 1


def test_a_row_that_names_a_piece_neo4j_does_not_hold_is_refused_and_rolled_back():
    neo, wv = _review_seeded()
    row = _row(wv, "procedure")
    held = {n["piece_id"] for n in neo.nodes}
    row["piece_ids"] = list(row["piece_ids"]) + [DOC + "#step-999"]
    assert DOC + "#step-999" not in held
    err = _refused_update(neo, wv, _decide(neo, "step", "approved"), "vector_rows")
    assert err.detail == "the transaction is rolled back"
    assert {n["review_status"] for n in neo.nodes if n["kind"] == "step"} == {"unreviewed"}


def _good(neo):
    return _decide(neo, "step", "approved")[:1]


@pytest.mark.parametrize("check,mutate", [
    ("empty", lambda ds: []),
    ("piece_id_unique", lambda ds: ds + ds),
    ("doc_id", lambda ds: [dict(ds[0], doc_id="ops.other")]),
    ("piece_id_prefix", lambda ds: [dict(ds[0], piece_id="other_x")]),
    ("piece_id_prefix", lambda ds: [dict(ds[0], piece_id=DOC)]),
    ("text_hash", lambda ds: [dict(ds[0], text_sha256="abc")]),
    ("text_hash", lambda ds: [dict(ds[0], text_sha256=None)]),
    ("review", lambda ds: [dict(ds[0], status=pw.NOT_REQUIRED)]),
    ("review", lambda ds: [dict(ds[0], status="maybe")]),
])
def test_each_decision_check_refuses_by_name_before_any_write(check, mutate):
    neo, wv = _review_seeded()
    _refused_update(neo, wv, mutate(_good(neo)), check)
    assert len(neo.transactions) == 1


def test_a_failed_row_patch_is_reported_and_a_second_run_repairs_it():
    neo, wv = _review_seeded(term=True)
    decisions = _decide(neo, "step", "approved") + _decide(neo, "term", "rejected")
    wv.coll.fail_update = True
    with pytest.raises(pw.PieceWriteError) as e:
        _update(neo, wv, decisions)
    assert e.value.checks == ["vector_status"] and "1 of 2 rows set" in str(e.value)
    assert {n["review_status"] for n in neo.nodes if n["kind"] == "term"} == {"rejected"}
    wv.coll.fail_update = False
    out = _update(neo, wv, decisions)
    assert out["vector_rows"] == 2 and out["vector_rows_changed"] == 1
    assert _row(wv, "procedure")["review_status"] == "approved"
    assert _row(wv, "term")["review_status"] == "rejected"


def test_a_patch_that_did_not_land_is_caught_on_the_read_back():
    neo, wv = _review_seeded()
    wv.coll.lose_update = True
    with pytest.raises(pw.PieceWriteError) as e:
        _update(neo, wv, _decide(neo, "step", "approved"))
    assert e.value.checks == ["vector_status"]


def test_a_patch_that_strips_the_vector_is_caught():
    neo, wv = _review_seeded()
    wv.coll.strip_vector_on_update = True
    with pytest.raises(pw.PieceWriteError) as e:
        _update(neo, wv, _decide(neo, "step", "approved"))
    assert e.value.checks == ["vector_lost"]


def test_an_update_leaves_another_documents_pieces_and_rows_alone():
    neo, wv = _review_seeded()
    _review_seeded(neo=neo, wv=wv, doc_id=OTHER)
    other = ([dict(n) for n in neo.nodes if n["doc_id"] == OTHER],
             {u: dict(o) for u, o in wv.coll.objects.items() if o["doc_id"] == OTHER})
    _update(neo, wv, _decide(neo, "step", "rejected"))
    assert ([dict(n) for n in neo.nodes if n["doc_id"] == OTHER],
            {u: dict(o) for u, o in wv.coll.objects.items() if o["doc_id"] == OTHER}) == other
    assert _row(wv, "procedure", OTHER)["review_status"] == "unreviewed"


_STATUS_PATH = ("decision_rows", "_status_in_transaction", "_fetch_rows", "_has_vector",
                "update_review_status")


def test_the_status_path_never_creates_or_deletes_in_neo4j():
    by_fn = _cypher_by_function()
    texts = [t for fn in _STATUS_PATH for t in by_fn.get(fn, [])]
    # four literals, and the other-documents count the path names as a constant
    assert len(texts) == 5
    assert pw._OTHER_DOCUMENTS in texts
    for t in texts:
        for word in ("CREATE", "DELETE", "DETACH", "MERGE", "REMOVE"):
            assert not re.search(rf"\b{word}\b", t), (word, t)
    sets = [t for t in texts if re.search(r"\bSET\b", t)]
    assert len(sets) == 1
    assert re.findall(r"\bSET\b[^R]*", sets[0]) == ["SET p.review_status = d.review_status "]


def test_every_decision_statement_is_keyed_on_piece_and_text_hash():
    # The double matches by parameters, so the key in the statement text is sealed here.
    texts = _cypher_by_function()["_status_in_transaction"]
    decided = [t for t in texts if "$decisions" in t]
    assert len(decided) == 2
    for t in decided:
        assert ("MATCH (p:Piece {doc_id: $doc_id, piece_id: d.piece_id, "
                "text_sha256: d.text_sha256})") in t, t


def test_the_status_path_never_inserts_or_deletes_a_vector_row():
    tree = ast.parse(Path(pw.__file__).read_text(encoding="utf-8"))
    called = set()
    for fn in tree.body:
        if isinstance(fn, ast.FunctionDef) and fn.name in _STATUS_PATH:
            called |= {n.func.attr for n in ast.walk(fn)
                       if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert "update" in called and "fetch_objects" in called
    assert not called & {"insert", "insert_many", "delete_by_id", "delete_many", "create",
                         "replace", "batch", "ensure_piece_collection"}


def test_nothing_under_doc_tools_calls_the_status_update():
    pkg = Path(pw.__file__).resolve().parents[1]
    callers = [str(p.relative_to(pkg)) for p in pkg.rglob("*.py")
               if p.name != "piece_writer.py"
               and "update_review_status" in p.read_text(encoding="utf-8", errors="replace")]
    assert callers == []

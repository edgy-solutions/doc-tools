"""The piece writer, create-only (doc_tools/utils/piece_writer.py).

Offline: Neo4j and Weaviate are doubles. The Neo4j double answers each of the
writer's statements from the rows it was given; it does not execute Cypher, so
the statements' own text is sealed separately below (create-only: no delete,
no merge, every match scoped to the document).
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
    """Answers the writer's statements from an in-memory node list."""

    def __init__(self, store, lose_edge=False, foreign_appears=False, race=False,
                 short_kind=None):
        self.store, self.lose_edge = store, lose_edge
        self.short_kind = short_kind
        self.foreign_appears, self.race = foreign_appears, race
        self.statements = []

    def run(self, query, **params):
        self.statements.append((query, params))
        doc = params.get("doc_id")
        if query.startswith("MATCH (p:Piece {doc_id: $doc_id}) RETURN count"):
            n = len([x for x in self.store.nodes if x["doc_id"] == doc]) + (1 if self.race else 0)
            return _Result([{"n": n}])
        if query.startswith("MATCH (p:Piece) WHERE p.doc_id <> $doc_id"):
            n = len([x for x in self.store.nodes if x["doc_id"] != doc])
            if self.foreign_appears and self.store.pending:
                n += 1
            return _Result([{"n": n}])
        if query.startswith("UNWIND $rows AS r CREATE (p:Piece:"):
            label = re.search(r"CREATE \(p:Piece:(\w+)\)", query).group(1)
            self.store.pending = [dict(r, _labels=("Piece", label)) for r in params["rows"]]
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
            self.store.pending_edges = n
            return _Result([{"n": n - (1 if self.lose_edge else 0)}])
        raise AssertionError(f"unexpected statement: {query[:60]}")


class _Result(list):
    def single(self):
        return self[0] if self else None


class FakeNeo4j:
    def __init__(self, nodes=None, **tx_knobs):
        self.nodes = list(nodes or [])
        self.edges = 0
        self.pending, self.pending_edges = [], 0
        self.tx_knobs = tx_knobs
        self.queries, self.transactions = [], []

    def execute_query(self, query, params=None):
        self.queries.append((query, params or {}))
        if query.startswith("MATCH (p:Piece {doc_id: $doc_id}) RETURN count"):
            return [{"n": len([x for x in self.nodes if x["doc_id"] == params["doc_id"]])}]
        raise AssertionError(f"unexpected query: {query[:60]}")

    def execute_write(self, work):
        tx = FakeTx(self, **self.tx_knobs)
        self.transactions.append(tx)
        self.pending, self.pending_edges = [], 0
        try:
            result = work(tx)
        except BaseException:
            self.pending, self.pending_edges = [], 0   # rolled back
            raise
        self.nodes.extend(self.pending)                 # committed
        self.edges += self.pending_edges
        self.pending, self.pending_edges = [], 0
        return result


class FakeCollection:
    def __init__(self, props, objects, lose_insert=False):
        self.props, self.objects, self.lose_insert = props, objects, lose_insert
        self.deleted = []
        self.config = SimpleNamespace(get=lambda: SimpleNamespace(
            properties=[SimpleNamespace(name=p) for p in self.props]))
        self.data = SimpleNamespace(insert=self._insert, delete_by_id=self._delete)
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

    def _over_all(self, filters, total_count):
        assert filters.target == "doc_id" and total_count
        return SimpleNamespace(total_count=sum(
            1 for o in self.objects.values() if o["doc_id"] == filters.value))


class FakeWeaviate:
    def __init__(self, exists=False, props=None, objects=None, lose_insert=False):
        self.created = []
        self.coll = FakeCollection(
            props if props is not None else [p for p, _ in pw.PROPERTIES],
            dict(objects or {}), lose_insert)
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
    assert neo.nodes == other and not wv.coll.objects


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
def _cypher_strings():
    tree = ast.parse(Path(pw.__file__).read_text(encoding="utf-8"))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if re.search(r"\b(MATCH|CREATE|UNWIND|RETURN)\b", node.value):
                out.append(node.value)
    return out


def test_the_module_issues_no_delete_merge_remove_or_set_of_labels():
    cypher = " ".join(_cypher_strings())
    assert "CREATE" in cypher and "MATCH" in cypher
    for word in ("DELETE", "DETACH", "REMOVE", "MERGE", "CALL", "apoc"):
        assert not re.search(rf"\b{word}\b", cypher), word


def test_every_match_of_a_piece_is_scoped_to_the_document():
    for text in _cypher_strings():
        for pattern in re.findall(r"\(\w+:Piece[^)]*\)", text):
            if "MATCH" in text and "WHERE p.doc_id <> $doc_id" not in text:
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
    seen = 0
    for text in _cypher_strings():
        assert text.count("MATCH") == len(_match_clauses(text)), text
        for body, nxt, where in _match_clauses(text):
            nodes = re.findall(r"\(([^()]*)\)", body)
            assert nodes, text
            for node in nodes:
                seen += 1
                m = re.fullmatch(r"(\w+):Piece(?:\s*\{(.*)\})?", node.strip())
                assert m, f"not a :Piece pattern: ({node})"
                var, props = m.group(1), m.group(2) or ""
                stated_other = where.strip().startswith(f"{var}.doc_id <> $doc_id")
                assert "doc_id: $doc_id" in props or stated_other, f"({node})"
    assert seen >= 5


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
    FakeNeo4jClient, _cfg, _make_repo, _run, harness,
)

PROCEDURE = "# Fix\n\n> [!WARNING]\n> Careful.\n\n1. one\n2. two\n"


def _meta(res):
    return {k: getattr(v, "value", v) for k, v in res.metadata.items()}


def test_the_writer_is_off_by_default_and_never_called(tmp_path, harness, monkeypatch):
    assert pi.PlaybookIngestionConfig(git_repo_url="x").piece_writer_enabled is False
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

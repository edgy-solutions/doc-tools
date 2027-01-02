"""One name record per page name, claimed in the write that stores the pieces
(saf, 2027-01-02; architect, 2027-01-02).

The record is the authority over a ``docs:`` name. A losing document is
refused whole and leaves no vector row; a replace that drops a name releases
it; a move hands the name over in the one transaction that retires the old
pieces; and nothing that reads pieces meets the record.

Offline: the store is the writer tests' double, whose name records commit and
roll back with its transaction. Whether a real Neo4j serialises two MERGEs on
one unique name is what the constraint is for, and a run against a real Neo4j
is owed before the switch goes on.
"""
import hashlib
from pathlib import Path

import pytest

import doc_tools
from doc_tools.assets import playbook_ingestion as pi
from doc_tools.utils import piece_writer as pw
from tests.test_doc_page_name import NS, _holder, _on, _page, _rows
from tests.test_piece_writer import FakeNeo4j, FakeWeaviate, _embed, _Res, pi_context
from tests.test_playbook_ingestion import (  # the same offline harness
    FakeNeo4jClient, _make_repo, _playbook_env, harness,  # noqa: F401
)

NAME = NS + "fixing"


def _doc(rows):
    return rows[0]["doc_id"]


def _write(neo, wv, rows, ingest="run-1"):
    return pw.write_new_document(neo, wv, rows, doc_id=_doc(rows), domain="playbook",
                                 domain_label="PLAYBOOK", ingest_id=ingest, embed=_embed)


def _refused(fn, *args, **kw):
    with pytest.raises(pw.PieceWriteError) as ei:
        fn(*args, **kw)
    return ei.value.checks


def _move(neo, wv, rows, from_doc_id, ingest="run-2"):
    return pw.move_document(neo, wv, rows, doc_id=_doc(rows), from_doc_id=from_doc_id,
                            domain="playbook", domain_label="PLAYBOOK", ingest_id=ingest,
                            embed=_embed)


def _replace(neo, wv, rows, ingest="run-2"):
    return pw.replace_document(neo, wv, rows, doc_id=_doc(rows), domain="playbook",
                               domain_label="PLAYBOOK", ingest_id=ingest, embed=_embed)


def _vector_rows(wv, doc):
    return [o for o in wv.coll.objects.values() if o["doc_id"] == doc]


def _nodes(neo, doc):
    return [n for n in neo.nodes if n["doc_id"] == doc]


def _statements(neo):
    return [q for q, _ in neo.queries] + [q for tx in neo.transactions for q, _ in tx.statements]


A, B = _rows(path="runbooks/a.md"), _rows(path="runbooks/b.md")
assert _doc(A) != _doc(B) and A[0]["page_iri"] == B[0]["page_iri"] == NAME


# --------------------------------------------------------------------------
# The statements.
# --------------------------------------------------------------------------

def test_the_constraint_the_label_and_the_move_lookup_are_pinned_word_for_word():
    assert pw.NAME_LABEL == "PageName"
    assert pw.PAGE_NAME_CONSTRAINT == ("CREATE CONSTRAINT page_name_unique IF NOT EXISTS "
                                       "FOR (n:PageName) REQUIRE n.page_iri IS UNIQUE")
    assert pw._PAGE_TAKEN_ELSEWHERE == (
        "MATCH (p:Piece {page_iri: $page_iri}) WHERE NOT p.doc_id IN $doc_ids "
        "RETURN count(p) AS n")


def test_the_record_is_named_by_the_writer_alone():
    # No other module reads, walks, searches or lists the record: none names it.
    pkg = Path(doc_tools.__file__).parent
    readers = [str(p.relative_to(pkg)) for p in pkg.rglob("*.py")
               if p.name != "piece_writer.py" and "PageName" in p.read_text(encoding="utf-8")]
    assert readers == []


def test_the_record_holds_the_name_and_its_owner_and_nothing_else():
    # The MERGE keys on the name and sets only the owner; no statement sets
    # any other property of a record.
    assert "{page_iri: $page_iri}" in pw._CLAIM_NAME
    assert pw._CLAIM_NAME.count("SET") == 1 and "SET n.doc_id = $doc_id" in pw._CLAIM_NAME
    assert pw._HAND_OVER.count("SET") == 1 and "SET n.doc_id = $doc_id" in pw._HAND_OVER
    neo, wv = FakeNeo4j(), FakeWeaviate()
    _write(neo, wv, A)
    assert neo.names == {NAME: _doc(A)}
    assert all(n.get("page_iri") == NAME for n in neo.nodes)     # the pieces are pieces
    assert all("piece_id" in o for o in wv.coll.objects.values())  # no vector row for it


# --------------------------------------------------------------------------
# Create: the claim.
# --------------------------------------------------------------------------

def test_a_written_page_holds_its_name_and_the_constraint_came_first():
    neo, wv = FakeNeo4j(), FakeWeaviate()
    _write(neo, wv, A)
    assert neo.names == {NAME: _doc(A)}
    assert pw.PAGE_NAME_CONSTRAINT in [q for q, _ in neo.queries]
    (tx,) = neo.transactions
    assert pw._CLAIM_NAME in [q for q, _ in tx.statements]


def test_a_constraint_that_fails_refuses_the_page_before_anything_is_written():
    class NoConstraint(FakeNeo4j):
        def execute_query(self, query, params=None):
            if query == pw.PAGE_NAME_CONSTRAINT:
                raise RuntimeError("no schema rights")
            return super().execute_query(query, params)
    neo, wv = NoConstraint(), FakeWeaviate()
    assert _refused(_write, neo, wv, A) == ["page_name_constraint"]
    assert neo.transactions == [] and neo.names == {} and wv.coll.objects == {}


def test_a_document_with_no_page_makes_no_constraint_and_no_record():
    rows = [{k: v for k, v in r.items() if k != "page_iri"} for r in A]
    neo, wv = FakeNeo4j(), FakeWeaviate()
    _write(neo, wv, rows)
    asked = _statements(neo)
    assert neo.names == {}
    assert not [q for q in asked if "PageName" in q]


def test_a_name_held_by_a_record_alone_is_refused_before_the_vector_insert():
    # No piece carries the name: only the record says who holds it.
    neo, wv = FakeNeo4j(names={NAME: "docs.elsewhere"}), FakeWeaviate()
    assert _refused(_write, neo, wv, A) == ["page_iri_taken"]
    assert neo.transactions == [] and wv.coll.objects == {}
    assert neo.names == {NAME: "docs.elsewhere"}


def test_two_claims_racing_on_one_name_give_one_owner_and_one_refusal():
    # B looks, finds the name free, inserts its vector rows and opens its
    # transaction; its piece check sees nothing. Then A's whole write commits
    # before B claims. The claim alone must refuse B.
    fired = []

    def a_commits_meanwhile(store):
        if not fired:
            fired.append(True)
            _write(store, wv, A, ingest="run-a")

    neo, wv = FakeNeo4j(before_claim=a_commits_meanwhile), FakeWeaviate()
    assert _refused(_write, neo, wv, B, ingest="run-b") == ["page_iri_taken"]
    assert fired
    assert neo.names == {NAME: _doc(A)}                       # one owner
    assert _nodes(neo, _doc(B)) == [] and _nodes(neo, _doc(A))
    assert _vector_rows(wv, _doc(B)) == []                    # the loser is not findable
    assert _vector_rows(wv, _doc(A))


def test_a_claim_lost_to_a_record_alone_rolls_back_and_leaves_no_vector_row():
    def record_meanwhile(store):
        store.names[NAME] = "docs.elsewhere"
    neo, wv = FakeNeo4j(before_claim=record_meanwhile), FakeWeaviate()
    assert _refused(_write, neo, wv, A) == ["page_iri_taken"]
    assert neo.nodes == [] and wv.coll.objects == {}
    assert neo.names == {NAME: "docs.elsewhere"}


# --------------------------------------------------------------------------
# Replace: a name no longer carried is released.
# --------------------------------------------------------------------------

def _renamed(rows, name):
    return [dict(r, page_iri=NS + name) for r in rows]


def test_a_replace_that_keeps_the_name_keeps_the_record():
    neo, wv = FakeNeo4j(), FakeWeaviate()
    _write(neo, wv, A)
    _replace(neo, wv, A)
    assert neo.names == {NAME: _doc(A)}


def test_a_replace_under_a_new_name_claims_it_and_releases_the_old_in_one_write():
    neo, wv = FakeNeo4j(), FakeWeaviate()
    _write(neo, wv, A)
    before = len(neo.transactions)
    _replace(neo, wv, _renamed(A, "mending"))
    assert neo.names == {NS + "mending": _doc(A)}
    assert len(neo.transactions) == before + 1


def test_a_replace_with_no_name_releases_it():
    neo, wv = FakeNeo4j(), FakeWeaviate()
    _write(neo, wv, A)
    _replace(neo, wv, [{k: v for k, v in r.items() if k != "page_iri"} for r in A])
    assert neo.names == {}


def test_a_replace_under_a_name_another_record_holds_is_refused_and_deletes_nothing():
    neo, wv = FakeNeo4j(), FakeWeaviate()
    _write(neo, wv, A)
    neo.names[NS + "mending"] = "docs.elsewhere"
    nodes, objects, names = list(neo.nodes), dict(wv.coll.objects), dict(neo.names)
    opened = len(neo.transactions)
    assert _refused(_replace, neo, wv, _renamed(A, "mending")) == ["page_iri_taken"]
    assert neo.nodes == nodes and wv.coll.objects == objects and neo.names == names
    # Refused before the vector insert: nothing was inserted and undone.
    assert len(neo.transactions) == opened and wv.coll.deleted == []


def test_a_replace_that_loses_the_claim_in_its_transaction_deletes_nothing():
    neo, wv = FakeNeo4j(), FakeWeaviate()
    _write(neo, wv, A)
    nodes, objects = list(neo.nodes), dict(wv.coll.objects)
    neo.tx_knobs["before_claim"] = lambda store: store.names.__setitem__(
        NS + "mending", "docs.elsewhere")
    assert _refused(_replace, neo, wv, _renamed(A, "mending")) == ["page_iri_taken"]
    assert neo.nodes == nodes and wv.coll.objects == objects
    assert neo.names == {NAME: _doc(A), NS + "mending": "docs.elsewhere"}


# --------------------------------------------------------------------------
# Move: the name is handed over in the write that retires the old pieces.
# --------------------------------------------------------------------------

def _a_written():
    neo, wv = FakeNeo4j(), FakeWeaviate()
    _write(neo, wv, A)
    return neo, wv


def test_a_moved_page_is_refused_as_a_new_document_while_the_old_one_stands():
    neo, wv = _a_written()
    assert _refused(_write, neo, wv, B, ingest="run-2") == ["page_iri_taken"]
    assert neo.names == {NAME: _doc(A)} and _vector_rows(wv, _doc(B)) == []


def test_a_move_hands_the_name_over_in_the_write_that_retires_the_old_pieces():
    neo, wv = _a_written()
    before = len(neo.transactions)
    out = _move(neo, wv, B, _doc(A))
    (tx,) = neo.transactions[before:]                         # one write
    issued = [q for q, _ in tx.statements]
    assert pw._DELETE_SELECTED in issued and pw._HAND_OVER in issued
    assert neo.names == {NAME: _doc(B)}
    assert _nodes(neo, _doc(A)) == [] and _vector_rows(wv, _doc(A)) == []
    assert len(_nodes(neo, _doc(B))) == out["pieces"] and _vector_rows(wv, _doc(B))
    assert out["deleted"] == len(A) and out["names_released"] == 0


def test_a_move_releases_every_other_name_the_retired_document_held():
    neo, wv = _a_written()
    neo.names[NS + "old-alias"] = _doc(A)
    out = _move(neo, wv, B, _doc(A))
    assert neo.names == {NAME: _doc(B)} and out["names_released"] == 1


def test_a_move_that_fails_in_its_transaction_changes_nothing_and_leaves_no_new_row():
    neo, wv = _a_written()
    nodes, objects = list(neo.nodes), dict(wv.coll.objects)
    neo.tx_knobs["short_kind"] = "step"                       # the store reports one fewer
    checks = _refused(_move, neo, wv, B, _doc(A))
    assert "written_by_kind" in checks
    assert neo.nodes == nodes and wv.coll.objects == objects  # old rows kept, new undone
    assert neo.names == {NAME: _doc(A)}


def test_a_move_from_a_document_that_does_not_hold_the_name_is_refused():
    neo, wv = _a_written()
    neo.names.clear()                       # A's pieces stand, but no record is A's
    nodes = list(neo.nodes)
    assert "page_iri_not_held" in _refused(_move, neo, wv, B, _doc(A))
    assert neo.nodes == nodes and neo.names == {} and _vector_rows(wv, _doc(B)) == []


def test_a_move_while_a_third_document_holds_the_name_is_refused_before_any_write():
    neo, wv = _a_written()
    neo.names[NAME] = "docs.elsewhere"
    tx_before = len(neo.transactions)
    assert _refused(_move, neo, wv, B, _doc(A)) == ["page_iri_taken"]
    assert len(neo.transactions) == tx_before and _vector_rows(wv, _doc(B)) == []


def test_a_move_of_pieces_of_a_third_document_is_refused_in_the_transaction():
    neo, wv = _a_written()
    neo.nodes.append(dict(_holder(), _labels=("Piece", "PLAYBOOK"), _id=neo.mint()))
    # The early look can be passed by a write in between; the transaction asks again.
    real = neo.execute_query
    neo.execute_query = lambda q, p=None: ([{"n": 0}] if q == pw._PAGE_TAKEN_ELSEWHERE
                                           else real(q, p))
    nodes = list(neo.nodes)
    assert "page_iri_taken" in _refused(_move, neo, wv, B, _doc(A))
    assert neo.nodes == nodes and _vector_rows(wv, _doc(B)) == []


def test_a_move_names_a_page_and_another_document():
    neo, wv = _a_written()
    bare = [{k: v for k, v in r.items() if k != "page_iri"} for r in B]
    assert _refused(_move, neo, wv, bare, _doc(A)) == ["page_iri"]
    assert _refused(_move, neo, wv, A, _doc(A)) == ["move_to_self"]


def test_a_move_to_a_document_that_has_pieces_is_refused():
    neo, wv = _a_written()
    _write(neo, wv, _rows(name="other", path="runbooks/b.md"), ingest="run-b")
    with pytest.raises(pw.PiecesExistError):
        _move(neo, wv, B, _doc(A))


def test_no_module_calls_the_move():
    pkg = Path(doc_tools.__file__).parent
    callers = [str(p.relative_to(pkg)) for p in pkg.rglob("*.py")
               if p.name != "piece_writer.py"
               and "move_document" in p.read_text(encoding="utf-8")]
    assert callers == []


# --------------------------------------------------------------------------
# The asset: a refusal over a name logs a hash, never the file or the page.
# --------------------------------------------------------------------------

def test_the_asset_refuses_a_name_a_record_holds_and_logs_it_by_hash(
        tmp_path, harness, monkeypatch):
    neo, wv = FakeNeo4j(names={NAME: "docs.elsewhere"}), FakeWeaviate()

    class Both(FakeNeo4jClient):
        def execute_write(self, work):
            return neo.execute_write(work)

        def execute_query(self, query, params=None):
            if ":Piece" in query or "PageName" in query:
                return neo.execute_query(query, params)
            return super().execute_query(query, params)

    monkeypatch.setattr("doc_tools.utils.embed.embed_document", _embed)
    logged = []
    monkeypatch.setattr(pi.logger, "error", lambda m, *a, **k: logged.append(str(m)))
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": _page("fixing")})
    with pytest.raises(pi.PlaybookIngestError):
        pi.ingest_playbook_repo(pi_context(), _on(repo, piece_writer_enabled=True),
                                _Res(Both()), _Res(wv))
    hashed = "path sha256:" + hashlib.sha256(b"runbooks/fix.md").hexdigest()[:8]
    assert f"playbook pieces failed: {hashed}: PieceWriteError (page_iri_taken)" in logged
    assert not [m for m in logged if "runbooks/fix.md" in m or "fixing" in m]
    assert neo.nodes == [] and wv.coll.objects == {}
    assert neo.names == {NAME: "docs.elsewhere"}

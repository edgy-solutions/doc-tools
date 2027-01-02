"""The piece writer creates the ``:Piece`` indexes on ``doc_id``, ``piece_id`` and
``parent_id`` if absent, before it writes anything (build-linux #1045; architect,
2027-01-01 and 2027-01-02).

Offline: the store is the writer tests' double. The writer is off by default, so
with it off no index statement is issued.
"""
import re

import pytest

from doc_tools.assets import playbook_ingestion as pi
from doc_tools.utils import piece_writer as pw
from tests.test_piece_writer import (
    DOC, FakeNeo4j, FakeWeaviate, TEXT2, _Res, _embed, _replace, _rows, _write, pi_context,
)
from tests.test_playbook_ingestion import (  # the same offline harness
    FakeNeo4jClient, _cfg, _make_repo, _run, harness,  # noqa: F401
)

PROCEDURE = "# Fix\n\n> [!WARNING]\n> Careful.\n\n1. one\n2. two\n"


def test_the_four_statements_are_pinned_word_for_word():
    assert pw.PIECE_INDEXES == (
        "CREATE INDEX piece_doc_id IF NOT EXISTS FOR (p:Piece) ON (p.doc_id)",
        "CREATE INDEX piece_piece_id IF NOT EXISTS FOR (p:Piece) ON (p.piece_id)",
        "CREATE INDEX piece_parent_id IF NOT EXISTS FOR (p:Piece) ON (p.parent_id)",
        "CREATE INDEX piece_page_iri IF NOT EXISTS FOR (p:Piece) ON (p.page_iri)",
    )


def test_the_module_never_drops_an_index_or_a_constraint():
    from tests.test_piece_writer import _cypher_strings
    assert not [t for t in _cypher_strings() if re.search(r"\bDROP\b", t)]


class _Seen(FakeNeo4j):
    """Records, at each index statement, what had been written by then."""

    def __init__(self, wv, fail=None, **kw):
        super().__init__(**kw)
        self.wv, self.fail, self.at_index = wv, fail, []

    def execute_query(self, query, params=None):
        if query in pw.PIECE_INDEXES:
            self.at_index.append((query, len(self.transactions), len(self.wv.coll.objects)))
            if query == self.fail:
                raise RuntimeError("no schema rights")
        return super().execute_query(query, params)


def test_a_new_document_creates_both_indexes_before_anything_is_written():
    wv = FakeWeaviate()
    neo = _Seen(wv)
    out, _, _ = _write(neo, wv)
    assert out["pieces"] == len(neo.nodes) > 0
    assert neo.at_index == [(q, 0, 0) for q in pw.PIECE_INDEXES]


def test_a_replace_creates_both_indexes_before_anything_is_written():
    wv = FakeWeaviate()
    neo = _Seen(wv)
    _write(neo, wv)
    neo.at_index.clear()
    rows_before, tx_before = len(wv.coll.objects), len(neo.transactions)
    _replace(neo, wv)
    assert neo.at_index == [(q, tx_before, rows_before) for q in pw.PIECE_INDEXES]


@pytest.mark.parametrize("fail", pw.PIECE_INDEXES)
def test_an_index_that_cannot_be_made_refuses_the_document_and_writes_nothing(fail):
    wv = FakeWeaviate()
    neo = _Seen(wv, fail=fail)
    with pytest.raises(pw.PieceWriteError) as ei:
        _write(neo, wv)
    assert ei.value.checks == ["index"]
    assert "no schema rights" not in str(ei.value)          # the type, not the message
    assert neo.nodes == [] and neo.transactions == [] and wv.coll.objects == {}


@pytest.mark.parametrize("fail", pw.PIECE_INDEXES)
def test_a_replace_whose_index_cannot_be_made_deletes_nothing(fail):
    wv = FakeWeaviate()
    neo = _Seen(wv)
    _write(neo, wv)
    nodes, rows, txs = list(neo.nodes), dict(wv.coll.objects), len(neo.transactions)
    neo.fail = fail
    with pytest.raises(pw.PieceWriteError) as ei:
        _replace(neo, wv, _rows(TEXT2))
    assert ei.value.checks == ["index"]
    assert neo.nodes == nodes and wv.coll.objects == rows and len(neo.transactions) == txs


def test_a_document_that_already_has_pieces_still_asks_for_the_indexes():
    # The indexes are made for the store, not for this document: a skipped
    # document still creates them if absent, and is then skipped as before.
    wv = FakeWeaviate()
    neo = _Seen(wv, nodes=[{"doc_id": DOC, "piece_id": DOC, "kind": "section"}])
    with pytest.raises(pw.PiecesExistError):
        _write(neo, wv)
    assert [q for q, _, _ in neo.at_index] == list(pw.PIECE_INDEXES)


# --------------------------------------------------------------------------
# Through the asset: the writer's own switch governs the indexes.
# --------------------------------------------------------------------------

def test_the_writer_off_issues_no_index_statement(tmp_path, harness):
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": PROCEDURE})
    _, n = _run(_cfg(repo, structure_enabled=True, access_scope="ops-internal"))
    assert not [q for q, _ in n.calls if "INDEX" in q]


def test_the_writer_on_creates_the_indexes_through_the_asset(tmp_path, harness, monkeypatch):
    wv = FakeWeaviate()
    neo = _Seen(wv)

    class Both(FakeNeo4jClient):
        def execute_write(self, work):
            return neo.execute_write(work)

        def execute_query(self, query, params=None):
            if ":Piece" in query:
                return neo.execute_query(query, params)
            return super().execute_query(query, params)

    monkeypatch.setattr("doc_tools.utils.embed.embed_document", _embed)
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": PROCEDURE})
    res = pi.ingest_playbook_repo(
        pi_context(), _cfg(repo, structure_enabled=True, access_scope="ops-internal",
                           piece_writer_enabled=True), _Res(Both()), _Res(wv))
    written = res.metadata["documents_written"]
    written = getattr(written, "value", written)
    assert written == 3
    assert [q for q, _, _ in neo.at_index] == list(pw.PIECE_INDEXES) * written

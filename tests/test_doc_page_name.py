"""One docs: name names one page (saf, 2027-01-01).

Two files of one run that declare the same name are both refused, and the rest
of the run writes. A page whose name another document's pieces already hold in
the store is refused by the piece writer, and a lookup that fails refuses it too.
Offline: the store is the writer tests' double.
"""
import hashlib

import pytest

from doc_tools.assets import playbook_ingestion as pi
from doc_tools.utils import piece_writer as pw
from tests.test_piece_writer import (
    FakeNeo4j, FakeWeaviate, _Result, _embed, _Res, pi_context,
)
from tests.test_playbook_ingestion import (  # the same offline harness
    FakeNeo4jClient, _cfg, _make_repo, _playbook_env, _run, harness,  # noqa: F401
)

NS = "urn:example:docs#"          # a test namespace; the real one is deployment config
BODY = "# Fix\n\n> [!WARNING]\n> Careful.\n\n1. one\n2. two\n"
URL = "https://git.example/platform/docs.git"


def _page(name):
    return f"---\niri: docs:{name}\ndoc_kind: runbook\n---\n" + BODY


def _on(repo, **kw):
    return _cfg(repo, structure_enabled=True, access_scope="platform-docs",
                page_iri_enabled=True, page_iri_namespace=NS, **kw)


def _errors(monkeypatch):
    logged = []
    monkeypatch.setattr(pi.logger, "error", lambda m, *a, **k: logged.append(str(m)))
    return logged


def _hashed(path):
    """A name refusal's log line names the file by this, never in clear (saf, 2027-01-02)."""
    return "path sha256:" + hashlib.sha256(path.encode("utf-8")).hexdigest()[:8]


def _written_paths(n):
    return {p["path"] for q, p in n.writes() if "MERGE (d:Playbook" in q}


# The harness repo's own two markdown files have no front matter, so with the
# switch on each fails in its own turn.
NO_FRONT_MATTER = [
    "playbook file failed: runbooks/headless.md: PageIriError (no_front_matter)",
    "playbook file failed: runbooks/nested.md: PageIriError (no_front_matter)"]


# --------------------------------------------------------------------------
# Within one run.
# --------------------------------------------------------------------------

def test_the_names_declared_twice_or_more_are_the_shared_ones():
    assert pi.shared_page_iris(["a", "b", "a", "c", "c", "c"]) == {"a", "c"}
    assert pi.shared_page_iris(["a", "b"]) == set()
    assert pi.shared_page_iris([]) == set()


def test_two_files_declaring_one_name_are_both_refused_and_the_rest_writes(
        tmp_path, harness, monkeypatch):
    repo = _make_repo(tmp_path, extra={"runbooks/a.md": _page("fixing"),
                                       "runbooks/b.md": _page("fixing"),
                                       "runbooks/c.md": _page("other")})
    logged = _errors(monkeypatch)
    n = FakeNeo4jClient()
    with pytest.raises(pi.PlaybookIngestError) as ei:
        _run(_on(repo), n)
    assert "1 written" in str(ei.value) and "4 failed" in str(ei.value)
    assert sorted(logged) == sorted(NO_FRONT_MATTER + [
        f"playbook file failed: {_hashed('runbooks/a.md')}: PageIriError (shared)",
        f"playbook file failed: {_hashed('runbooks/b.md')}: PageIriError (shared)"])
    assert not [m for m in logged if "runbooks/a.md" in m or "runbooks/b.md" in m]
    assert _written_paths(n) == {"runbooks/c.md"}
    indexed = {row["path"] for row in harness[0]}
    assert indexed == {"runbooks/c.md"}            # no chunk of a refused file


def test_a_name_declared_three_times_refuses_all_three(tmp_path, harness, monkeypatch):
    repo = _make_repo(tmp_path, extra={f"runbooks/{x}.md": _page("fixing") for x in "abc"})
    logged = _errors(monkeypatch)
    n = FakeNeo4jClient()
    with pytest.raises(pi.PlaybookIngestError) as ei:
        _run(_on(repo), n)
    assert "0 written" in str(ei.value) and "5 failed" in str(ei.value)
    assert sum("(shared)" in m for m in logged) == 3 and _written_paths(n) == set()


def test_names_are_compared_as_exact_strings(tmp_path, harness, monkeypatch):
    repo = _make_repo(tmp_path, extra={"runbooks/a.md": _page("Fixing"),
                                       "runbooks/b.md": _page("fixing")})
    logged = _errors(monkeypatch)
    n = FakeNeo4jClient()
    with pytest.raises(pi.PlaybookIngestError):
        _run(_on(repo), n)
    assert sorted(logged) == NO_FRONT_MATTER
    assert _written_paths(n) == {"runbooks/a.md", "runbooks/b.md"}


def test_a_file_whose_name_cannot_be_read_shares_nothing(tmp_path, harness, monkeypatch):
    # b.md names the same page only in a form that is refused, so a.md keeps it.
    repo = _make_repo(tmp_path, extra={"runbooks/a.md": _page("fixing"),
                                       "runbooks/b.md": "---\niri: mesh:fixing\n---\n" + BODY})
    logged = _errors(monkeypatch)
    n = FakeNeo4jClient()
    with pytest.raises(pi.PlaybookIngestError):
        _run(_on(repo), n)
    assert sorted(logged) == sorted(NO_FRONT_MATTER + [
        "playbook file failed: runbooks/b.md: PageIriError (iri)"])
    assert _written_paths(n) == {"runbooks/a.md"}


def test_the_refusal_quotes_no_name():
    e = pi.PageIriError("runbooks/a.md", pi.SHARED)
    assert e.check == "shared"
    assert str(e) == "runbooks/a.md: page IRI declared by another file too (shared)"


def test_the_switch_off_writes_two_files_of_one_name_as_before(tmp_path, harness):
    repo = _make_repo(tmp_path, extra={"runbooks/a.md": _page("fixing"),
                                       "runbooks/b.md": _page("fixing")})
    res, n = _run(_cfg(repo, structure_enabled=True, access_scope="platform-docs",
                       page_iri_namespace=NS))
    assert {"runbooks/a.md", "runbooks/b.md"} <= _written_paths(n)
    assert getattr(res.metadata["failed"], "value", res.metadata["failed"]) == 0


# --------------------------------------------------------------------------
# Against the store: the piece writer.
# --------------------------------------------------------------------------

def _rows(name="fixing", path="runbooks/fix.md"):
    plan = pi.plan_playbook(_page(name), "docs", URL, path, "0" * 40,
                            structure_scope="platform-docs", page_iri_namespace=NS)
    return plan["structure"]


def _holder(name="fixing", doc_id="docs.elsewhere"):
    """A piece of another document that already names the page."""
    return {"doc_id": doc_id, "piece_id": doc_id, "kind": "section",
            "parent_id": doc_id, "review_status": "approved",
            "written_by": pw.WRITTEN_BY, "page_iri": NS + name}


def _write(neo, wv, rows=None):
    rows = rows if rows is not None else _rows()
    return pw.write_new_document(neo, wv, rows, doc_id=rows[0]["doc_id"], domain="playbook",
                                 domain_label="PLAYBOOK", ingest_id="run-1", embed=_embed)


def _refused(neo, wv, rows=None):
    with pytest.raises(pw.PieceWriteError) as ei:
        _write(neo, wv, rows)
    return ei.value.checks


def test_a_name_another_document_holds_refuses_before_anything_is_written():
    neo, wv = FakeNeo4j(nodes=[_holder()]), FakeWeaviate()
    assert _refused(neo, wv) == ["page_iri_taken"]
    assert len(neo.nodes) == 1 and neo.transactions == [] and wv.coll.objects == {}


def test_a_name_no_other_document_holds_is_written():
    neo, wv = FakeNeo4j(nodes=[_holder("other")]), FakeWeaviate()
    out = _write(neo, wv)
    assert out["pieces"] == len(neo.nodes) - 1
    assert {n["page_iri"] for n in neo.nodes} == {NS + "other", NS + "fixing"}


def test_the_documents_own_pieces_are_not_another_documents():
    rows = _rows()
    neo, wv = FakeNeo4j(nodes=[_holder(doc_id=rows[0]["doc_id"])]), FakeWeaviate()
    with pytest.raises(pw.PiecesExistError):         # create-only, as before
        _write(neo, wv, rows)


class _Lookup(FakeNeo4j):
    """A store whose page lookup, outside the transaction, answers ``answer``."""

    def __init__(self, answer, **kw):
        super().__init__(**kw)
        self.answer = answer

    def execute_query(self, query, params=None):
        if query == pw._PAGE_TAKEN:
            self.queries.append((query, params))
            if isinstance(self.answer, BaseException):
                raise self.answer
            return self.answer
        return super().execute_query(query, params)


@pytest.mark.parametrize("answer", [RuntimeError("store down"), [], None, [{}]])
def test_a_lookup_that_fails_refuses_the_page(answer):
    neo, wv = _Lookup(answer), FakeWeaviate()
    assert _refused(neo, wv) == ["page_iri_lookup"]
    assert neo.nodes == [] and neo.transactions == [] and wv.coll.objects == {}


def test_a_name_taken_after_the_first_look_is_refused_in_the_transaction():
    # The first look answers none; by the transaction another document holds it.
    neo, wv = _Lookup([{"n": 0}], nodes=[_holder()]), FakeWeaviate()
    assert _refused(neo, wv) == ["page_iri_taken"]
    assert len(neo.nodes) == 1                       # rolled back
    assert wv.coll.objects == {}                     # the inserted rows undone


def test_a_transaction_lookup_with_no_answer_refuses_the_page():
    class Tx:
        def run(self, query, **params):
            return _Result([])
    plan = {"doc_id": "d", "page_iri": NS + "fixing"}
    with pytest.raises(pw.PieceWriteError) as ei:
        pw._page_taken_in(Tx(), plan)
    assert ei.value.checks == ["page_iri_lookup"]


def test_a_document_with_no_page_iri_asks_nothing_about_pages():
    rows = _rows()
    for r in rows:
        del r["page_iri"]
    neo, wv = FakeNeo4j(nodes=[_holder()]), FakeWeaviate()
    _write(neo, wv, rows)
    asked = [q for q, _ in neo.queries] + [q for tx in neo.transactions for q, _ in tx.statements]
    assert pw._PAGE_TAKEN not in asked


def test_the_lookup_is_pinned_word_for_word():
    assert pw._PAGE_TAKEN == ("MATCH (p:Piece {page_iri: $page_iri}) WHERE p.doc_id <> $doc_id "
                              "RETURN count(p) AS n")


def test_the_replace_refuses_a_name_another_document_holds_before_any_delete():
    rows = _rows()
    doc = rows[0]["doc_id"]
    neo, wv = FakeNeo4j(), FakeWeaviate()
    _write(neo, wv, rows)
    neo.nodes.append(dict(_holder(), _labels=("Piece", "PLAYBOOK"), _id=neo.mint()))
    before, rows_before, opened = list(neo.nodes), dict(wv.coll.objects), len(neo.transactions)
    with pytest.raises(pw.PieceWriteError) as ei:
        pw.replace_document(neo, wv, rows, doc_id=doc, domain="playbook",
                            domain_label="PLAYBOOK", ingest_id="run-2", embed=_embed)
    assert ei.value.checks == ["page_iri_taken"]
    assert neo.nodes == before
    # Refused before the vector insert: no transaction was opened and no row
    # was inserted and then undone, so the refused document was never findable.
    assert len(neo.transactions) == opened
    assert wv.coll.objects == rows_before and wv.coll.deleted == []


def test_the_replace_transaction_refuses_a_name_taken_after_the_first_look():
    rows = _rows()
    doc = rows[0]["doc_id"]
    neo, wv = _Lookup([{"n": 0}]), FakeWeaviate()
    _write(neo, wv, rows)
    neo.nodes.append(dict(_holder(), _labels=("Piece", "PLAYBOOK"), _id=neo.mint()))
    before, rows_before = list(neo.nodes), dict(wv.coll.objects)
    with pytest.raises(pw.PieceWriteError) as ei:
        pw.replace_document(neo, wv, rows, doc_id=doc, domain="playbook",
                            domain_label="PLAYBOOK", ingest_id="run-2", embed=_embed)
    assert ei.value.checks == ["page_iri_taken"]
    assert neo.nodes == before and wv.coll.objects == rows_before
    issued = [q for q, _ in neo.transactions[-1].statements]
    assert pw._PAGE_TAKEN in issued
    assert not any("DELETE" in q for q in issued)    # refused before the delete


# --------------------------------------------------------------------------
# Through the asset.
# --------------------------------------------------------------------------

def test_the_asset_logs_a_taken_name_by_its_check_and_stores_no_piece(
        tmp_path, harness, monkeypatch):
    neo, wv = FakeNeo4j(nodes=[_holder()]), FakeWeaviate()

    class Both(FakeNeo4jClient):
        def execute_write(self, work):
            return neo.execute_write(work)

        def execute_query(self, query, params=None):
            if ":Piece" in query or "PageName" in query:
                return neo.execute_query(query, params)
            return super().execute_query(query, params)

    monkeypatch.setattr("doc_tools.utils.embed.embed_document", _embed)
    logged = _errors(monkeypatch)
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": _page("fixing")})
    with pytest.raises(pi.PlaybookIngestError):
        pi.ingest_playbook_repo(pi_context(), _on(repo, piece_writer_enabled=True),
                                _Res(Both()), _Res(wv))
    assert (f"playbook pieces failed: {_hashed('runbooks/fix.md')}: "
            "PieceWriteError (page_iri_taken)") in logged
    assert not [m for m in logged if "runbooks/fix.md" in m]
    assert len(neo.nodes) == 1 and wv.coll.objects == {}

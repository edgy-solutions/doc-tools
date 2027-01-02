"""The platform's documentation pages as pieces: wired, and switched off.

Offline: a local git repository, and the piece writer's doubles for the stores.
"""
import base64
import hashlib
import subprocess

import pytest

from doc_tools.assets import docs_pages_ingestion as dp
from doc_tools.assets import playbook_ingestion as pi
from doc_tools.utils import piece_writer as pw
from tests.test_doc_page_name import NS, _holder, _page
from tests.test_piece_writer import FakeNeo4j, FakeWeaviate, _Res, _embed, pi_context
from tests.test_playbook_ingestion import _git

PAGES = "docs/runbooks"
NOT_PAGES = "README.md,_TEMPLATE.md"


def _repo(tmp_path, pages=None):
    """A platform repository: pages, two not-pages, a nested file, and files outside."""
    repo = tmp_path / "platform"
    (repo / PAGES / "sub").mkdir(parents=True)
    files = {f"{PAGES}/alpha.md": _page("alpha"), f"{PAGES}/beta.md": _page("beta"),
             f"{PAGES}/README.md": "# Runbooks\n\nAn index.\n",
             f"{PAGES}/_TEMPLATE.md": "# Template\n\n1. a step\n",
             f"{PAGES}/sub/deep.md": _page("deep"), f"{PAGES}/notes.txt": "not markdown",
             "docs/other.md": _page("other"), "top.md": _page("top")}
    files.update(pages or {})
    for name, body in files.items():
        (repo / name).write_text(body)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _cfg(repo, **kw):
    values = dict(git_repo_url=str(repo), pages_path_in_repo=PAGES, not_pages=NOT_PAGES,
                  access_scope="platform-docs", page_iri_namespace=NS, git_ssl_verify=True)
    values.update(kw)
    return dp.DocsPagesIngestionConfig(**values)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(dp.ENABLED_ENV, "true")
    monkeypatch.setattr("doc_tools.utils.embed.embed_document", _embed)

    def never(*a, **k):
        raise AssertionError("the playbook's older tiers are never written for a docs page")
    monkeypatch.setattr(pi, "_index_chunk", never)
    monkeypatch.setattr(pi, "_ensure_weaviate_collection", never)
    logged = {"error": [], "warning": []}
    for level in logged:
        monkeypatch.setattr(dp.logger, level,
                            lambda m, *a, _l=level, **k: logged[_l].append(str(m)))
    return logged


def _run(cfg, neo=None, wv=None):
    neo, wv = neo or FakeNeo4j(), wv or FakeWeaviate()
    return dp.ingest_docs_pages(pi_context(), cfg, _Res(neo), _Res(wv)), neo, wv


def _doc(path):
    return pi.playbook_doc_id("platform", path)


def _hashed(path):
    return "path sha256:" + hashlib.sha256(path.encode("utf-8")).hexdigest()[:8]


A, B = f"{PAGES}/alpha.md", f"{PAGES}/beta.md"


# --------------------------------------------------------------------------
# Switched off.
# --------------------------------------------------------------------------

@pytest.mark.parametrize("value", [None, "", "false", "1", "yes", "True "])
def test_the_ingest_is_off_unless_the_environment_says_true(value, tmp_path, monkeypatch):
    cloned = []
    monkeypatch.setattr(dp, "clone_playbook_repo", lambda *a, **k: cloned.append(a))
    if value is None:
        monkeypatch.delenv(dp.ENABLED_ENV, raising=False)
    else:
        monkeypatch.setenv(dp.ENABLED_ENV, value)
    if value == "True ":
        assert dp.switched_on()   # the one spelling of on, in any case, trimmed
        return
    with pytest.raises(dp.DocsPagesIngestError, match="switched off"):
        _run(_cfg(tmp_path))
    assert cloned == []


def test_a_run_config_cannot_switch_it_on():
    assert not [f for f in dp.DocsPagesIngestionConfig.model_fields if "enab" in f or "switch" in f]


def test_nothing_launches_the_job():
    from doc_tools import definitions
    from tests.test_kinds_route import _what_reaches
    defs = definitions.defs
    assert dp.docs_pages_ingest_job.name in {j.name for j in defs.jobs}
    assert defs.sensors, "no sensor read: the check is blind"
    assert _what_reaches(defs, "ingest_docs_pages", dp.docs_pages_ingest_job.name) == []


# --------------------------------------------------------------------------
# Declared, never guessed: each refusal comes before the clone.
# --------------------------------------------------------------------------

@pytest.mark.parametrize("field,value", [
    ("git_repo_url", ""), ("access_scope", "  "), ("page_iri_namespace", ""),
    ("page_iri_namespace", "urn:has space#"), ("pages_path_in_repo", " "),
    ("not_pages", "docs/runbooks/README.md"), ("not_pages", ".."),
])
def test_each_declaration_is_required_before_the_clone(field, value, tmp_path, on, monkeypatch):
    cloned = []
    monkeypatch.setattr(dp, "clone_playbook_repo", lambda *a, **k: cloned.append(a))
    with pytest.raises(dp.DocsPagesIngestError):
        _run(_cfg(tmp_path, **{field: value}))
    assert cloned == []


def test_the_not_pages_are_file_names():
    assert dp.parse_not_pages(" README.md , ,_TEMPLATE.md") == {"README.md", "_TEMPLATE.md"}
    assert dp.parse_not_pages("") == frozenset()


# --------------------------------------------------------------------------
# The scan: the pages folder only, as the platform's generator reads it.
# --------------------------------------------------------------------------

def test_the_scan_reads_the_pages_folder_alone_and_leaves_out_the_not_pages(tmp_path):
    repo = _repo(tmp_path)
    assert dp.scan_pages(repo, PAGES, {"README.md", "_TEMPLATE.md"}) == [A, B]
    assert dp.scan_pages(repo, PAGES, frozenset()) == [
        f"{PAGES}/README.md", f"{PAGES}/_TEMPLATE.md", A, B]


@pytest.mark.parametrize("path", [".", "..", "/", "../platform", f"{PAGES}/alpha.md", "absent"])
def test_the_pages_path_names_a_folder_inside_the_repository(path, tmp_path):
    with pytest.raises(dp.DocsPagesIngestError):
        dp.scan_pages(_repo(tmp_path), path, frozenset())


def test_an_empty_pages_folder_is_refused(tmp_path, on):
    repo = _repo(tmp_path)
    with pytest.raises(dp.DocsPagesIngestError, match="no page matched"):
        _run(_cfg(repo, pages_path_in_repo="docs/runbooks/sub",
                  not_pages="deep.md"))


# --------------------------------------------------------------------------
# A run.
# --------------------------------------------------------------------------

def test_each_page_is_written_as_pieces_named_by_its_page(tmp_path, on):
    repo = _repo(tmp_path)
    res, neo, wv = _run(_cfg(repo))
    meta = res.metadata
    assert meta["revision"] == _git(repo, "rev-parse", "HEAD")
    assert meta["files_scanned"] == 2 and meta["pages_written"] == 2
    assert meta["failed"] == 0 and meta["pages_skipped_existing"] == 0
    assert meta["pieces_written"] == len(neo.nodes) > 2
    assert meta["piece_vector_rows"] == len(wv.coll.objects) > 0
    by_doc = {}
    for node in neo.nodes:
        by_doc.setdefault(node["doc_id"], set()).add(node["page_iri"])
        assert node["access_scope"] == "platform-docs" and node.get("uri") is None
    assert by_doc == {_doc(A): {NS + "alpha"}, _doc(B): {NS + "beta"}}
    assert neo.names == {NS + "alpha": _doc(A), NS + "beta": _doc(B)}
    assert {o["doc_id"] for o in wv.coll.objects.values()} == {_doc(A), _doc(B)}
    assert [name for name, _ in wv.created] == [pw.COLLECTION]
    assert on["error"] == []


def test_a_markdown_file_not_declared_a_not_page_fails_and_the_rest_write(tmp_path, on):
    neo, wv = FakeNeo4j(), FakeWeaviate()
    with pytest.raises(dp.DocsPagesIngestError, match="2 written, 2 failed"):
        _run(_cfg(_repo(tmp_path), not_pages=""), neo, wv)
    assert on["error"] == [
        f"docs page failed: {PAGES}/README.md: PageIriError (no_front_matter)",
        f"docs page failed: {PAGES}/_TEMPLATE.md: PageIriError (no_front_matter)"]
    assert {n["doc_id"] for n in neo.nodes} == {_doc(A), _doc(B)}


def test_two_pages_of_one_name_are_both_refused_by_hash_and_the_rest_write(tmp_path, on):
    twin = f"{PAGES}/gamma.md"
    neo, wv = FakeNeo4j(), FakeWeaviate()
    with pytest.raises(dp.DocsPagesIngestError, match="1 written, 2 failed"):
        _run(_cfg(_repo(tmp_path, {twin: _page("alpha")})), neo, wv)
    assert on["error"] == [f"docs page failed: {_hashed(A)}: PageIriError (shared)",
                           f"docs page failed: {_hashed(twin)}: PageIriError (shared)"]
    assert not [m for m in on["error"] if "alpha" in m or "gamma" in m]
    assert {n["doc_id"] for n in neo.nodes} == {_doc(B)}
    assert neo.names == {NS + "beta": _doc(B)}


def test_a_name_another_document_holds_is_refused_by_hash_and_leaves_no_row(tmp_path, on):
    neo, wv = FakeNeo4j(names={NS + "alpha": "docs.elsewhere"}), FakeWeaviate()
    with pytest.raises(dp.DocsPagesIngestError, match="1 written, 1 failed"):
        _run(_cfg(_repo(tmp_path)), neo, wv)
    assert on["error"] == [f"docs page pieces failed: {_hashed(A)}: PieceWriteError (page_iri_taken)"]
    assert not [m for m in on["error"] if "alpha" in m]
    assert {o["doc_id"] for o in wv.coll.objects.values()} == {_doc(B)}
    assert wv.coll.deleted == []
    assert neo.names == {NS + "alpha": "docs.elsewhere", NS + "beta": _doc(B)}


def test_a_page_already_stored_is_skipped_not_failed(tmp_path, on):
    neo = FakeNeo4j()
    neo.nodes.append(dict(_holder("alpha", _doc(A)), _labels=("Piece", "PLAYBOOK"), _id=neo.mint()))
    res, neo, wv = _run(_cfg(_repo(tmp_path)), neo)
    assert res.metadata["pages_skipped_existing"] == 1
    assert res.metadata["pages_written"] == 1 and res.metadata["failed"] == 0
    assert on["warning"] == [f"{A}: pieces skipped: already in neo4j (this writer only creates)"]


def test_the_clone_reads_the_docs_token_and_never_the_playbooks(tmp_path, on, monkeypatch):
    monkeypatch.setenv(dp.TOKEN_ENV, "docs-token-xyz")
    monkeypatch.setenv(pi.TOKEN_ENV, "playbook-token-xyz")
    seen = []

    def run(cmd, **k):
        seen.append(k.get("env") or {})
        raise subprocess.CalledProcessError(128, ["git"], stderr="fatal")
    monkeypatch.setattr(pi.subprocess, "run", run)
    monkeypatch.setattr(pi.logger, "error", lambda *a, **k: None)
    with pytest.raises(RuntimeError, match="git clone failed"):
        _run(_cfg(tmp_path / "absent"))
    header = base64.b64encode(b"x-access-token:docs-token-xyz").decode()
    assert seen[0]["GIT_CONFIG_VALUE_0"] == f"Authorization: Basic {header}"

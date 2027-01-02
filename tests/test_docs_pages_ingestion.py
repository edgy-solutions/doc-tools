"""The platform's documentation pages as pieces: wired, and switched off.

Offline: a local git repository, and the piece writer's doubles for the stores.
"""
import base64
import hashlib
import pathlib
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


def _repo(tmp_path, pages=None, links=None):
    """A platform repository: pages, two not-pages, a nested file, and files outside.

    ``links`` maps a repo path to a link target, made before the commit."""
    repo = tmp_path / "platform"
    (repo / PAGES / "sub").mkdir(parents=True)
    files = {f"{PAGES}/alpha.md": _page("alpha"), f"{PAGES}/beta.md": _page("beta"),
             f"{PAGES}/README.md": "# Runbooks\n\nAn index.\n",
             f"{PAGES}/_TEMPLATE.md": "# Template\n\n1. a step\n",
             f"{PAGES}/sub/deep.md": _page("deep"), f"{PAGES}/notes.txt": "not markdown",
             "docs/other.md": _page("other"), "top.md": _page("top")}
    files.update(pages or {})
    for name, body in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(body)
    for name, target in (links or {}).items():
        (repo / name).symlink_to(target)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


_MP = {}


@pytest.fixture(autouse=True)
def _declared_env(monkeypatch):
    """No test inherits a declaration from the shell; ``_cfg`` sets them."""
    for env in dp.DEPLOYMENT_DECLARED.values():
        monkeypatch.delenv(env, raising=False)
    _MP["mp"] = monkeypatch
    yield
    _MP.clear()


def _cfg(repo, **kw):
    """A run: the declarations go to the environment, the rest to the config."""
    env = dict(git_repo_url=str(repo), pages_path_in_repo=PAGES,
               access_scope="platform-docs", page_iri_namespace=NS)
    values = dict(not_pages=NOT_PAGES)
    for k, v in kw.items():
        (env if k in dp.DEPLOYMENT_DECLARED else values)[k] = v
    for k, v in env.items():
        _MP["mp"].setenv(dp.DEPLOYMENT_DECLARED[k], v)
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


# --------------------------------------------------------------------------
# Set by the deployment, never by a run (saf, 2027-01-02).
# --------------------------------------------------------------------------

def test_the_declarations_are_no_config_fields():
    assert set(dp.DocsPagesIngestionConfig.model_fields) == {"git_token_username", "not_pages"}
    assert set(dp.DEPLOYMENT_DECLARED) == {
        "git_repo_url", "git_branch", "git_ssl_verify",
        "pages_path_in_repo", "access_scope", "page_iri_namespace"}


def _launch(config):
    """Launch the asset with a run config, as the launchpad or a sensor would."""
    from dagster import materialize
    return materialize([dp.ingest_docs_pages], raise_on_error=False,
                       resources={"neo4j": _Res(FakeNeo4j()), "weaviate": _Res(FakeWeaviate())},
                       run_config={"ops": {"ingest_docs_pages": {"config": config}}})


@pytest.mark.parametrize("field", sorted(dp.DEPLOYMENT_DECLARED))
def test_a_run_config_naming_a_declaration_is_refused_at_launch(field, on, monkeypatch):
    from dagster import DagsterInvalidConfigError
    began = []
    monkeypatch.setattr(dp, "switched_on", lambda: began.append(1) or True)
    with pytest.raises(DagsterInvalidConfigError, match=f'unexpected config entry "{field}"'):
        _launch({field: "urn:a-run-s-own#"})
    assert began == []


def test_a_run_config_may_still_name_the_token_user(monkeypatch):
    monkeypatch.delenv(dp.ENABLED_ENV, raising=False)
    result = _launch({"git_token_username": "x-access-token"})   # the check is not blind
    assert not result.success
    failures = [e for e in result.all_events if e.is_step_failure]
    assert "switched off" in str(failures[0].step_failure_data.error)   # the body ran


def test_the_declarations_are_read_when_the_asset_runs(tmp_path, on, monkeypatch):
    cfg = _cfg(tmp_path / "at-build", git_branch="at-build", git_ssl_verify="true")
    monkeypatch.setenv(dp.URL_ENV, str(tmp_path / "at-run"))
    monkeypatch.setenv(dp.BRANCH_ENV, "at-run")
    monkeypatch.setenv(dp.SSL_VERIFY_ENV, "false")
    seen = []

    def clone(c, dest, token_env):
        seen.append((c.git_repo_url, c.git_branch, c.git_ssl_verify, token_env))
        raise dp.DocsPagesIngestError("stop here")
    monkeypatch.setattr(dp, "clone_playbook_repo", clone)
    with pytest.raises(dp.DocsPagesIngestError, match="stop here"):
        _run(cfg)
    assert seen == [(str(tmp_path / "at-run"), "at-run", False, dp.TOKEN_ENV)]


@pytest.mark.parametrize("branch,tls,expected", [
    (None, None, ("main", True)), ("", "", ("main", True)), (" rel ", "true", ("rel", True)),
    ("main", "FALSE ", ("main", False)), ("main", "no", ("main", True)),
    ("main", "0", ("main", True)), ("main", "flase", ("main", True)),
])
def test_the_branch_defaults_to_main_and_only_false_turns_tls_off(
        branch, tls, expected, tmp_path, on, monkeypatch):
    _cfg(tmp_path)
    for env, value in ((dp.BRANCH_ENV, branch), (dp.SSL_VERIFY_ENV, tls)):
        if value is None:
            monkeypatch.delenv(env, raising=False)
        else:
            monkeypatch.setenv(env, value)
    seen = []

    def clone(c, dest, token_env):
        seen.append((c.git_branch, c.git_ssl_verify))
        raise dp.DocsPagesIngestError("stop here")
    monkeypatch.setattr(dp, "clone_playbook_repo", clone)
    with pytest.raises(dp.DocsPagesIngestError, match="stop here"):
        _run(dp.DocsPagesIngestionConfig(not_pages=NOT_PAGES))
    assert seen == [expected]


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
    assert dp.scan_pages(repo, PAGES, {"README.md", "_TEMPLATE.md"}) == ([A, B], {})
    assert dp.scan_pages(repo, PAGES, frozenset()) == ([
        f"{PAGES}/README.md", f"{PAGES}/_TEMPLATE.md", A, B], {})


@pytest.mark.parametrize("path", [".", "..", "/", "../platform", f"{PAGES}/alpha.md", "absent"])
def test_the_pages_path_names_a_folder_inside_the_repository(path, tmp_path):
    with pytest.raises(dp.DocsPagesIngestError):
        dp.scan_pages(_repo(tmp_path), path, frozenset())


# A page is a regular file directly in the pages folder (saf, 2027-01-02).
LINKS = {f"{PAGES}/gamma.md": "alpha.md",                 # in the folder: still a link
         f"{PAGES}/delta.md": "../../../outside.md",      # out of the repository
         f"{PAGES}/epsilon.md": "sub/deep.md",            # below the folder
         f"{PAGES}/zeta.md": "../other.md",               # beside it
         f"{PAGES}/theta.md": "theta.md"}                 # itself: resolves nowhere
SKIPPED = {f"{PAGES}/gamma.md": dp.SKIP_LINK, f"{PAGES}/delta.md": dp.SKIP_OUTSIDE,
           f"{PAGES}/epsilon.md": dp.SKIP_OUTSIDE, f"{PAGES}/zeta.md": dp.SKIP_OUTSIDE,
           f"{PAGES}/theta.md": dp.SKIP_OUTSIDE,
           f"{PAGES}/eta.md": dp.SKIP_NOT_A_FILE}


def _linked_repo(tmp_path):
    (tmp_path / "outside.md").write_text(_page("outside"))
    return _repo(tmp_path, {f"{PAGES}/eta.md/inner.txt": "a folder named like a page"},
                 links=LINKS)


def test_a_link_or_a_folder_is_no_page_and_is_named_by_reason(tmp_path):
    assert dp.scan_pages(_linked_repo(tmp_path), PAGES, {"README.md", "_TEMPLATE.md"}) == (
        [A, B], SKIPPED)


def test_a_link_is_skipped_unread_and_counted_in_a_run(tmp_path, on, monkeypatch):
    repo = _linked_repo(tmp_path)
    read, real = [], pathlib.Path.read_text
    monkeypatch.setattr(pathlib.Path, "read_text",
                        lambda self, *a, **k: read.append(self.name) or real(self, *a, **k))
    res, neo, wv = _run(_cfg(repo))
    md = res.metadata
    assert (md["pages_written"], md["failed"]) == (2, 0)
    assert (md["skipped_link"], md["skipped_outside_folder"],
            md["skipped_not_a_regular_file"]) == (1, 4, 1)
    assert {"alpha.md", "beta.md"} <= set(read)
    assert not set(read) & {"gamma.md", "delta.md", "epsilon.md", "zeta.md", "eta.md", "theta.md",
                            "outside.md", "deep.md", "other.md"}
    assert {n.get("doc_id") for n in neo.nodes} == {_doc(A), _doc(B)}
    assert sorted(w for w in on["warning"] if "skipped unread" in w) == sorted(
        f"{p}: not a page, skipped unread ({r})" for p, r in SKIPPED.items())


@pytest.mark.parametrize("path,target", [("docs/linked", "runbooks"), ("docs/loop", "loop")])
def test_a_pages_path_reached_through_a_link_is_refused(path, target, tmp_path):
    repo = _repo(tmp_path, links={path: target})
    with pytest.raises(dp.DocsPagesIngestError, match="no link"):
        dp.scan_pages(repo, path, frozenset())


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

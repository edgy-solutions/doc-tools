"""The playbook asset's declarations and switches come from the deployment
(saf, 2027-01-02), and its scan reads regular files only.

Offline: a local git repository and fakes, as in test_playbook_ingestion.
"""
import os
import pathlib

import pytest

from doc_tools.assets import playbook_ingestion as pi
from tests.test_piece_writer import FakeNeo4j, FakeWeaviate, _Res
from tests.test_playbook_ingestion import (  # the same offline harness
    DECLARED, _cfg, _declare, _git, _make_repo, _run,
    _playbook_env, harness,  # noqa: F401
)

PROCEDURE = "# Fix\n\n1. one\n2. two\n"


# --------------------------------------------------------------------------
# Launch: a run config that names a declaration or a switch is refused.
# --------------------------------------------------------------------------

def _launch(config):
    """Launch the asset with a run config, as the launchpad or a sensor would."""
    from dagster import materialize
    return materialize([pi.ingest_playbook_repo], raise_on_error=False,
                       resources={"neo4j": _Res(FakeNeo4j()), "weaviate": _Res(FakeWeaviate())},
                       run_config={"ops": {"ingest_playbook_repo": {"config": config}}})


def test_the_config_holds_only_the_token_user():
    assert set(pi.PlaybookIngestionConfig.model_fields) == {"git_token_username"}
    assert set(pi.DEPLOYMENT_DECLARED) == {
        "git_repo_url", "git_branch", "git_ssl_verify", "playbook_path_in_repo",
        "access_scope", "review_ledger", "vector_collection_name", "page_iri_namespace"}
    assert set(pi.SWITCHES) == {"structure_enabled", "piece_writer_enabled", "page_iri_enabled"}


@pytest.mark.parametrize("field", sorted(DECLARED))
def test_a_run_config_naming_a_declaration_or_switch_is_refused_at_launch(field, monkeypatch):
    from dagster import DagsterInvalidConfigError
    began = []
    monkeypatch.setattr(pi, "clone_settings", lambda c: began.append(1) or pytest.fail("ran"))
    value = True if field in pi.SWITCHES else "a-run-s-own"
    with pytest.raises(DagsterInvalidConfigError, match=f'unexpected config entry "{field}"'):
        _launch({field: value})
    assert began == []


def test_a_run_config_may_still_name_the_token_user():
    result = _launch({"git_token_username": "x-access-token"})   # the check is not blind
    assert not result.success
    failures = [e for e in result.all_events if e.is_step_failure]
    assert "no repository is declared" in str(failures[0].step_failure_data.error)  # the body ran


# --------------------------------------------------------------------------
# Run time: each is read from the environment when the asset runs.
# --------------------------------------------------------------------------

def test_the_declarations_are_read_when_the_asset_runs(tmp_path, harness, monkeypatch):
    repo = _make_repo(tmp_path)
    cfg = _cfg(tmp_path / "at-build", git_branch="at-build")
    _declare(git_repo_url=str(repo), git_branch="main", git_ssl_verify="false",
             playbook_path_in_repo="runbooks", vector_collection_name="AtRun")
    seen = []
    real = pi.clone_playbook_repo

    def clone(c, dest):
        seen.append((c.git_repo_url, c.git_branch, c.git_ssl_verify, c.git_token_username))
        return real(c, dest)
    monkeypatch.setattr(pi, "clone_playbook_repo", clone)
    res, _ = _run(cfg)
    assert seen == [(str(repo), "main", False, "x-access-token")]
    assert harness[1] == ["AtRun"]
    assert res.metadata["repo"] == str(repo)


def test_an_unset_collection_is_the_reviewed_default(tmp_path, harness):
    _run(_cfg(_make_repo(tmp_path)))
    assert harness[1] == [pi.DEFAULT_COLLECTION] == ["DocumentChunk"]


@pytest.mark.parametrize("branch,tls,expected", [
    (None, None, ("main", True)), ("", "", ("main", True)), (" rel ", "true", ("rel", True)),
    ("main", "FALSE ", ("main", False)), ("main", "false", ("main", False)),
    ("main", "no", ("main", True)), ("main", "0", ("main", True)),
    ("main", "flase", ("main", True)), ("main", "off", ("main", True)),
])
def test_the_branch_defaults_to_main_and_tls_is_off_only_for_false(branch, tls, expected):
    values = {k: v for k, v in (("git_branch", branch), ("git_ssl_verify", tls)) if v is not None}
    _declare(git_repo_url="https://git.example/x.git", **values)
    c = pi.clone_settings(pi.PlaybookIngestionConfig())
    assert (c.git_branch, c.git_ssl_verify) == expected


@pytest.mark.parametrize("field", sorted(pi.SWITCHES))
@pytest.mark.parametrize("value,on", [
    (None, False), ("", False), ("false", False), ("1", False), ("yes", False), ("on", False),
    ("ture", False), ("true", True), (" TRUE ", True), ("True", True),
])
def test_a_switch_is_on_only_for_true(field, value, on):
    _declare(**({} if value is None else {field: value}))
    assert pi.switched_on(field) is on


def test_the_switches_are_read_when_the_asset_runs(tmp_path, harness, monkeypatch):
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": PROCEDURE})
    cfg = _cfg(repo)                    # built with structure off
    _declare(git_repo_url=str(repo), playbook_path_in_repo="runbooks",
             structure_enabled=True, access_scope="ops-internal")
    res, _ = _run(cfg)
    assert "structure_pieces_planned" in res.metadata          # structure ran
    monkeypatch.setenv(pi.PIECE_WRITER_ENV, "true")
    monkeypatch.delenv(pi.STRUCTURE_ENV)
    with pytest.raises(pi.PlaybookIngestError, match="needs structure on"):
        _run(cfg)


def test_the_ledger_is_read_from_the_deployment(tmp_path, harness, monkeypatch):
    opened = []
    monkeypatch.setattr(pi, "open_read_store", lambda where: opened.append(where) or {})
    monkeypatch.setattr(pi, "ReviewLedger", lambda store: None)
    repo = _make_repo(tmp_path)
    _run(_cfg(repo, structure_enabled=True, access_scope="ops-internal",
              review_ledger=str(tmp_path / "ledger")))
    assert opened == [str(tmp_path / "ledger")]
    opened.clear()
    _run(_cfg(repo, structure_enabled=True, access_scope="ops-internal"))
    assert opened == []


# --------------------------------------------------------------------------
# The scan: a playbook is a regular file; a link is skipped unread.
# --------------------------------------------------------------------------

def _linked_repo(tmp_path):
    repo = _make_repo(tmp_path, extra={"elsewhere.md": PROCEDURE})
    rb = repo / "runbooks"
    (rb / "sub").mkdir()
    (rb / "sub" / "deep.md").write_text(PROCEDURE)
    (rb / "folder.md").mkdir()
    (rb / "folder.md" / "keep.txt").write_text("x")
    (repo / "away").mkdir()
    (repo / "away" / "hidden.md").write_text(PROCEDURE)
    os.symlink("nested.md", rb / "alias.md")             # a link inside the folder
    os.symlink("../elsewhere.md", rb / "out.md")         # a link out of it
    os.symlink("loop.md", rb / "loop.md")                # a link to itself
    os.symlink("../away", rb / "awaydir")                # a linked folder, out of it
    os.symlink("../nested.md", rb / "sub" / "up.md")     # a link to a file in the folder
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "links")
    return repo


LINKS_SKIPPED = {
    "runbooks/alias.md": pi.SKIP_LINK,
    "runbooks/out.md": pi.SKIP_OUTSIDE,
    "runbooks/loop.md": pi.SKIP_OUTSIDE,
    "runbooks/awaydir": pi.SKIP_OUTSIDE,
    "runbooks/sub/up.md": pi.SKIP_LINK,
    "runbooks/folder.md": pi.SKIP_NOT_A_FILE,
}


def test_the_scan_reads_regular_files_and_names_each_skip(tmp_path):
    repo = _linked_repo(tmp_path)
    files, skipped = pi.scan_playbooks(repo, "runbooks", (".md",))
    assert files == ["runbooks/headless.md", "runbooks/nested.md", "runbooks/sub/deep.md"]
    assert skipped == LINKS_SKIPPED


def test_a_run_never_reads_a_link_and_counts_each_reason(tmp_path, harness, monkeypatch):
    repo = _linked_repo(tmp_path)
    read, warned = [], []
    real = pathlib.Path.read_text

    def read_text(self, *a, **k):
        read.append(self.name)
        return real(self, *a, **k)
    monkeypatch.setattr(pathlib.Path, "read_text", read_text)
    monkeypatch.setattr(pi.logger, "warning", lambda m, *a, **k: warned.append(str(m)))
    res, _ = _run(_cfg(repo))
    assert sorted(read) == ["deep.md", "headless.md", "nested.md"]
    assert res.metadata["files_scanned"] == 3
    assert {k: res.metadata[f"skipped_{k}"] for k in pi.SKIP_REASONS} == {
        pi.SKIP_LINK: 2, pi.SKIP_OUTSIDE: 3, pi.SKIP_NOT_A_FILE: 1}
    assert sorted(warned) == sorted(f"{p}: not a playbook, skipped unread ({r})"
                                    for p, r in LINKS_SKIPPED.items())


def test_a_run_with_no_link_counts_no_skip(tmp_path, harness):
    res, _ = _run(_cfg(_make_repo(tmp_path)))
    assert [res.metadata[f"skipped_{k}"] for k in pi.SKIP_REASONS] == [0, 0, 0]


@pytest.mark.parametrize("path", ["/", "/runbooks", "../x", "runbooks/../../x"])
def test_the_folder_must_lie_inside_the_repository(tmp_path, path):
    with pytest.raises(ValueError, match="escapes the repository root"):
        pi.scan_playbooks(_make_repo(tmp_path), path, (".md",))


@pytest.mark.parametrize("path,target", [("linked", "runbooks"), ("loop", "loop")])
def test_the_folder_is_reached_through_no_link(tmp_path, path, target):
    repo = _make_repo(tmp_path)
    os.symlink(target, repo / path)
    with pytest.raises(ValueError, match="through no link"):
        pi.scan_playbooks(repo, path, (".md",))
    with pytest.raises(ValueError, match="through no link"):
        pi.scan_playbooks(repo, f"{path}/x", (".md",))


def test_the_empty_folder_is_the_root_and_skips_git(tmp_path):
    repo = _make_repo(tmp_path)
    (repo / ".git" / "notes.md").write_text(PROCEDURE)
    os.symlink("../outside.md", repo / ".git" / "linked.md")
    files, skipped = pi.scan_playbooks(repo, "", (".md",))
    assert files == ["outside.md", "runbooks/headless.md", "runbooks/nested.md"]
    assert skipped == {}

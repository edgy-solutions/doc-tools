"""Offline tests for the playbook source asset (a local git repo, fakes only)."""
import dataclasses
import re
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from dagster import build_asset_context

from doc_tools.assets import playbook_ingestion as pi
from doc_tools.utils import content_kind

URL_ENV = "PLAYBOOK_GIT_REPO_URL"
NESTED = "Preamble line.\n\n# Top\nTop prose.\n\n## Child\nChild prose.\n\n### Leaf\nLeaf prose.\n"
HEADLESS = "Just some steps\nwith no heading at all.\n"
HEAD_FIRST = "# First\nBody under first line heading.\n"


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t",
                           "-c", "user.email=t@example.invalid", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def _make_repo(tmp_path, extra=None):
    repo = tmp_path / "playbooks"
    (repo / "runbooks").mkdir(parents=True)
    (repo / "runbooks" / "nested.md").write_text(NESTED)
    (repo / "runbooks" / "headless.md").write_text(HEADLESS)
    (repo / "runbooks" / "notes.txt").write_text("not markdown")
    (repo / "outside.md").write_text(HEAD_FIRST)
    for name, body in (extra or {}).items():
        (repo / name).write_text(body)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


class FakeNeo4jClient:
    def __init__(self, stored=None):
        self.calls, self.stored = [], dict(stored or {})

    def execute_query(self, query, params=None):
        self.calls.append((query, params or {}))
        if "RETURN d.content_sha256" in query:
            did = params["doc_id"]
            return [{"content_sha256": self.stored[did]}] if did in self.stored else []
        return []

    def close(self):
        pass

    def writes(self):
        return [c for c in self.calls if "RETURN d.content_sha256" not in c[0]]


class FakeRes:
    def __init__(self, client):
        self.client = client

    def get_client(self):
        return self.client


@pytest.fixture
def harness(monkeypatch):
    indexed, ensured = [], []
    monkeypatch.setattr(pi, "_index_chunk",
                        lambda c, n, props, **k: indexed.append(props) or "written")
    monkeypatch.setattr(pi, "_ensure_weaviate_collection", lambda c, n: ensured.append(n))
    return indexed, ensured


# The deployment's declarations and switches, as the asset reads them.
DECLARED = {**pi.DEPLOYMENT_DECLARED, **pi.SWITCHES}
_MP = None


@pytest.fixture(autouse=True)
def _playbook_env(monkeypatch):
    """Each test starts with none of the deployment's playbook settings set.

    A file that uses ``_cfg`` imports this fixture, so it runs there too."""
    global _MP
    for name in DECLARED.values():
        monkeypatch.delenv(name, raising=False)
    _MP = monkeypatch
    yield
    _MP = None


def _declare(**values):
    """Set the deployment: exactly these declarations and switches, the rest unset."""
    for name in DECLARED.values():
        _MP.delenv(name, raising=False)
    for field, value in values.items():
        if isinstance(value, bool):
            value = "true" if value else "false"
        _MP.setenv(DECLARED[field], str(value))


def _cfg(repo, **kw):
    """The run config, with the deployment around it set in the environment.

    A declared key goes to the environment, as the deployment would set it;
    the rest is config. Each call sets the deployment afresh."""
    declared = {"git_repo_url": str(repo), "playbook_path_in_repo": "runbooks"}
    declared.update({k: v for k, v in kw.items() if k in DECLARED})
    _declare(**declared)
    return pi.PlaybookIngestionConfig(**{k: v for k, v in kw.items() if k not in DECLARED})


def _run(cfg, neo4j_client=None):
    n = neo4j_client or FakeNeo4jClient()
    res = pi.ingest_playbook_repo(build_asset_context(), cfg, FakeRes(n), FakeRes(MagicMock()))
    return res, n


def test_revision_is_head_and_recorded(tmp_path, harness):
    repo = _make_repo(tmp_path)
    head = _git(repo, "rev-parse", "HEAD")
    assert pi.clone_playbook_repo(pi.clone_settings(_cfg(repo)), str(tmp_path / "c")) == head
    assert re.fullmatch(r"[0-9a-f]{40}", head)
    res, n = _run(_cfg(repo))
    assert res.metadata["revision"] == head
    docs = [p for q, p in n.writes() if "MERGE (d:Playbook" in q]
    assert docs and all(p["revision"] == head for p in docs)


def test_token_is_read_at_clone_time_and_never_reaches_argv_error_or_log(tmp_path, monkeypatch):
    import base64
    token = "s3cr3ttoken"
    header = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    monkeypatch.setenv(pi.TOKEN_ENV, token)
    seen, logged = [], []

    def run(cmd, **k):
        seen.append((cmd, k.get("env") or {}))
        # A git that echoes both the token and the header it was given.
        raise subprocess.CalledProcessError(128, ["git"], stderr=f"fatal: {token} Basic {header}")

    monkeypatch.setattr(pi.subprocess, "run", run)
    monkeypatch.setattr(pi.logger, "error", lambda m, *a, **k: logged.append(str(m)))
    cfg = pi.clone_settings(_cfg(tmp_path / "nope"))
    with pytest.raises(RuntimeError) as ei:
        pi.clone_playbook_repo(cfg, str(tmp_path / "d"))
    cmd, env = seen[0]
    assert env["GIT_CONFIG_VALUE_0"] == f"Authorization: Basic {header}"
    assert env["GIT_CONFIG_KEY_0"] == "http.extraHeader" and env["GIT_CONFIG_COUNT"] == "1"
    assert logged
    for text in [str(ei.value), repr(ei.value.__cause__), *logged, *cmd]:
        assert token not in text and header not in text


def test_no_token_means_no_header(tmp_path, monkeypatch):
    monkeypatch.delenv(pi.TOKEN_ENV, raising=False)
    seen = []
    real = subprocess.run
    monkeypatch.setattr(pi.subprocess, "run",
                        lambda cmd, **k: seen.append(k.get("env") or {}) or real(cmd, **k))
    repo = _make_repo(tmp_path)
    cfg = pi.clone_settings(_cfg(repo))
    assert len(pi.clone_playbook_repo(cfg, str(tmp_path / "d"))) == 40
    assert "GIT_CONFIG_VALUE_0" not in seen[0]


def test_the_config_schema_carries_no_token_even_with_the_variable_set(monkeypatch):
    import importlib
    token = "s3cr3ttoken-in-env"
    monkeypatch.setenv(pi.TOKEN_ENV, token)
    try:
        mod = importlib.reload(pi)
        fields = mod.PlaybookIngestionConfig.model_fields
        assert "git_token" not in fields
        assert all(token not in repr(f.default) for f in fields.values())
        assert token not in repr(mod.PlaybookIngestionConfig.model_json_schema())
        assert token not in repr(mod.PlaybookIngestionConfig().model_dump())
    finally:
        monkeypatch.delenv(pi.TOKEN_ENV)
        importlib.reload(pi)


def test_an_outline_and_chunker_id_disagreement_fails_the_file_with_no_graph_write(
        tmp_path, monkeypatch, harness):
    repo = _make_repo(tmp_path)
    did = pi.playbook_doc_id("playbooks", "runbooks/nested.md")
    real = pi.chunk_markdown

    def chunk(text, doc_id, **k):
        chunks = real(text, doc_id, **k)
        if doc_id == did:
            chunks[0] = dict(chunks[0], chunk_id=chunks[0]["chunk_id"] + "-drifted")
        return chunks

    monkeypatch.setattr(pi, "chunk_markdown", chunk)
    indexed, _ = harness
    n = FakeNeo4jClient()
    with pytest.raises(pi.PlaybookIngestError) as ei:
        _run(_cfg(repo), n)
    assert "1 failed" in str(ei.value) and "1 written" in str(ei.value)
    assert not any(p.get("doc_id") == did for q, p in n.writes())
    assert not any(p.get("doc_id") == did for p in indexed)

def test_scan_filters_sorts_and_rejects_escapes(tmp_path):
    repo = _make_repo(tmp_path)
    assert pi.scan_playbooks(repo, "runbooks", (".md",)) == (
        ["runbooks/headless.md", "runbooks/nested.md"], {})
    assert pi.scan_playbooks(repo, "", (".md",))[0][0] == "outside.md"
    assert pi.scan_playbooks(repo, "runbooks", (".txt",)) == (["runbooks/notes.txt"], {})
    with pytest.raises(ValueError):
        pi.scan_playbooks(repo, "../x", (".md",))
    with pytest.raises(FileNotFoundError):
        pi.scan_playbooks(repo, "missing", (".md",))


def test_suffixes_and_domain_come_from_the_row(tmp_path, harness, monkeypatch):
    repo = _make_repo(tmp_path)
    row = content_kind.KIND_MAPPING["playbook"]
    monkeypatch.setitem(content_kind.KIND_MAPPING, "playbook",
                        dataclasses.replace(row, file_suffixes=(".txt",), domain_type="other_dom"))
    seen = []
    monkeypatch.setattr(pi, "scan_playbooks",
                        lambda r, p, s: seen.append(tuple(s)) or (["runbooks/nested.md"], {}))
    _run(_cfg(repo))
    assert seen == [(".txt",)]
    indexed, _ = harness
    assert {p["domain"] for p in indexed} == {"other_dom"}


def _plan(text=NESTED, path="runbooks/nested.md", url="https://git.example/ops/playbooks.git"):
    return pi.plan_playbook(text, "playbooks", url, path, "a" * 40)


def test_indexed_chunks_carry_citation(tmp_path, harness):
    repo = _make_repo(tmp_path)
    _run(_cfg(repo))
    indexed, ensured = harness
    assert indexed and ensured == ["DocumentChunk"]
    for p in indexed:
        assert p["source"] == str(repo)
        assert p["path"] and p["chunk_id"] and p["doc_id"]
        assert "page" not in p


def test_chunk_ids_agree_across_tiers_and_are_not_page_keyed(tmp_path, harness):
    repo = _make_repo(tmp_path)
    _, n = _run(_cfg(repo))
    indexed, _ = harness
    idx = {p["chunk_id"] for p in indexed}
    merged = {p["chunk_id"] for q, p in n.writes() if "MERGE (c:Chunk" in q}
    matched = {p["chunk_id"] for q, p in n.writes() if "MATCH (c:Chunk" in q}
    plan = _plan()
    outline_ids = {c["chunk_id"] for c in plan["chunks"]}
    assert idx == merged and matched <= merged and outline_ids <= idx
    assert not any(re.search(r"_p\d+$", i) for i in idx)


def test_match_chunk_preceded_by_merge_and_playbook_first():
    plan = _plan()
    cy = plan["cypher"]
    assert "MERGE (d:Playbook:PLAYBOOK" in cy[0]["query"]
    merged = set()
    n_match = 0
    for item in cy:
        if "MERGE (c:Chunk" in item["query"]:
            merged.add(item["params"]["chunk_id"])
        if "MATCH (c:Chunk" in item["query"]:
            n_match += 1
            assert item["params"]["chunk_id"] in merged
    assert n_match


def test_plugin_gets_raw_text():
    plan = _plan(HEAD_FIRST, "outside.md")
    assert any(i["query"].lstrip().startswith("MERGE (s:Section") and
               i["params"]["heading"] == "First" for i in plan["cypher"])
    assert plan["chunks"][0]["heading"] == "First"


def test_empty_file_fails_that_file_only(tmp_path, harness):
    repo = _make_repo(tmp_path, extra={"runbooks/empty.md": ""})
    n = FakeNeo4jClient()
    with pytest.raises(pi.PlaybookIngestError) as ei:
        _run(_cfg(repo), n)
    assert "1 failed" in str(ei.value) and "2 written" in str(ei.value)
    paths = {p["path"] for q, p in n.writes() if "MERGE (d:Playbook" in q}
    assert paths == {"runbooks/nested.md", "runbooks/headless.md"}


def test_an_unclosed_comment_fails_that_file_only_and_the_log_names_the_line(
        tmp_path, harness, monkeypatch):
    repo = _make_repo(tmp_path, extra={
        "runbooks/unclosed.md": "# Title\n\nbody\n\n<!--\n## Never closed\n\ntext\n"})
    logged = []
    monkeypatch.setattr(pi.logger, "error", lambda m, *a, **k: logged.append(str(m)))
    n = FakeNeo4jClient()
    with pytest.raises(pi.PlaybookIngestError) as ei:
        _run(_cfg(repo), n)
    assert "1 failed" in str(ei.value) and "2 written" in str(ei.value)
    assert logged == ["playbook file failed: runbooks/unclosed.md: UnclosedCommentError at line 5"]
    paths = {p["path"] for q, p in n.writes() if "MERGE (d:Playbook" in q}
    assert "runbooks/unclosed.md" not in paths and len(paths) == 2
    assert not any(p.get("path") == "runbooks/unclosed.md" for p in harness[0])


def test_empty_scan_and_empty_url_raise(tmp_path, harness):
    repo = _make_repo(tmp_path)
    (repo / "empty").mkdir()
    (repo / "empty" / "keep.txt").write_text("x")
    _git(repo, "add", "empty/keep.txt")
    _git(repo, "commit", "-q", "-m", "e")
    with pytest.raises(pi.PlaybookIngestError):
        _run(_cfg(repo, playbook_path_in_repo="empty"))
    with pytest.raises(ValueError, match=URL_ENV):
        _run(_cfg(""))
    with pytest.raises(ValueError, match=URL_ENV):
        pi.clone_playbook_repo(pi.clone_settings(_cfg("")), str(tmp_path / "z"))


def test_different_stored_content_skips_same_content_rewrites(tmp_path, harness):
    """Per FILE, not per repo revision: a new commit elsewhere must not strand
    every unchanged playbook."""
    import hashlib
    repo = _make_repo(tmp_path)
    head = _git(repo, "rev-parse", "HEAD")
    did = pi.playbook_doc_id("playbooks", "runbooks/nested.md")
    same = hashlib.sha256((repo / "runbooks" / "nested.md").read_bytes()).hexdigest()
    indexed, _ = harness
    for stored in ("b" * 64, None):  # a different hash, and a node with no hash at all
        indexed.clear()
        res, n = _run(_cfg(repo), FakeNeo4jClient({did: stored}))
        assert res.metadata["skipped_changed"] == 1
        assert res.metadata["documents_written"] == 1
        assert not any(p.get("doc_id") == did for p in indexed)
        assert not any(p.get("doc_id") == did or p.get("path") == "runbooks/nested.md"
                       for q, p in n.writes())
    indexed.clear()
    res, n = _run(_cfg(repo), FakeNeo4jClient({did: same}))
    assert res.metadata["skipped_changed"] == 0
    assert res.metadata["documents_written"] == 2
    doc = [p for q, p in n.writes() if p.get("doc_id") == did and "revision" in p]
    assert doc and doc[0]["revision"] == head and doc[0]["content_sha"] == same


def test_a_chunk_without_a_vector_fails_its_file_and_writes_no_graph(tmp_path, monkeypatch, harness):
    # A file that sorts AFTER the failing one: the loop must go on, not stop.
    repo = _make_repo(tmp_path, extra={"runbooks/zlast.md": HEAD_FIRST})
    did = pi.playbook_doc_id("playbooks", "runbooks/nested.md")
    after = pi.playbook_doc_id("playbooks", "runbooks/zlast.md")
    seen = []

    def index(c, n, props, **k):
        seen.append(k)
        if props["doc_id"] == did:
            raise pi.MissingVectorError("no vector")
        return "written"

    monkeypatch.setattr(pi, "_index_chunk", index)
    n = FakeNeo4jClient()
    with pytest.raises(pi.PlaybookIngestError) as ei:
        _run(_cfg(repo), n)
    assert "1 failed" in str(ei.value) and "2 written" in str(ei.value)
    assert seen and all(k == {"require_vector": True} for k in seen)
    assert not any(p.get("doc_id") == did for q, p in n.writes())
    assert any(p.get("doc_id") == after for q, p in n.writes())
    assert n.writes()  # the other file was still written


def test_module_source_has_no_delete_and_no_mock():
    src = Path(pi.__file__).read_text()
    for word in ("DELETE", "DETACH", "REMOVE"):
        assert word not in src
    assert "Mock extracted text" not in src


def test_registered_in_definitions():
    from doc_tools.definitions import defs
    keys = {k.to_user_string() for k in defs.resolve_asset_graph().get_all_asset_keys()}
    assert "ingest_playbook_repo" in keys
    assert defs.resolve_job_def("playbook_ingest_job") is not None


@pytest.mark.parametrize("url,name", [
    ("https://git.example/team/playbooks.git", "playbooks"),
    ("https://git.example/team/playbooks", "playbooks"),
    ("/tmp/x/playbooks", "playbooks"),
    # A Windows path, as a test's temporary clone is: the document id, and so
    # the review ledger's prefix, must not depend on the path separator.
    ("C:\\Users\\x\\AppData\\Local\\Temp\\playbooks", "playbooks"),
    ("C:\\tmp\\playbooks.git", "playbooks"),
])
def test_the_repo_name_does_not_depend_on_the_path_separator(url, name):
    assert pi.repo_name_from_url(url) == name

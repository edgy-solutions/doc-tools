"""A documentation page's pieces carry their page's IRI (saf, 2027-01-01).

Each piece of a page names its page in ``page_iri``, the same on every piece,
and the reader asks ``can_read`` about it. ``access_scope`` stays a label. The
switch is off by default; a page with no ``iri:`` in its front matter is
refused, never stored without its page. Offline: a local git repo and fakes.
"""
import pytest

from doc_tools.assets import playbook_ingestion as pi
from doc_tools.utils import piece_writer as pw
from doc_tools.utils.md_structure import (
    PAGE_IRI_MAX, StructureError, extract_structure, stamp,
)
from tests.test_piece_writer import FakeNeo4j, FakeWeaviate, _embed
from tests.test_playbook_ingestion import (  # the same offline harness
    FakeNeo4jClient, _cfg, _make_repo, _run, harness,  # noqa: F401
)

NS = "urn:example:docs#"          # a test namespace; the real one is deployment config
BODY = "# Fix\n\n> [!WARNING]\n> Careful.\n\n1. one\n2. two\n"
PAGE = "---\niri: docs:fixing-things\nexplains: []\ndoc_kind: runbook\n---\n" + BODY
URL = "https://git.example/platform/docs.git"


def _plan(text=PAGE, namespace=NS):
    return pi.plan_playbook(text, "docs", URL, "runbooks/fix.md", "0" * 40,
                            structure_scope="platform-docs", page_iri_namespace=namespace)


# --------------------------------------------------------------------------
# Reading the IRI from the front matter.
# --------------------------------------------------------------------------

def test_the_iri_is_the_namespace_followed_by_the_declared_name():
    assert pi.read_page_iri(PAGE, NS) == NS + "fixing-things"
    assert pi.read_page_iri(PAGE.replace("\n", "\r\n"), NS) == NS + "fixing-things"


@pytest.mark.parametrize("text, check", [
    (BODY, "no_front_matter"),
    ("---\niri: docs:x\n" + BODY, "no_front_matter"),           # never closed
    ("---\niri: [docs:x\n---\n" + BODY, "front_matter_unreadable"),
    ("---\n- docs:x\n---\n" + BODY, "iri"),                      # not a mapping
    ("---\nexplains: []\n---\n" + BODY, "iri"),                  # no iri
    ("---\niri: mesh:x\n---\n" + BODY, "iri"),                   # another prefix
    ("---\niri: urn:example:docs#x\n---\n" + BODY, "iri"),       # a full IRI, not docs:
    ("---\niri: 'docs:'\n---\n" + BODY, "iri"),                  # no name
    ("---\niri: 'docs:a b'\n---\n" + BODY, "iri"),               # whitespace
    ("---\niri: 7\n---\n" + BODY, "iri"),
    ("---\niri: docs:" + "x" * PAGE_IRI_MAX + "\n---\n" + BODY, "iri"),
])
def test_a_page_whose_iri_cannot_be_read_is_refused_by_name(text, check):
    with pytest.raises(pi.PageIriError) as ei:
        pi.read_page_iri(text, NS, "runbooks/fix.md")
    assert ei.value.check == check
    assert str(ei.value) == f"runbooks/fix.md: no page IRI ({check})"


def test_an_iri_of_exactly_the_limit_is_read():
    name = "x" * (PAGE_IRI_MAX - len(NS))
    assert pi.read_page_iri(f"---\niri: docs:{name}\n---\n" + BODY, NS) == NS + name


# --------------------------------------------------------------------------
# The stamp and the plan.
# --------------------------------------------------------------------------

def test_every_piece_of_a_page_carries_the_same_page_iri_and_keeps_its_scope():
    plan = _plan()
    rows = plan["structure"]
    assert [r["kind"] for r in rows] == ["section", "procedure", "warning", "step", "step"]
    assert {r["page_iri"] for r in rows} == {NS + "fixing-things"}
    assert {r["access_scope"] for r in rows} == {"platform-docs"}
    assert all(r["doc_id"] == plan["doc_id"] for r in rows)       # doc_id is unchanged


def test_without_a_namespace_no_row_has_the_key_and_the_plan_is_as_before():
    with_off = pi.plan_playbook(PAGE, "docs", URL, "runbooks/fix.md", "0" * 40,
                                structure_scope="platform-docs")
    assert not any("page_iri" in r for r in with_off["structure"])
    assert with_off == _plan(namespace=None)


def test_a_page_without_its_iri_is_refused_before_anything_is_stamped():
    with pytest.raises(pi.PageIriError):
        _plan(BODY)


@pytest.mark.parametrize("bad", ["", "a b", "x" * (PAGE_IRI_MAX + 1), 7])
def test_the_stamp_refuses_a_page_iri_the_reader_would_refuse(bad):
    pieces = extract_structure(BODY, "docs.runbooks.fix", title="fix")
    with pytest.raises(StructureError) as ei:
        stamp(pieces, doc_id="docs.runbooks.fix", source=URL, path="runbooks/fix.md",
              revision="0" * 40, access_scope="platform-docs", page_iri=bad)
    assert "page_iri" in str(ei.value)


# --------------------------------------------------------------------------
# The writer: all of a document's pieces name one page, or none does.
# --------------------------------------------------------------------------

def _rows():
    return _plan()["structure"]


def _checks(mutate):
    rows = _rows()
    mutate(rows)
    with pytest.raises(pw.PieceWriteError) as e:
        pw.node_rows(rows, rows[0]["doc_id"])
    return e.value.checks


def test_the_writer_stores_the_page_iri_on_every_node():
    rows = _rows()
    neo, wv = FakeNeo4j(), FakeWeaviate()
    pw.write_new_document(neo, wv, rows, doc_id=rows[0]["doc_id"], domain="playbook",
                          domain_label="PLAYBOOK", ingest_id="run-1", embed=_embed)
    assert len(neo.nodes) == len(rows)
    assert {n["page_iri"] for n in neo.nodes} == {NS + "fixing-things"}


def test_a_page_whose_pieces_disagree_or_mix_is_refused():
    assert _checks(lambda r: r[2].update(page_iri=NS + "other")) == ["page_iri"]
    assert _checks(lambda r: r[2].pop("page_iri")) == ["page_iri"]
    assert _checks(lambda r: [x.update(page_iri="") for x in r]) == ["page_iri"]
    assert _checks(lambda r: [x.update(page_iri=NS + "a b") for x in r]) == ["page_iri"]
    assert _checks(lambda r: [x.update(page_iri="x" * (PAGE_IRI_MAX + 1)) for x in r]) == [
        "page_iri"]
    assert _checks(lambda r: [x.update(page_iri=None) for x in r]) == ["page_iri"]


def test_a_document_with_no_page_iri_at_all_is_written_as_before():
    rows = _rows()
    for r in rows:
        del r["page_iri"]
    assert all("page_iri" not in n for n in pw.node_rows(rows, rows[0]["doc_id"]))


# --------------------------------------------------------------------------
# The switch.
# --------------------------------------------------------------------------

def _on(repo, **kw):
    return _cfg(repo, structure_enabled=True, access_scope="platform-docs",
                page_iri_enabled=True, **kw)


def test_the_switch_is_off_by_default_with_no_namespace():
    cfg = pi.PlaybookIngestionConfig(git_repo_url=URL)
    assert cfg.page_iri_enabled is False and cfg.page_iri_namespace == ""


@pytest.mark.parametrize("kw, word", [
    (dict(structure_enabled=False, page_iri_enabled=True, page_iri_namespace=NS), "structure"),
    (dict(structure_enabled=True, access_scope="platform-docs", page_iri_enabled=True),
     "namespace"),
    (dict(structure_enabled=True, access_scope="platform-docs", page_iri_enabled=True,
          page_iri_namespace="   "), "namespace"),
    (dict(structure_enabled=True, access_scope="platform-docs", page_iri_enabled=True,
          page_iri_namespace="urn:a b#"), "namespace"),
])
def test_the_switch_on_without_structure_or_a_namespace_refuses_before_the_clone(
        tmp_path, harness, monkeypatch, kw, word):
    repo = _make_repo(tmp_path)
    monkeypatch.setattr(pi, "clone_playbook_repo",
                        lambda *a, **k: pytest.fail("cloned before the config was checked"))
    n = FakeNeo4jClient()
    with pytest.raises(pi.PlaybookIngestError) as ei:
        _run(_cfg(repo, **kw), n)
    assert word in str(ei.value)
    assert n.writes() == [] and harness[0] == []


def test_the_switch_on_fails_each_file_without_an_iri_and_logs_only_the_check(
        tmp_path, harness, monkeypatch):
    # The harness repo's three other files have no front matter, so each fails.
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": PAGE})
    logged = []
    monkeypatch.setattr(pi.logger, "error", lambda m, *a, **k: logged.append(str(m)))
    n = FakeNeo4jClient()
    with pytest.raises(pi.PlaybookIngestError) as ei:
        _run(_on(repo, page_iri_namespace=NS), n)
    assert "1 written" in str(ei.value) and "2 failed" in str(ei.value)
    assert sorted(logged) == [
        "playbook file failed: runbooks/headless.md: PageIriError (no_front_matter)",
        "playbook file failed: runbooks/nested.md: PageIriError (no_front_matter)"]
    paths = {p["path"] for q, p in n.writes() if "MERGE (d:Playbook" in q}
    assert paths == {"runbooks/fix.md"}


def test_the_switch_off_leaves_a_run_exactly_as_it_was(tmp_path, harness):
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": PAGE})
    base = dict(structure_enabled=True, access_scope="platform-docs")
    off, n_off = _run(_cfg(repo, **base))
    rows_off = list(harness[0])
    harness[0].clear()
    named, n_named = _run(_cfg(repo, **base, page_iri_namespace=NS))   # a namespace, switch off
    assert n_named.writes() == n_off.writes() and harness[0] == rows_off
    assert dict(named.metadata) == dict(off.metadata)

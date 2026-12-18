"""Rules-based playbook structure: goldens, the contract's example, tr's
hand-written expectations, the conservation checks, and the ingest flag.

No model, no store, no cluster. Every fixture is invented.
"""
import dataclasses
import hashlib
import json
from pathlib import Path

import pytest

from doc_tools.assets import playbook_ingestion as pi
from doc_tools.utils import md_structure as ms
from doc_tools.utils.md_chunks import MarkdownChunkError, UnclosedCommentError
from doc_tools.utils.md_structure import (
    ConservationError, StructureError, check_conservation, extract_structure, stamp,
)
from tests.test_playbook_ingestion import (  # the same offline harness
    FakeNeo4jClient, _cfg, _make_repo, _run, harness,  # noqa: F401
)

FIXTURES = Path(__file__).parent / "fixtures"
QUALITY = FIXTURES / "playbook_quality"          # tr's, not edited here
STRUCTURE = FIXTURES / "playbook_structure"      # this lane's
GOLDENS = sorted(STRUCTURE.glob("*.structure.json"))


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def _doc_id(path: Path) -> str:
    return "playbooks." + path.stem


def _pieces(path: Path):
    return extract_structure(_read(path), _doc_id(path), title=path.stem)


def golden_form(pieces) -> list:
    """A piece as a golden states it. Section text is left to its line span."""
    out = []
    for p in pieces:
        row = {"kind": p.kind, "id": p.piece_id, "parent": p.parent_id,
               "lines": [p.first_line, p.last_line], "attrs": p.attrs}
        if p.kind in ("step", "warning", "term"):
            row["text"] = p.text
        out.append(row)
    return out


# --------------------------------------------------------------------------
# Goldens: tr's seven fixtures and this lane's four.
# --------------------------------------------------------------------------

def test_every_fixture_has_a_golden():
    mds = sorted(p for d in (QUALITY, STRUCTURE) for p in d.glob("*.md")
                 if p.name != "README.md")
    assert [p.stem for p in mds] == sorted(g.name[: -len(".structure.json")] for g in GOLDENS)
    assert len(mds) == 11


@pytest.mark.parametrize("golden", GOLDENS, ids=lambda g: g.name.split(".")[0])
def test_the_extractor_matches_its_golden(golden):
    want = json.loads(golden.read_text(encoding="utf-8"))
    md = FIXTURES / want["md"]
    assert hashlib.sha256(md.read_bytes()).hexdigest() == want["md_sha256"], \
        "the fixture moved under its golden"
    if want["outcome"] == "refused":
        with pytest.raises(MarkdownChunkError):
            _pieces(md)
        return
    assert golden_form(_pieces(md)) == want["pieces"]


# --------------------------------------------------------------------------
# The contract's own example (playbook-structure.md section 8), written here
# by hand from the contract's table and not from the extractor's output.
# --------------------------------------------------------------------------

CONTRACT_EXAMPLE = [
    ("section", 1, 3, None),
    ("section", 5, 7, None),
    ("term", 7, 7, None),
    ("section", 9, 18, None),
    ("procedure", 9, 18, None),
    ("warning", 11, 12, "warning"),
    ("step", 14, 14, None),
    ("step", 15, 15, None),
    ("step", 16, 16, None),
    ("warning", 18, 18, "caution"),
]


def test_the_contract_example_gives_the_contract_table():
    pieces = _pieces(STRUCTURE / "08_restore_cache.md")
    got = [(p.kind, p.first_line, p.last_line, p.attrs.get("type")) for p in pieces]
    assert got == CONTRACT_EXAMPLE
    by_kind = ms.counts_by_kind(pieces)
    assert by_kind["warning"] == 2 and by_kind["step"] == 3      # the contract's counts
    procedure = next(p for p in pieces if p.kind == "procedure")
    assert all(p.parent_id == procedure.piece_id
               for p in pieces if p.kind in ("warning", "step"))
    term = next(p for p in pieces if p.kind == "term")
    assert term.attrs == {"term": "Warm copy",
                          "definition": "the replica that is refreshed every hour."}
    assert pieces[6].text == "1. Pause the build queue with `queuectl pause`."


def test_the_contract_example_is_the_text_in_the_contract():
    contract = (Path(__file__).parents[1] / "docs/contracts/playbook-structure.md").read_text()
    block = contract.split("```markdown\n", 1)[1].split("```", 1)[0]
    assert block == _read(STRUCTURE / "08_restore_cache.md")


# --------------------------------------------------------------------------
# tr's hand-written expectations: a section's text is tr's chunk text.
# --------------------------------------------------------------------------

TR = sorted(QUALITY.glob("*.expected.json"))


@pytest.mark.parametrize("expected", TR, ids=lambda p: p.name.split(".")[0])
def test_sections_agree_with_trs_expected_chunks(expected):
    want = json.loads(expected.read_text(encoding="utf-8"))
    md = QUALITY / (expected.name[: -len(".expected.json")] + ".md")
    if want["outcome"] == "refused":
        with pytest.raises(MarkdownChunkError):
            _pieces(md)
        return
    lines = _read(md).splitlines()
    sections = [p for p in _pieces(md) if p.kind == "section"]
    by_first = {p.first_line: p for p in sections}
    for chunk in want["chunks"]:
        first, last = chunk["lines"]
        cut = set(chunk.get("excluded_lines", []))
        text = "\n".join(lines[n - 1] for n in range(first, last + 1) if n not in cut).strip()
        start = next(n for n in range(first, last + 1) if lines[n - 1].strip())
        assert by_first[start].text.strip() == text
    # tr lists every heading; each is a section, whether or not it has prose.
    assert {h["line"] for h in want.get("headings", [])} <= set(by_first)


def test_trs_fixtures_hold_two_procedures_and_no_marked_warning_or_term():
    """What tr's set does and does not exercise, so nobody reads it as wider."""
    total = {}
    for md in sorted(QUALITY.glob("0*.md")):
        try:
            for kind, n in ms.counts_by_kind(_pieces(md)).items():
                total[kind] = total.get(kind, 0) + n
        except MarkdownChunkError:
            pass
    assert total.get("procedure") == 2 and total.get("step") == 5
    assert "warning" not in total and "term" not in total


# --------------------------------------------------------------------------
# The rules.
# --------------------------------------------------------------------------

def _kinds(text, kind):
    return [p for p in extract_structure(text, "d") if p.kind == kind]


@pytest.mark.parametrize("line, kind", [
    ("> [!WARNING]", "warning"), ("> [!caution]", "caution"), ("> [!NOTE] tail", "note"),
    ("> [!TIP]", "untyped"), ("> [!IMPORTANT]", "untyped"), ("> [!ANYTHING]", "untyped"),
    ("**Warning:** x", "warning"), ("**Warning**: x", "warning"), ("**warning** : x", "warning"),
    ("__Caution:__ x", "caution"), ("__Note__: x", "note"),
    ("WARNING: x", "warning"), ("NOTE:", "note"),
    ("**Danger:** x", "untyped"), ("IMPORTANT: x", "untyped"),
    ("> **Note:** x", "note"), ("> CAUTION: x", "caution"),
    ("   **Warning:** indented", "warning"),
])
def test_a_declared_marker_gives_its_type_and_never_a_guess(line, kind):
    found = _kinds(f"# T\n\ntext\n\n{line}\n", "warning")
    assert [w.attrs["type"] for w in found] == [kind]
    assert found[0].text == line.rstrip() and found[0].attrs["attached_to"] == "section"


@pytest.mark.parametrize("line", [
    "Warning: lower case and not bold", "A Warning: in the middle", "**Owner:** a team",
    "**Warning** with no colon", "> quoted and plain", "WARNINGS: plural", "No: too short",
    "`WARNING:` quoted in code at the start is still text",
])
def test_what_is_not_a_marker(line):
    assert _kinds(f"# T\n\ntext\n\n{line}\n", "warning") == []


def test_a_marker_in_a_fence_or_a_comment_is_not_a_warning():
    text = "# T\n\nx\n\n```\nWARNING: quoted\n```\n\n<!-- **Warning:** gone -->\n<!--\nNOTE: gone\n-->\n"
    assert _kinds(text, "warning") == []


def test_a_warning_runs_to_the_blank_line_and_a_new_marker_starts_a_new_one():
    text = "# T\n\n**Warning:** one\nstill one\n**Note:** two\n\nafter\n"
    found = _kinds(text, "warning")
    assert [(w.first_line, w.last_line, w.attrs["type"]) for w in found] == [
        (3, 4, "warning"), (5, 5, "note")]


def test_a_quoted_warning_ends_where_the_quote_ends():
    found = _kinds("# T\n\n> [!WARNING]\n> body\nnot quoted\n", "warning")
    assert (found[0].first_line, found[0].last_line) == (3, 4)


def test_a_warning_attaches_to_its_step_then_its_procedure_then_its_section():
    text = ("# P\n\n**Note:** before\n\n1. one\n\n   **Warning:** in step one\n"
            "2. two\n\n**Caution:** after\n\n# S\n\n**Note:** alone\n")
    pieces = extract_structure(text, "d")
    on = [(w.attrs["type"], w.attrs["attached_to"]) for w in pieces if w.kind == "warning"]
    assert on == [("note", "procedure"), ("warning", "step"), ("caution", "procedure"),
                  ("note", "section")]
    step_one = next(p for p in pieces if p.kind == "step")
    inside = next(p for p in pieces if p.attrs.get("type") == "warning")
    assert inside.parent_id == step_one.piece_id
    assert (step_one.first_line, step_one.last_line) == (5, 7)


def test_a_step_keeps_its_words_and_a_nested_list_is_not_a_step():
    text = "# P\n\n1. one\n   more\n2. two\n   1. nested\n   - bullet\n3) three\n"
    steps = _kinds(text, "step")
    assert [s.text for s in steps] == ["1. one\n   more", "2. two\n   1. nested\n   - bullet",
                                       "3) three"]
    assert [s.attrs["ordinal"] for s in steps] == [1, 2, 3]
    assert [s.attrs["marker"] for s in steps] == ["1.", "2.", "3)"]


def test_a_paragraph_after_a_blank_line_ends_the_step():
    steps = _kinds("# P\n\n1. one\n\nprose\n\n2. two\n", "step")
    assert [(s.first_line, s.last_line) for s in steps] == [(3, 3), (7, 7)]


def test_a_numbered_line_in_a_fence_is_not_a_step_and_a_fence_in_a_step_stays():
    text = "# P\n\n```\n1. code\n```\n\n1. real\n\n   ```\n   2. code\n   ```\n2. next\n"
    steps = _kinds(text, "step")
    assert [(s.first_line, s.last_line) for s in steps] == [(7, 11), (12, 12)]


def test_a_fence_at_the_margin_ends_the_step():
    steps = _kinds("# P\n\n1. one\n```\ncode\n```\n2. two\n", "step")
    assert [(s.first_line, s.last_line) for s in steps] == [(3, 3), (7, 7)]


def test_one_procedure_per_section_and_none_without_a_list():
    text = "# A\n\n1. x\n\ntext\n\n1. y\n\n# B\n\nprose\n\n## C\n\n1. z\n"
    pieces = extract_structure(text, "d")
    procedures = [p for p in pieces if p.kind == "procedure"]
    assert [p.attrs["step_count"] for p in procedures] == [2, 1]
    assert [p.piece_id for p in procedures] == ["d_a__procedure", "d_b__c__procedure"]


def test_a_file_with_no_heading_can_still_be_a_procedure():
    pieces = extract_structure("Do this.\n\n1. a\n2. b\n", "d")
    assert [p.kind for p in pieces] == ["section", "procedure", "step", "step"]
    assert pieces[0].piece_id == "d_synthetic"


def test_comment_text_is_cut_from_a_step_and_its_hash_is_of_the_cut_text():
    step = _kinds("# P\n\n1. keep <!-- gone --> this\n", "step")[0]
    assert step.text == "1. keep  this"
    assert step.text_sha256 == hashlib.sha256(step.text.encode()).hexdigest()


def test_terms_are_read_only_under_a_glossary_heading():
    text = ("# Terms\n\n**A**: one\n- **B** - two\n\nC\n: three\n\n"
            "# Elsewhere\n\n**D**: four\n")
    terms = _kinds(text, "term")
    assert [(t.attrs["term"], t.attrs["definition"]) for t in terms] == [
        ("A", "one"), ("B", "two"), ("C", "three")]
    assert (terms[2].first_line, terms[2].last_line) == (6, 7)


def test_every_piece_id_starts_with_the_document_id_and_is_unique():
    for md in sorted(STRUCTURE.glob("*.md")):
        pieces = _pieces(md)
        ids = [p.piece_id for p in pieces]
        assert len(set(ids)) == len(ids)
        assert all(i.startswith(_doc_id(md)) for i in ids)


def test_a_file_the_chunker_refuses_is_refused_here_too():
    with pytest.raises(UnclosedCommentError):
        extract_structure("# T\n\nx\n<!--\n1. y\n", "d")
    with pytest.raises(MarkdownChunkError):
        extract_structure("# only a heading\n", "d")


# --------------------------------------------------------------------------
# Conservation: each check is shown to fail on a planted fault.
# --------------------------------------------------------------------------

RICH = STRUCTURE / "09_marker_forms.md"
GLOSSARY = STRUCTURE / "11_glossary.md"


def _checks(text, pieces):
    return sorted({v.check for v in check_conservation(text, pieces)})


def test_conservation_holds_on_every_fixture():
    for md in sorted(p for d in (QUALITY, STRUCTURE) for p in d.glob("*.md")
                     if p.name not in ("README.md", "05_decommission_worker.md")):
        text = _read(md)
        assert check_conservation(text, ms._extract(text, _doc_id(md), md.stem)) == []


def _without(pieces, kind, index=0):
    victim = [p for p in pieces if p.kind == kind][index]
    return [p for p in pieces if p is not victim]


def test_a_dropped_warning_fails_warning_count():
    text = _read(RICH)
    for index in range(7):
        assert _checks(text, _without(_pieces(RICH), "warning", index)) == ["warning_count"]


def test_a_warning_counted_twice_fails():
    pieces = _pieces(RICH)
    twice = pieces + [dataclasses.replace(
        next(p for p in pieces if p.kind == "warning"), piece_id="playbooks.09_x")]
    assert "warning_count" in _checks(_read(RICH), twice)


def test_a_dropped_step_fails_step_count():
    pieces = _pieces(RICH)
    step = [p for p in pieces if p.kind == "step"][2]      # no warning hangs on step 3
    assert _checks(_read(RICH), [p for p in pieces if p is not step]) == ["step_count"]


def test_a_procedure_with_no_steps_or_steps_with_no_procedure_fails():
    pieces = _pieces(RICH)
    no_procedure = [p for p in pieces if p.kind != "procedure"]
    assert {"step_count", "parent"} <= set(_checks(_read(RICH), no_procedure))


def test_a_dropped_term_fails_term_count():
    text = _read(GLOSSARY)
    for index in range(4):
        assert _checks(text, _without(_pieces(GLOSSARY), "term", index)) == ["term_count"]


@pytest.mark.parametrize("change", [
    lambda p: dataclasses.replace(p, text=p.text + " added"),
    lambda p: dataclasses.replace(p, text=p.text + "x",
                                  text_sha256=hashlib.sha256((p.text + "x").encode()).hexdigest()),
    lambda p: dataclasses.replace(p, last_line=p.last_line + 1),
    lambda p: dataclasses.replace(p, first_line=p.first_line - 1),
    lambda p: dataclasses.replace(p, last_line=10_000),
])
@pytest.mark.parametrize("kind", ["step", "warning", "section"])
def test_text_that_is_not_the_cited_lines_fails_text_hash(change, kind):
    pieces = _pieces(RICH)
    victim = [p for p in pieces if p.kind == kind][1]
    changed = [change(p) if p is victim else p for p in pieces]
    assert "text_hash" in _checks(_read(RICH), changed)


def test_a_piece_whose_parent_is_missing_or_of_the_wrong_kind_fails_parent():
    pieces = _pieces(RICH)
    section = pieces[0]
    for kind in ("step", "warning", "procedure"):
        victim = next(p for p in pieces if p.kind == kind)
        for parent in ("playbooks.09_nowhere", victim.piece_id if kind == "step" else "nope"):
            moved = [dataclasses.replace(p, parent_id=parent) if p is victim else p
                     for p in pieces]
            assert _checks(_read(RICH), moved) == ["parent"]
    step = next(p for p in pieces if p.kind == "step")
    wrong = [dataclasses.replace(p, parent_id=section.piece_id) if p is step else p
             for p in pieces]
    assert _checks(_read(RICH), wrong) == ["parent"]


def test_an_id_used_twice_fails_parent():
    pieces = _pieces(RICH)
    warnings = [p for p in pieces if p.kind == "warning"]      # nothing hangs on a warning
    same = [dataclasses.replace(p, piece_id=warnings[0].piece_id) if p is warnings[1] else p
            for p in pieces]
    assert _checks(_read(RICH), same) == ["parent"]


def test_a_step_filed_under_a_section_that_does_not_exist_fails_step_count():
    pieces = _pieces(RICH)
    extra = dataclasses.replace(next(p for p in pieces if p.kind == "step"),
                                piece_id="playbooks.09_extra", section_id="playbooks.09_nowhere")
    assert _checks(_read(RICH), pieces + [extra]) == ["step_count"]


def test_a_walker_that_misses_a_warning_makes_the_extractor_refuse(monkeypatch):
    real = ms._walk

    def blind(*a, **k):
        found = real(*a, **k)
        return [f for f in found if not (f.kind == "warning" and f.attrs["type"] == "caution")]

    monkeypatch.setattr(ms, "_walk", blind)
    with pytest.raises(ConservationError) as ei:
        _pieces(RICH)
    assert ei.value.checks == ["warning_count"]
    message = str(ei.value)
    assert "expected 7, got 5" in message
    for word in ("relay", "Drain", "sessions", "dashboard"):
        assert word not in message                 # the message quotes no document text


def test_a_walker_that_misses_a_step_makes_the_extractor_refuse(monkeypatch):
    real = ms._walk
    monkeypatch.setattr(ms, "_walk", lambda *a, **k: [
        f for f in real(*a, **k) if not (f.kind == "step" and f.attrs["marker"] == "3.")])
    with pytest.raises(ConservationError) as ei:
        _pieces(RICH)
    assert ei.value.checks == ["step_count"]


# --------------------------------------------------------------------------
# Source and scope on every piece.
# --------------------------------------------------------------------------

STAMP = dict(doc_id="playbooks.08_restore_cache", source="https://git.example/ops/example-playbooks.git",
             path="ops/restore-cache.md", revision="0" * 40, access_scope="ops-internal")


def test_every_row_carries_its_source_its_scope_and_no_review_state():
    rows = stamp(_pieces(STRUCTURE / "08_restore_cache.md"), **STAMP)
    assert len(rows) == 10
    for row in rows:
        assert row["source"] == STAMP["source"] and row["path"] == STAMP["path"]
        assert row["revision"] == STAMP["revision"] and row["access_scope"] == "ops-internal"
        assert row["found_by"] == "structure" and row["review_required"] is False
        assert "review_status" not in row
        assert row["first_line"] <= row["last_line"] and len(row["text_sha256"]) == 64


@pytest.mark.parametrize("field", ["source", "path", "revision", "access_scope"])
@pytest.mark.parametrize("empty", ["", "   ", None])
def test_a_piece_with_no_source_or_no_scope_is_refused(field, empty):
    with pytest.raises(StructureError) as ei:
        stamp(_pieces(STRUCTURE / "08_restore_cache.md"), **{**STAMP, field: empty})
    assert field in str(ei.value)


# --------------------------------------------------------------------------
# The ingest flag: off by default, and nothing is written for a piece.
# --------------------------------------------------------------------------

PROCEDURE = "# Fix\n\n> [!WARNING]\n> Careful.\n\n1. one\n2. two\n"


def test_the_flag_is_off_by_default_and_the_plan_is_unchanged():
    cfg = pi.PlaybookIngestionConfig(git_repo_url="https://git.example/x.git")
    assert cfg.structure_enabled is False and cfg.access_scope == ""
    plan = pi.plan_playbook(PROCEDURE, "playbooks", "https://git.example/x.git",
                            "runbooks/fix.md", "0" * 40)
    assert "structure" not in plan


def test_with_the_flag_off_the_run_reports_no_structure(tmp_path, harness):
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": PROCEDURE})
    res, _n = _run(_cfg(repo))
    assert not [k for k in res.metadata if k.startswith("structure")]


def test_the_flag_on_with_no_scope_refuses_before_anything_is_read(tmp_path, harness, monkeypatch):
    repo = _make_repo(tmp_path)
    monkeypatch.setattr(pi, "clone_playbook_repo",
                        lambda *a, **k: pytest.fail("cloned with no declared scope"))
    n = FakeNeo4jClient()
    for scope in ("", "   "):
        with pytest.raises(pi.PlaybookIngestError) as ei:
            _run(_cfg(repo, structure_enabled=True, access_scope=scope), n)
        assert "scope" in str(ei.value)
    assert n.writes() == [] and harness[0] == []


def test_the_flag_on_counts_pieces_and_writes_nothing_more(tmp_path, harness):
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": PROCEDURE})
    off, n_off = _run(_cfg(repo))
    indexed_off = list(harness[0])
    harness[0].clear()
    on, n_on = _run(_cfg(repo, structure_enabled=True, access_scope="ops-internal"))
    assert n_on.writes() == n_off.writes()           # the same graph writes, to the byte
    assert harness[0] == indexed_off                 # the same vector rows
    meta = {k: getattr(v, "value", v) for k, v in on.metadata.items()}
    assert meta["structure_pieces_written"] == 0
    assert meta["structure_procedures"] == 1 and meta["structure_steps"] == 2
    assert meta["structure_warnings"] == 1
    assert meta["structure_pieces_planned"] == sum(
        v for k, v in meta.items()
        if k.startswith("structure_") and not k.startswith("structure_pieces"))


def test_the_plan_carries_stamped_pieces_when_a_scope_is_given():
    plan = pi.plan_playbook(PROCEDURE, "playbooks", "https://git.example/x.git",
                            "runbooks/fix.md", "0" * 40, structure_scope="ops-internal")
    kinds = [r["kind"] for r in plan["structure"]]
    assert kinds == ["section", "procedure", "warning", "step", "step"]
    assert {r["access_scope"] for r in plan["structure"]} == {"ops-internal"}
    assert {r["revision"] for r in plan["structure"]} == {"0" * 40}
    assert all(r["piece_id"].startswith(plan["doc_id"]) for r in plan["structure"])


def test_a_conservation_failure_fails_that_file_only_and_logs_check_names(
        tmp_path, harness, monkeypatch):
    repo = _make_repo(tmp_path, extra={"runbooks/fix.md": PROCEDURE})
    real = pi.extract_structure

    def broken(text, doc_id, title=None):
        if doc_id.endswith("fix"):
            raise ConservationError(doc_id, [ms.Violation("warning_count", 0, 1, 0)])
        return real(text, doc_id, title=title)

    monkeypatch.setattr(pi, "extract_structure", broken)
    logged = []
    monkeypatch.setattr(pi.logger, "error", lambda m, *a, **k: logged.append(str(m)))
    n = FakeNeo4jClient()
    with pytest.raises(pi.PlaybookIngestError) as ei:
        _run(_cfg(repo, structure_enabled=True, access_scope="ops-internal"), n)
    assert "1 failed" in str(ei.value) and "2 written" in str(ei.value)
    assert logged == ["playbook file failed: runbooks/fix.md: ConservationError (warning_count)"]
    paths = {p["path"] for q, p in n.writes() if "MERGE (d:Playbook" in q}
    assert "runbooks/fix.md" not in paths and len(paths) == 2
    assert not any(p.get("path") == "runbooks/fix.md" for p in harness[0])


def test_the_module_calls_no_model_and_no_store():
    source = Path(ms.__file__).read_text().lower()
    for name in ("baml", "openai", "weaviate", "neo4j", "requests", "httpx", "import os"):
        assert name not in source, name

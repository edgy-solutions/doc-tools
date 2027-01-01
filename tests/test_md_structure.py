"""Rules-based playbook structure: tr's hand-written expectations, this lane's
goldens, the conservation checks, and the ingest flag.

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
QUALITY = FIXTURES / "playbook_quality"            # tr's chunk fixtures, not edited here
HAND = FIXTURES / "playbook_structure"             # tr's structure fixtures, not edited here
RULES = FIXTURES / "playbook_structure_rules"      # this lane's
GOLDENS = sorted(RULES.glob("*.structure.json"))
HAND_WRITTEN = sorted(HAND.glob("*.expected.json"))
CONTRACT_FIXTURE = HAND / "01_restore_cache.md"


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
# tr's five hand-written structure fixtures (doc-tools #261) are the goldens:
# written by hand before this extractor read them, and not edited here.
# --------------------------------------------------------------------------

def hand_form(pieces) -> dict:
    """The extractor's pieces in the shape tr's expected files use."""
    by_id = {p.piece_id: p for p in pieces}

    def heading_line(p) -> int:
        section = by_id[p.section_id]
        return section.first_line if section.attrs["heading"] else 0

    procedures = [
        {"heading_line": heading_line(pr), "heading": by_id[pr.section_id].attrs["heading"],
         "heading_path": list(pr.heading_path),
         "steps": [{"path": s.attrs["path"], "lines": [s.first_line, s.last_line], "text": s.text}
                   for s in pieces if s.kind == "step" and s.section_id == pr.section_id]}
        for pr in pieces if pr.kind == "procedure"]
    warnings = []
    for w in (p for p in pieces if p.kind == "warning"):
        on = {"kind": w.attrs["attached_to"], "heading_line": heading_line(w)}
        if on["kind"] == "step":
            on["path"] = by_id[w.parent_id].attrs["path"]
        warnings.append({"type": w.attrs["type"], "marker": w.attrs["marker"],
                         "lines": [w.first_line, w.last_line], "text": w.text,
                         "attached_to": on})
    terms = [{"term": t.attrs["term"], "definition": t.attrs["definition"],
              "lines": [t.first_line, t.last_line], "form": t.attrs["form"],
              "heading_line": heading_line(t)}
             for t in pieces if t.kind == "term"]
    return {"procedures": procedures, "warnings": warnings, "terms": terms}


def test_trs_five_structure_fixtures_are_all_here():
    assert [p.name.split(".")[0] for p in HAND_WRITTEN] == [
        "01_restore_cache", "02_rotate_signing_key", "03_replace_storage_node",
        "04_rebalance_message_bus", "05_restart_report_scheduler"]


@pytest.mark.parametrize("expected", HAND_WRITTEN, ids=lambda p: p.name.split(".")[0])
def test_the_extractor_gives_what_tr_wrote_by_hand(expected):
    want = json.loads(expected.read_text(encoding="utf-8"))
    md = HAND / (want["fixture"] + ".md")
    assert hashlib.sha256(md.read_bytes()).hexdigest() == want["md_sha256"]
    pieces = _pieces(md)
    got = hand_form(pieces)
    assert got["procedures"] == want["procedures"]
    assert got["warnings"] == want["warnings"]
    assert got["terms"] == want["terms"]

    # What must NOT become a piece.
    of = lambda kind: [p for p in pieces if p.kind == kind]          # noqa: E731
    procedure_lines = {p["heading_line"] for p in got["procedures"]}
    assert not procedure_lines & {n["heading_line"] for n in want["not_procedures"]}
    for n in want["not_steps"]:
        assert not [s for s in of("step") if s.first_line <= n["line"] <= s.last_line]
    for n in want["not_warnings"]:
        assert not [w for w in of("warning") if w.first_line <= n["line"] <= w.last_line]
    for n in want["not_terms"]:
        assert not [t for t in of("term") if t.first_line <= n["line"] <= t.last_line]

    # The section 6 counts, as tr counted them by hand.
    counts = want["conservation"]
    by_type = {k: sum(1 for w in of("warning") if w.attrs["type"] == k)
               for k in ("warning", "caution", "note", "untyped")}
    assert by_type == counts["markers"]
    assert len(of("warning")) == counts["warning_pieces"]
    assert len(of("step")) == counts["steps"] == counts["procedure_list_items"]
    assert len(of("term")) == counts["terms"]

    # Every fixture declares the source it is read as, and a row carries it.
    rows = stamp(pieces, doc_id=_doc_id(md), source=want["repo"], path=want["path"],
                 revision="0" * 40, access_scope=want["scope"])
    assert {r["access_scope"] for r in rows} == {want["scope"]} and len(rows) == len(pieces)


RULED_FIXTURE_POINTS = 15


def test_no_point_in_trs_files_is_unruled_beyond_the_ones_the_contract_ruled():
    """tr marked 15 points unruled in the hand-written files; the contract
    rules all of them (section 9), and tr has since cited the contract as the
    basis of each. A basis marked unruled now is a new point, and it needs a
    ruling before its fixture lands."""
    unruled = sorted({r["case"] for e in HAND_WRITTEN
                      for r in json.loads(e.read_text(encoding="utf-8"))["rulings"]
                      if r["basis"].startswith("UNRULED")})
    assert unruled == []
    contract = " ".join((Path(__file__).parents[1]
                         / "docs/contracts/playbook-structure.md").read_text().split())
    assert f"follows all {RULED_FIXTURE_POINTS} points tr marked in those five files" in contract
    assert "### The fixture questions, ruled 2026-12-19" in contract
    for n in range(1, 13):
        assert f"| F{n} |" in contract


# --------------------------------------------------------------------------
# This lane's goldens: the extractor's output on tr's eight chunk fixtures and
# on three files of its own, generated and then read line by line.
# --------------------------------------------------------------------------

def test_every_fixture_has_a_golden():
    mds = sorted(p for d in (QUALITY, RULES) for p in d.glob("*.md")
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
    pieces = _pieces(CONTRACT_FIXTURE)
    got = [(p.kind, p.first_line, p.last_line, p.attrs.get("type")) for p in pieces]
    assert got == CONTRACT_EXAMPLE
    by_kind = ms.counts_by_kind(pieces)
    assert by_kind["warning"] == 2 and by_kind["step"] == 3      # the contract's counts
    procedure = next(p for p in pieces if p.kind == "procedure")
    assert all(p.parent_id == procedure.piece_id
               for p in pieces if p.kind in ("warning", "step"))
    term = next(p for p in pieces if p.kind == "term")
    assert term.attrs == {"term": "Warm copy", "form": "bold-colon",
                          "definition": "the replica that is refreshed every hour."}
    assert pieces[6].text == "Pause the build queue with `queuectl pause`."


def test_the_contract_example_is_the_text_in_the_contract():
    contract = (Path(__file__).parents[1] / "docs/contracts/playbook-structure.md").read_text()
    block = contract.split("```markdown\n", 1)[1].split("```", 1)[0]
    assert block == _read(CONTRACT_FIXTURE)


# --------------------------------------------------------------------------
# tr's chunk expectations: a section's text is tr's chunk text.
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


# --------------------------------------------------------------------------
# The rules.
# --------------------------------------------------------------------------

def _kinds(text, kind):
    return [p for p in extract_structure(text, "d") if p.kind == kind]


@pytest.mark.parametrize("line, kind, marker", [
    ("> [!WARNING]", "warning", "> [!WARNING]"),
    ("> [!caution]", "caution", "> [!caution]"),
    (">[!Note]", "note", "> [!Note]"),
    ("> [!TIP]", "untyped", "> [!TIP]"),
    ("> [!IMPORTANT]", "untyped", "> [!IMPORTANT]"),
    ("> [!ANYTHING]", "untyped", "> [!ANYTHING]"),
    ("**Warning:** x", "warning", "**Warning:**"),
    ("**CAUTION:** x", "caution", "**CAUTION:**"),
    ("**note:** x", "note", "**note:**"),
    ("   **Warning:** indented", "warning", "**Warning:**"),
    ("**Warning:**", "warning", "**Warning:**"),
    ("**Danger:** x", "untyped", "**Danger:**"),
    ("**DANGER:** x", "untyped", "**DANGER:**"),
    ("**danger:**", "untyped", "**danger:**"),
    # F13, ruled 2026-12-21: any letter case, the marker kept as written.
    ("> [!warning]", "warning", "> [!warning]"),
    ("> [!WaRnInG]", "warning", "> [!WaRnInG]"),
    ("> [!tip]", "untyped", "> [!tip]"),
    ("**wArNiNg:** x", "warning", "**wArNiNg:**"),
    ("**NOTE:** x", "note", "**NOTE:**"),
])
def test_a_declared_marker_gives_its_type_and_never_a_guess(line, kind, marker):
    found = _kinds(f"# T\n\ntext\n\n{line}\n", "warning")
    assert [(w.attrs["type"], w.attrs["marker"]) for w in found] == [(kind, marker)]
    assert found[0].attrs["attached_to"] == "section"
    assert (found[0].first_line, found[0].last_line) == (5, 5)


@pytest.mark.parametrize("line", [
    "Warning: lower case and not bold", "A **Warning:** in the middle", "**Owner:** a team",
    "**Important:** not a declared word", "**Dangerous:** not the word",
    "**Danger**: colon outside the bold", "A **Danger:** in the middle",
    "- **Danger:** in a bullet", "**Warning** with no colon",
    "**Warning**: colon outside the bold", "__Warning:__ underscores", "WARNING: bare capitals",
    "> **Caution:** quoted bold", "> quoted and plain", "- **Note:** in a bullet",
    "`> [!WARNING]` in code",
])
def test_what_is_not_on_the_marker_list(line):
    assert _kinds(f"# T\n\ntext\n\n{line}\n", "warning") == []


def test_a_bold_marker_must_start_its_paragraph_and_an_alert_need_not():
    assert _kinds("# T\n\ntext\n**Warning:** mid-paragraph\n", "warning") == []
    assert len(_kinds("# T\n**Warning:** right under the heading\n", "warning")) == 1
    assert len(_kinds("# T\n\ntext\n> [!NOTE]\n> x\n", "warning")) == 1
    assert len(_kinds("# T\n\n```\ncode\n```\n**Note:** after a fence\n", "warning")) == 1


def test_a_marker_in_a_fence_or_a_comment_is_not_a_warning():
    text = "# T\n\nx\n\n```\n> [!WARNING]\n```\n\n<!-- **Warning:** gone -->\n\n<!--\n> [!NOTE]\n-->\n"
    assert _kinds(text, "warning") == []


def test_a_warnings_text_leaves_out_the_marker_and_its_lines_keep_it():
    alert = _kinds("# T\n\n> [!WARNING]\n> one\n>two\n>\n> three\nnot quoted\n", "warning")[0]
    assert (alert.first_line, alert.last_line) == (3, 7)
    assert alert.text == "one\ntwo\n\nthree"
    bold = _kinds("# T\n\n**Warning:** one\nstill one\n**Note:** not a new one\n\nafter\n", "warning")
    assert [(w.first_line, w.last_line, w.text) for w in bold] == [
        (3, 5, "one\nstill one\n**Note:** not a new one")]
    assert _kinds("# T\n\n> [!NOTE] same line\n> more\n", "warning")[0].text == "same line\nmore"
    assert _kinds("# T\n\n**Caution:**\nalone\n", "warning")[0].text == "alone"
    empty = _kinds("# T\n\ntext\n\n> [!NOTE]\n", "warning")[0]
    assert empty.text == "" and empty.first_line == empty.last_line == 5


def test_a_new_alert_starts_a_new_warning():
    found = _kinds("# T\n\n> [!WARNING]\n> one\n> [!NOTE]\n> two\n", "warning")
    assert [(w.attrs["type"], w.first_line, w.last_line, w.text) for w in found] == [
        ("warning", 3, 4, "one"), ("note", 5, 6, "two")]


def test_a_warning_attaches_to_its_step_then_its_procedure_then_its_section():
    text = ("# P\n\n**Note:** before\n\n1. one\n\n   **Warning:** in step one\n"
            "2. two\n   1. sub\n\n      > [!CAUTION]\n      > in the sub-step\n\n"
            "**Caution:** after\n\n# S\n\n**Note:** alone\n")
    pieces = extract_structure(text, "d")
    on = [(w.attrs["type"], w.attrs["attached_to"]) for w in pieces if w.kind == "warning"]
    assert on == [("note", "procedure"), ("warning", "step"), ("caution", "step"),
                  ("caution", "procedure"), ("note", "section")]
    steps = [p for p in pieces if p.kind == "step"]
    warnings = [p for p in pieces if p.kind == "warning"]
    assert warnings[1].parent_id == steps[0].piece_id
    assert warnings[2].parent_id == steps[2].piece_id and steps[2].attrs["path"] == [2, 1]
    # A warning inside a step is a piece of its own: not in the step's lines or text.
    assert (steps[0].first_line, steps[0].last_line, steps[0].text) == (5, 5, "one")


def test_steps_are_numbered_by_position_and_a_sub_item_is_a_step_of_its_own():
    text = ("# P\n\n1. one\n   more\nlazy\n1. two\n   1. first under two\n"
            "      1. deeper\n   2. second under two\n\n   back in two\n7) three\n")
    steps = _kinds(text, "step")
    assert [s.attrs["path"] for s in steps] == [[1], [2], [2, 1], [2, 1, 1], [2, 2], [3]]
    assert [s.text for s in steps] == ["one\nmore\nlazy", "two", "first under two", "deeper",
                                       "second under two", "three"]
    assert [(s.first_line, s.last_line) for s in steps] == [
        (3, 5), (6, 6), (7, 7), (8, 8), (9, 9), (12, 12)]
    assert [s.attrs["marker"] for s in steps] == ["1.", "1.", "1.", "1.", "2.", "7)"]
    ids = [s.piece_id for s in steps]
    assert ids == ["d_p__procedure__step-001", "d_p__procedure__step-002",
                   "d_p__procedure__step-002-001", "d_p__procedure__step-002-001-001",
                   "d_p__procedure__step-002-002", "d_p__procedure__step-003"]
    assert [s.parent_id for s in steps] == ["d_p__procedure", "d_p__procedure", ids[1], ids[2],
                                            ids[1], "d_p__procedure"]


def test_a_steps_own_text_runs_to_its_first_sub_step_or_warning_or_its_end():
    text = ("# P\n\n1. run this:\n\n   ```sh\n   cmd --flag\n     indented\n   ```\n\n"
            "   - a bullet\n\n   a second paragraph\n2. next\n")
    steps = _kinds(text, "step")
    assert (steps[0].first_line, steps[0].last_line) == (3, 12)
    assert steps[0].text == ("run this:\n\n```sh\ncmd --flag\n  indented\n```\n\n"
                             "- a bullet\n\na second paragraph")
    assert steps[1].text == "next"


def test_a_steps_text_does_not_reopen_after_a_warning_inside_it():
    """A known gap, pinned: the line after the warning is in no step."""
    text = "# P\n\n1. one\n\n   > [!NOTE]\n   > inside\n\n   after the note\n2. two\n"
    steps = _kinds(text, "step")
    assert [(s.first_line, s.last_line, s.text) for s in steps] == [(3, 3, "one"), (9, 9, "two")]
    assert [(w.first_line, w.last_line, w.text) for w in _kinds(text, "warning")] == [(5, 6, "inside")]


def test_a_quoted_warning_in_a_step_does_not_run_on_into_a_quote_at_the_margin():
    text = "# P\n\n1. one\n   > [!NOTE]\n   > inside\n> outside\n"
    assert [(w.first_line, w.last_line, w.text) for w in _kinds(text, "warning")] == [(4, 5, "inside")]


def test_a_paragraph_after_a_blank_line_ends_the_step():
    steps = _kinds("# P\n\n1. one\n\nprose\n\n2. two\n", "step")
    assert [(s.first_line, s.last_line, s.attrs["path"]) for s in steps] == [
        (3, 3, [1]), (7, 7, [2])]


def test_a_numbered_line_in_a_fence_or_indented_as_code_is_not_a_step():
    text = "# P\n\n```\n1. code\n```\n\n    1. indented code\n\n1. real\n\n   ```\n   2. code\n   ```\n2. next\n"
    steps = _kinds(text, "step")
    assert [(s.first_line, s.last_line) for s in steps] == [(9, 13), (14, 14)]
    assert _kinds("# P\n\ntext\n\n```\n1. code\n```\n", "procedure") == []


def test_a_fence_at_the_margin_ends_the_step():
    steps = _kinds("# P\n\n1. one\n```\ncode\n```\n2. two\n", "step")
    assert [(s.first_line, s.last_line) for s in steps] == [(3, 3), (7, 7)]


def test_one_procedure_per_section_and_none_without_a_list():
    text = "# A\n\n1. x\n\ntext\n\n1. y\n\n# B\n\nprose\n\n## C\n\n1. z\n   1. zz\n"
    pieces = extract_structure(text, "d")
    procedures = [p for p in pieces if p.kind == "procedure"]
    assert [p.attrs["step_count"] for p in procedures] == [2, 2]
    assert [p.piece_id for p in procedures] == ["d_a__procedure", "d_b__c__procedure"]
    assert [s.attrs["path"] for s in pieces if s.kind == "step"] == [[1], [2], [1], [1, 1]]


def test_a_file_with_no_heading_can_still_be_a_procedure():
    pieces = extract_structure("Do this.\n\n1. a\n2. b\n", "d")
    assert [p.kind for p in pieces] == ["section", "procedure", "step", "step"]
    assert pieces[0].piece_id == "d_synthetic"


def test_comment_text_is_cut_from_a_step_and_its_hash_is_of_the_cut_text():
    step = _kinds("# P\n\n1. keep <!-- gone --> this\n", "step")[0]
    assert step.text == "keep  this"
    assert step.text_sha256 == hashlib.sha256(step.text.encode()).hexdigest()


def test_a_bold_term_is_read_only_under_a_glossary_heading_and_a_definition_list_anywhere():
    text = ("# Terms\n\n**A**: one\n- **B**: two\n  and more\n- **C:** colon inside\n"
            "- **D** - a dash\n\nE\n: three\n  and four\n\n**Note**: a term named Note\n\n"
            "**Note:** a note, not a term\n\n"
            "# Elsewhere\n\n**F**: not a term here\n\nG\n: five\n\nrunning\ntext\n: not a list\n")
    pieces = extract_structure(text, "d")
    terms = [p for p in pieces if p.kind == "term"]
    assert [(t.attrs["term"], t.attrs["definition"], t.attrs["form"]) for t in terms] == [
        ("A", "one", "bold-colon"), ("B", "two\nand more", "bold-colon"),
        ("E", "three\nand four", "definition-list"),
        ("Note", "a term named Note", "bold-colon"), ("G", "five", "definition-list")]
    assert [(t.first_line, t.last_line) for t in terms] == [(3, 3), (4, 5), (9, 11), (13, 13),
                                                            (21, 22)]
    assert terms[2].text == "E\nthree\nand four"
    assert [w.attrs["type"] for w in pieces if w.kind == "warning"] == ["note"]
    assert _kinds("# Glossary\n\n**A**: one\n", "term") and not _kinds("# Definitions\n\n**A**: one\n", "term")


def _ids(pieces, kind):
    return [(p.piece_id, p.parent_id, p.section_id) for p in pieces if p.kind == kind]


def test_a_subsection_titled_procedure_beside_its_parents_steps_is_not_refused():
    # The layout build-linux found: the subsection's section id and the parent's
    # procedure id were both d_a__procedure, so the document was refused.
    pieces = extract_structure("# A\n\n1. x\n\n## Procedure\n\n1. y\n", "d")
    assert [p.kind for p in pieces] == ["section", "procedure", "step",
                                        "section", "procedure", "step"]
    assert _ids(pieces, "section") == [("d_a", "d", "d_a"),
                                       ("d_a__procedure", "d_a", "d_a__procedure")]
    assert _ids(pieces, "procedure") == [
        ("d_a__procedure_2", "d_a", "d_a"),
        ("d_a__procedure__procedure", "d_a__procedure", "d_a__procedure")]
    assert _ids(pieces, "step") == [
        ("d_a__procedure_2__step-001", "d_a__procedure_2", "d_a"),
        ("d_a__procedure__procedure__step-001", "d_a__procedure__procedure",
         "d_a__procedure")]
    assert [p.text for p in pieces if p.kind == "step"] == ["x", "y"]


def test_a_suffix_already_taken_twice_moves_on_to_the_next_number():
    text = "# A\n\n1. x\n\n## Procedure\n\none\n\n## Procedure\n\ntwo\n"
    pieces = extract_structure(text, "d")
    assert [i for i, *_ in _ids(pieces, "section")] == ["d_a", "d_a__procedure",
                                                        "d_a__procedure_2"]
    assert _ids(pieces, "procedure") == [("d_a__procedure_3", "d_a", "d_a")]
    assert _ids(pieces, "step") == [("d_a__procedure_3__step-001", "d_a__procedure_3", "d_a")]


@pytest.mark.parametrize("body, heading, kind, taken", [
    ("> [!WARNING]\n> hot\n", "Warning 001", "warning", "d_a__warning-001"),
    ("E\n: a term\n", "Term 001", "term", "d_a__term-001"),
])
def test_a_subsection_named_like_a_warning_or_a_term_does_not_take_its_id(
        body, heading, kind, taken):
    pieces = extract_structure(f"# A\n\n{body}\n## {heading}\n\ntext\n", "d")
    assert [i for i, *_ in _ids(pieces, "section")] == ["d_a", taken]
    assert _ids(pieces, kind) == [(f"{taken}_2", "d_a", "d_a")]


def test_a_document_with_no_such_heading_keeps_its_ids():
    pieces = extract_structure("# A\n\n1. x\n\n> [!NOTE]\n> n\n\nE\n: t\n", "d")
    assert [p.piece_id for p in pieces] == [
        "d_a", "d_a__procedure", "d_a__procedure__step-001", "d_a__warning-001",
        "d_a__term-001"]


def test_every_piece_id_starts_with_the_document_id_and_is_unique():
    for md in sorted([*RULES.glob("*.md"), *HAND.glob("*.md")]):
        if md.name == "README.md":
            continue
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

RICH = RULES / "09_marker_forms.md"
SHAPES = RULES / "10_step_shapes.md"
GLOSSARY = RULES / "11_glossary.md"


def _checks(text, pieces):
    return sorted({v.check for v in check_conservation(text, pieces)})


def test_conservation_holds_on_every_fixture():
    seen = 0
    for md in sorted(p for d in (QUALITY, RULES, HAND) for p in d.glob("*.md")
                     if p.name not in ("README.md", "05_decommission_worker.md")):
        text = _read(md)
        assert check_conservation(text, ms._extract(text, _doc_id(md), md.stem)) == []
        seen += 1
    assert seen == 15


def _without(pieces, kind, index=0):
    victim = [p for p in pieces if p.kind == kind][index]
    return [p for p in pieces if p is not victim]


def test_a_dropped_warning_fails_warning_count():
    text = _read(RICH)
    assert len([p for p in _pieces(RICH) if p.kind == "warning"]) == 6
    for index in range(6):
        assert _checks(text, _without(_pieces(RICH), "warning", index)) == ["warning_count"]


def test_a_warning_counted_twice_fails():
    pieces = _pieces(RICH)
    twice = pieces + [dataclasses.replace(
        next(p for p in pieces if p.kind == "warning"), piece_id="playbooks.09_x")]
    assert "warning_count" in _checks(_read(RICH), twice)


def test_a_warning_filed_under_another_type_fails_warning_count():
    pieces = _pieces(RICH)
    victim = next(p for p in pieces if p.attrs.get("type") == "caution")
    for other in ("warning", "note", "untyped"):
        wrong = [dataclasses.replace(p, attrs={**p.attrs, "type": other}) if p is victim else p
                 for p in pieces]
        assert _checks(_read(RICH), wrong) == ["warning_count"]


def test_a_dropped_step_fails_step_count():
    pieces = _pieces(RICH)
    step = [p for p in pieces if p.kind == "step"][2]      # no warning hangs on step 3
    assert _checks(_read(RICH), [p for p in pieces if p is not step]) == ["step_count"]


def test_a_dropped_sub_step_fails_step_count():
    pieces = _pieces(SHAPES)
    for step in [p for p in pieces if p.kind == "step" and len(p.attrs["path"]) > 1]:
        hangs = {p.piece_id for p in pieces if p.parent_id == step.piece_id}
        left = [p for p in pieces if p is not step and p.piece_id not in hangs
                and p.parent_id not in hangs]
        assert "step_count" in _checks(_read(SHAPES), left)
    assert len([p for p in pieces if p.kind == "step" and len(p.attrs["path"]) > 1]) == 5


def test_a_procedure_with_no_steps_or_steps_with_no_procedure_fails():
    pieces = _pieces(RICH)
    no_procedure = [p for p in pieces if p.kind != "procedure"]
    assert {"step_count", "parent"} <= set(_checks(_read(RICH), no_procedure))


def test_a_dropped_term_fails_term_count():
    text = _read(GLOSSARY)
    assert len([p for p in _pieces(GLOSSARY) if p.kind == "term"]) == 4
    for index in range(4):
        assert _checks(text, _without(_pieces(GLOSSARY), "term", index)) == ["term_count"]


@pytest.mark.parametrize("change", [
    lambda p: dataclasses.replace(p, text=p.text + " added"),
    lambda p: dataclasses.replace(p, text=p.text + "x",
                                  text_sha256=hashlib.sha256((p.text + "x").encode()).hexdigest()),
    lambda p: dataclasses.replace(p, first_line=p.first_line + 1, last_line=max(p.last_line, p.first_line + 1)),
    lambda p: dataclasses.replace(p, last_line=p.first_line - 1),
    lambda p: dataclasses.replace(p, last_line=10_000),
])
@pytest.mark.parametrize("kind", ["step", "warning", "section", "term"])
def test_text_that_is_not_in_the_cited_lines_fails_text_hash(change, kind):
    source = GLOSSARY if kind == "term" else RICH
    pieces = _pieces(source)
    victim = [p for p in pieces if p.kind == kind][1]
    changed = [change(p) if p is victim else p for p in pieces]
    assert "text_hash" in _checks(_read(source), changed)


@pytest.mark.parametrize("kind", ["step", "warning", "section", "procedure", "term"])
def test_a_hash_that_is_not_the_hash_of_the_text_fails_text_hash(kind):
    source = GLOSSARY if kind == "term" else RICH
    pieces = _pieces(source)
    victim = next(p for p in pieces if p.kind == kind)
    changed = [dataclasses.replace(p, text_sha256="0" * 64) if p is victim else p for p in pieces]
    assert _checks(_read(source), changed) == ["text_hash"]


def test_text_out_of_order_fails_text_hash():
    pieces = _pieces(SHAPES)
    victim = next(p for p in pieces if p.kind == "step" and "\n" in p.text)
    turned = "\n".join(reversed(victim.text.split("\n")))
    changed = [dataclasses.replace(p, text=turned,
                                   text_sha256=hashlib.sha256(turned.encode()).hexdigest())
               if p is victim else p for p in pieces]
    assert _checks(_read(SHAPES), changed) == ["text_hash"]


def test_a_piece_whose_parent_is_missing_or_of_the_wrong_kind_fails_parent():
    pieces = _pieces(RICH)
    section = pieces[0]
    warning = next(p for p in pieces if p.kind == "warning")
    for kind in ("step", "warning", "procedure"):
        victim = next(p for p in pieces if p.kind == kind)
        for parent in ("playbooks.09_nowhere", warning.piece_id):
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
    assert "expected 6, got 4" in message
    for word in ("relay", "Drain", "sessions", "plan"):
        assert word not in message                 # the message quotes no document text


def test_a_walker_that_misses_a_step_makes_the_extractor_refuse(monkeypatch):
    real = ms._walk
    monkeypatch.setattr(ms, "_walk", lambda *a, **k: [
        f for f in real(*a, **k) if not (f.kind == "step" and f.attrs["path"] == [3])])
    with pytest.raises(ConservationError) as ei:
        _pieces(RICH)
    assert ei.value.checks == ["step_count"]


def test_a_walker_that_misses_a_sub_step_makes_the_extractor_refuse(monkeypatch):
    real = ms._walk
    monkeypatch.setattr(ms, "_walk", lambda *a, **k: [
        f for f in real(*a, **k) if not (f.kind == "step" and f.attrs["path"] == [3, 2])])
    with pytest.raises(ConservationError) as ei:
        _pieces(SHAPES)
    assert ei.value.checks == ["step_count"]


# --------------------------------------------------------------------------
# Source and scope on every piece.
# --------------------------------------------------------------------------

STAMP = dict(doc_id="playbooks.01_restore_cache", source="https://git.example/ops/example-playbooks.git",
             path="ops/restore-cache.md", revision="0" * 40, access_scope="ops-internal")


def test_every_row_carries_its_source_its_scope_and_no_review_state():
    rows = stamp(_pieces(CONTRACT_FIXTURE), **STAMP)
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
        stamp(_pieces(CONTRACT_FIXTURE), **{**STAMP, field: empty})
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


# --------------------------------------------------------------------------
# Rules a reviewer's planted faults showed were unpinned (doc-tools #262).
# --------------------------------------------------------------------------

def _spans(text, kind):
    return [(p.first_line, p.last_line) for p in _kinds(text, kind)]


def test_an_indented_bold_term_line_in_a_glossary_is_not_a_term():
    text = "# Terms\n\n- item\n\n  **A:** inside the item\n\n  **B**: inside it too\n"
    assert _kinds(text, "term") == []
    assert [t.attrs["term"] for t in _kinds("# Terms\n\n**C**: at the margin\n", "term")] == ["C"]


def test_a_bold_colon_line_above_a_definition_line_is_not_a_definition_list_name():
    text = "# Notes\n\n**X**: a line\n: a definition\n"          # not a glossary heading
    assert _kinds(text, "term") == []
    assert [t.attrs["term"] for t in _kinds("# Notes\n\nName\n: a definition\n", "term")] == ["Name"]


def test_a_fence_opener_closes_an_open_warning():
    text = "# P\n\n**Warning:** careful\n```\ncode\n```\nplain after the fence\n"
    (w,) = _kinds(text, "warning")
    assert (w.first_line, w.last_line, w.text) == (3, 3, "careful")


def test_a_terms_definition_continues_on_two_spaces_and_not_on_one():
    text = "# Terms\n\n**A**: one\n  two spaces\n three? no\n"
    (t,) = _kinds(text, "term")
    assert (t.first_line, t.last_line, t.attrs["definition"]) == (3, 4, "one\ntwo spaces")
    (t,) = _kinds("# Terms\n\n**A**: one\n one space\n", "term")
    assert (t.first_line, t.last_line, t.attrs["definition"]) == (3, 3, "one")


def test_a_fence_after_a_steps_own_text_has_closed_is_not_in_the_steps_span():
    text = "# P\n\n1. Do it\n\n   **Warning:** careful\n   ```\n   code\n   ```\n"
    assert _spans(text, "step") == [(3, 3)]
    assert _spans("# P\n\n1. Do it\n   ```\n   code\n   ```\n", "step") == [(3, 6)]


def test_a_table_row_under_a_step_or_a_definition_list_name_is_not_a_lazy_continuation():
    assert _spans("# P\n\n1. Do it\n| a | b |\n", "step") == [(3, 3)]
    assert _spans("# P\n\nName\n| a | b |\n: def\n", "term") == []


def test_span_text_strips_trailing_whitespace_from_each_line():
    text = "# Title  \n\nIntro \t\n\n## Run it\n\n1. First step  \t\n2. Second\t \n"
    pieces = extract_structure(text, "d")
    section = next(p for p in pieces if p.kind == "section" and p.attrs["heading"] == "Run it")
    procedure = next(p for p in pieces if p.kind == "procedure")
    assert section.text == "## Run it\n\n1. First step\n2. Second"
    assert procedure.text == "## Run it\n\n1. First step\n2. Second"


def test_no_piece_of_any_fixture_has_a_line_ending_in_whitespace():
    mds = {m for m in [*RULES.glob("*.md"), *HAND.glob("*.md")] if m.name != "README.md"}
    wants = [json.loads(g.read_text(encoding="utf-8")) for g in GOLDENS]
    mds |= {FIXTURES / w["md"] for w in wants if w["outcome"] != "refused"}
    assert len(mds) >= 14
    for md in sorted(mds):
        for p in _pieces(md):
            for line in p.text.split("\n"):
                assert line == line.rstrip(), (md.name, p.piece_id)


def test_a_piece_id_that_does_not_start_with_the_document_id_is_refused(monkeypatch):
    real = ms._extract

    def foreign(*a, **k):
        pieces = real(*a, **k)
        return [dataclasses.replace(pieces[0], piece_id="other." + pieces[0].piece_id)] + pieces[1:]

    monkeypatch.setattr(ms, "_extract", foreign)
    with pytest.raises(ms.StructureError, match="does not start with the document id"):
        extract_structure("# P\n\n1. Do it\n", "d")


def test_a_goldens_counts_are_the_counts_of_its_pieces():
    for golden in GOLDENS:
        want = json.loads(golden.read_text(encoding="utf-8"))
        if want["outcome"] == "refused":
            continue
        assert want["counts"] == ms.counts_by_kind(_pieces(FIXTURES / want["md"])), golden.name



def test_a_danger_paragraph_is_an_untyped_warning_and_is_counted():
    """Ruled 2026-12-19: ``**Danger:**`` marks a warning but names none of the
    three types, so it is stored untyped. It attaches like any other marker."""
    text = ("# T\n\n## Do\n\n1. Open the valve.\n\n   **Danger:** the line is live.\n"
            "2. Close it.\n\n**Danger:** stand clear\nof the outlet.\n\n**Owner:** a team\n")
    pieces = extract_structure(text, "d")
    found = [p for p in pieces if p.kind == "warning"]
    assert [(w.attrs["type"], w.attrs["attached_to"], w.text) for w in found] == [
        ("untyped", "step", "the line is live."),
        ("untyped", "procedure", "stand clear\nof the outlet."),
    ]
    assert ms.counts_by_kind(pieces)["warning"] == 2
    assert check_conservation(text, pieces) == []


def test_the_untyped_bold_words_are_danger_alone():
    assert ms.UNTYPED_BOLD_WORDS == ("danger",)

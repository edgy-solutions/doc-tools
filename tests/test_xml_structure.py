"""Rule-found structure of an XML manual module: the rules, the goldens, the
conservation checks, the measurement, the report tool and the stage-1 promise
that nothing in the ingest imports the extractor.

No model, no store, no cluster. Every document here is invented.
"""
import dataclasses
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from doc_tools.utils import xml_structure as xs
from doc_tools.utils.md_structure import (
    ConservationError, StructureError, counts_by_kind,
)
from doc_tools.utils.xml_structure import (
    XmlStructureError, check_xml_conservation, extract_xml_structure, source_counts,
)
from doc_tools.utils.md_structure import Violation
from doc_tools.utils.xml_structure_measure import OUTCOMES, measure

REPO = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).parent / "fixtures"
SYNTH = FIXTURES / "xml_structure"
S1000D = FIXTURES / "s1000d"
XMLS = sorted(SYNTH.glob("*.xml"))
GOLDENS = sorted(SYNTH.glob("*.structure.json"))
NESTED = SYNTH / "01_nested_steps.xml"
DOC = "doc.t"


def _wrap(body: str, outer: str = "procedure") -> bytes:
    return f"<dmodule>\n<{outer}>\n{body}\n</{outer}>\n</dmodule>\n".encode()


def _pieces(raw: bytes, doc_id: str = DOC):
    return xs._extract(raw, doc_id)


def _of(pieces, kind):
    return [p for p in pieces if p.kind == kind]


def _checks(raw, pieces):
    return sorted({v.check for v in check_xml_conservation(raw, pieces)})


def _by_text(pieces, text):
    return next(p for p in pieces if p.text == text)


# ---------------------------------------------------------------- goldens

def test_every_fixture_has_a_golden_and_there_are_seven():
    stems = {p.name[: -len(".xml")] for p in XMLS}
    golden_stems = {p.name[: -len(".structure.json")] for p in GOLDENS}
    assert len(XMLS) == 4
    assert stems <= golden_stems
    assert len(GOLDENS) == 7


@pytest.mark.parametrize("golden", GOLDENS, ids=lambda p: p.name[:12])
def test_golden_matches_the_extractor(golden):
    gold = json.loads(golden.read_text(encoding="utf-8"))
    raw = (FIXTURES / gold["xml"]).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == gold["xml_sha256"]
    assert gold["source_counts"] == source_counts(raw)
    if gold["outcome"] == "refused":
        with pytest.raises(ConservationError) as info:
            extract_xml_structure(raw, gold["doc_id"])
        assert info.value.checks == gold["checks"]
        return
    pieces = extract_xml_structure(raw, gold["doc_id"])
    assert counts_by_kind(pieces) == gold["counts"]
    assert len(pieces) == len(gold["pieces"])
    for got, want in zip(pieces, gold["pieces"]):
        assert got.kind == want["kind"]
        assert got.piece_id == want["id"]
        assert got.parent_id == want["parent"]
        assert [got.first_line, got.last_line] == want["lines"]
        assert got.text == want["text"]
        assert got.text_sha256 == want["text_sha256"]
        assert got.attrs == want["attrs"]


# ------------------------------------------------------------------ rules

def test_a_step_inside_a_step_is_a_sub_step_numbered_with_its_parent():
    raw = _wrap("<proceduralStep><para>one</para>"
                "<proceduralStep><para>sub</para></proceduralStep></proceduralStep>")
    pieces = _pieces(raw)
    outer, inner = _of(pieces, "step")
    assert outer.attrs["number"] == [1]
    assert inner.attrs["number"] == [1, 1]
    assert inner.parent_id == outer.piece_id
    assert outer.piece_id.endswith("__step-001")
    assert inner.piece_id == outer.piece_id + "-001"
    assert inner.piece_id.endswith("__step-001-001")


def test_sub_steps_nest_three_levels_deep():
    raw = _wrap("<proceduralStep><para>a</para><proceduralStep><para>b</para>"
                "<proceduralStep><para>c</para></proceduralStep></proceduralStep>"
                "</proceduralStep>")
    pieces = _pieces(raw)
    a, b, c = _of(pieces, "step")
    assert c.attrs["number"] == [1, 1, 1]
    assert c.piece_id.endswith("__step-001-001-001")
    assert c.parent_id == b.piece_id and b.parent_id == a.piece_id
    assert check_xml_conservation(raw, pieces) == []


def test_a_step_number_counts_only_the_steps_beside_it():
    raw = _wrap("<proceduralStep><para>one</para></proceduralStep>"
                "<note><notePara>between</notePara></note>"
                "<proceduralStep><para>two</para></proceduralStep>")
    steps = _of(_pieces(raw), "step")
    assert [s.attrs["number"] for s in steps] == [[1], [2]]
    assert steps[1].piece_id.endswith("__step-002")


def test_a_step_text_leaves_out_sub_steps_and_warnings_and_keeps_text_after_them():
    raw = _wrap("<proceduralStep><warning><para>hot</para></warning>"
                "<para>before</para>"
                "<proceduralStep><para>inner</para></proceduralStep>"
                "<para>after</para></proceduralStep>")
    pieces = _pieces(raw)
    step = _of(pieces, "step")[0]
    assert step.text == "before\nafter"
    assert "inner" not in step.text and "hot" not in step.text


@pytest.mark.parametrize("wrapper, body, attached", [
    ("proceduralStep", "<warning><para>w</para></warning>", "step"),
    ("mainProcedure", "<proceduralStep><para>s</para></proceduralStep>"
                      "<warning><para>w</para></warning>", "procedure"),
    ("reqSafety", "<warning><para>w</para></warning>", "section"),
    ("description", "<warning><para>w</para></warning>", "section"),
])
def test_a_warning_is_attached_to_its_step_else_procedure_else_section(wrapper, body, attached):
    if wrapper == "proceduralStep":
        raw = _wrap(f"<proceduralStep>{body}<para>s</para></proceduralStep>")
    elif wrapper == "mainProcedure":
        raw = _wrap(f"<mainProcedure>{body}</mainProcedure>")
    else:
        raw = f"<dmodule><{wrapper}>\n{body}\n</{wrapper}></dmodule>".encode()
    pieces = _pieces(raw)
    (w,) = _of(pieces, "warning")
    assert w.attrs["attached_to"] == attached
    parent = {p.piece_id: p for p in pieces}[w.parent_id]
    assert parent.kind == {"step": "step", "procedure": "procedure",
                           "section": "section"}[attached]
    assert check_xml_conservation(raw, pieces) == []


def test_a_referenced_warning_stays_where_it_is_declared_a_named_gap():
    """Stage 1 does not resolve warningRefs; it reads where an element sits.

    A warning declared once in warningsAndCautions and referenced from a step is
    one piece, attached to the section (the declaration sits in no step or step-holding
    procedure), not to the step that references it. Resolving references is later work; if this test
    fails because references are now resolved, update contract row M6 and this
    test together.
    """
    raw = _wrap('<preliminaryRqmts><warningsAndCautions>'
                '<warning id="warn-0001"><para>w</para></warning>'
                '</warningsAndCautions></preliminaryRqmts>'
                '<mainProcedure><proceduralStep><para>s</para>'
                '<warningRefs><warningRef warningIdentNumber="warn-0001"/></warningRefs>'
                '</proceduralStep></mainProcedure>')
    pieces = _pieces(raw)
    (w,) = _of(pieces, "warning")
    (step,) = _of(pieces, "step")
    assert w.parent_id != step.piece_id
    assert w.attrs["attached_to"] == "section"
    assert check_xml_conservation(raw, pieces) == []


def test_a_warning_before_the_first_step_of_a_procedure_is_attached_to_the_procedure():
    raw = _wrap("<mainProcedure><warning><para>w</para></warning>"
                "<proceduralStep><para>s</para></proceduralStep></mainProcedure>")
    pieces = _pieces(raw)
    (w,) = _of(pieces, "warning")
    (procedure,) = _of(pieces, "procedure")
    assert w.attrs["attached_to"] == "procedure"
    assert w.parent_id == procedure.piece_id
    assert check_xml_conservation(raw, pieces) == []


def test_a_warning_attached_further_out_than_it_sits_fails_the_parent_check():
    raw = _wrap("<mainProcedure><proceduralStep><para>s</para>"
                "<warning><para>w</para></warning></proceduralStep></mainProcedure>")
    pieces = xs._extract(raw, "d")
    (section,) = _of(pieces, "section")
    (procedure,) = _of(pieces, "procedure")
    for parent, kind in ((section, "section"), (procedure, "procedure")):
        moved = [dataclasses.replace(p, parent_id=parent.piece_id,
                                     attrs={**p.attrs, "attached_to": kind})
                 if p.kind == "warning" else p for p in pieces]
        assert "parent" in {v.check for v in check_xml_conservation(raw, moved)}


@pytest.mark.parametrize("name", ["warning", "caution", "note"])
def test_a_warning_type_is_the_element_name(name):
    raw = _wrap(f"<{name}><para>w</para></{name}>", outer="reqSafety")
    (w,) = _of(_pieces(raw), "warning")
    assert w.attrs["type"] == name
    assert w.attrs["element"] == name


def test_a_warning_with_two_paragraphs_is_one_piece_joined_by_a_newline():
    raw = _wrap("<warning><para>first</para><para>second</para></warning>", outer="reqSafety")
    ws = _of(_pieces(raw), "warning")
    assert len(ws) == 1
    assert ws[0].text == "first\nsecond"


def test_whitespace_runs_collapse_to_one_space():
    raw = _wrap("<proceduralStep><para>Fit   the\n        wrapped\t\n   bolt.</para>"
                "</proceduralStep>")
    assert _of(_pieces(raw), "step")[0].text == "Fit the wrapped bolt."


def test_an_inline_element_adds_no_space():
    raw = _wrap("<proceduralStep><para>Open <emphasis>slowly</emphasis>, then wait."
                "</para></proceduralStep>")
    assert _of(_pieces(raw), "step")[0].text == "Open slowly, then wait."


def test_m5_two_inline_only_children_of_a_wordless_parent_read_as_two_blocks():
    """M5, ruled 2026-12-22: the gap is accepted, and this pins today's
    behaviour. A block is an element whose parent holds no words of its own,
    so a ``para`` holding only two inline elements gives two blocks joined by a
    newline. Every word is kept; only the separator differs from what a reader
    of the rendered page would see. A fix changes this test on purpose."""
    raw = _wrap("<proceduralStep><para><emphasis>Open</emphasis>"
                "<emphasis>slowly</emphasis></para></proceduralStep>")
    pieces = _pieces(raw)
    assert _of(pieces, "step")[0].text == "Open\nslowly"
    assert _checks(raw, pieces) == []


def test_m5_one_word_of_its_own_makes_the_parent_one_block():
    """The other side of M5's boundary: a single word in the parent's own text
    makes the parent the block, and the inline children join it with no space."""
    raw = _wrap("<proceduralStep><para><emphasis>Open</emphasis> "
                "<emphasis>slowly</emphasis>.</para></proceduralStep>")
    assert _of(_pieces(raw), "step")[0].text == "Open slowly."


def test_a_comment_and_a_processing_instruction_are_not_text():
    raw = _wrap("<proceduralStep><!-- hidden -->\n<?pi secret?>\n<para>visible</para>"
                "<para>a<!-- x --><?q y?>b</para></proceduralStep>")
    pieces = _pieces(raw)
    assert _of(pieces, "step")[0].text == "visible\nab"
    assert check_xml_conservation(raw, pieces) == []


def test_close_steps_make_a_second_procedure_whose_steps_restart_at_one():
    raw = (b"<dmodule>\n<procedure>\n<mainProcedure>\n"
           b"<proceduralStep><para>a</para></proceduralStep>\n"
           b"<proceduralStep><para>b</para></proceduralStep>\n</mainProcedure>\n"
           b"<closeRqmts>\n<closeStep><para>c</para></closeStep>\n</closeRqmts>\n"
           b"</procedure>\n</dmodule>\n")
    pieces = _pieces(raw)
    assert len(_of(pieces, "procedure")) == 2
    steps = _of(pieces, "step")
    assert [s.attrs["number"] for s in steps] == [[1], [2], [1]]
    assert steps[2].parent_id == _of(pieces, "procedure")[1].piece_id
    assert steps[2].attrs["element"] == "closeStep"


@pytest.mark.parametrize("name", xs.NOT_READ_STEP_ELEMENTS)
def test_a_not_read_step_is_counted_gives_no_step_and_its_warning_is_read(name):
    raw = _wrap(f"<{name}>\n<para>question</para>\n"
                "<warning><para>mind the edge</para></warning>\n"
                f"</{name}>", outer="faultIsolation")
    assert source_counts(raw)["not_read_step"] == 1
    pieces = _pieces(raw)
    assert _of(pieces, "step") == []
    (w,) = _of(pieces, "warning")
    assert w.attrs["attached_to"] == "section"
    assert check_xml_conservation(raw, pieces) == []


@pytest.mark.parametrize("name", ["repairStep", "SubStep", "stepStep", "nextstep", "substep"])
def test_an_unlisted_element_named_like_a_step_is_refused(name):
    raw = _wrap(f"<{name}><para>x</para></{name}>")
    assert source_counts(raw)["unknown_step"] == 1
    with pytest.raises(ConservationError) as info:
        extract_xml_structure(raw, DOC)
    assert info.value.checks == ["unknown_step"]


_NUMBERED_STEPS = (
    "<step1>\n<para>first action</para>\n"
    "<warning><para>mind the edge</para></warning>\n"
    "<step2><para>nested action</para></step2>\n</step1>\n"
    "<step1><para>second action</para></step1>"
)


def test_numbered_step_names_are_refused_not_read_as_zero_steps():
    raw = _wrap(_NUMBERED_STEPS)
    assert source_counts(raw)["unknown_step"] == 3
    with pytest.raises(ConservationError) as info:
        extract_xml_structure(raw, DOC)
    assert [v.got for v in info.value.violations if v.check == "unknown_step"] == [3]


@pytest.mark.parametrize("name", ["step1", "step10", "Step1", "STEP2"])
def test_every_step_then_digits_name_is_refused_in_any_case(name):
    """M3 says "step followed by digits", and the arm's other clause folds
    case, so more than one digit and any case refuse too. A stage-1 reader
    that stopped refusing one of these would read zero steps silently
    (rev-a, Z4 and Z5 on #298)."""
    raw = _wrap(f"<{name}><para>x</para></{name}>")
    assert source_counts(raw)["unknown_step"] == 1


@pytest.mark.parametrize("name", ["stepping", "steps", "stepX", "xstep1", "step1a"])
def test_the_numbered_step_arm_is_no_broader_than_ruled(name):
    raw = _wrap(f"<{name}><para>x</para></{name}>")
    assert source_counts(raw)["unknown_step"] == 0


def test_a_multi_line_start_tag_cites_the_line_it_opens_on_and_its_closing_line():
    raw = (b"<dmodule>\n<procedure>\n<proceduralStep\n    id=\"a\"\n    other=\"b\">\n"
           b"<para>text</para>\n</proceduralStep>\n</procedure>\n</dmodule>\n")
    pieces = _pieces(raw)
    step = _of(pieces, "step")[0]
    assert (step.first_line, step.last_line) == (3, 7)
    assert check_xml_conservation(raw, pieces) == []


def test_a_self_closing_element_cites_one_line():
    raw = b"<dmodule>\n<procedure>\n<proceduralStep/>\n</procedure>\n</dmodule>\n"
    pieces = _pieces(raw)
    step = _of(pieces, "step")[0]
    assert (step.first_line, step.last_line) == (3, 3)
    assert step.text == ""
    assert check_xml_conservation(raw, pieces) == []


def test_a_default_namespace_is_read_the_same():
    plain = _wrap("<proceduralStep><para>go</para><warning><para>w</para></warning>"
                  "</proceduralStep>")
    spaced = plain.replace(b"<dmodule>", b'<dmodule xmlns="urn:x">')
    a, b = _pieces(plain), _pieces(spaced)
    assert [(p.kind, p.piece_id, p.text, p.parent_id) for p in a] == \
           [(p.kind, p.piece_id, p.text, p.parent_id) for p in b]
    assert check_xml_conservation(spaced, b) == []
    assert source_counts(spaced) == source_counts(plain)


def test_malformed_xml_is_refused_and_the_message_holds_no_document_text():
    raw = b"<dmodule>\n<para>UNIQUEWORD</para>\n<oops>\n</dmodule>\n"
    for call in (lambda: extract_xml_structure(raw, DOC), lambda: source_counts(raw),
                 lambda: xs.element_spans(raw)):
        with pytest.raises(XmlStructureError) as info:
            call()
        assert "UNIQUEWORD" not in str(info.value)
        assert "UNIQUEWORD" not in repr(info.value)
        assert "line" in str(info.value)


def test_an_empty_input_is_refused():
    with pytest.raises(XmlStructureError):
        extract_xml_structure(b"", DOC)


def test_a_doctype_entity_is_not_expanded_into_text():
    # Observed: the parser keeps the reference unresolved, so the entity's value
    # never reaches a piece; the file is NOT refused and the reference leaves
    # nothing behind in the text.
    raw = (b'<?xml version="1.0"?>\n<!DOCTYPE d [<!ENTITY e "SECRETWORD">]>\n'
           b"<d><procedure><proceduralStep><para>a &e; b</para></proceduralStep>"
           b"</procedure></d>\n")
    pieces = extract_xml_structure(raw, DOC)
    assert all("SECRETWORD" not in p.text for p in pieces)
    assert _of(pieces, "step")[0].text == "a b"


def test_an_external_entity_is_not_read():
    raw = (b'<?xml version="1.0"?>\n<!DOCTYPE d [<!ENTITY e SYSTEM "file:///etc/hostname">]>\n'
           b"<d><procedure><proceduralStep><para>a &e; b</para></proceduralStep>"
           b"</procedure></d>\n")
    pieces = extract_xml_structure(raw, DOC)
    assert _of(pieces, "step")[0].text == "a b"


def test_every_piece_id_starts_with_the_doc_id():
    pieces = extract_xml_structure(NESTED.read_bytes(), "manuals.zz")
    assert pieces and all(p.piece_id.startswith("manuals.zz") for p in pieces)


def test_a_piece_whose_id_does_not_start_with_the_doc_id_is_refused(monkeypatch):
    raw = _wrap("<proceduralStep><para>x</para></proceduralStep>")
    real = xs._extract

    def bad(raw_, doc_id):
        pieces = real(raw_, doc_id)
        pieces[1] = dataclasses.replace(pieces[1], piece_id="other__x")
        return pieces

    monkeypatch.setattr(xs, "_extract", bad)
    with pytest.raises(StructureError) as info:
        extract_xml_structure(raw, DOC)
    assert not isinstance(info.value, ConservationError)


def test_a_conservation_error_holds_no_document_text_on_a_fixture():
    raw = (SYNTH / "03_unknown_step_element.xml").read_bytes()
    text = raw.decode("utf-8")
    with pytest.raises(ConservationError) as info:
        extract_xml_structure(raw, "manuals.03")
    message = str(info.value)
    words = {w for w in text.replace("<", " ").replace(">", " ").split()
             if w.isalpha() and len(w) > 4 and w not in ("check", "conservation", "failed",
                                                          "expected", "manuals")}
    para_words = {w for w in text.split("<para>")[1].split("</para>")[0].split()
                  if w.isalpha() and len(w) > 3}
    assert para_words
    assert not any(w in message for w in para_words)
    assert words  # the fixture is not empty


def test_a_conservation_error_from_a_monkeypatched_case_holds_no_document_text(monkeypatch):
    raw = _wrap("<proceduralStep><para>DISTINCTIVE words here</para></proceduralStep>")
    real = xs._extract
    monkeypatch.setattr(xs, "_extract", lambda r, d: real(r, d)[:-1])
    with pytest.raises(ConservationError) as info:
        extract_xml_structure(raw, DOC)
    assert "step_count" in info.value.checks
    assert "DISTINCTIVE" not in str(info.value)


# ------------------------------------------------------- conservation checks

CASE = _wrap(
    "<mainProcedure>\n<title>Heading</title>\n"
    "<proceduralStep>\n<warning><para>careful</para></warning>\n<para>outer one</para>\n"
    "<proceduralStep>\n<para>inner words</para>\n</proceduralStep>\n"
    "<para>outer two</para>\n</proceduralStep>\n</mainProcedure>")


def _case():
    return CASE, _pieces(CASE)


def _swap(pieces, old, new):
    return [new if p is old else p for p in pieces]


def test_the_case_document_conserves():
    raw, pieces = _case()
    assert check_xml_conservation(raw, pieces) == []


def test_a_dropped_step_fails_step_count():
    raw, pieces = _case()
    inner = _of(pieces, "step")[1]
    assert "step_count" in _checks(raw, [p for p in pieces if p is not inner])


def test_a_dropped_warning_fails_warning_count():
    raw, pieces = _case()
    assert "warning_count" in _checks(raw, [p for p in pieces if p.kind != "warning"])


def test_a_changed_warning_type_fails_warning_count():
    raw, pieces = _case()
    w = _of(pieces, "warning")[0]
    other = dataclasses.replace(w, attrs={**w.attrs, "type": "caution"})
    assert _checks(raw, _swap(pieces, w, other)) == ["warning_count"]


def test_text_changed_with_a_matching_hash_fails_text_hash():
    raw, pieces = _case()
    step = _of(pieces, "step")[0]
    text = step.text + "\nextra"
    other = dataclasses.replace(step, text=text, text_sha256=xs._sha(text))
    assert "text_hash" in _checks(raw, _swap(pieces, step, other))


def test_a_changed_hash_fails_text_hash():
    raw, pieces = _case()
    step = _of(pieces, "step")[0]
    other = dataclasses.replace(step, text_sha256="0" * 64)
    assert _checks(raw, _swap(pieces, step, other)) == ["text_hash"]


def test_a_path_pointing_at_another_element_fails_source():
    raw, pieces = _case()
    a = _of(pieces, "step")[0]
    w = _of(pieces, "warning")[0]
    other = dataclasses.replace(a, attrs={**a.attrs, "path": w.attrs["path"]})
    assert "source" in _checks(raw, _swap(pieces, a, other))


def test_a_path_pointing_at_a_nested_element_of_the_same_name_is_still_refused():
    # The nested step opens inside the outer's lines, so `source` alone passes;
    # the text check is what refuses it.
    raw, pieces = _case()
    a, b = _of(pieces, "step")
    other = dataclasses.replace(a, attrs={**a.attrs, "path": b.attrs["path"]})
    assert _checks(raw, _swap(pieces, a, other)) != []


def test_a_path_pointing_at_nothing_fails_source():
    raw, pieces = _case()
    a = _of(pieces, "step")[0]
    other = dataclasses.replace(a, attrs={**a.attrs, "path": "/dmodule/nothing"})
    assert "source" in _checks(raw, _swap(pieces, a, other))


@pytest.mark.parametrize("field", ["first_line", "last_line"])
@pytest.mark.parametrize("shift", [-1, 1])
def test_shifted_cited_lines_fail_source(field, shift):
    raw, pieces = _case()
    step = _of(pieces, "step")[1]
    other = dataclasses.replace(step, **{field: getattr(step, field) + shift})
    assert "source" in _checks(raw, _swap(pieces, step, other))


def test_text_truncated_consistently_on_a_nested_step_fails_hash_and_coverage():
    raw, pieces = _case()
    inner = _of(pieces, "step")[1]
    assert inner.text == "inner words"
    other = dataclasses.replace(inner, text="inner", text_sha256=xs._sha("inner"))
    assert _checks(raw, _swap(pieces, inner, other)) == ["text_coverage", "text_hash"]


def test_a_duplicate_id_fails_parent():
    raw, pieces = _case()
    a, b = _of(pieces, "step")
    other = dataclasses.replace(b, piece_id=a.piece_id)
    assert "parent" in _checks(raw, _swap(pieces, b, other))


def test_a_parent_that_does_not_exist_fails_parent():
    raw, pieces = _case()
    step = _of(pieces, "step")[0]
    other = dataclasses.replace(step, parent_id="nowhere")
    assert "parent" in _checks(raw, _swap(pieces, step, other))


def test_a_step_whose_parent_is_a_warning_fails_parent():
    raw, pieces = _case()
    step = _of(pieces, "step")[1]
    w = _of(pieces, "warning")[0]
    other = dataclasses.replace(step, parent_id=w.piece_id)
    assert "parent" in _checks(raw, _swap(pieces, step, other))


# ------------------------------------------- conservation: one check, one case
# Each case below is built so that only the named check can fire, and the
# assertion is the whole violation list, so a neighbouring check cannot cover.

def _two_steps():
    raw = _wrap("<proceduralStep>\n<para>same words</para>\n</proceduralStep>\n"
                "<proceduralStep>\n<para>same words</para>\n</proceduralStep>")
    return raw, _pieces(raw)


def test_a_section_text_changed_with_a_matching_hash_fails_text_hash():
    raw, pieces = _case()
    (section,) = _of(pieces, "section")
    other = dataclasses.replace(section, text="Another title", text_sha256=xs._sha("Another title"))
    assert check_xml_conservation(raw, _swap(pieces, section, other)) == [
        Violation("text_hash", section.first_line, 1, 0)]


def test_words_counted_twice_fail_text_coverage():
    raw = _wrap("<proceduralStep><para>aaa</para></proceduralStep>")
    pieces = _pieces(raw)
    (procedure,) = _of(pieces, "procedure")
    (step,) = _of(pieces, "step")
    twin = dataclasses.replace(step, piece_id=step.piece_id + "-twin")
    got = check_xml_conservation(raw, pieces + [twin])
    assert Violation("text_coverage", procedure.first_line, 3, 6) in got


def test_a_duplicate_id_is_itself_a_violation():
    raw, pieces = _case()
    a, b = _of(pieces, "step")
    other = dataclasses.replace(b, piece_id=a.piece_id)
    assert Violation("parent", b.first_line, 1, 2) in check_xml_conservation(
        raw, _swap(pieces, b, other))


def test_a_warning_whose_attached_to_alone_is_wrong_fails_parent():
    raw, pieces = _case()
    (w,) = _of(pieces, "warning")
    other = dataclasses.replace(w, attrs={**w.attrs, "attached_to": "procedure"})
    assert check_xml_conservation(raw, _swap(pieces, w, other)) == [
        Violation("parent", w.first_line, 1, 0)]


def test_a_path_matching_two_elements_fails_source_though_the_first_is_right():
    raw, pieces = _two_steps()
    first, _second = _of(pieces, "step")
    other = dataclasses.replace(first, attrs={**first.attrs, "path": "//proceduralStep"})
    assert Violation("source", first.first_line, 1, 2) in check_xml_conservation(
        raw, _swap(pieces, first, other))


def test_a_path_to_a_same_named_sibling_with_identical_text_fails_source():
    raw, pieces = _two_steps()
    first, second = _of(pieces, "step")
    assert first.text == second.text and first.first_line != second.first_line
    other = dataclasses.replace(first, attrs={**first.attrs, "path": second.attrs["path"]})
    assert check_xml_conservation(raw, _swap(pieces, first, other)) == [
        Violation("source", first.first_line, first.first_line, second.first_line)]


def test_a_piece_naming_another_element_fails_source():
    raw, pieces = _case()
    step = _of(pieces, "step")[0]
    other = dataclasses.replace(step, attrs={**step.attrs, "element": "closeStep"})
    got = check_xml_conservation(raw, _swap(pieces, step, other))
    assert len(got) == 1
    assert got[0].check == "source" and got[0].line == step.first_line


def test_pieces_with_no_section_fail_parent():
    raw, pieces = _case()
    got = check_xml_conservation(raw, [p for p in pieces if p.kind != "section"])
    assert Violation("parent", 0, 1, 0) in got


def test_a_procedure_whose_parent_is_a_step_fails_parent():
    raw, pieces = _case()
    (procedure,) = _of(pieces, "procedure")
    step = _of(pieces, "step")[0]
    other = dataclasses.replace(procedure, parent_id=step.piece_id)
    assert check_xml_conservation(raw, _swap(pieces, procedure, other)) == [
        Violation("parent", procedure.first_line, 1, 0)]


def test_a_warning_piece_of_an_unlisted_type_fails_the_total_warning_count():
    raw, pieces = _case()
    (w,) = _of(pieces, "warning")
    extra = dataclasses.replace(w, piece_id=w.piece_id + "-x",
                                attrs={**w.attrs, "type": "danger"})
    assert Violation("warning_count", 0, 1, 2) in check_xml_conservation(raw, pieces + [extra])


@pytest.mark.parametrize("path", sorted(S1000D.rglob("*.xml")) +
                         [p for p in XMLS if "03_" not in p.name], ids=lambda p: p.name[:20])
def test_conservation_holds_on_every_real_and_synthetic_module(path):
    raw = path.read_bytes()
    assert check_xml_conservation(raw, xs._extract(raw, "manuals.t")) == []


# ---------------------------------------------------------------- measure

def _leaves(node):
    if isinstance(node, dict):
        for value in node.values():
            yield from _leaves(value)
    else:
        yield node


def test_measure_on_the_nested_fixture_counts_each_outcome():
    got = measure(NESTED.read_bytes())
    zero = {"own": 0, "mistyped": 0, "folded": 0, "lost": 0, "empty": 0}
    assert got["step"] == {**zero, "own": 2, "folded": 4, "lost": 1}
    assert got["warning"] == {**zero, "own": 1, "folded": 1}
    assert got["caution"] == {**zero, "mistyped": 1, "folded": 1}
    assert got["note"] == {**zero, "folded": 1, "lost": 1}


def test_measure_on_the_two_existing_procedure_files_sums():
    files = sorted(S1000D.glob("mrad/*-520A-*.xml")) + sorted(S1000D.glob("mrad/*-720A-*.xml"))
    assert len(files) == 2
    rows = [measure(p.read_bytes()) for p in files]
    assert sum(r["step"]["own"] for r in rows) == 9
    assert sum(r["step"]["lost"] for r in rows) == 4
    assert sum(r["warning"]["own"] for r in rows) == 2


def test_measure_returns_only_integers_at_the_leaves():
    got = measure(NESTED.read_bytes())
    leaves = list(_leaves(got))
    assert leaves and all(type(v) is int for v in leaves)


def _module(body: str) -> bytes:
    code = ('<dmCode modelIdentCode="ZZZ" systemDiffCode="A" systemCode="00" subSystemCode="0" '
            'subSubSystemCode="0" assyCode="00" disassyCode="00" disassyCodeVariant="A" '
            'infoCode="000" infoCodeVariant="A" itemLocationCode="A"/>')
    return (f"<dmodule>\n<identAndStatusSection><dmAddress><dmIdent>{code}</dmIdent></dmAddress>"
            f"</identAndStatusSection>\n<content>\n<procedure>\n{body}\n</procedure>\n"
            f"</content>\n</dmodule>\n").encode()


def test_a_step_with_no_words_of_its_own_is_empty_not_own():
    raw = _module("<mainProcedure><proceduralStep><proceduralStep><para>inner words</para>"
                  "</proceduralStep></proceduralStep></mainProcedure>")
    zero = {"own": 0, "mistyped": 0, "folded": 0, "lost": 0, "empty": 0}
    assert measure(raw)["step"] == {**zero, "own": 1, "empty": 1}


def test_a_step_holding_only_a_sub_step_is_empty_not_lost():
    raw = _module("<mainProcedure><proceduralStep><proceduralStep><para>inner words</para>"
                  "</proceduralStep></proceduralStep></mainProcedure>")
    step = measure(raw)["step"]
    assert set(step) == {"own", "mistyped", "folded", "lost", "empty"}
    assert step["empty"] == 1
    assert step["lost"] == 0


def test_a_piece_with_one_block_kept_and_one_not_is_not_kept():
    # S1 is one paragraph, so it is a node of its own. S2's second block equals
    # S1's text but its first is only inside S2's own node text: folded. The
    # close step is outside what the builder reads, so its first block is
    # nowhere and only the second is found: lost.
    raw = _module("<mainProcedure><proceduralStep><para>shared</para></proceduralStep>"
                  "<proceduralStep><para>gamma</para><para>shared</para></proceduralStep>"
                  "</mainProcedure><closeRqmts><closeStep><para>delta</para>"
                  "<para>shared</para></closeStep></closeRqmts>")
    zero = {"own": 0, "mistyped": 0, "folded": 0, "lost": 0, "empty": 0}
    assert measure(raw)["step"] == {**zero, "own": 1, "folded": 1, "lost": 1}


# ----------------------------------------------------------------- report

def test_the_report_tool_prints_counts_and_no_file_name_or_text():
    run = subprocess.run([sys.executable, str(REPO / "tools" / "xml_structure_report.py"),
                          *map(str, XMLS)], capture_output=True, text=True, cwd=REPO,
                         timeout=300)
    assert run.returncode == 0
    out = run.stdout
    assert "files: 4, refused: 1" in out
    for path in XMLS:
        assert path.stem not in out
        assert path.name not in out
    low = out.lower()
    for word in ("pump", "seal", "casing"):
        assert word not in low


def _report(paths) -> tuple[list[str], list[dict]]:
    """Run the report tool; return its header and its total rows by column.

    The header is found by content, not taken as stdout's first line: an
    import on the way to the tool can print first (a machine without
    Tesseract gets two warning lines on stdout from `utils/extraction.py`)."""
    run = subprocess.run([sys.executable, str(REPO / "tools" / "xml_structure_report.py"),
                          *map(str, paths)], capture_output=True, text=True, cwd=REPO,
                         timeout=300)
    assert run.returncode == 0
    lines = run.stdout.splitlines()
    at = [i for i, line in enumerate(lines) if line.split()[:3] == ["file", "kind", "held"]]
    assert len(at) == 1
    header = lines[at[0]].split()
    totals = []
    for line in lines[at[0] + 1:]:
        if line.startswith("total"):
            cells = line.split()
            assert len(cells) == len(header)
            totals.append({"kind": cells[1], **{k: int(v) for k, v in zip(header[2:], cells[2:])}})
    return header, totals


def _adds_up(row: dict) -> bool:
    return row["held"] == sum(row[k] for k in OUTCOMES)


def test_the_report_prints_a_column_for_every_outcome_and_held_adds_up():
    # held is the sum over OUTCOMES: a column left out of the print would make
    # a printed row that does not add up, and its pieces would vanish.
    header, totals = _report(XMLS)
    assert header[3:] == list(OUTCOMES)
    assert totals
    assert [row["kind"] for row in totals if not _adds_up(row)] == []


def test_the_report_counts_an_empty_piece_in_its_total_and_in_held(tmp_path):
    # No SYNTH file has an empty piece, so the test above cannot see a total
    # that drops the empties, or a held that leaves them out (rev-a, X3 and X4
    # on #299). This module's outer step holds only a sub-step.
    path = tmp_path / "empty-piece.xml"
    path.write_bytes(_module("<mainProcedure><proceduralStep><proceduralStep><para>inner "
                             "words</para></proceduralStep></proceduralStep></mainProcedure>"))
    header, totals = _report([path])
    step = [row for row in totals if row["kind"] == "step"]
    assert len(step) == 1
    assert step[0]["empty"] == 1
    assert _adds_up(step[0])


# ------------------------------------------------------------ not wired in

def test_nothing_in_the_package_imports_the_extractor():
    skip = {REPO / "doc_tools" / "utils" / "xml_structure.py",
            REPO / "doc_tools" / "utils" / "xml_structure_measure.py"}
    files = [p for p in (REPO / "doc_tools").rglob("*.py") if p not in skip]
    assert files
    assert [str(p) for p in files if "xml_structure" in p.read_text(encoding="utf-8",
                                                                   errors="replace")] == []


# ------------------------------------------------ extractor guards, not_read

def test_two_readers_that_count_different_elements_refuse_the_file():
    # An internal entity whose replacement text holds an element: expat expands
    # it and lxml, told not to resolve entities, does not.
    raw = (b'<!DOCTYPE dmodule [<!ENTITY e "<proceduralStep><para>x</para></proceduralStep>">]>\n'
           b"<dmodule>\n<procedure>\n<mainProcedure>&e;<proceduralStep><para>y</para>"
           b"</proceduralStep></mainProcedure>\n</procedure>\n</dmodule>\n")
    with pytest.raises(XmlStructureError) as info:
        extract_xml_structure(raw, DOC)
    assert str(info.value) == "the two readers disagree on the number of elements"


def test_not_read_counts_the_fault_isolation_steps_and_not_the_steps():
    raw = _wrap("<proceduralStep><para>s</para></proceduralStep>"
                "<isolationStep><para>q</para></isolationStep>"
                "<isolationProcedureEnd><para>e</para></isolationProcedureEnd>")
    assert xs.not_read(raw) == 2
    assert source_counts(raw)["step"] == 1
    assert xs.not_read(_wrap("<proceduralStep><para>s</para></proceduralStep>")) == 0

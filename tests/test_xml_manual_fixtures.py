"""Self-check of the XML manual fixtures (``tests/fixtures/xml_manuals``).

Each fixture's ``.expected.json`` was written by hand from reading the file.
These tests recount the file with a reader of their own and hold every number
and every piece in the expected file to it, so a fixture cannot drift from its
counts. The last test runs the stage-1 extractor (``xml_structure``) on the
S1000D fixtures and holds it to the same pieces.

The checks are the manuals plan's conservation checks, stated on the fixture:

* the step elements are the listed steps, none missing and none extra, at the
  depth and number the file gives them;
* the warning, caution and note elements are the listed warnings, by type and
  by what holds them (a step, a procedure, or the module);
* every listed text is found in the element it cites, and the words of each
  procedure, and of each warning outside every procedure, are exactly the words
  of the pieces inside it.

All fixture text is invented.
"""

from __future__ import annotations

import hashlib
import json
import re
import xml.parsers.expat
from collections import Counter
from pathlib import Path

import pytest
from lxml import etree

FIXTURES = Path(__file__).parent / "fixtures" / "xml_manuals"
EXPECTED = sorted(FIXTURES.glob("*.expected.json"))
_WS = re.compile(r"\s+")
# The element names are pinned here, not read from the expected file: a hand
# reading that left an element out would otherwise recount the file with the
# same short list and agree with itself.
WARNING_ELEMENTS = ("warning", "caution", "note")
STEP_ELEMENTS = {
    "s1000d": ("proceduralStep", "closeStep"),
    # UNRULED: no 40051 rule names its step elements (see that fixture's rulings).
    "mil-std-40051": ("step1", "step2", "step3", "step4"),
}


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _squeeze(value: str) -> str:
    return _WS.sub("", value)


def _name(el) -> str:
    return etree.QName(el).localname


def _all_text(el) -> str:
    """Every word under ``el`` in file order; comments and instructions left out."""
    out = [el.text or ""]
    for child in el:
        if isinstance(child.tag, str):
            out.append(_all_text(child))
        out.append(child.tail or "")
    return "".join(out)


class Reading:
    """The file, read by this module alone."""

    def __init__(self, exp: dict):
        self.exp = exp
        self.raw = (FIXTURES / exp["xml"]).read_bytes()
        parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
        self.root = etree.fromstring(self.raw, parser)
        self.elements = [el for el in self.root.iter() if isinstance(el.tag, str)]
        spans: list[list[int]] = []
        open_: list[int] = []
        reader = xml.parsers.expat.ParserCreate()

        def start(_n, _a):
            open_.append(len(spans))
            spans.append([reader.CurrentLineNumber, 0])

        def end(_n):
            spans[open_.pop()][1] = reader.CurrentLineNumber

        reader.StartElementHandler = start
        reader.EndElementHandler = end
        reader.Parse(self.raw, True)
        assert len(spans) == len(self.elements)
        self.span = {id(el): tuple(s) for el, s in zip(self.elements, spans)}
        self.step_names = set(STEP_ELEMENTS[exp["format"]])
        self.warning_names = set(WARNING_ELEMENTS)
        self.steps = [el for el in self.elements if _name(el) in self.step_names]
        self.warnings = [el for el in self.elements if _name(el) in self.warning_names]
        tops = [el for el in self.steps if self.step_above(el) is None]
        self.procedures = []
        for el in tops:
            holder = el.getparent()
            if not any(holder is p for p in self.procedures):
                self.procedures.append(holder)

    def step_above(self, el):
        return next((up for up in el.iterancestors() if _name(up) in self.step_names), None)

    def procedure_above(self, el):
        return next((up for up in el.iterancestors()
                     if any(up is p for p in self.procedures)), None)

    def procedure_number(self, holder) -> int:
        return next(n for n, p in enumerate(self.procedures, 1) if p is holder)

    def number(self, step) -> list[int]:
        path = []
        el = step
        while el is not None and _name(el) in self.step_names:
            beside = [c for c in el.getparent() if isinstance(c.tag, str)
                      and _name(c) in self.step_names]
            path.insert(0, next(n for n, c in enumerate(beside, 1) if c is el))
            el = self.step_above(el)
        return path

    def procedure_of_step(self, step) -> int:
        top = step
        while self.step_above(top) is not None:
            top = self.step_above(top)
        return self.procedure_number(top.getparent())

    def held_by(self, warning) -> dict:
        step = self.step_above(warning)
        if step is not None:
            return {"procedure": self.procedure_of_step(step), "step": self.number(step)}
        holder = self.procedure_above(warning)
        if holder is not None:
            return {"procedure": self.procedure_number(holder)}
        return {}

    def lines(self, el) -> list[int]:
        return list(self.span[id(el)])

    def title(self) -> str:
        for el in self.elements:
            if _name(el) == "dmTitle":
                return " - ".join(_WS.sub(" ", _all_text(c)).strip() for c in el
                                  if isinstance(c.tag, str))
        found = self.root.find("wpidinfo/title")
        return _WS.sub(" ", _all_text(found)).strip() if found is not None else ""


@pytest.fixture(scope="module", params=EXPECTED, ids=lambda p: p.name[:2])
def reading(request) -> Reading:
    return Reading(_load(request.param))


# ------------------------------------------------------------ the inventory

def test_three_fixtures_each_with_its_expected_file():
    xmls = sorted(p.name[: -len(".xml")] for p in FIXTURES.glob("*.xml"))
    assert xmls == sorted(p.name[: -len(".expected.json")] for p in EXPECTED)
    assert len(xmls) == 3
    formats = sorted(_load(p)["format"] for p in EXPECTED)
    assert formats == ["mil-std-40051", "s1000d", "s1000d"]


def test_the_expected_file_names_the_bytes_it_was_read_from(reading):
    assert hashlib.sha256(reading.raw).hexdigest() == reading.exp["xml_sha256"]
    assert b"\r" not in reading.raw


# --------------------------------------------------------------- the counts

def test_the_element_names_are_the_pinned_ones(reading):
    assert reading.exp["elements"] == {"step": list(STEP_ELEMENTS[reading.exp["format"]]),
                                       "warning": list(WARNING_ELEMENTS)}


def test_the_s1000d_names_are_the_stage_1_extractors():
    from doc_tools.utils import xml_structure

    assert STEP_ELEMENTS["s1000d"] == xml_structure.STEP_ELEMENTS
    assert WARNING_ELEMENTS == xml_structure.WARNING_ELEMENTS


def test_step_count_and_depths_are_the_files(reading):
    counts = reading.exp["counts"]
    assert counts["step"] == len(reading.steps) == len(reading.exp["steps"])
    depths = Counter(str(len(reading.number(el))) for el in reading.steps)
    assert counts["step_by_depth"] == dict(sorted(depths.items()))


def test_a_40051_step_element_names_its_depth(reading):
    if reading.exp["format"] != "mil-std-40051":
        pytest.skip("S1000D names every depth the same")
    for el in reading.steps:
        assert _name(el) == f"step{len(reading.number(el))}"


def test_warning_counts_by_type_and_by_holder_are_the_files(reading):
    counts = reading.exp["counts"]
    by_type = Counter(_name(el) for el in reading.warnings)
    for name in reading.exp["elements"]["warning"]:
        assert counts[name] == by_type.get(name, 0)
    attached = {kind: {name: 0 for name in reading.exp["elements"]["warning"]}
                for kind in ("step", "procedure", "section")}
    for el in reading.warnings:
        held = reading.held_by(el)
        kind = "step" if "step" in held else "procedure" if held else "section"
        attached[kind][_name(el)] += 1
    assert counts["attached"] == attached
    assert len(reading.exp["warnings"]) == len(reading.warnings)


def test_piece_counts_follow_from_the_file(reading):
    assert reading.exp["counts"]["pieces"] == {
        "section": 1,
        "procedure": len(reading.procedures),
        "step": len(reading.steps),
        "warning": len(reading.warnings),
    }
    assert len(reading.exp["procedures"]) == len(reading.procedures)


# --------------------------------------------------------------- the pieces

def test_each_step_cites_its_own_element_in_file_order(reading):
    for el, want in zip(reading.steps, reading.exp["steps"], strict=True):
        assert want["lines"] == reading.lines(el)
        assert want["element"] == _name(el)
        assert want["number"] == reading.number(el)
        assert want["procedure"] == reading.procedure_of_step(el)


def test_each_warning_cites_its_own_element_in_file_order(reading):
    for el, want in zip(reading.warnings, reading.exp["warnings"], strict=True):
        assert want["lines"] == reading.lines(el)
        assert want["type"] == _name(el)
        assert want["held_by"] == reading.held_by(el)


def test_each_procedure_cites_its_holder(reading):
    for el, want in zip(reading.procedures, reading.exp["procedures"], strict=True):
        assert want["lines"] == reading.lines(el)
        assert want["element"] == _name(el)


def test_the_module_title(reading):
    assert reading.exp["title"] == reading.title() != ""


def _pieces_and_elements(reading):
    exp = reading.exp
    return ([(el, w["text"]) for el, w in zip(reading.procedures, exp["procedures"])]
            + [(el, s["text"]) for el, s in zip(reading.steps, exp["steps"])]
            + [(el, w["text"]) for el, w in zip(reading.warnings, exp["warnings"])])


def _has_own_words(el) -> bool:
    return bool((el.text or "").strip()) or any((c.tail or "").strip() for c in el)


def _nearest_piece(el, pieces):
    return next((up for up in (el, *el.iterancestors()) if id(up) in pieces), None)


def test_every_text_is_clean_and_found_in_the_element_it_cites(reading):
    pairs = _pieces_and_elements(reading)
    pieces = {id(el) for el, _ in pairs}
    for el, text in pairs:
        words = _squeeze(_all_text(el))
        # A block is the words of one element that holds words of its own (a
        # paragraph or a title), so two paragraphs run together are refused.
        # It belongs to the piece nearest above it, so a step cannot claim
        # the words of a sub-step or of a warning it holds.
        blocks = {_WS.sub(" ", _all_text(b)).strip() for b in el.iter()
                  if isinstance(b.tag, str) and _has_own_words(b)
                  and _nearest_piece(b, pieces) is el}
        for block in text.split("\n") if text else []:
            assert block == block.strip() and "  " not in block and block
            assert _squeeze(block) in words
            assert block in blocks


def test_the_words_of_each_outermost_element_are_the_words_of_its_pieces(reading):
    pairs = _pieces_and_elements(reading)
    tops = list(reading.procedures) + [el for el in reading.warnings
                                       if reading.procedure_above(el) is None]
    assert tops
    for top in tops:
        inside = [text for el, text in pairs
                  if el is top or any(up is top for up in el.iterancestors())]
        assert Counter(_squeeze(_all_text(top))) == Counter(_squeeze("".join(inside)))


def test_rulings_name_a_status_and_a_basis(reading):
    for row in reading.exp["rulings"]:
        assert set(row) == {"case", "status", "basis"}
        assert row["status"] in ("RULED", "UNRULED")
        if row["status"] == "RULED":
            assert "manuals-structure.md" in row["basis"]


# ------------------------------------------------- against the stage-1 code

@pytest.mark.parametrize("path", [p for p in EXPECTED if _load(p)["format"] == "s1000d"],
                         ids=lambda p: p.name[:2])
def test_the_stage_1_extractor_finds_exactly_these_pieces(path):
    from doc_tools.utils.xml_structure import extract_xml_structure

    exp = _load(path)
    pieces = extract_xml_structure((FIXTURES / exp["xml"]).read_bytes(), "fixture")
    assert Counter(p.kind for p in pieces) == Counter(exp["counts"]["pieces"])
    ids = {p.piece_id: p for p in pieces}
    procs = [p for p in pieces if p.kind == "procedure"]
    number = {p.piece_id: n for n, p in enumerate(procs, 1)}

    def procedure_of(p):
        while p.kind != "procedure":
            p = ids[p.parent_id]
        return number[p.piece_id]

    def held_by(p):
        parent = ids[p.parent_id]
        if parent.kind == "section":
            return {}
        if parent.kind == "procedure":
            return {"procedure": number[parent.piece_id]}
        return {"procedure": procedure_of(parent), "step": parent.attrs["number"]}

    assert pieces[0].kind == "section" and pieces[0].text == exp["title"]
    assert [{"lines": [p.first_line, p.last_line], "element": p.attrs["element"],
             "text": p.text} for p in procs] == exp["procedures"]
    assert [{"procedure": procedure_of(p), "number": p.attrs["number"],
             "lines": [p.first_line, p.last_line], "element": p.attrs["element"],
             "text": p.text} for p in pieces if p.kind == "step"] == exp["steps"]
    assert [{"type": p.attrs["type"], "lines": [p.first_line, p.last_line],
             "held_by": held_by(p), "text": p.text}
            for p in pieces if p.kind == "warning"] == exp["warnings"]

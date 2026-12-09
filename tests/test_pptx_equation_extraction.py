"""A text box holding an equation must not be dropped, and the equation must
arrive in both forms.

MEASURED 2026-12-08, before the fix, on the deck these tests build:

    Title            'Energy Relations'
    NarrativeText    'The mass-energy relation is:'
    NarrativeText    'Given  for a body at rest.'      <- equation gone
    Title            'E = mc2 and H2O'                 <- flattened
    Title            'Plain control sentence.'

The math-only paragraph produced no element at all. Three defects, where the
dispatch described two: the drop, the mangled sentence, and the flattening.

The decks here are SYNTHETIC and built at run time. No real deck is reachable
from any lane, and a census of real decks is owed separately. When tr's real
fixtures arrive they are added as committed files and asserted the same way;
every assertion below is written against a path for that reason.

No model calls anywhere in this module.
"""
import hashlib
from pathlib import Path

import pytest
from pptx import Presentation
from pptx.oxml import parse_xml
from pptx.util import Inches

from doc_tools.utils.extraction import extract_text_and_metadata
from doc_tools.utils.pptx_equations import (
    ALTERNATE_CONTENT,
    MC_FALLBACK,
    OMATH,
    deck_needs_normalizing,
    normalize_paragraph_equations,
    normalize_pptx_math,
    omml_plain_text,
    omml_to_latex,
    promote_alternate_content,
)

A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
M = 'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'
A14 = 'xmlns:a14="http://schemas.microsoft.com/office/drawing/2010/main"'
MC = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'

# E = mc^2 as OMML: two plain runs, then a superscript group.
OMATH_BODY = (
    "<m:oMath %s>"
    "<m:r><m:t>E</m:t></m:r>"
    "<m:r><m:t>=</m:t></m:r>"
    "<m:sSup>"
    "<m:e><m:r><m:t>mc</m:t></m:r></m:e>"
    "<m:sup><m:r><m:t>2</m:t></m:r></m:sup>"
    "</m:sSup>"
    "</m:oMath>"
) % M

# How a display equation usually sits in a paragraph: a bare a14:m wrapper.
BARE_MATH = (
    "<a14:m %s><m:oMathPara %s>%s</m:oMathPara></a14:m>"
) % (A14, M, OMATH_BODY)

# The AlternateContent form, whose Fallback older consumers are meant to read.
ALT_MATH = (
    "<mc:AlternateContent %s>"
    '<mc:Choice %s Requires="a14"><a14:m>'
    "<m:oMathPara %s>%s</m:oMathPara>"
    "</a14:m></mc:Choice>"
    "<mc:Fallback><a:r %s><a:t>E=mc2</a:t></a:r></mc:Fallback>"
    "</mc:AlternateContent>"
) % (MC, A14, M, OMATH_BODY, A)

LATEX = "$E={mc}^{2}$"
# Written as escapes to keep this file ASCII: U+00B2 and U+2082.
SUPER_TWO = "\u00b2"
SUB_TWO = "\u2082"
SUPER_THREE = "\u00b3"


def _box(slide, left, top, width, height):
    return slide.shapes.add_textbox(
        Inches(left), Inches(top), Inches(width), Inches(height)
    )


def _build_deck(path):
    """A deck carrying one of each case, plus a plain control."""
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.title.text = "Energy Relations"

    # A sentence, then a MATH-ONLY paragraph. Before the fix the paragraph
    # produced nothing; a box whose paragraphs are ALL math-only lost
    # everything, which is the reported "text box dropped" case.
    box = _box(slide, 0.5, 1.8, 4.0, 1.5)
    frame = box.text_frame
    frame.text = "The mass-energy relation is:"
    frame.add_paragraph()._p.append(parse_xml(BARE_MATH))

    # ONE paragraph: text, inline math, text.
    paragraph = _box(slide, 5.0, 1.8, 4.0, 1.5).text_frame.paragraphs[0]
    paragraph.add_run().text = "Given "
    paragraph._p.append(parse_xml(ALT_MATH))
    paragraph.add_run().text = " for a body at rest."

    # Typed raised and lowered runs, no equation object at all.
    paragraph = _box(slide, 0.5, 3.5, 4.5, 1.2).text_frame.paragraphs[0]
    for text, baseline in (
        ("E = mc", None),
        ("2", 30000),
        (" and H", None),
        ("2", -25000),
        ("O", None),
    ):
        run = paragraph.add_run()
        run.text = text
        if baseline is not None:
            run.font._rPr.set("baseline", str(baseline))

    _box(slide, 5.0, 3.5, 4.0, 1.0).text_frame.text = "Plain control sentence."

    presentation.save(str(path))
    return str(path)


@pytest.fixture
def deck(tmp_path):
    return _build_deck(tmp_path / "equations.pptx")


@pytest.fixture
def extracted(deck):
    equations = []
    elements = extract_text_and_metadata(deck, equations_out=equations)
    return [element.get("text") for element in elements], equations


def test_a_math_only_paragraph_is_no_longer_dropped(extracted):
    texts, _ = extracted
    assert LATEX in texts
    # The sentence above it is still its own element: the paragraph was
    # repaired, not merged into its neighbour.
    assert "The mass-energy relation is:" in texts


def test_an_inline_equation_stays_in_its_own_place_in_the_sentence(extracted):
    texts, _ = extracted
    assert "Given %s for a body at rest." % LATEX in texts
    # The mangled form, two spaces where the equation was, is gone.
    assert "Given  for a body at rest." not in texts


def test_typed_superscripts_and_subscripts_survive(extracted):
    texts, _ = extracted
    assert "E = mc%s and H%sO" % (SUPER_TWO, SUB_TWO) in texts
    assert "E = mc2 and H2O" not in texts


def test_a_plain_paragraph_is_untouched(extracted):
    texts, _ = extracted
    assert "Plain control sentence." in texts


def test_both_forms_are_carried(extracted):
    _, equations = extracted
    assert len(equations) == 2
    for record in equations:
        # The original, kept as it is, for an export that writes a real
        # editable equation.
        assert record["omml"].startswith("<m:oMath")
        assert "<m:sSup>" in record["omml"]
        # And LaTeX alongside it.
        assert record["latex"] == LATEX
        assert record["converted"] is True
        assert record["text"] == "E=mc2"
        assert record["slide"] == 1
        assert record["display"] is True


def test_the_source_deck_is_never_modified(deck):
    before = hashlib.sha256(open(deck, "rb").read()).hexdigest()
    extract_text_and_metadata(deck)
    after = hashlib.sha256(open(deck, "rb").read()).hexdigest()
    assert before == after


def test_a_deck_with_nothing_to_lose_is_not_copied(tmp_path):
    path = tmp_path / "plain.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.title.text = "No equations here"
    presentation.save(str(path))

    assert deck_needs_normalizing(str(path)) is False

    equations = []
    texts = [
        element.get("text")
        for element in extract_text_and_metadata(str(path), equations_out=equations)
    ]
    assert texts == ["No equations here"]
    assert equations == []


def test_a_deck_with_an_equation_is_recognised(deck):
    assert deck_needs_normalizing(deck) is True


def test_the_recorded_filename_is_the_original_not_the_copy(deck):
    elements = extract_text_and_metadata(deck)
    for element in elements:
        metadata = element.get("metadata", {})
        assert metadata.get("filename") == "equations.pptx"
        # A temporary working directory must never reach the manifest, which
        # derives extraction_metadata from element metadata.
        assert "doc_tools_pptx_" not in (metadata.get("file_directory") or "")


def test_content_survives_without_the_converter(deck, tmp_path, monkeypatch):
    """Conversion must never decide whether content survives.

    With the converter returning nothing, the equation's own characters are
    inserted instead. The paragraph still stops being dropped.
    """
    import doc_tools.utils.pptx_equations as module

    monkeypatch.setattr(module, "omml_to_latex", lambda element: "")
    records = normalize_pptx_math(deck, str(tmp_path / "fallback.pptx"))

    assert len(records) == 2
    for record in records:
        assert record["latex"] == ""
        assert record["converted"] is False
        assert record["inserted"] == "E=mc2"
        # The original is still carried: it does not depend on the converter.
        assert record["omml"].startswith("<m:oMath")

    texts = [
        element.get("text")
        for element in extract_text_and_metadata(str(tmp_path / "fallback.pptx"))
    ]
    assert "E=mc2" in texts
    assert "Given E=mc2 for a body at rest." in texts


def test_the_wrapper_node_converts_to_nothing(deck):
    """A measured trap, kept as a test because it fails SILENTLY.

    Handed the ``a14:m`` wrapper instead of the ``m:oMath`` node, the converter
    returns an empty string and raises nothing. If this ever starts returning
    LaTeX the module can be simplified; until then, the root node choice in
    ``normalize_paragraph_equations`` is load-bearing.
    """
    from lxml import etree

    wrapper = etree.fromstring(BARE_MATH.encode("utf-8"))
    assert omml_to_latex(wrapper) == ""

    omath = wrapper.find(
        ".//{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath"
    )
    assert omml_to_latex(omath) == LATEX


def test_an_empty_equation_is_a_miss_not_a_dollar_sign():
    """The converter returns '$$' for an equation with no content."""
    from lxml import etree

    empty = etree.fromstring(
        ('<m:oMath %s><m:r><m:t></m:t></m:r></m:oMath>' % M).encode("utf-8")
    )
    assert omml_to_latex(empty) == ""
    assert omml_plain_text(empty) == ""


def test_an_equation_in_a_table_cell_is_found(tmp_path):
    path = tmp_path / "table.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.title.text = "Table deck"
    table = slide.shapes.add_table(
        1, 1, Inches(0.5), Inches(2.0), Inches(4.0), Inches(0.8)
    ).table
    cell_paragraph = table.cell(0, 0).text_frame.paragraphs[0]
    cell_paragraph._p.append(parse_xml(BARE_MATH))
    presentation.save(str(path))

    records = normalize_pptx_math(str(path), str(tmp_path / "table-out.pptx"))
    assert len(records) == 1
    assert records[0]["latex"] == LATEX


def test_normalizing_an_already_normalized_deck_changes_nothing(deck, tmp_path):
    """Measured: before this was guarded, a second pass produced 'E=mc2E=mc2'
    and 'x^{^{max}}'. Extraction always starts from an untouched source, so
    this is a guard on the function, not on the pipeline."""
    once = str(tmp_path / "once.pptx")
    twice = str(tmp_path / "twice.pptx")
    normalize_pptx_math(deck, once)
    normalize_pptx_math(once, twice)

    first = [element.get("text") for element in extract_text_and_metadata(once)]
    second = [element.get("text") for element in extract_text_and_metadata(twice)]
    assert first == second
    assert LATEX in first
    assert "E = mc%s and H%sO" % (SUPER_TWO, SUB_TWO) in first


def test_an_unmappable_raised_run_is_wrapped_not_flattened(tmp_path):
    """Unicode where every character maps, ``^{...}`` where it does not.

    Nothing is silently flattened and nothing is silently dropped.
    """
    path = tmp_path / "baseline.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.title.text = "Baselines"
    paragraph = _box(slide, 0.5, 2.0, 5.0, 1.0).text_frame.paragraphs[0]
    for text, baseline in (("x", None), ("max", 30000), ("y", None), ("ij", -25000)):
        run = paragraph.add_run()
        run.text = text
        if baseline is not None:
            run.font._rPr.set("baseline", str(baseline))
    presentation.save(str(path))

    out = str(tmp_path / "baseline-out.pptx")
    normalize_pptx_math(str(path), out)
    texts = [element.get("text") for element in extract_text_and_metadata(out)]
    assert "x^{max}y_{ij}" in texts


# tr's committed fixture carries the SHAPE-level wrapper, which is the form
# PowerPoint writes. It is the only case a synthetic paragraph-level deck
# cannot exercise, so these tests read it rather than rebuild it.
TR_DECK = str(
    Path(__file__).parent / "fixtures" / "formulas" / "formula-omml.pptx"
)


def test_a_shape_level_wrapper_hides_the_whole_box_from_python_pptx():
    """tr's measurement, re-measured here rather than taken on report.

    This is why unwrapping is necessary and inserting a run is not sufficient:
    the box is not a shape at all until the wrapper is gone, so nothing
    downstream can see anything inside it.
    """
    presentation = Presentation(TR_DECK)
    slide = presentation.slides[0]
    before = len(slide.shapes)

    promoted = promote_alternate_content(slide._element)

    assert promoted >= 1
    assert len(slide.shapes) > before, (
        "the wrapper hid no shape, so the fixture or python-pptx has changed"
    )


def test_a_deck_whose_equation_is_hidden_still_needs_normalizing():
    """The guard must not share the blind spot it exists to work around.

    A shape-walk here would answer False for exactly the deck that loses a
    whole text box, and the normalisation would never run.
    """
    assert deck_needs_normalizing(TR_DECK) is True


def test_the_choice_branch_is_taken_and_not_the_fallback(deck):
    """A Fallback is a degraded stand-in by design.

    On the measured fixtures it is a picture of the box with its text blanked,
    or a plain-text 'E=mc2' where the equation should be. Taking it would lose
    exactly what this module exists to keep.
    """
    texts = [element.get("text") for element in extract_text_and_metadata(deck)]
    assert "Given %s for a body at rest." % LATEX in texts
    # The Fallback's plain run, verbatim, is not what arrived.
    assert not [text for text in texts if text == "E=mc2"]


def test_the_original_travels_on_the_element_that_carries_it(deck):
    elements = extract_text_and_metadata(deck)
    carriers = [
        element
        for element in elements
        if (element.get("metadata") or {}).get("equations")
    ]
    assert carriers, "no element carried an equation record"

    for element in carriers:
        for record in element["metadata"]["equations"]:
            assert "oMath" in record["omml"]
            assert record["latex"] == LATEX
            page = element["metadata"].get("page_number")
            if page is not None:
                # The record must belong to the slide it is attached to.
                assert record["slide"] == page


# ---------------------------------------------------------------------------
# gov's two asks on #240 (2026-12-08). Both are about decks the rewrite reached
# without needing to: one that cannot be partitioned as a copy, and one with no
# equations in it at all.
# ---------------------------------------------------------------------------

# A modern slide TRANSITION, which PowerPoint also writes as
# mc:AlternateContent. No equation, no raised run: nothing the 2026-12-07
# ruling reaches.
P = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
P14 = 'xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main"'
TRANSITION_ALT = (
    "<mc:AlternateContent %s %s %s>"
    '<mc:Choice Requires="p14">'
    '<p:transition spd="slow" p14:dur="2000"><p14:vortex dir="u"/></p:transition>'
    "</mc:Choice>"
    "<mc:Fallback>"
    '<p:transition spd="slow"><p:fade/></p:transition>'
    "</mc:Fallback>"
    "</mc:AlternateContent>"
) % (MC, P, P14)


def _transition_only_deck(path):
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.title.text = "A deck with a transition and no equations"
    _box(slide, 0.5, 2.0, 5.0, 1.0).text_frame.text = "Plain control sentence."
    slide._element.append(parse_xml(TRANSITION_ALT))
    presentation.save(str(path))
    return str(path)


def test_a_transition_only_deck_is_not_rewritten(tmp_path):
    """gov ask 2: a wrapper alone is not a reason to copy the deck."""
    path = _transition_only_deck(tmp_path / "transition.pptx")

    # The wrapper really is there, or this control proves nothing.
    presentation = Presentation(path)
    slide = presentation.slides[0]
    assert next(slide._element.iter(ALTERNATE_CONTENT), None) is not None

    assert deck_needs_normalizing(path) is False

    # And if it is normalised anyway, the wrapper is left as PowerPoint wrote
    # it -- Fallback included.
    assert promote_alternate_content(slide._element) == 0
    assert next(slide._element.iter(ALTERNATE_CONTENT), None) is not None
    assert next(slide._element.iter(MC_FALLBACK), None) is not None


def test_a_wrapper_holding_an_equation_is_still_promoted(tmp_path):
    """The narrowing must not cost the case the promotion exists for."""
    path = _transition_only_deck(tmp_path / "both.pptx")
    presentation = Presentation(path)
    slide = presentation.slides[0]
    wrapped = (
        "<mc:AlternateContent %s>"
        "<mc:Choice %s %s %s Requires=\"a14\">"
        "<a14:m>%s</a14:m>"
        "</mc:Choice>"
        "</mc:AlternateContent>"
    ) % (MC, A, A14, M, OMATH_BODY)
    slide._element.append(parse_xml(wrapped))

    # One wrapper in scope, one not: only the equation's is promoted, and the
    # transition's survives beside it.
    assert promote_alternate_content(slide._element) == 1
    assert next(slide._element.iter(OMATH), None) is not None
    remaining = list(slide._element.iter(ALTERNATE_CONTENT))
    assert len(remaining) == 1
    assert next(remaining[0].iter(MC_FALLBACK), None) is not None


def test_a_copy_that_cannot_be_partitioned_falls_back_to_the_original(
    deck, monkeypatch
):
    """gov ask 1: normalisation is an improvement, never a precondition.

    The guard in `extract_text_and_metadata` covered normalisation RAISING. It
    did not cover normalisation succeeding and the COPY then failing to
    partition, which costs an extraction that worked before this feature.
    """
    from doc_tools.utils import extraction as extraction_module

    real_partition = extraction_module.partition
    calls = []

    def failing_for_the_copy(filename, **kwargs):
        calls.append((filename, dict(kwargs)))
        if filename != deck:
            raise RuntimeError("the normalised copy is unreadable")
        return real_partition(filename=filename, **kwargs)

    monkeypatch.setattr(extraction_module, "partition", failing_for_the_copy)

    # A record the caller already held: a fallback must leave the list it was
    # given exactly as it found it.
    equations = [{"caller": "had this already"}]
    texts = [
        element.get("text")
        for element in extract_text_and_metadata(deck, equations_out=equations)
    ]

    assert len(calls) == 2, "the original was not retried"
    assert calls[0][0] != deck, "the copy was not tried first"
    assert calls[1][0] == deck, "the retry did not read the original"
    # The recorded name only needed overriding because a copy was being read.
    assert "metadata_filename" in calls[0][1]
    assert "metadata_filename" not in calls[1][1]

    # The original's elements came back.
    assert "Plain control sentence." in texts
    assert "The mass-energy relation is:" in texts

    # And it extracted exactly what it extracted before the feature existed:
    # no LaTeX, and no equations reported to the caller.
    assert LATEX not in texts
    assert equations == [{"caller": "had this already"}]


def test_a_failure_with_nothing_substituted_still_raises(tmp_path, monkeypatch):
    """A plain deck takes no copy, so there is nothing to fall back to."""
    path = tmp_path / "plain.pptx"
    presentation = Presentation()
    presentation.slides.add_slide(presentation.slide_layouts[6])
    presentation.save(str(path))
    assert deck_needs_normalizing(str(path)) is False

    from doc_tools.utils import extraction as extraction_module

    calls = []

    def always_failing(filename, **kwargs):
        calls.append(filename)
        raise RuntimeError("unreadable deck")

    monkeypatch.setattr(extraction_module, "partition", always_failing)

    with pytest.raises(RuntimeError, match="unreadable deck"):
        extract_text_and_metadata(str(path))
    assert calls == [str(path)], "a failure was retried with no copy to fall back from"


# ---------------------------------------------------------------------------
# gov's round-3 asks on #240 (2026-12-08): two surviving mutants, both on the
# RAISED-RUN half of the scope widening. Every existing raised-run test either
# called the module directly or used a deck that also held an equation, so the
# oMath test answered first and the baseline test was never reached alone.
# ---------------------------------------------------------------------------


def _raised_only_deck(path):
    """No equation object anywhere. Only typed raised and lowered runs."""
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    paragraph = _box(slide, 0.5, 1.0, 8.5, 1.5).text_frame.paragraphs[0]
    for text, baseline in (
        ("Rated 25 m", None),
        ("3", 30000),          # maps to a Unicode superscript
        (" per note", None),
        ("st", 30000),         # does not map: wrapped as ^{st}
        (" at load x", None),
        ("max", -25000),       # does not map: wrapped as _{max}
    ):
        run = paragraph.add_run()
        run.text = text
        if baseline is not None:
            run.font._rPr.set("baseline", str(baseline))
    presentation.save(str(path))
    return str(path)


def test_a_deck_with_raised_runs_and_no_equation_is_normalized_end_to_end(tmp_path):
    """gov ask 1: the raised-run check must be reached on its own.

    Kills the mutant that makes `deck_needs_normalizing` ignore raised runs.
    Under it, such a deck skips normalisation entirely and `partition` reads
    the ORIGINAL, so the raised characters are flattened exactly as they were
    before this PR.
    """
    path = _raised_only_deck(tmp_path / "raised-only.pptx")

    # There is no equation in it, or this would not test what it says.
    presentation = Presentation(path)
    assert next(presentation.slides[0]._element.iter(OMATH), None) is None

    assert deck_needs_normalizing(path) is True

    equations = []
    texts = [
        element.get("text")
        for element in extract_text_and_metadata(path, equations_out=equations)
    ]
    assert equations == []

    joined = "\n".join(text or "" for text in texts)
    # Both wrapped forms, and the Unicode one.
    assert "^{st}" in joined
    assert "_{max}" in joined
    assert SUPER_THREE in joined
    # And the flattened reading this exists to prevent is gone.
    assert "notest" not in joined
    assert "25 m3" not in joined


def _shape_level_raised_wrapper_deck(path):
    """A SHAPE-level wrapper whose Choice holds a raised run and no equation.

    This is the form PowerPoint writes, and the form python-pptx cannot see at
    all: `slide.shapes` never yields the box.
    """
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    box = _box(slide, 0.5, 1.0, 8.5, 1.5)
    paragraph = box.text_frame.paragraphs[0]
    for text, baseline in (
        ("Tolerance is 10 mm", None),
        ("2", 30000),
        (" per note", None),
        ("st", 30000),
    ):
        run = paragraph.add_run()
        run.text = text
        if baseline is not None:
            run.font._rPr.set("baseline", str(baseline))

    shape = box._element
    tree = shape.getparent()
    position = tree.index(shape)
    wrapper = parse_xml(
        '<mc:AlternateContent %s %s><mc:Choice Requires="a14"/>'
        "</mc:AlternateContent>" % (MC, A14)
    )
    tree.insert(position, wrapper)
    tree.remove(shape)
    wrapper[0].append(shape)

    presentation.save(str(path))
    return str(path)


def test_a_shape_level_wrapper_holding_only_a_raised_run_is_promoted(tmp_path):
    """gov ask 2: pin the widening itself.

    Kills the mutant that makes `wrapper_is_in_scope` ignore raised runs. Under
    it the wrapper stays, so python-pptx never yields the box, the fold never
    reaches the run, and the whole text box is lost -- which is the defect the
    promotion exists to close, arriving by a different door.
    """
    source = _shape_level_raised_wrapper_deck(tmp_path / "wrapped-raised.pptx")

    # The wrapper really does hide the box, or the test proves nothing.
    hidden = Presentation(source)
    assert len(hidden.slides[0].shapes) == 0, (
        "the wrapper hid no shape, so the fixture or python-pptx has changed"
    )
    assert next(hidden.slides[0]._element.iter(OMATH), None) is None

    assert deck_needs_normalizing(source) is True

    destination = str(tmp_path / "wrapped-raised-normalized.pptx")
    records = normalize_pptx_math(source, destination)
    assert records == [], "no equation is in this deck"

    copy = Presentation(destination)
    shapes = copy.slides[0].shapes
    assert len(shapes) == 1, "the box did not come back, so it was not promoted"
    text = "".join(
        run.text
        for shape in shapes
        if shape.has_text_frame
        for paragraph in shape.text_frame.paragraphs
        for run in paragraph.runs
    )
    assert SUPER_TWO in text
    assert "^{st}" in text
    assert "notest" not in text

    # The wrapper is gone from the copy, and the source is untouched.
    assert next(copy.slides[0]._element.iter(ALTERNATE_CONTENT), None) is None
    assert len(Presentation(source).slides[0].shapes) == 0


def test_a_nested_equation_is_one_equation_not_two(tmp_path):
    """gov's E9 note: the nested-oMath rule had no fixture. It has one now.

    A nested `m:oMath` is part of its parent equation. Counting it separately
    would report two equations for one, and insert a second run for the inner
    fragment beside the whole.
    """
    nested = (
        "<a14:m %s><m:oMathPara %s><m:oMath>"
        "<m:r><m:t>a</m:t></m:r>"
        "<m:d><m:e><m:oMath><m:r><m:t>b</m:t></m:r></m:oMath></m:e></m:d>"
        "</m:oMath></m:oMathPara></a14:m>"
    ) % (A14, M)

    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    paragraph = _box(slide, 0.5, 1.0, 6.0, 1.2).text_frame.paragraphs[0]
    paragraph.add_run().text = "Given "
    paragraph._p.append(parse_xml(nested))

    # Two oMath elements are present; exactly one is an equation.
    assert len(list(paragraph._p.iter(OMATH))) == 2
    records = normalize_paragraph_equations(paragraph._p)
    assert len(records) == 1, "the nested oMath was counted as its own equation"

    # The one record covers both fragments, inner included.
    assert "a" in records[0]["text"]
    assert "b" in records[0]["text"]

    # And exactly one run was inserted, not two.
    inserted = [run.text for run in paragraph.runs]
    assert inserted.count(records[0]["inserted"]) == 1

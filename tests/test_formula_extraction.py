"""Native equations and typed formulas through the ingest's text extraction.

Fixture: tests/fixtures/formulas/formula-omml.pptx, built by make_formula_deck.py
(synthetic test material). The architect's 12-07 ruling: a text box holding an
equation is never dropped; each native equation travels in both forms (the
original OMML, and LaTeX); raised and lowered characters in typed text are kept.

The six cases tr handed over were ``xfail(strict=True, raises=AssertionError)``.
**All six turned green on 2026-12-08** and the marks are removed, which is what
the strict mark was for: an XPASS fails the suite, so the fix cannot quietly
leave an expectation stale. They are ordinary tests now, and a regression in
any of them fails the suite.

Where the two forms land (element text or metadata) was the implementer's
choice: the tests look at every string in the element dicts. The LaTeX is in
the element text; the original OMML is in ``metadata.equations`` on the element
that carries it, and in the manifest's ``equations.json``.
"""
import re
from pathlib import Path

import pytest

from doc_tools.utils.extraction import extract_text_and_metadata

DECK = Path(__file__).parent / "fixtures" / "formulas" / "formula-omml.pptx"


@pytest.fixture(scope="module")
def elements():
    if not DECK.is_file():  # deliberately not an AssertionError
        raise FileNotFoundError(f"fixture missing: {DECK}; build it with make_formula_deck.py")
    return extract_text_and_metadata(str(DECK))


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _strings(v)


def page(elements, n):
    return [e for e in elements if (e.get("metadata") or {}).get("page_number") == n]


def text_of(elements, n):
    return " ".join(e.get("text") or "" for e in page(elements, n))


def everything_on(elements, n):
    return list(_strings(page(elements, n)))


def tex(s):
    """Fold the spellings a converter may choose: spaces, and braces around one character."""
    s = re.sub(r"\s+", "", s)
    return re.sub(r"\{(\\?\w)\}", r"\1", s)


def test_control_sentences_survive(elements):
    assert "Slide one control sentence." in text_of(elements, 1)
    assert "Slide two control sentence." in text_of(elements, 2)


def test_paragraph_level_label_survives_today(elements):
    assert "Average speed:" in text_of(elements, 2)


def test_text_box_holding_an_equation_is_not_dropped(elements):
    assert "Mass-energy relation:" in text_of(elements, 1)


@pytest.mark.parametrize("slide,want", [(1, "E=mc^2"), (2, r"v=\fracdt")])
def test_native_equation_arrives_as_latex(elements, slide, want):
    assert any(want in tex(s) for s in everything_on(elements, slide)), want


@pytest.mark.parametrize("slide", [1, 2])
def test_native_equation_keeps_its_original_omml(elements, slide):
    assert any("oMath" in s for s in everything_on(elements, slide))


def test_typed_exponent_and_subscript_are_kept(elements):
    t = text_of(elements, 3)
    assert "mc2" not in t and "H2O" not in t, t
    folded = tex(t)
    assert "mc^2" in folded or "mc²" in t, t
    assert "H_2O" in folded or "H₂O" in t, t

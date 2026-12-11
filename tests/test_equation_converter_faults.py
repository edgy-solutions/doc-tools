"""Equation-converter faults, from made-up OMML only.

Lane tr hands these to 7f, on the architect's order of 2026-12-10. The
architect accepted the converter as it stands for most constructs (68 of 76
probed came out right) and named two faults to fix *because they are silent*,
plus the unescaped TeX characters as fixtures:

1. An element the converter does not recognise is dropped without a word, and
   the shortened LaTeX is recorded as a complete conversion. The plain-text
   fallback, which still holds the content, is never reached.
2. An underbrace comes out as ``\\overbrace``: when the element sets no
   character at all (ECMA-376's defaults are U+23DF and ``pos=bot``) and when
   it sets U+23DF explicitly. ``omml2latex`` 0.1.3 maps the character to LaTeX
   before comparing it with its own under/over sets, so the comparison never
   matches and only an explicit ``pos`` decides.
3. TeX's special characters inside a run pass through unescaped, except ``%``.

The OMML is kept beside the LaTeX (ruled 2026-12-08), so nothing is lost from
storage; what is wrong is the LaTeX people see. Each fault case is
``xfail(strict=True, raises=AssertionError)``, so a fix turns it into an
XPASS failure and the mark has to come off. The controls pass today and must
still pass after the fix: they pin what a fix must not break (an empty
unknown element loses nothing; ``pos=bot`` already gives an underbrace; ``&``
inside an equation array is an alignment point and must stay bare; ``%`` is
already escaped).

These assert the outcome, not the mechanism. Whether the fix lives in the
wrapper (``doc_tools/utils/pptx_equations.py``) or upstream is 7f's call.
"""
import re

import pytest
from lxml import etree

from doc_tools.utils.pptx_equations import equation_record

NS = (
    'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
)

FAULT = pytest.mark.xfail(strict=True, raises=AssertionError)


def _r(text):
    return '<m:r><m:t xml:space="preserve">%s</m:t></m:r>' % text


def _record(inner):
    return equation_record(etree.fromstring("<m:oMath %s>%s</m:oMath>" % (NS, inner)))


def _body(latex):
    """The LaTeX between its math delimiters."""
    if len(latex) > 4 and latex.startswith("$$") and latex.endswith("$$"):
        return latex[2:-2]
    assert latex.startswith("$") and latex.endswith("$"), latex
    return latex[1:-1]


# --- 1. an unrecognised element must not be dropped in silence ---------------

UNKNOWN = {
    # a tag outside the 20 math elements the converter dispatches on
    "unknown_tag": (_r("a+") + "<m:zzFuture>%s</m:zzFuture>" % _r("b"), "b"),
    # markup compatibility: how Office ships an element older readers lack
    "alternate_content": (
        _r("a+")
        + '<mc:AlternateContent><mc:Choice Requires="zz">%s</mc:Choice>'
        "<mc:Fallback>%s</mc:Fallback></mc:AlternateContent>" % (_r("b"), _r("b")),
        "b",
    ),
    # inside an argument: today the base vanishes and the LaTeX is {}^{2}
    "inside_an_argument": (
        "<m:sSup><m:e><m:zzFuture>%s</m:zzFuture></m:e><m:sup>%s</m:sup></m:sSup>"
        % (_r("x"), _r("2")),
        "x",
    ),
}


@FAULT
@pytest.mark.parametrize("case", sorted(UNKNOWN))
def test_an_unrecognised_element_is_not_dropped_in_silence(case):
    inner, dropped = UNKNOWN[case]
    rec = _record(inner)
    carried = dropped in _body(rec["latex"]) if rec["latex"] else False
    fell_back = (not rec["converted"]) and dropped in rec["inserted"]
    assert carried or fell_back, rec


def test_an_empty_unrecognised_element_loses_nothing_and_still_converts():
    rec = _record(_r("a+b") + "<m:zzFuture/>")
    assert rec["converted"] and _body(rec["latex"]) == "a+b", rec


# --- 2. an underbrace must come out as an underbrace -------------------------

def _group(pr):
    return "<m:groupChr>%s<m:e>%s</m:e></m:groupChr>" % (pr, _r("a+b"))


UNDER = {
    "no_properties": _group(""),
    "empty_properties": _group("<m:groupChrPr/>"),
    "explicit_U+23DF": _group('<m:groupChrPr><m:chr m:val="⏟"/></m:groupChrPr>'),
}


@FAULT
@pytest.mark.parametrize("case", sorted(UNDER))
def test_a_default_or_explicit_underbrace_is_an_underbrace(case):
    rec = _record(UNDER[case])
    assert r"\underbrace" in rec["latex"] and r"\overbrace" not in rec["latex"], rec


def test_an_underbrace_with_pos_bot_is_an_underbrace():
    rec = _record(_group('<m:groupChrPr><m:pos m:val="bot"/></m:groupChrPr>'))
    assert r"\underbrace" in rec["latex"], rec


def test_an_overbrace_is_an_overbrace():
    rec = _record(_group(
        '<m:groupChrPr><m:chr m:val="⏞"/><m:pos m:val="top"/>'
        '<m:vertJc m:val="bot"/></m:groupChrPr>'
    ))
    assert r"\overbrace" in rec["latex"], rec


# --- 3. TeX's special characters in a run must be escaped --------------------

def _unescaped(body, char):
    """True if ``char`` occurs in ``body`` other than as ``\\<char>``."""
    return char in re.sub(r"\\[^A-Za-z]", "", body)


SPECIAL = {
    "hash": ("#1", "#"),
    "ampersand": ("a&amp;b", "&"),
    "underscore": ("c_d", "_"),
    "dollar": ("$5", "$"),
    "caret": ("x^2", "^"),
    "tilde": ("a~b", "~"),
}


@FAULT
@pytest.mark.parametrize("case", sorted(SPECIAL))
def test_a_tex_special_character_in_a_run_is_escaped(case):
    text, char = SPECIAL[case]
    rec = _record(_r(text))
    assert not _unescaped(_body(rec["latex"]), char), rec


@FAULT
def test_braces_in_a_run_are_shown_not_swallowed():
    body = _body(_record(_r("{x}"))["latex"])
    assert (r"\{" in body and r"\}" in body) or (r"\lbrace" in body and r"\rbrace" in body), body


@FAULT
def test_a_backslash_in_a_run_is_shown_not_read_as_a_command():
    body = _body(_record(_r("a\\b"))["latex"])
    assert r"\backslash" in body or r"\setminus" in body, body


def test_a_percent_sign_is_already_escaped():
    body = _body(_record(_r("50%"))["latex"])
    assert r"\%" in body and not _unescaped(body, "%"), body


def test_an_ampersand_in_an_equation_array_stays_an_alignment_point():
    rec = _record("<m:eqArr><m:e>%s</m:e><m:e>%s</m:e></m:eqArr>" % (_r("x&amp;=1"), _r("y&amp;=2")))
    body = _body(rec["latex"])
    assert "x&=1" in body.replace(" ", "") and r"\&" not in body, body

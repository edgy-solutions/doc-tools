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


# Not tr's: 7f's, because the fallback is where the refusal lands. tr's packet
# names the consequence and declines to assert it -- "the plain text joins every
# m:t, so with mc:AlternateContent it reads a+bb, both the Choice and the
# Fallback. A fix that falls back to plain text should count one branch only."
#
# This is reachable in a real deck: ``promote_alternate_content`` only replaces
# a wrapper that is in the 2026-12-07 ruling's scope, and a wrapper nested
# INSIDE an ``m:oMath`` holds no ``m:oMath`` of its own, so it is left exactly
# as PowerPoint wrote it and both branches are still there when the record is
# made.

def _alternate(choice, fallback):
    return (
        _r("a+")
        + '<mc:AlternateContent><mc:Choice Requires="zz">%s</mc:Choice>'
        "<mc:Fallback>%s</mc:Fallback></mc:AlternateContent>"
        % (_r(choice), _r(fallback))
    )


def test_the_plain_text_counts_one_branch_of_an_alternate_content():
    rec = _record(_alternate("b", "b"))
    assert not rec["converted"], rec
    assert rec["text"] == "a+b", rec


def test_the_plain_text_takes_the_choice_branch_not_the_fallback():
    rec = _record(_alternate("b", "degraded"))
    assert not rec["converted"], rec
    assert rec["text"] == "a+b", rec


def test_the_plain_text_falls_back_when_the_choice_is_empty():
    inner = (
        _r("a+")
        + '<mc:AlternateContent><mc:Choice Requires="zz"/>'
        "<mc:Fallback>%s</mc:Fallback></mc:AlternateContent>" % _r("b")
    )
    rec = _record(inner)
    assert not rec["converted"], rec
    assert rec["text"] == "a+b", rec


# --- 2. an underbrace must come out as an underbrace -------------------------

def _group(pr):
    return "<m:groupChr>%s<m:e>%s</m:e></m:groupChr>" % (pr, _r("a+b"))


UNDER = {
    "no_properties": _group(""),
    "empty_properties": _group("<m:groupChrPr/>"),
    "explicit_U+23DF": _group('<m:groupChrPr><m:chr m:val="⏟"/></m:groupChrPr>'),
}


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


# 7f, on gov's review of #245. tr's set probed U+23DF; the same defect was live
# on its sibling U+23DD, and a mutant that wrote pos=bot for ANY character
# survived the suite. These cover all seven group characters with pos absent,
# which is the only state where the fix decides anything, so no character can
# be fixed or broken without a test saying so.
#
# Three of these would FAIL under a blanket ECMA pos=bot default: the top
# characters are correct today only because the absent pos falls through to
# the converter's assumed top. That is why the side comes from the character.

GROUP_CHR_SIDE = {
    "U+23DF bottom brace": ("⏟", "bot"),
    "U+23DD bottom paren": ("⏝", "bot"),
    "U+23B5 bottom bracket": ("⎵", "bot"),
    "U+23DE top brace": ("⏞", "top"),
    "U+23DC top paren": ("⏜", "top"),
    "U+23B4 top bracket": ("⎴", "top"),
    "U+2322 arc": ("⌢", "top"),
}


@pytest.mark.parametrize("case", sorted(GROUP_CHR_SIDE))
def test_a_group_character_with_no_pos_takes_its_own_side(case):
    character, side = GROUP_CHR_SIDE[case]
    rec = _record(_group('<m:groupChrPr><m:chr m:val="%s"/></m:groupChrPr>' % character))
    wanted = r"\underbrace" if side == "bot" else r"\overbrace"
    unwanted = r"\overbrace" if side == "bot" else r"\underbrace"
    assert wanted in rec["latex"] and unwanted not in rec["latex"], (case, rec)


# The converter's own behaviour, pinned rather than changed. U+23B5 and U+23B4
# are the two characters parse_m_ST_Char does NOT map to LaTeX, so they are the
# only two its chr arm ever sees -- and that arm ignores pos completely. An
# explicit pos=top on a bottom bracket is therefore DISREGARDED by the
# converter, which is wrong and is not ours to fix here. Pinned so that a
# version bump which starts honouring pos shows up as a red test rather than as
# a quiet change of meaning.

@pytest.mark.parametrize("character,explicit,still", [
    ("⎵", "top", r"\underbrace"),
    ("⎴", "bot", r"\overbrace"),
])
def test_an_unmapped_group_character_ignores_an_explicit_pos(character, explicit, still):
    rec = _record(_group(
        '<m:groupChrPr><m:chr m:val="%s"/><m:pos m:val="%s"/></m:groupChrPr>'
        % (character, explicit)
    ))
    assert still in rec["latex"], rec


def test_an_unknown_group_character_is_left_as_written():
    """Not in the side map: nothing is asserted about it, so nothing is added.

    The converter falls through to its assumed top. Pinned, not fixed -- an
    arbitrary group character has no under/over meaning for us to claim.
    """
    rec = _record(_group('<m:groupChrPr><m:chr m:val="←"/></m:groupChrPr>'))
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
}

# Left unescaped ON PURPOSE by 7f's fix, so these two stay faults rather than
# becoming XPASS failures. The architect's order named `#`, `&` and `_`; the
# fix adds `$`, `{`, `}` and `\`, which break math mode or lose characters
# outright. These two do not: a bare `^` in run text renders as the
# superscript the author almost certainly meant, and neither `^` nor `~` has
# an unambiguous literal in math mode (`\sim` changes the meaning). Widening
# the set to cover them is a ruling, not a fix -- the fixtures stay here so
# that the day it is ruled, the cases are already written.
NOT_ESCAPED_BY_RULING = {
    "caret": ("x^2", "^"),
    "tilde": ("a~b", "~"),
}


@pytest.mark.parametrize("case", sorted(SPECIAL))
def test_a_tex_special_character_in_a_run_is_escaped(case):
    text, char = SPECIAL[case]
    rec = _record(_r(text))
    assert not _unescaped(_body(rec["latex"]), char), rec


@FAULT
@pytest.mark.parametrize("case", sorted(NOT_ESCAPED_BY_RULING))
def test_a_caret_or_tilde_in_a_run_is_still_bare(case):
    text, char = NOT_ESCAPED_BY_RULING[case]
    rec = _record(_r(text))
    assert not _unescaped(_body(rec["latex"]), char), rec


def test_braces_in_a_run_are_shown_not_swallowed():
    body = _body(_record(_r("{x}"))["latex"])
    assert (r"\{" in body and r"\}" in body) or (r"\lbrace" in body and r"\rbrace" in body), body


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


# --- 4. the pin, sealed (added by 7f with the fix) ---------------------------
# The refusal in `dropped_element_tags` is only as good as its list of the
# twenty elements the converter dispatches on, and that list is a copy of
# something in a pinned third-party package. A version bump that adds or
# renames an element would leave the copy stale, and a stale copy fails in the
# quiet direction: an element the converter now handles would be refused, or
# worse, one it has stopped handling would be let through and dropped again in
# silence -- which is the fault this whole file exists for. These read the
# installed parser so that a bump is a red test and not a regression.

def _parser_source():
    from pathlib import Path

    import omml2latex

    return (Path(omml2latex.__file__).parent / "_parser.py").read_text(
        encoding="utf-8"
    )


def test_the_recognised_element_set_still_matches_the_converters_dispatch():
    from doc_tools.utils.pptx_equations import _CONVERTER_ELEMENTS

    block = re.search(r"dispatch_map\s*=\s*\{(.*?)\}", _parser_source(), re.S)
    assert block, (
        "omml2latex no longer has a dispatch_map literal; "
        "re-derive _CONVERTER_ELEMENTS from whatever replaced it"
    )
    tags = set(re.findall(r"'([A-Za-z]+)'\s*:", block.group(1)))
    assert tags == set(_CONVERTER_ELEMENTS), (
        "the converter's recognised elements have changed: "
        "only in the converter %s, only in our copy %s"
        % (sorted(tags - _CONVERTER_ELEMENTS), sorted(_CONVERTER_ELEMENTS - tags))
    )


def test_the_argument_positions_still_match_the_converter():
    from doc_tools.utils.pptx_equations import _CONVERTER_ARGUMENTS

    tags = set(re.findall(
        r"parse_m_CT_OMathArg\(_get_child\(node,\s*'([A-Za-z]+)'\)",
        _parser_source(),
    ))
    assert tags == set(_CONVERTER_ARGUMENTS), (
        "the positions where the converter's dispatch decides have changed: "
        "only in the converter %s, only in our copy %s"
        % (sorted(tags - _CONVERTER_ARGUMENTS), sorted(_CONVERTER_ARGUMENTS - tags))
    )


def test_an_escaped_character_is_not_escaped_twice():
    """The converter escapes `%` itself and nothing else we touch.

    If it ever starts escaping one of ours, the character arrives here already
    carrying a backslash and comes out as `\\\\#` -- which is a line break
    followed by a comment, not a hash.
    """
    body = _body(_record(_r("#1 $5 c_d"))["latex"])
    assert "\\\\" not in body, body

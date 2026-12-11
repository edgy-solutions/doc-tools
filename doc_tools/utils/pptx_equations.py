"""Carry a PowerPoint equation through extraction instead of dropping it.

MEASURED 2026-12-08 on a synthetic deck built for the purpose (real decks are
not reachable from any lane, and a census of them is owed separately).
unstructured's pptx partitioner drops any paragraph whose ``paragraph.text`` is
blank (``_iter_shape_elements``), and python-pptx builds that text from ``a:r``
runs only. An OMML equation is not a run, so three things happen:

  * a paragraph whose only content is an equation extracts as ``''`` and is
    DROPPED. If it is the only paragraph in a text box, everything in that box
    is gone -- the reported "text box dropped" case;
  * an inline equation vanishes and leaves the sentence mangled:
    ``'Given  for a body at rest.'``, two spaces where the equation was;
  * typed raised and lowered runs flatten: ``'E = mc2'``, ``'H2O'``.

**The unit of loss is the PARAGRAPH, not the shape.** A box loses everything
only when every paragraph in it is equation-only; that is what decides which
decks lose a whole box.

This module normalises a COPY of the deck before it is partitioned. Each
equation gains an ordinary run carrying its LaTeX, inserted at the equation's
own position so the surrounding sentence reads correctly, and each raised or
lowered run is rewritten so its characters survive. The source file is never
modified, and the equation element is left in place in the copy, so the
original OMML is still there to be read -- the 2026-12-08 ruling that a formula
arrives in both forms, the original kept as it is and LaTeX alongside it.

Three traps here were measured, not assumed:

  * The converter must be handed the ``m:oMath`` node. Handed the ``a14:m``
    wrapper that PowerPoint writes around it, it returns an empty string
    SILENTLY -- not an error. Handed ``m:oMathPara`` it returns display
    ``$$...$$`` with newlines inside.
  * It takes an ``xml.etree`` element and raises ``AttributeError`` on a
    string, while python-pptx hands out lxml. We serialise and re-parse. That
    also produces the original XML this module has to carry anyway, so there is
    one source of truth and no reliance on undocumented duck-typing between the
    two libraries.
  * A degenerate equation converts to ``'$$'``, which carries no content at
    all. That is treated as a conversion miss, never as text.

**Conversion never decides whether content survives.** If the converter is
absent, raises, or returns nothing usable, the equation's own ``m:t`` text is
inserted instead. The paragraph stops being dropped either way: a failure here
costs fidelity, never content.

Three further faults in the converter are handled here, measured by lane tr on
2026-12-10 against made-up OMML and fixed on the architect's order. All three
were SILENT, which is what made them worth fixing: the LaTeX came out looking
like a complete equation.

  * An element the converter does not recognise is dropped with its text, and
    the shortened LaTeX was recorded as a complete conversion. Such an
    equation is now refused outright and falls back to its own characters --
    see ``dropped_element_tags``. ``mc:AlternateContent`` is the realistic
    route.
  * An under-brace came out as ``\\overbrace`` whenever ``m:pos`` was not
    spelled out, including when ``m:chr`` said U+23DF explicitly. ECMA-376's
    defaults are now written into the copy that is converted.
  * TeX's special characters in run text passed through bare, so ``$5``
    opened display math and ``{x}`` lost its braces. They are escaped in that
    same copy, with ``&`` left alone inside an ``m:eqArr`` where it is the
    alignment point.

The two corrections are applied to the re-parsed COPY, never to the deck and
never to the element whose XML goes into the record. ``omml_plain_text`` reads
the original, so the characters it reports stay the author's.

The converter is ``omml2latex``, pinned to an exact version. It is pure Python,
depends on nothing, and its licence is Apache-2.0 -- the conditions set on
2026-12-08. Audited at 0.1.3: it imports only ``xml.etree.ElementTree`` and
``unicodedata`` on the conversion path and makes no network call.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Iterator
from xml.sax.saxutils import escape

logger = logging.getLogger(__name__)

A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
MATH_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"

ALTERNATE_CONTENT = "{%s}AlternateContent" % MC_NS
MC_CHOICE = "{%s}Choice" % MC_NS
MC_FALLBACK = "{%s}Fallback" % MC_NS

OMATH = "{%s}oMath" % MATH_NS
OMATH_PARA = "{%s}oMathPara" % MATH_NS
MATH_T = "{%s}t" % MATH_NS
A_R = "{%s}r" % A_NS
A_T = "{%s}t" % A_NS
A_RPR = "{%s}rPr" % A_NS

# Raised and lowered characters, so a typed formula keeps its meaning as plain
# text. Written as escapes to keep this file ASCII-only: the repo has been
# bitten by encoding damage in source more than once.
_SUPERSCRIPT = {
    "0": "\u2070", "1": "\u00b9", "2": "\u00b2", "3": "\u00b3", "4": "\u2074",
    "5": "\u2075", "6": "\u2076", "7": "\u2077", "8": "\u2078", "9": "\u2079",
    "+": "\u207a", "-": "\u207b", "=": "\u207c", "(": "\u207d", ")": "\u207e",
    "n": "\u207f", "i": "\u2071",
}
_SUBSCRIPT = {
    "0": "\u2080", "1": "\u2081", "2": "\u2082", "3": "\u2083", "4": "\u2084",
    "5": "\u2085", "6": "\u2086", "7": "\u2087", "8": "\u2088", "9": "\u2089",
    "+": "\u208a", "-": "\u208b", "=": "\u208c", "(": "\u208d", ")": "\u208e",
    "a": "\u2090", "e": "\u2091", "o": "\u2092", "x": "\u2093", "i": "\u1d62",
    "n": "\u2099",
}


# What the pinned converter can and cannot see. Measured in
# omml2latex 0.1.3 `_parser.py`, not assumed, and sealed by
# `tests/test_equation_converter_faults.py` so that a version bump fails
# loudly instead of quietly re-opening the fault.
#
# `parse_m_EG_OMathMathElements` dispatches on a fixed map of twenty math
# elements and returns `''` for every other tag -- no error, no warning. The
# rest of the equation converts, so a shortened result was being recorded as a
# complete conversion.
_CONVERTER_ELEMENTS = frozenset({
    "acc", "bar", "box", "borderBox", "d", "eqArr", "f", "func", "groupChr",
    "limLow", "limUpp", "m", "nary", "phant", "rad", "sPre", "sSub",
    "sSubSup", "sSup", "r",
})

# The positions where that dispatch decides what survives: the children of
# `m:oMath` itself, and the children of every element handed to
# `parse_m_CT_OMathArg`. An unrecognised tag anywhere else is read by a
# handler that knows its own children by name, so it is not this fault.
_CONVERTER_ARGUMENTS = frozenset({
    "deg", "den", "e", "fName", "lim", "num", "sub", "sup",
})

# Skipped deliberately inside an argument, and carrying no text anywhere.
_CONVERTER_IGNORES = frozenset({"argPr", "ctrlPr"})

# ECMA-376 m_CT_GroupChrPr: `chr` defaults to U+23DF, the under-brace.
_UNDER_BRACE = "⏟"

# Which side of the expression each group character sits on. ECMA-376's own
# default `pos` is `bot`, which is right for the default character (U+23DF)
# and wrong for the four that belong on top, so the side is taken from the
# character and ECMA's default is used only where there is no character at
# all. A character absent from this map is left exactly as written: it has no
# under/over meaning to assert, and the converter's existing answer for it is
# pinned by test rather than changed here.
_GROUP_CHR_SIDE = {
    "⏟": "bot",   # bottom curly bracket -- ECMA's default character
    "⏝": "bot",   # bottom parenthesis
    "⎵": "bot",   # bottom square bracket
    "⏞": "top",   # top curly bracket
    "⏜": "top",   # top parenthesis
    "⎴": "top",   # top square bracket
    "⌢": "top",   # frown / arc
}

# TeX's special characters, as they must appear inside math. Ordered: the
# backslash is escaped first, or it would escape the escapes.
#
# `%` is absent because the converter already escapes it (its own
# `UNICODE_TO_LATEX` holds exactly that one entry, and doing it twice would
# give `\\%`). `^` and `~` are absent deliberately -- see the module seam note
# in `_escape_run_text`.
_TEX_ESCAPES = (
    ("\\", "\\backslash "),
    ("{", "\\{"),
    ("}", "\\}"),
    ("#", "\\#"),
    ("$", "\\$"),
    ("_", "\\_"),
)


def _local(tag: Any) -> str:
    """The local name of an element tag, namespace dropped."""
    return str(tag).split("}")[-1]


def _serialize(element: Any) -> str:
    """The element's own XML, which is what "the original, kept as it is" means."""
    from lxml import etree

    return etree.tostring(element, encoding="unicode")


def dropped_element_tags(omath_element: Any) -> list[str]:
    """Tags in this equation whose content the converter will drop in silence.

    An element is counted when it stands in a position the converter's
    dispatch decides, its tag is not one the dispatch knows, and it carries
    text. All three conditions matter:

      * position, because a handler that reads its own children by name is not
        affected;
      * the tag, because the dispatch returns `''` for anything outside its
        twenty;
      * text, because an empty unrecognised element loses nothing and the
        equation around it must still convert. That case is a fixture.

    The realistic route here is `mc:AlternateContent`, which is how Office
    ships an element older readers lack: the whole wrapper sits in the math as
    a child of `m:oMath`, and all of it vanishes.

    Returns tag names only -- never document text -- so the result is safe to
    log.
    """
    dropped: list[str] = []
    for element in omath_element.iter():
        parent = element.getparent()
        if parent is None:
            continue
        position = _local(parent.tag)
        if position != "oMath" and position not in _CONVERTER_ARGUMENTS:
            continue
        tag = _local(element.tag)
        if tag in _CONVERTER_ELEMENTS or tag in _CONVERTER_IGNORES:
            continue
        carried = "".join(node.text or "" for node in element.iter())
        if carried.strip():
            dropped.append(tag)
    return dropped


def _escape_run_text(text: str, alignment_ampersand: bool) -> str:
    """TeX's special characters, escaped, for one `m:t`.

    The converter passes `#`, `$` and `&` through on purpose -- its own note
    says OMML text uses them as "raw LaTeX structural characters". That is
    true of `&` in an equation array and of nothing else here: `$5` came out
    as `$$5$`, which opens display math, `{x}` lost its braces, and `a\\b` read
    as a command.

    `&` is left bare inside an `m:eqArr`, where it is the alignment point.
    That is a measured control, not a guess.

    `^` and `~` are deliberately NOT escaped, which leaves two of lane tr's
    fixtures failing on purpose. A bare `^` in run text renders as the
    superscript the author almost certainly meant, and `\\textasciicircum`
    would make the reading worse rather than better; `~` has no unambiguous
    literal in math mode either, and `\\sim` changes the meaning. The
    architect's order named `#`, `&` and `_`; the set below adds `$`, `{`, `}`
    and `\\`, which break math mode or lose characters outright. Widening it
    further is a ruling, not a fix.
    """
    for character, replacement in _TEX_ESCAPES:
        text = text.replace(character, replacement)
    if not alignment_ampersand:
        text = text.replace("&", "\\&")
    return text


def _prepare_for_conversion(node: Any, in_equation_array: bool = False) -> None:
    """Normalise a COPY of the equation in place, before it is converted.

    Two defects in `omml2latex` 0.1.3 are fixed here rather than worked around
    afterwards, because afterwards there is no way to tell the converter's own
    syntax from the author's characters:

      * `parse_m_CT_GroupChr` reads `chr` through `parse_m_ST_Char`, which
        has already mapped the character to LaTeX, so its comparison against
        raw Unicode never matches and only `pos` decides -- with `top`
        assumed when `pos` is absent. Writing the character's own side into
        `pos` explicitly puts the element on the path the converter does read
        correctly.
      * run text is escaped, as `_escape_run_text` describes.

    MEASURED, all seven group characters x three `pos` states, against the
    pinned converter (gov, 2026-12-10, on #245). `parse_m_ST_Char` maps five
    of the seven to LaTeX and leaves two alone:

        chr                     maps to         chr arm   pos absent
        U+23DF bottom brace     \\underbrace     dead      was \\overbrace
        U+23DD bottom paren     \\undergroup     dead      was \\overbrace
        U+23B5 bottom bracket   (unmapped)       LIVE      \\underbrace
        U+23DE top brace        \\overbrace      dead      \\overbrace
        U+23DC top paren        \\overgroup      dead      \\overbrace
        U+23B4 top bracket      (unmapped)       LIVE      \\overbrace
        U+2322 arc              \\frown          dead      \\overbrace

    So the `chr` arm is NOT wholly dead, as this module first recorded: it is
    live for exactly the two characters that have no LaTeX mapping, and for
    those two `pos` is ignored altogether -- U+23B5 with `pos=top` still
    converts to `\\underbrace`. For the five mapped characters `pos` alone
    decides.

    WHY THE POSITION COMES FROM THE CHARACTER AND NOT FROM ECMA'S DEFAULT.
    ECMA-376 defaults `pos` to `bot`, and writing `bot` whenever `pos` is
    absent would indeed fix U+23DF and U+23DD. It would also turn U+23DE,
    U+23DC and U+2322 -- correct today -- into `\\underbrace`, because for
    them the absent `pos` is what produces the right answer by accident. A
    blanket default therefore trades two defects for three. The character
    names its own side in every case the converter can represent, so that is
    what is written; ECMA's `bot` is used only where there is no character at
    all, which is the case that default was written for.

    NOT FIXED, AND VISIBLE RATHER THAN SILENT: the converter collapses all
    seven characters onto `\\overbrace` and `\\underbrace`, so a group
    parenthesis or bracket renders as a brace even when it is on the right
    side -- and it discards its own correct mapping to do it, having just
    computed `\\undergroup` for U+23DD. That is a wrong glyph in the right
    place, which a reader can see, so it is not in the class this PR is about
    and is left alone deliberately.

    The node handed in is the re-parsed copy, never the deck: the original
    element is serialised straight into the record, and `omml_plain_text`
    reads the original too, so the characters it reports stay the author's.
    """
    import xml.etree.ElementTree as ElementTree

    tag = _local(node.tag)
    inside_array = in_equation_array or tag == "eqArr"

    if tag == "groupChr":
        properties = node.find("{%s}groupChrPr" % MATH_NS)
        if properties is None:
            properties = ElementTree.Element("{%s}groupChrPr" % MATH_NS)
            node.insert(0, properties)
        character_element = properties.find("{%s}chr" % MATH_NS)
        character = _UNDER_BRACE
        if character_element is not None:
            character = character_element.get("{%s}val" % MATH_NS) or _UNDER_BRACE
        side = _GROUP_CHR_SIDE.get(character)
        if side is not None and properties.find("{%s}pos" % MATH_NS) is None:
            # Appended rather than placed in schema order: the converter reads
            # these by tag name, and this copy is never written back out.
            position = ElementTree.SubElement(properties, "{%s}pos" % MATH_NS)
            position.set("{%s}val" % MATH_NS, side)

    if tag == "t" and node.text:
        node.text = _escape_run_text(node.text, alignment_ampersand=inside_array)

    for child in node:
        _prepare_for_conversion(child, inside_array)


def omml_plain_text(omath_element: Any) -> str:
    """Every ``m:t`` under this equation, joined, counting one branch only.

    This is the floor: whatever the converter does, these characters were in
    the deck and must not be lost.

    An ``mc:AlternateContent`` holds the SAME content twice -- once under
    ``mc:Choice`` for a reader that understands it and once under
    ``mc:Fallback`` for one that does not -- so joining every ``m:t`` read
    ``a+bb``. Only the chosen branch is counted, the ``mc:Choice`` where there
    is one, so a fallback to these characters does not double a term.

    The branch is chosen by the same rule ``promote_alternate_content`` uses --
    the Choice, and the Fallback only when the Choice carries nothing -- so the
    characters this returns are the characters that reach the partitioner.
    """
    skipped: set[int] = set()
    for alternate in omath_element.iter(ALTERNATE_CONTENT):
        branches = [
            child for child in alternate
            if child.tag in (MC_CHOICE, MC_FALLBACK)
        ]
        chosen = next(
            (
                child for tag in (MC_CHOICE, MC_FALLBACK)
                for child in branches
                if child.tag == tag and len(child)
            ),
            None,
        )
        for branch in branches:
            if branch is chosen:
                continue
            for node in branch.iter(MATH_T):
                skipped.add(id(node))
    return "".join(
        node.text or ""
        for node in omath_element.iter(MATH_T)
        if id(node) not in skipped
    ).strip()


def omml_to_latex(omath_element: Any) -> str:
    """LaTeX for one ``m:oMath``, or ``''`` when nothing usable came back.

    Returns ``''`` rather than raising for every failure mode -- a missing
    converter, a malformed subtree, an equation that carries no content, an
    element the converter would drop with its text -- so that the caller's
    fallback is the single place that decides what is inserted.
    """
    # Refuse BEFORE converting, not after. A dropped element leaves LaTeX that
    # parses and reads as a complete equation, and nothing downstream can tell
    # it from one: there is no second instrument. The equation's own
    # characters are a worse rendering and an honest one.
    dropped = dropped_element_tags(omath_element)
    if dropped:
        logger.warning(
            "equation not converted: omml2latex does not recognise %d "
            "element(s) carrying text (%s), and drops them silently. Falling "
            "back to the equation's own characters.",
            len(dropped),
            ", ".join(sorted(set(dropped))),
        )
        return ""

    try:
        from omml2latex import convert_omml
    except Exception:  # not installed, or broken install
        return ""

    import xml.etree.ElementTree as ElementTree

    try:
        # Serialise and re-parse: the converter wants an xml.etree element and
        # raises on anything else, and we need this string regardless.
        node = ElementTree.fromstring(_serialize(omath_element))
        _prepare_for_conversion(node)
        latex = convert_omml(node) or ""
    except Exception:
        return ""

    latex = latex.strip()
    # '$$', '$ $' and bare delimiters carry no content. The converter returns
    # exactly this for a degenerate equation, and for the wrapper element.
    if not latex.strip("$").strip():
        return ""
    return latex


def equation_record(omath_element: Any) -> dict:
    """Both forms of one equation, plus what will actually be inserted."""
    latex = omml_to_latex(omath_element)
    plain = omml_plain_text(omath_element)
    parent = omath_element.getparent()
    return {
        # The original, verbatim, for an export that writes a real equation.
        "omml": _serialize(omath_element),
        "latex": latex,
        "text": plain,
        # A display equation sits in an m:oMathPara; an inline one does not.
        # Recorded rather than expressed in the text, so the text carries one
        # form only and a consumer can still tell the two apart.
        "display": parent is not None and parent.tag == OMATH_PARA,
        # LaTeX when we have it, the equation's own characters when we do not.
        "inserted": latex or plain,
        "converted": bool(latex),
    }


def _make_run(text: str) -> Any:
    from pptx.oxml import parse_xml

    return parse_xml(
        '<a:r xmlns:a="%s"><a:t>%s</a:t></a:r>' % (A_NS, escape(text))
    )


def _paragraph_child_ancestor(element: Any, paragraph_element: Any) -> Any:
    """The direct child of ``a:p`` that contains ``element``.

    An equation sits one, two or three levels down (``a14:m``, or
    ``mc:AlternateContent`` > ``mc:Choice`` > ``a14:m``). The run has to be
    inserted beside the whole wrapper, not beside the equation.
    """
    node = element
    while node is not None:
        parent = node.getparent()
        if parent is None:
            return None
        if parent is paragraph_element:
            return node
        node = parent
    return None


def normalize_paragraph_equations(paragraph_element: Any) -> list[dict]:
    """Insert a text run for each equation in this paragraph, in its position."""
    records: list[dict] = []
    for omath_element in list(paragraph_element.iter(OMATH)):
        # A nested oMath is part of its parent equation, not a second one.
        if any(
            ancestor.tag == OMATH
            for ancestor in omath_element.iterancestors()
        ):
            continue
        anchor = _paragraph_child_ancestor(omath_element, paragraph_element)
        record = equation_record(omath_element)
        if anchor is None:
            # Never guess at a position: record the equation, insert nothing.
            record["inserted"] = ""
            records.append(record)
            continue
        if record["inserted"] and not _already_inserted(anchor, record["inserted"]):
            anchor.addprevious(_make_run(record["inserted"]))
        records.append(record)
    return records


def _already_inserted(anchor: Any, text: str) -> bool:
    """True when this equation's run is there from an earlier pass.

    Normalising twice must not append a second copy -- it produced
    ``'E=mc2E=mc2'`` before this check existed. Extraction always works from
    an untouched source, but a caller holding a normalised deck is free to
    pass it through again, and doing so has to be a no-op.
    """
    previous = anchor.getprevious()
    if previous is None or previous.tag != A_R:
        return False
    text_element = previous.find(A_T)
    return text_element is not None and (text_element.text or "") == text


def fold_baseline_runs(paragraph_element: Any) -> int:
    """Rewrite raised and lowered runs so their characters survive as text.

    ``E = mc<sup>2</sup>`` arrives as ``E = mc2`` today, which reads as a
    different quantity. Unicode is used where every character maps, and
    ``^{...}`` / ``_{...}`` otherwise, so nothing is silently flattened and
    nothing is silently dropped.
    """
    folded = 0
    for run in paragraph_element.findall(A_R):
        run_properties = run.find(A_RPR)
        if run_properties is None:
            continue
        raw = run_properties.get("baseline")
        if raw in (None, ""):
            continue
        try:
            baseline = int(raw)
        except (TypeError, ValueError):
            continue
        if baseline == 0:
            continue
        text_element = run.find(A_T)
        text = (text_element.text or "") if text_element is not None else ""
        if not text:
            continue

        table = _SUPERSCRIPT if baseline > 0 else _SUBSCRIPT
        # Already-raised characters are left alone rather than raised again.
        if all(character in table.values() for character in text):
            del run_properties.attrib["baseline"]
            continue
        if all(character in table for character in text):
            text_element.text = "".join(table[character] for character in text)
        else:
            template = "^{%s}" if baseline > 0 else "_{%s}"
            text_element.text = template % text
        # The characters now carry the information, so the run is no longer
        # marked raised. Without this, a second pass wraps the wrapper:
        # 'x^{max}' became 'x^{^{max}}'. It also stops the copy rendering a
        # superscript inside a superscript. The source file is untouched
        # either way.
        del run_properties.attrib["baseline"]
        folded += 1
    return folded


def _holds_raised_or_lowered_run(element: Any) -> bool:
    """True when some run under ``element`` is typed raised or lowered."""
    for run_properties in element.iter(A_RPR):
        raw = run_properties.get("baseline")
        if raw in (None, ""):
            continue
        try:
            if int(raw) != 0:
                return True
        except (TypeError, ValueError):
            continue
    return False


def wrapper_is_in_scope(wrapper: Any) -> bool:
    """True when this ``mc:AlternateContent`` holds what the ruling covers.

    THE SCOPE IS THE 2026-12-07 RULING'S, NOT "ANY WRAPPER": equations, and
    raised or lowered characters in typed text. Those are the two things this
    module exists to keep, and they are the only two that justify handing the
    partitioner a rewritten deck.

    WHY A NARROWER TEST THAN "HAS A WRAPPER" (gov, 2026-12-08, on #240): a
    modern slide TRANSITION is also written as ``mc:AlternateContent``. Under
    the blanket test, a deck whose only wrapper is a transition was rewritten
    and partitioned as a copy while holding zero equations -- no gain, and two
    real costs. First, it put every such deck on the copy path, which is the
    path that can fail. Second, a ``Fallback`` is written FOR the consumer that
    cannot read the Choice: taking the Choice on behalf of a partitioner that
    reads it less well can lose what the Fallback carried. Neither cost buys
    anything where there is no math and no baseline run, so the wrapper is left
    exactly as PowerPoint wrote it.

    An ``a14:m`` Choice needs no special case: it contains the ``m:oMath`` this
    looks for.
    """
    if next(wrapper.iter(OMATH), None) is not None:
        return True
    if next(wrapper.iter(OMATH_PARA), None) is not None:
        return True
    return _holds_raised_or_lowered_run(wrapper)


def promote_alternate_content(root: Any) -> int:
    """Replace each in-scope ``mc:AlternateContent`` with its ``mc:Choice``.

    MEASURED, and the reason a whole text box disappears: python-pptx
    understands neither ``mc:AlternateContent`` nor ``a14:m`` and drops the
    element whole. When the wrapper is at SHAPE level -- which is the form
    PowerPoint writes -- ``slide.shapes`` never yields the text box at all, so
    the box and its label are gone before unstructured reads a paragraph.
    Inserting a run inside such a box would change nothing, because nothing
    reads the box. The wrapper has to go.

    A consumer that understands the ``Requires`` namespace is supposed to take
    the Choice, and that is what is done here on its behalf. The Fallback is
    used only when the Choice carries nothing, because a Fallback is a degraded
    stand-in by design: on the measured fixture the shape-level Fallback is the
    same box rendered as a PICTURE with its text blanked, and the
    paragraph-level one is a plain ``v = d/t`` where the equation should be.
    Taking either in preference to the Choice would lose exactly what this
    module exists to keep.
    """
    promoted = 0
    for wrapper in list(root.iter(ALTERNATE_CONTENT)):
        parent = wrapper.getparent()
        if parent is None:
            continue
        if not wrapper_is_in_scope(wrapper):
            # A transition, or any other wrapper the ruling does not reach.
            continue
        branch = None
        for tag in (MC_CHOICE, MC_FALLBACK):
            for child in wrapper:
                if child.tag == tag and len(child):
                    branch = child
                    break
            if branch is not None:
                break
        if branch is None:
            # Nothing in either branch: leave it alone rather than drop it.
            continue
        position = parent.index(wrapper)
        for offset, node in enumerate(list(branch)):
            parent.insert(position + offset, node)
        parent.remove(wrapper)
        promoted += 1
    return promoted


def attach_equations_to_elements(
    element_dicts: list, records: list
) -> int:
    """Put each equation's record in the metadata of the element carrying it.

    The original XML then travels with the text wherever ``text.json`` goes,
    beside the element whose slide and position it belongs to, so an export
    never has to guess which equation went where.

    Matched on the slide and on the inserted text, both in document order. Two
    identical equations on one slide in two different elements would both
    attach to the first of them; that is a mis-association of identical
    content, and is preferred to attaching nothing.

    A NAMED LIMIT, not a fixed one (gov, 2026-12-08, on #240). An element
    whose ``page_number`` is absent is treated as being on the same slide as
    every record, so it can take an equation from ANOTHER slide when it
    happens to contain that equation's inserted text. The permissiveness is
    deliberate -- a page-less element would otherwise attach nothing at all --
    but the trade is only correct while a cross-slide text collision is
    rarer than a missing page number, and NEITHER rate is measured here.
    Whether unstructured ever omits ``page_number`` for a pptx element is NOT
    ESTABLISHED. Tightening it is a behaviour change and is left for the
    architect rather than taken in a review turnaround.

    Returns the number of records that found no element.
    """
    pending = list(records)
    for element in element_dicts:
        if not pending:
            break
        text = element.get("text") or ""
        if not text:
            continue
        page = (element.get("metadata") or {}).get("page_number")
        taken = []
        remaining = []
        for record in pending:
            needle = record.get("inserted") or ""
            same_slide = page is None or record.get("slide") == page
            if needle and same_slide and needle in text:
                taken.append(record)
            else:
                remaining.append(record)
        if taken:
            element.setdefault("metadata", {})["equations"] = taken
            pending = remaining
    return len(pending)


def _iter_paragraph_elements(shape: Any) -> Iterator[Any]:
    """Every ``a:p`` under a shape, including group members and table cells.

    A table cell and a grouped shape lose an equation exactly the same way a
    plain text box does.
    """
    if getattr(shape, "shape_type", None) is not None:
        try:
            from pptx.enum.shapes import MSO_SHAPE_TYPE

            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                for member in shape.shapes:
                    yield from _iter_paragraph_elements(member)
                return
        except Exception:
            pass

    if getattr(shape, "has_text_frame", False):
        for paragraph in shape.text_frame.paragraphs:
            yield paragraph._p

    if getattr(shape, "has_table", False):
        for cell in shape.table.iter_cells():
            for paragraph in cell.text_frame.paragraphs:
                yield paragraph._p


def normalize_pptx_math(source_path: str, destination_path: str) -> list[dict]:
    """Write a normalised COPY of the deck. Returns one record per equation.

    The source file is never modified. The copy keeps every equation element
    where it was and adds a text run beside it, so the copy carries both forms
    and partitioning it yields the text that is in the deck.
    """
    from pptx import Presentation

    presentation = Presentation(source_path)
    records: list[dict] = []
    folded = 0

    for slide_number, slide in enumerate(presentation.slides, start=1):
        # BEFORE the shapes are read: a shape-level wrapper hides the whole
        # text box from python-pptx, and therefore from unstructured.
        promote_alternate_content(slide._element)
        for shape in slide.shapes:
            for paragraph_element in _iter_paragraph_elements(shape):
                folded += fold_baseline_runs(paragraph_element)
                for record in normalize_paragraph_equations(paragraph_element):
                    record["slide"] = slide_number
                    record["index"] = len(records)
                    records.append(record)

    presentation.save(destination_path)
    for record in records:
        record["runs_folded_in_deck"] = folded
    return records


def deck_needs_normalizing(source_path: str) -> bool:
    """True when the deck holds an equation or a raised or lowered run.

    Lets the caller skip the copy entirely for the common deck, so the cost is
    paid only where there is something to lose.
    """
    from pptx import Presentation

    try:
        presentation = Presentation(source_path)
    except Exception:
        return False

    # Read the slide XML, NOT slide.shapes: the shape-level wrapper this
    # module exists to unwrap is invisible to python-pptx, so a shape-walk here
    # would answer False for exactly the deck that loses a whole text box.
    for slide in presentation.slides:
        root = slide._element
        if next(root.iter(OMATH), None) is not None:
            return True
        # NO BLANKET `mc:AlternateContent` CHECK, deliberately. It was here to
        # catch the deck whose equation is hidden inside a shape-level wrapper,
        # and it answered True for a deck whose only wrapper is a slide
        # transition (gov, 2026-12-08). It is not needed for the case it was
        # added for: both tests above and below read the slide XML, so they
        # already see INSIDE a wrapper, hidden shape and all. Together they are
        # exactly `wrapper_is_in_scope`'s question asked over the whole slide.
        if _holds_raised_or_lowered_run(root):
            return True
    return False


def is_pptx(file_path: str) -> bool:
    return os.path.splitext(file_path)[1].lower() == ".pptx"

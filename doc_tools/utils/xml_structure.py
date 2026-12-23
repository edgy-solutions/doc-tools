"""Rule-found structure of one XML technical manual module: procedures, steps
and typed warnings.

Stage 1 of moving the manuals onto the playbook piece shape. ``extract_xml_structure``
is a pure function from one file's bytes to the same ``Piece`` the playbook
extractor returns (``md_structure``). It reads no store, writes nothing and
calls no model, and nothing in the ingest calls it.

The rules
---------
* **Section**: one, for the module. Its text is the module's title.
* **Procedure**: every element that is the parent of a step element which is
  not inside another step. Its text is the text it holds outside its steps and
  warnings, such as a title.
* **Step**: every element on ``STEP_ELEMENTS``. A step inside a step is a
  sub-step, numbered ``[parent, n]``. A step's number is its position among the
  steps beside it. Its text stops short of its sub-steps and its warnings.
* **Warning**: every element on ``WARNING_ELEMENTS``, wherever it sits. Its
  type is the element's name, never a guess. It is attached to the step it sits
  in, else to the procedure, else to the module.
* **Text**: the words of the element, in file order. A run of whitespace is one
  space, because authoring tools wrap a paragraph and indent the rest. Blocks
  (elements whose parent holds no words of its own) are joined with a newline;
  inline elements are joined to the words around them with nothing added.

Not read, on purpose
--------------------
Fault-isolation steps (``NOT_READ_STEP_ELEMENTS``) form a tree of questions and
answers, not a numbered sequence, so they are counted and left alone. A warning
inside one is still read.

Conservation
------------
``check_xml_conservation`` recounts from the file. A file that fails any check
is REFUSED by ``extract_xml_structure``: a dropped warning is the failure this
exists to prevent. No message quotes document text.
"""

from __future__ import annotations

import re
import xml.parsers.expat
from typing import Iterator, Optional

from lxml import etree

from doc_tools.utils.md_structure import (
    ConservationError, FOUND_BY_STRUCTURE, Piece, StructureError, Violation, _sha,
)

# Elements that are one step of a procedure. ``closeStep`` is a step of the
# work that closes the task; its procedure is the element that holds it.
STEP_ELEMENTS = ("proceduralStep", "closeStep")
# Steps of a fault-isolation tree. Counted, never read as a numbered step.
NOT_READ_STEP_ELEMENTS = ("isolationStep", "isolationProcedureEnd", "isolationProcStep")
# The element's name is the warning's type.
WARNING_ELEMENTS = ("warning", "caution", "note")

_WS = re.compile(r"\s+")


class XmlStructureError(StructureError):
    """The file cannot be read as XML. The message holds no document text."""


def _collapse(value: str) -> str:
    return _WS.sub(" ", value).strip()


def _squeeze(value: str) -> str:
    return _WS.sub("", value)


def _name(el) -> str:
    return etree.QName(el).localname


def _is_element(node) -> bool:
    return isinstance(node.tag, str)


def parse(raw: bytes):
    """The root element. No entity is resolved, no DTD loaded, no network used."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False,
                             huge_tree=False)
    try:
        root = etree.fromstring(raw, parser)
    except etree.XMLSyntaxError as exc:
        line = exc.lineno or 0
        raise XmlStructureError(f"not well-formed XML at line {line}") from None
    if root is None:
        raise XmlStructureError("not well-formed XML at line 0")
    return root


def _elements(root) -> Iterator:
    return (el for el in root.iter() if _is_element(el))


def _words(el, stop=()) -> str:
    """Every word under ``el``, comments and instructions left out. An element
    in ``stop`` is skipped with everything under it."""
    out = [el.text or ""]
    for child in el:
        if _is_element(child) and not any(child is s for s in stop):
            out.append(_words(child, stop))
        out.append(child.tail or "")
    return "".join(out)


def _has_own_words(el) -> bool:
    if (el.text or "").strip():
        return True
    return any((child.tail or "").strip() for child in el)


def _own_blocks(el, is_cut) -> list[str]:
    """The text of ``el`` as blocks, without any element ``is_cut`` accepts."""
    if _has_own_words(el):
        cut = [c for c in el.iter() if c is not el and _is_element(c) and is_cut(c)]
        text = _collapse(_words(el, cut))
        return [text] if text else []
    out: list[str] = []
    for child in el:
        if _is_element(child) and not is_cut(child):
            out.extend(_own_blocks(child, is_cut))
    return out


def _is_piece_element(el) -> bool:
    return _name(el) in STEP_ELEMENTS or _name(el) in WARNING_ELEMENTS


def own_text(el) -> str:
    """A piece's text: the element's words without the steps and warnings in it."""
    return "\n".join(_own_blocks(el, _is_piece_element))


def element_spans(raw: bytes) -> list[tuple[int, int]]:
    """(line of the opening tag, line of the closing tag) of every element, in
    file order. Read by a second parser, so the lines a piece cites do not rest
    on the tree that found the piece."""
    spans: list[list[int]] = []
    open_: list[int] = []
    reader = xml.parsers.expat.ParserCreate()

    def start(_name, _attrs):
        open_.append(len(spans))
        spans.append([reader.CurrentLineNumber, 0])

    def end(_name):
        spans[open_.pop()][1] = reader.CurrentLineNumber

    reader.StartElementHandler = start
    reader.EndElementHandler = end
    try:
        reader.Parse(raw, True)
    except xml.parsers.expat.ExpatError as exc:
        raise XmlStructureError(f"not well-formed XML at line {exc.lineno}") from None
    return [(a, b) for a, b in spans]


def _step_ancestor(el):
    for up in el.iterancestors():
        if _name(up) in STEP_ELEMENTS:
            return up
    return None


def _title(root) -> str:
    for el in _elements(root):
        if _name(el) == "dmTitle":
            parts = [_collapse(_words(c)) for c in el if _is_element(c)]
            return " - ".join(p for p in parts if p) or _collapse(_words(el))
    return ""


def step_id(procedure_id: str, path: list[int]) -> str:
    return f"{procedure_id}__step-" + "-".join(f"{n:03d}" for n in path)


def _extract(raw: bytes, doc_id: str) -> list[Piece]:
    root = parse(raw)
    tree = root.getroottree()
    # Held for the whole walk: lxml makes an element's Python object on demand,
    # and an id() is only stable while that object is alive.
    alive = list(_elements(root))
    order = {id(el): n for n, el in enumerate(alive)}
    spans = element_spans(raw)
    if len(spans) != len(order):
        raise XmlStructureError("the two readers disagree on the number of elements")
    section_id = f"{doc_id}__module"
    title = _title(root)
    heading_path = (title,) if title else ()
    pieces: list[Piece] = []

    def piece(kind, piece_id, parent_id, el, text, attrs):
        attrs = {"element": _name(el), "path": tree.getpath(el), **attrs}
        pieces.append(Piece(kind=kind, piece_id=piece_id, parent_id=parent_id,
                            section_id=section_id, heading_path=heading_path,
                            first_line=spans[order[id(el)]][0],
                            last_line=spans[order[id(el)]][1],
                            text=text, text_sha256=_sha(text),
                            found_by=FOUND_BY_STRUCTURE, attrs=attrs))

    piece("section", section_id, doc_id, root, title, {"heading": title})

    # Procedures and steps, in file order. A step's id is fixed by its position.
    ids: dict[int, str] = {}          # id(element) -> piece id
    numbers: dict[int, list[int]] = {}
    procedure_of: dict[int, str] = {}
    procedures: dict[int, str] = {}
    children: dict[int, int] = {}
    warnings = 0
    # Known before the walk, so that a warning ahead of a procedure's first
    # step is attached to the procedure and not to the module.
    holders = {id(el.getparent()) for el in alive
               if _name(el) in STEP_ELEMENTS and _step_ancestor(el) is None}
    for el in alive:
        name = _name(el)
        if id(el) in holders:
            procedure_id = f"{section_id}__procedure-{len(procedures) + 1:02d}"
            procedures[id(el)] = procedure_id
            ids[id(el)] = procedure_id
            piece("procedure", procedure_id, section_id, el, own_text(el), {})
        if name in STEP_ELEMENTS:
            outer = _step_ancestor(el)
            if outer is None:
                holder = el.getparent()
                procedure_id = procedures[id(holder)]
                children[id(holder)] = children.get(id(holder), 0) + 1
                path = [children[id(holder)]]
                parent_id = procedure_id
            else:
                procedure_id = procedure_of[id(outer)]
                children[id(outer)] = children.get(id(outer), 0) + 1
                path = numbers[id(outer)] + [children[id(outer)]]
                parent_id = ids[id(outer)]
            numbers[id(el)] = path
            procedure_of[id(el)] = procedure_id
            ids[id(el)] = step_id(procedure_id, path)
            piece("step", ids[id(el)], parent_id, el, own_text(el), {"number": list(path)})
        elif name in WARNING_ELEMENTS:
            warnings += 1
            outer = _step_ancestor(el)
            if outer is not None:
                parent_id, attached = ids[id(outer)], "step"
            else:
                holder = next((up for up in el.iterancestors() if id(up) in procedures), None)
                if holder is not None:
                    parent_id, attached = procedures[id(holder)], "procedure"
                else:
                    parent_id, attached = section_id, "section"
            piece("warning", f"{section_id}__warning-{warnings:03d}", parent_id, el,
                  own_text(el), {"type": name, "attached_to": attached})
    return pieces


def source_counts(raw: bytes) -> dict:
    """What the file holds, counted by element name alone."""
    out = {"step": 0, "not_read_step": 0, "unknown_step": 0,
           **{name: 0 for name in WARNING_ELEMENTS}}
    for el in _elements(parse(raw)):
        name = _name(el)
        if name in STEP_ELEMENTS:
            out["step"] += 1
        elif name in NOT_READ_STEP_ELEMENTS:
            out["not_read_step"] += 1
        # MIL-STD-40051 names its steps step1, step2, ...: numbered, not "...Step".
        elif name.lower().endswith("step") or re.fullmatch(r"step\d+", name, re.I):
            out["unknown_step"] += 1
        elif name in WARNING_ELEMENTS:
            out[name] += 1
    return out


def check_xml_conservation(raw: bytes, pieces: list[Piece]) -> list[Violation]:
    """Recount from the file. An empty list means every check holds.

    * ``unknown_step``: no element is named like a step without being on a
      declared list.
    * ``step_count``: step elements in the file == step pieces.
    * ``warning_count``: warning, caution and note elements == warning pieces,
      in total and for each type.
    * ``source``: each piece's path finds exactly one element, of the name the
      piece gives, opening inside the piece's lines; the first cited line holds
      the element's opening tag and the last its closing tag.
    * ``text_hash``: each piece's hash is of its text, and each block of its
      text is in the element it cites.
    * ``text_coverage``: the words of a procedure are the words of the pieces
      in it, none lost and none twice; the same for a warning outside one.
    * ``parent``: a step belongs to a procedure or a step, a warning to a step,
      procedure or section that exists, and no id is used twice.
    """
    root = parse(raw)
    lines = raw.decode("utf-8", errors="replace").split("\n")
    counts = source_counts(raw)
    out: list[Violation] = []

    def of(kind):
        return [p for p in pieces if p.kind == kind]

    if counts["unknown_step"]:
        out.append(Violation("unknown_step", 0, 0, counts["unknown_step"]))
    if counts["step"] != len(of("step")):
        out.append(Violation("step_count", 0, counts["step"], len(of("step"))))
    total = sum(counts[name] for name in WARNING_ELEMENTS)
    if total != len(of("warning")):
        out.append(Violation("warning_count", 0, total, len(of("warning"))))
    for name in WARNING_ELEMENTS:
        got = sum(1 for w in of("warning") if w.attrs.get("type") == name)
        if counts[name] != got:
            out.append(Violation("warning_count", 0, counts[name], got))

    by_id: dict[str, Piece] = {}
    for p in pieces:
        if p.piece_id in by_id:
            out.append(Violation("parent", p.first_line, 1, 2))
        by_id[p.piece_id] = p

    found: dict[str, object] = {}
    for p in pieces:
        try:
            hits = root.xpath(p.attrs.get("path", "/.."))
        except etree.XPathError:
            hits = []
        if len(hits) != 1 or not _is_element(hits[0]):
            out.append(Violation("source", p.first_line, 1, len(hits)))
            continue
        el = hits[0]
        found[p.piece_id] = el
        name = _name(el)
        # The tree reports the line an opening tag ENDS on, so a tag written
        # over several lines opens above it: the line is held to the span.
        if name != p.attrs.get("element") or not (
                p.first_line <= (el.sourceline or 0) <= p.last_line):
            out.append(Violation("source", p.first_line, p.first_line, el.sourceline or 0))
            continue
        first = lines[p.first_line - 1] if 0 < p.first_line <= len(lines) else ""
        last = lines[p.last_line - 1] if 0 < p.last_line <= len(lines) else ""
        if not re.search(rf"<(\w+:)?{re.escape(name)}\b", first) or not (
                re.search(rf"</(\w+:)?{re.escape(name)}\s*>", last) or "/>" in last):
            out.append(Violation("source", p.first_line, p.first_line, p.last_line))
        if p.text_sha256 != _sha(p.text):
            out.append(Violation("text_hash", p.first_line, 1, 0))
        elif p.kind == "section":
            if p.text != _title(root):
                out.append(Violation("text_hash", p.first_line, 1, 0))
        else:
            # Block by block: a step's words are not one run when a sub-step
            # sits between two of its paragraphs.
            words = _squeeze(_words(el))
            blocks = p.text.split("\n") if p.text else []
            missing = sum(1 for block in blocks if _squeeze(block) not in words)
            if missing or p.text != own_text(el):
                out.append(Violation("text_hash", p.first_line, len(blocks),
                                     len(blocks) - missing))

    # Coverage: recount the words of each outermost element against its pieces.
    inside: dict[str, list[Piece]] = {}
    for p in pieces:
        el = found.get(p.piece_id)
        if el is None or p.kind == "section":
            continue
        top = p
        for up in el.iterancestors():
            holder = next((q for q in pieces if q.kind != "section"
                           and found.get(q.piece_id) is up), None)
            if holder is not None:
                top = holder
        inside.setdefault(top.piece_id, []).append(p)
    for top_id, members in inside.items():
        want = len(_squeeze(_words(found[top_id])))
        got = sum(len(_squeeze(m.text)) for m in members)
        if want != got:
            out.append(Violation("text_coverage", by_id[top_id].first_line, want, got))

    section = next((p for p in pieces if p.kind == "section"), None)
    if section is None:
        return out + [Violation("parent", 0, 1, 0)]
    allowed = {"step": ("procedure", "step"), "warning": ("step", "procedure", "section"),
               "procedure": ("section",)}
    for p in pieces:
        if p.kind == "section":
            continue
        parent = by_id.get(p.parent_id)
        if parent is None or parent.kind not in allowed.get(p.kind, ()):
            out.append(Violation("parent", p.first_line, 1, 0))
            continue
        # The parent is the nearest step or procedure the element sits in,
        # else the module: a warning is never attached further out than that.
        el = found.get(p.piece_id)
        if el is None or p.kind == "procedure":
            continue
        nearest = next((q for up in el.iterancestors() for q in pieces
                        if q.kind in ("step", "procedure")
                        and found.get(q.piece_id) is up), None)
        want = nearest.piece_id if nearest is not None else section.piece_id
        if p.parent_id != want or (
                p.kind == "warning" and p.attrs.get("attached_to") != by_id[want].kind):
            out.append(Violation("parent", p.first_line, 1, 0))
    return out


def extract_xml_structure(raw: bytes, doc_id: str) -> list[Piece]:
    """Every rule-found piece of one XML module, in file order.

    Raises ``XmlStructureError`` for a file that is not well-formed XML and
    ``ConservationError`` if a conservation check fails.
    """
    pieces = _extract(raw, doc_id)
    for p in pieces:
        if not p.piece_id.startswith(doc_id):
            raise StructureError(f"{doc_id}: a piece id does not start with the document id")
    violations = check_xml_conservation(raw, pieces)
    if violations:
        raise ConservationError(doc_id, violations)
    return pieces


def not_read(raw: bytes) -> Optional[int]:
    """How many fault-isolation steps the file holds and this module leaves alone."""
    return source_counts(raw)["not_read_step"]

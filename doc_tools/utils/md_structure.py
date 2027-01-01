"""Playbook structure, found by rules: sections, procedures, steps, marked
warnings and terms.

The contract is ``docs/contracts/playbook-structure.md``. This module is its
first build and covers only what a RULE can find. It calls no model, reads no
store and writes nothing. Tool mentions, proposed warnings and terms outside a
glossary are found by a model in the contract and are NOT built here.

What a rule finds
-----------------
* **Ids**: a section keeps the chunker's id. A procedure, step, warning or
  term id is its section's id plus a suffix (``__procedure``,
  ``__step-001``, ``__warning-001``, ``__term-001``). A heading can slug to
  the same text -- a subsection titled "Procedure" -- so a derived id that a
  section or an earlier piece already holds takes ``_2``, ``_3``... rather
  than the document being refused for an id used twice. Only such a document
  gets a suffix; every other id is as before.
* **Section**: every heading the chunker places (``md_chunks.layout``), with
  the lines it owns up to the next heading of any level. Text before the first
  heading, and a file with no heading, are sections too; they take the section
  id the chunker gives their chunk, so a section joins its chunk by id.
* **Procedure**: a section that owns at least one ordered-list item. One
  procedure per section, however many lists the section holds.
* **Step**: one ordered-list item. A top-level item is numbered by its position
  among the section's top-level items, across every list in the section and
  whatever number is written. An ordered item indented under a step is a
  sub-step: a step of its own, numbered within its parent (``path`` ``[3, 1]``).
  A step's own lines run from its number to the line before its first sub-step
  or marked warning, or to the end of the item. Its text is those lines with
  the number and the item's indent removed.
* **Warning**: a line that is a declared marker (``MARKERS`` below), with the
  lines that continue it. Its type is the marker's, never a guess. Its lines
  include the marker; its text does not. It attaches to the step it sits
  inside, else to its section's procedure, else to its section.
* **Term**: ``**Term**: definition`` as a paragraph or a bullet in a section
  headed with a glossary heading (``GLOSSARY_HEADINGS``), or a definition list
  anywhere (a term line, then a line starting ``: ``). Indented lines after
  either continue the definition.

Lines are 1-based, inclusive. HTML comments are cut out as the chunker cuts
them before any rule reads a line.

Conservation
------------
``check_conservation`` recounts from the source and compares. A document that
fails any check is REFUSED by ``extract_structure``: a dropped warning is the
worst miss, so the counts must match exactly.

A message from this module never quotes the document. It carries check names,
counts and line numbers only, so a caller may log it.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Optional

from doc_tools.utils.md_chunks import (
    MarkdownChunkError, _Line, _scan, document_title, layout, normalise_newlines,
    split_markdown,
)

FOUND_BY_STRUCTURE = "structure"

WARNING_TYPES = ("warning", "caution", "note")
UNTYPED = "untyped"
# Bold labels that mark a warning but name no type. Ruled 2026-12-19: ``Danger``
# alone. A hazard word is added here by a ruling, never by a guess.
UNTYPED_BOLD_WORDS = ("danger",)
# The declared marker list. Nothing else is a marker: any other bold label
# (``**Owner:**``, ``**Important:**``) is plain prose.
MARKERS = (
    "> [!WARNING] / > [!CAUTION] / > [!NOTE]   an alert block; any letter case",
    "> [!ANYTHING ELSE]                       an alert block; stored untyped",
    "**Warning:** / **Caution:** / **Note:**   at the start of a paragraph; any letter case",
    "**Danger:**                              at the start of a paragraph; stored untyped",
)
GLOSSARY_HEADINGS = ("terms", "glossary")

_ALERT = re.compile(r"^>[ \t]?\[!([A-Za-z]+)\](?:[ \t]+(\S.*))?$")
_BOLD = re.compile(r"^\*\*([A-Za-z]+):\*\*(?:[ \t]+(\S.*))?$")
_ORDERED = re.compile(r"^([ \t]*)(\d{1,9}[.)])([ \t]+)(\S.*)$")
_BULLET = re.compile(r"^[-*+][ \t]+")
_TERM = re.compile(r"^(?:[-*+][ \t]+)?\*\*([^*]+)\*\*:[ \t]+(\S.*)$")
_DEFINITION = re.compile(r"^:[ \t]+(\S.*)$")


class StructureError(MarkdownChunkError):
    """The structure could not be read, or a piece lacks what it must carry."""


class ConservationError(StructureError):
    """A conservation check failed. ``violations`` holds no document text."""

    def __init__(self, doc_id: str, violations: list["Violation"]):
        self.violations = list(violations)
        self.checks = sorted({v.check for v in self.violations})
        detail = "; ".join(str(v) for v in self.violations[:10])
        super().__init__(
            f"{doc_id}: {len(self.violations)} conservation check(s) failed: {detail}")


@dataclass(frozen=True)
class Violation:
    check: str
    line: int          # 1-based; 0 when the check is about the whole document
    expected: int
    got: int

    def __str__(self) -> str:
        where = f" at line {self.line}" if self.line else ""
        return f"{self.check}{where}: expected {self.expected}, got {self.got}"


@dataclass(frozen=True)
class Piece:
    kind: str                  # section | procedure | step | warning | term
    piece_id: str              # starts with the document's id
    parent_id: str             # the piece it belongs to; the doc id for a section
    section_id: str
    heading_path: tuple
    first_line: int            # 1-based, inclusive
    last_line: int
    text: str                  # the cited lines, comments cut out
    text_sha256: str
    found_by: str = FOUND_BY_STRUCTURE
    attrs: dict = field(default_factory=dict)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def span_text(scanned: list[_Line], first_line: int, last_line: int) -> str:
    """The text of lines ``first_line..last_line`` as a piece stores it."""
    return "\n".join(l.visible.rstrip() for l in scanned[first_line - 1:last_line]
                     if not l.dropped)


def _indent(visible: str) -> int:
    width = 0
    for ch in visible:
        if ch == " ":
            width += 1
        elif ch == "\t":
            width += 4 - width % 4
        else:
            break
    return width


def _is_blank(line: _Line) -> bool:
    return not line.fence and not line.visible.strip()


def _starts_block(scanned: list[_Line], i: int, headings: frozenset) -> bool:
    """Line ``i`` begins a paragraph: nothing, a blank line, a heading or the
    end of a code fence comes before it."""
    j = i - 1
    while j >= 0 and scanned[j].dropped:
        j -= 1
    if j < 0 or j in headings:
        return True
    return _is_blank(scanned[j]) or scanned[j].fence == "close"


def marker_at(scanned: list[_Line], i: int,
              headings: frozenset = frozenset()) -> Optional[tuple[str, str, str]]:
    """``(type, marker, rest of the line)`` if line ``i`` is a declared marker.

    Indentation is ignored, so a marker inside a list item is read. A marker in
    a fenced code block, in a comment or on a heading line is not one.
    """
    line = scanned[i]
    if line.dropped or line.fence or i in headings:
        return None
    text = line.visible.strip()
    alert = _ALERT.match(text)
    if alert:
        word = alert.group(1)
        return (word.lower() if word.lower() in WARNING_TYPES else UNTYPED,
                f"> [!{word}]", (alert.group(2) or "").rstrip())
    bold = _BOLD.match(text)
    if bold and _starts_block(scanned, i, headings):
        word = bold.group(1).lower()
        if word in WARNING_TYPES or word in UNTYPED_BOLD_WORDS:
            return (word if word in WARNING_TYPES else UNTYPED,
                    f"**{bold.group(1)}:**", (bold.group(2) or "").rstrip())
    return None


def _is_plain(text: str, ordered, marker) -> bool:
    """A line that can lazily continue the paragraph above it."""
    return (marker is None and ordered is None and not text.startswith(">")
            and not _BULLET.match(text) and not text.startswith("|"))


def term_at(scanned: list[_Line], i: int, headings: frozenset,
            glossary: bool) -> Optional[tuple[int, str, str, str]]:
    """``(first line, term, definition's first line, form)`` if line ``i``
    defines a term. Decided from the lines alone, so the extractor and the
    recount cannot disagree about it. Indices are 0-based."""
    line = scanned[i]
    if line.dropped or line.fence or i in headings or _indent(line.visible) > 0:
        return None
    text = line.visible.strip()
    if glossary:
        hit = _TERM.match(text)
        if hit:
            return (i, hit.group(1).strip(), hit.group(2).rstrip(), "bold-colon")
    definition = _DEFINITION.match(text)
    if definition is None or i == 0:
        return None
    above = scanned[i - 1]
    name = above.visible.strip()
    if (above.dropped or above.fence or (i - 1) in headings or not name
            or _indent(above.visible) > 0 or _DEFINITION.match(name) or _TERM.match(name)
            or not _is_plain(name, _ORDERED.match(above.visible),
                             marker_at(scanned, i - 1, headings))
            or not _starts_block(scanned, i - 1, headings)):
        return None
    return (i - 1, name, definition.group(1).rstrip(), "definition-list")


@dataclass
class _Open:
    """A step, warning or term whose last line is not known yet."""
    kind: str
    first: int                      # 0-based line index
    last: int
    attrs: dict
    rest: str = ""                  # the first line after its number or marker
    column: int = 0                 # a step's content column
    parent: Optional["_Open"] = None    # the step this sits inside
    own_open: bool = True           # a step still taking lines as its own text
    children: int = 0
    quoted: bool = False            # a warning written as an alert block
    tail: list = field(default_factory=list)


def _sections(text: str, doc_id: str, title: Optional[str],
              scanned: list[_Line]) -> list[dict]:
    """Every section as ``{id, parent, path, first, end}``; 0-based, end exclusive."""
    nodes = layout(text, doc_id)
    chunks = split_markdown(text, doc_id, title=title or document_title(doc_id))
    if not nodes:
        return [{"id": chunks[0]["section_id"], "parent": doc_id, "path": (),
                 "first": 0, "end": len(scanned), "heading": ""}]
    out: list[dict] = []
    known = {n.section_id for n in nodes}
    lead = [c for c in chunks if c["section_id"] not in known]
    if lead:
        out.append({"id": lead[0]["section_id"], "parent": doc_id,
                    "path": tuple(lead[0]["heading_path"]), "first": 0,
                    "end": nodes[0].heading.line, "heading": ""})
    for i, node in enumerate(nodes):
        end = nodes[i + 1].heading.line if i + 1 < len(nodes) else len(scanned)
        out.append({"id": node.section_id, "parent": node.parent_id,
                    "path": tuple(node.path), "first": node.heading.line,
                    "end": end, "heading": node.heading.heading,
                    "body": node.heading.body_start})
    return out


def _trim(scanned: list[_Line], first: int, end: int) -> Optional[tuple[int, int]]:
    """``(first, last)`` 0-based inclusive with blank and dropped edges removed."""
    def empty(i: int) -> bool:
        return scanned[i].dropped or _is_blank(scanned[i])
    while first < end and empty(first):
        first += 1
    last = end - 1
    while last >= first and empty(last):
        last -= 1
    return (first, last) if last >= first else None


def _walk(scanned: list[_Line], body_first: int, end: int, glossary: bool,
          headings: frozenset) -> list[_Open]:
    """The steps, warnings and terms in one section's own lines."""
    found: list[_Open] = []
    stack: list[_Open] = []         # the list items the current line sits inside
    warning: Optional[_Open] = None
    term: Optional[_Open] = None
    fence_owner: Optional[_Open] = None
    top_level = 0
    blank_seen = False

    for i in range(body_first, end):
        line = scanned[i]
        if line.dropped:
            continue
        if line.fence:
            if line.fence == "open":
                warning = term = None
                indent = _indent(line.raw)
                while stack and indent < stack[-1].column:
                    stack.pop()
                fence_owner = stack[-1] if stack and stack[-1].own_open else None
            if fence_owner is not None:
                fence_owner.last = i
            blank_seen = False
            continue
        if _is_blank(line):
            warning = term = None
            blank_seen = True
            continue

        indent = _indent(line.visible)
        text = line.visible.strip()
        marker = marker_at(scanned, i, headings)
        ordered = _ORDERED.match(line.visible)
        lazy = not blank_seen and _is_plain(text, ordered, marker)
        blank_seen = False
        if not lazy:
            while stack and indent < stack[-1].column:
                stack.pop()
        top = stack[-1] if stack else None

        entry = term_at(scanned, i, headings, glossary)
        if entry is not None:
            warning = None
            term = _Open("term", entry[0], i, {"term": entry[1], "form": entry[3]},
                         rest=entry[2])
            found.append(term)
            continue
        if marker is None and warning is not None and warning.parent is top \
                and (text.startswith(">") if warning.quoted else ordered is None):
            warning.last = i
            continue
        warning = None
        if term is not None and marker is None and ordered is None \
                and line.visible.startswith("  "):
            term.last = i
            term.tail.append(text)
            continue
        term = None

        if ordered is not None and (top is not None or indent <= 3):
            if top is not None:
                top.own_open = False
                top.children += 1
                number, path = top.children, top.attrs["path"] + [top.children]
            else:
                top_level += 1
                number, path = top_level, [top_level]
            step = _Open("step", i, i,
                         {"ordinal": number, "path": path, "marker": ordered.group(2)},
                         rest=ordered.group(4).rstrip(), parent=top,
                         column=indent + len(ordered.group(2)) + len(ordered.group(3)))
            found.append(step)
            stack.append(step)
            continue
        if marker is not None:
            if top is not None:
                top.own_open = False
            warning = _Open("warning", i, i, {"type": marker[0], "marker": marker[1]},
                            rest=marker[2], parent=top, quoted=marker[1].startswith(">"))
            found.append(warning)
            continue
        if top is not None and top.own_open:
            top.last = i
    return found


def _cut_indent(text: str, width: int) -> str:
    cut = 0
    while cut < width and cut < len(text) and text[cut] == " ":
        cut += 1
    return text[cut:]


def _text_of(scanned: list[_Line], item: _Open) -> str:
    """A step's, warning's or term's text: its lines without the number, the
    marker, the quote prefix or the item's indent."""
    if item.kind == "term":
        return "\n".join([item.attrs["term"], item.rest, *item.tail])
    out = [item.rest] if (item.rest or item.kind == "step") else []
    for k in range(item.first + 1, item.last + 1):
        line = scanned[k]
        if line.dropped:
            continue
        if item.kind == "step" and line.fence:
            out.append(_cut_indent(line.visible.rstrip(), item.column))
            continue
        part = line.visible.strip()
        if item.quoted:
            part = part[1:] if part.startswith(">") else part
            part = part[1:] if part.startswith(" ") else part
        out.append(part.rstrip())
    return "\n".join(out)


def step_id(procedure_id: str, path: list) -> str:
    return f"{procedure_id}__step-" + "-".join(f"{n:03d}" for n in path)


def _extract(text: str, doc_id: str, title: Optional[str]) -> list[Piece]:
    text = normalise_newlines(text)
    scanned = _scan(text)
    headings = frozenset(i for n in layout(text, doc_id)
                         for i in range(n.heading.line, n.heading.body_start))
    pieces: list[Piece] = []
    sections = _sections(text, doc_id, title, scanned)
    taken = {section["id"] for section in sections}

    def fresh(base: str) -> str:
        """``base``, or ``base_2``, ``base_3``... if a section or an earlier
        piece already holds it. A heading can slug to a derived suffix: a
        subsection titled "Procedure" has the id its parent's procedure would
        have, "Warning 001" the id of its parent's first warning."""
        minted, n = base, 2
        while minted in taken:
            minted, n = f"{base}_{n}", n + 1
        taken.add(minted)
        return minted

    def piece(kind: str, piece_id: str, parent: str, section: dict,
              first: int, last: int, attrs: dict, body: Optional[str] = None) -> Piece:
        if body is None:
            body = span_text(scanned, first + 1, last + 1)
        made = Piece(kind=kind, piece_id=piece_id, parent_id=parent,
                     section_id=section["id"], heading_path=section["path"],
                     first_line=first + 1, last_line=last + 1, text=body,
                     text_sha256=_sha(body), attrs=attrs)
        pieces.append(made)
        return made

    for section in sections:
        span = _trim(scanned, section["first"], section["end"])
        if span is None:
            continue
        sid = section["id"]
        has_heading = bool(section["heading"])
        piece("section", sid, section["parent"], section, span[0], span[1],
              {"heading": section["heading"]})
        body_first = section["body"] if has_heading else section["first"]
        glossary = section["heading"].strip().casefold() in GLOSSARY_HEADINGS
        found = _walk(scanned, body_first, section["end"], glossary, headings)

        steps = [f for f in found if f.kind == "step"]
        procedure_id = fresh(f"{sid}__procedure") if steps else ""
        if steps:
            piece("procedure", procedure_id, sid, section, span[0], span[1],
                  {"step_count": len(steps)})
        ids: dict[int, str] = {}
        counters = {"warning": 0, "term": 0}
        for item in found:
            body = _text_of(scanned, item)
            if item.kind == "step":
                ids[id(item)] = fresh(step_id(procedure_id, item.attrs["path"]))
                parent = ids[id(item.parent)] if item.parent is not None else procedure_id
                piece("step", ids[id(item)], parent, section,
                      item.first, item.last, dict(item.attrs), body)
                continue
            counters[item.kind] += 1
            number = counters[item.kind]
            if item.kind == "warning":
                if item.parent is not None:
                    parent, on = ids[id(item.parent)], "step"
                elif steps:
                    parent, on = procedure_id, "procedure"
                else:
                    parent, on = sid, "section"
                piece("warning", fresh(f"{sid}__warning-{number:03d}"), parent, section,
                      item.first, item.last, {**item.attrs, "attached_to": on}, body)
            else:
                piece("term", fresh(f"{sid}__term-{number:03d}"), sid, section,
                      item.first, item.last,
                      {**item.attrs, "definition": "\n".join([item.rest, *item.tail])}, body)
    return pieces


def _count_items(scanned: list[_Line], first: int, end: int,
                 headings: frozenset) -> int:
    """Ordered-list items in lines ``first..end`` (0-based, end exclusive),
    counted without building a step: an item at the margin, or one indented
    under the item above it."""
    columns: list[int] = []
    count = 0
    blank_seen = False
    for i in range(first, end):
        line = scanned[i]
        if line.dropped:
            continue
        if line.fence:
            if line.fence == "open":
                while columns and _indent(line.raw) < columns[-1]:
                    columns.pop()
            blank_seen = False
            continue
        if _is_blank(line):
            blank_seen = True
            continue
        indent = _indent(line.visible)
        hit = _ORDERED.match(line.visible)
        lazy = not blank_seen and _is_plain(line.visible.strip(), hit,
                                             marker_at(scanned, i, headings))
        blank_seen = False
        if not lazy:
            while columns and indent < columns[-1]:
                columns.pop()
        if hit is not None and (columns or indent <= 3):
            count += 1
            columns.append(indent + len(hit.group(2)) + len(hit.group(3)))
    return count


def _cited(scanned: list[_Line], piece: Piece) -> bool:
    """Every line of the piece's text is in the lines it cites, in order."""
    lines = [l.visible for l in scanned[piece.first_line - 1:piece.last_line]
             if not l.dropped]
    row = col = 0
    for want in piece.text.split("\n"):
        if not want:
            continue
        while row < len(lines):
            at = lines[row].find(want, col)
            if at >= 0:
                col = at + len(want)
                break
            row, col = row + 1, 0
        else:
            return False
    return True


def check_conservation(text: str, pieces: list[Piece]) -> list[Violation]:
    """Recount from the source. An empty list means every check holds.

    * ``warning_count``: marker lines in the file == warning pieces, in total
      and for each type.
    * ``step_count``: ordered-list items in each section == its steps, sub-steps
      included; a section has a procedure exactly when it has an item; and
      items in the whole file == steps in the whole file.
    * ``term_count``: term entries == term pieces.
    * ``text_hash``: each piece's hash is of its text, and its text is in the
      lines it cites. A section's and a procedure's text IS those lines.
    * ``parent``: a step belongs to a procedure or a step, a warning to a step,
      procedure or section that exists, and no id is used twice.
    """
    text = normalise_newlines(text)
    scanned = _scan(text)
    out: list[Violation] = []

    def is_setext(first_line: int) -> bool:
        return 1 <= first_line <= len(scanned) and bool(scanned[first_line - 1].setext)
    by_kind: dict[str, list[Piece]] = {}
    for p in pieces:
        by_kind.setdefault(p.kind, []).append(p)

    def of(kind: str) -> list[Piece]:
        return by_kind.get(kind, [])

    sections = of("section")
    headings = frozenset(
        i for s in sections if s.attrs.get("heading")
        for i in range(s.first_line - 1,
                       s.first_line + (1 if is_setext(s.first_line) else 0)))

    markers: dict[str, int] = {}
    for i in range(len(scanned)):
        hit = marker_at(scanned, i, headings)
        if hit is not None:
            markers[hit[0]] = markers.get(hit[0], 0) + 1
    if sum(markers.values()) != len(of("warning")):
        out.append(Violation("warning_count", 0, sum(markers.values()), len(of("warning"))))
    for kind in (*WARNING_TYPES, UNTYPED):
        got = sum(1 for w in of("warning") if w.attrs.get("type") == kind)
        if markers.get(kind, 0) != got:
            out.append(Violation("warning_count", 0, markers.get(kind, 0), got))

    total = 0
    entries = 0
    procedures = {p.section_id for p in of("procedure")}
    for section in sections:
        heading = str(section.attrs.get("heading", ""))
        body_first = (section.first_line - 1
                      + ((2 if is_setext(section.first_line) else 1)
                         if heading else 0))
        last = min(section.last_line, len(scanned))     # a bad span fails text_hash
        expected = _count_items(scanned, body_first, last, headings)
        total += expected
        got = sum(1 for s in of("step") if s.section_id == section.piece_id)
        if expected != got or (expected > 0) != (section.piece_id in procedures):
            out.append(Violation("step_count", section.first_line, expected, got))
        glossary = heading.strip().casefold() in GLOSSARY_HEADINGS
        entries += sum(1 for i in range(max(body_first, 0), last)
                       if term_at(scanned, i, headings, glossary) is not None)
    if total != len(of("step")):
        out.append(Violation("step_count", 0, total, len(of("step"))))
    if entries != len(of("term")):
        out.append(Violation("term_count", 0, entries, len(of("term"))))

    for p in pieces:
        ok = 1 <= p.first_line <= p.last_line <= len(scanned) and _sha(p.text) == p.text_sha256
        if ok and p.kind in ("section", "procedure"):
            ok = p.text == span_text(scanned, p.first_line, p.last_line)
        elif ok:
            ok = _cited(scanned, p)
        if not ok:
            out.append(Violation("text_hash", p.first_line, 1, 0))

    ids = [p.piece_id for p in pieces]
    if len(set(ids)) != len(ids):
        out.append(Violation("parent", 0, len(ids), len(set(ids))))
    kind_of = {p.piece_id: p.kind for p in pieces}
    allowed = {"step": ("procedure", "step"), "warning": ("step", "procedure", "section"),
               "term": ("section",), "procedure": ("section",)}
    for p in pieces:
        if p.kind in allowed and kind_of.get(p.parent_id) not in allowed[p.kind]:
            out.append(Violation("parent", p.first_line, 1, 0))
    return out


def extract_structure(text: str, doc_id: str, title: Optional[str] = None) -> list[Piece]:
    """Every rule-found piece of one markdown playbook, in file order.

    Raises ``ConservationError`` if a conservation check fails, and whatever
    the chunker raises for a file it refuses.
    """
    text = normalise_newlines(text)
    pieces = _extract(text, doc_id, title)
    for p in pieces:
        if not p.piece_id.startswith(doc_id):
            raise StructureError(f"{doc_id}: a piece id does not start with the document id")
    violations = check_conservation(text, pieces)
    if violations:
        raise ConservationError(doc_id, violations)
    return pieces


#: A page IRI's longest form: the reader refuses a longer one.
PAGE_IRI_MAX = 256


def stamp(pieces: list[Piece], *, doc_id: str, source: str, path: str,
          revision: str, access_scope: str,
          page_iri: Optional[str] = None) -> list[dict]:
    """Rows carrying what every piece must carry: its source and its scope.

    Refuses an empty source, path, commit or scope. A source with no declared
    scope is not ingested as open (contract section 3). A structural piece
    needs no review, so ``review_required`` is False and no status is set.

    ``page_iri`` is given only for a documentation page (saf, 2027-01-01): the
    page's own IRI, the same on every piece, which the reader asks ``can_read``
    about. It never replaces ``access_scope``, which stays a label that admits
    nobody. Given, it must be non-empty, hold no whitespace and be at most
    ``PAGE_IRI_MAX`` characters. Not given, no row has the key.
    """
    missing = [name for name, value in (("source", source), ("path", path),
                                        ("revision", revision),
                                        ("access_scope", access_scope))
               if not str(value or "").strip()]
    if missing:
        raise StructureError(
            f"{doc_id}: every piece must carry a source and a scope; "
            f"missing {', '.join(missing)}")
    if page_iri is not None and not page_iri_ok(page_iri):
        raise StructureError(f"{doc_id}: page_iri is empty, holds whitespace or is too long")
    extra = {} if page_iri is None else {"page_iri": page_iri}
    return [{
        "piece_id": p.piece_id, "kind": p.kind, "doc_id": doc_id,
        "parent_id": p.parent_id, "section_id": p.section_id,
        "heading_path": list(p.heading_path),
        "first_line": p.first_line, "last_line": p.last_line,
        "text": p.text, "text_sha256": p.text_sha256,
        "found_by": p.found_by, "review_required": False,
        "source": source, "path": path, "revision": revision,
        "access_scope": access_scope, **extra,
        **{f"attr_{k}": v for k, v in p.attrs.items()},
    } for p in pieces]


def page_iri_ok(value) -> bool:
    """A string, non-empty, with no whitespace, at most ``PAGE_IRI_MAX`` long."""
    return (isinstance(value, str) and 0 < len(value) <= PAGE_IRI_MAX
            and not any(c.isspace() for c in value))


def counts_by_kind(pieces) -> dict:
    out: dict[str, int] = {}
    for p in pieces:
        kind = p["kind"] if isinstance(p, dict) else p.kind
        out[kind] = out.get(kind, 0) + 1
    return out

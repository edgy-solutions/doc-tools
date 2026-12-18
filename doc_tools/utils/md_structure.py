"""Playbook structure, found by rules: sections, procedures, steps, marked
warnings and glossary terms.

The contract is ``docs/contracts/playbook-structure.md``. This module is its
first build and covers only what a RULE can find. It calls no model, reads no
store and writes nothing. Tool mentions, proposed warnings and terms outside a
glossary are found by a model in the contract and are NOT built here.

What a rule finds
-----------------
* **Section**: every heading the chunker places (``md_chunks.layout``), with
  the lines it owns up to the next heading of any level. Text before the first
  heading, and a file with no heading, are sections too; they take the section
  id the chunker gives their chunk, so a section joins its chunk by id.
* **Procedure**: a section that owns at least one ordered-list item. One
  procedure per section, however many lists the section holds.
* **Step**: one ordered-list item at the list's own indent, with the lines that
  continue it. A nested list is part of its parent step's text and is not a
  step. Steps laid out as a table are not found.
* **Warning**: a line that starts with a declared marker (``MARKERS`` below),
  with the lines that continue it. Its type is the marker's, never a guess: a
  marker that is not ``warning``, ``caution`` or ``note`` is ``untyped``. It
  attaches to the step it sits inside, else to its section's procedure, else
  to its section.
* **Term**: an entry in a section whose heading is a glossary heading
  (``GLOSSARY_HEADINGS``), written ``**Term**: definition`` or as a definition
  list (a term line, then a line starting ``: ``).

Every piece's text is the source lines it cites, with HTML comments cut out as
the chunker cuts them, and nothing else changed. Lines are 1-based, inclusive.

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
    MarkdownChunkError, _Line, _scan, document_title, layout, split_markdown,
)

FOUND_BY_STRUCTURE = "structure"

WARNING_TYPES = ("warning", "caution", "note")
UNTYPED = "untyped"
# A label that marks a warning but is none of the three types. Stored untyped
# and counted; never guessed into a type (contract section 5).
UNTYPED_LABELS = ("danger", "important", "attention", "notice", "hazard", "tip")
# The declared marker forms. A label is one of the words above.
MARKERS = (
    "> [!LABEL]            an alert block; ANY label is a marker",
    "**Label:** / **Label**:   a bold label at the start of a line, any case",
    "__Label:__ / __Label__:   the same with underscores",
    "LABEL:                a bare label in capitals at the start of a line",
    "any of the three label forms after a leading '>'",
)
GLOSSARY_HEADINGS = ("terms", "glossary", "definitions", "terminology",
                     "terms and definitions")

_ALERT = re.compile(r"^>\s*\[!([A-Za-z]+)\]")
_BOLD_LABEL = re.compile(
    r"^(\*\*|__)([A-Za-z]+)(?::\1|\1\s*:)")
_CAPS_LABEL = re.compile(r"^([A-Z]{3,}):(?=\s|$)")
_ORDERED = re.compile(r"^( {0,3})(\d{1,9}[.)])([ \t]+)\S")
_BULLET = re.compile(r"^[-*+][ \t]+")
_TERM = re.compile(
    r"^(?:[-*+][ \t]+)?(\*\*|__)(?:(.+?):\1|(.+?)\1\s*(?::|--?|–|—))\s+(\S.*)$")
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


def marker_of(line: _Line) -> Optional[tuple[str, str]]:
    """``(type, marker)`` if this line starts a marked warning, else None.

    Indentation is ignored on purpose, so a marker in an indented code block
    is still read as a warning: showing a doubtful warning costs less than
    hiding a real one. A fenced block is the way to quote a marker.
    """
    if line.dropped or line.fence:
        return None
    text = line.visible.strip()
    quoted = False
    alert = _ALERT.match(text)
    if alert:
        label = alert.group(1).lower()
        return (label if label in WARNING_TYPES else UNTYPED, alert.group(0))
    if text.startswith(">"):
        text, quoted = text[1:].lstrip(), True
    for pattern, group in ((_BOLD_LABEL, 2), (_CAPS_LABEL, 1)):
        hit = pattern.match(text)
        if hit is None:
            continue
        label = hit.group(group).lower()
        if label in WARNING_TYPES:
            return (label, ("> " if quoted else "") + hit.group(0))
        if label in UNTYPED_LABELS:
            return (UNTYPED, ("> " if quoted else "") + hit.group(0))
    return None


def _is_blank(line: _Line) -> bool:
    return not line.fence and not line.visible.strip()


def _term_of(line: _Line) -> Optional[tuple[str, str]]:
    if line.dropped or line.fence or marker_of(line) is not None:
        return None
    hit = _TERM.match(line.visible.strip())
    if hit is None:
        return None
    return ((hit.group(2) or hit.group(3)).strip(), hit.group(4).strip())


@dataclass
class _Open:
    """A step, warning or term whose last line is not known yet."""
    kind: str
    first: int                      # 0-based line index
    last: int
    attrs: dict
    column: int = 0                 # a step's content column
    in_step: Optional["_Open"] = None
    quoted: bool = False            # a warning written in a block quote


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
                    "end": end, "heading": node.heading.heading})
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


def _walk(scanned: list[_Line], body_first: int, end: int, glossary: bool) -> list[_Open]:
    """The steps, warnings and terms in one section's own lines."""
    found: list[_Open] = []
    step: Optional[_Open] = None
    warning: Optional[_Open] = None
    term: Optional[_Open] = None
    fence_in_step = False
    blank_seen = False

    def close_step() -> None:
        nonlocal step
        step = None

    def close_inline() -> None:
        nonlocal warning, term
        warning = term = None

    for i in range(body_first, end):
        line = scanned[i]
        if line.dropped:
            continue
        if line.fence:
            if line.fence == "open":
                close_inline()
                fence_in_step = step is not None and _indent(line.raw) >= step.column
                if not fence_in_step:
                    close_step()
            if fence_in_step and step is not None:
                step.last = i
            blank_seen = False
            continue
        if _is_blank(line):
            close_inline()
            blank_seen = True
            continue

        indent = _indent(line.visible)
        text = line.visible.strip()
        inside = step is not None and indent >= step.column
        marker = marker_of(line)
        ordered = _ORDERED.match(line.visible)

        if step is not None and not inside:
            lazy = (not blank_seen and marker is None and ordered is None
                    and not text.startswith(">") and not _BULLET.match(text)
                    and not text.startswith("|"))
            if lazy:
                inside = True
            else:
                close_step()
                close_inline()
        blank_seen = False

        if inside:
            step.last = i
        elif ordered is not None:
            close_inline()
            marker_text = ordered.group(2)
            step = _Open("step", i, i, {"marker": marker_text},
                         column=len(ordered.group(1)) + len(marker_text) + len(ordered.group(3)))
            found.append(step)
            continue

        if marker is not None:
            term = None
            warning = _Open("warning", i, i, {"type": marker[0], "marker": marker[1]},
                            in_step=step if inside else None,
                            quoted=text.startswith(">"))
            found.append(warning)
            continue
        if warning is not None:
            if warning.quoted and not text.startswith(">"):
                warning = None
            elif (warning.in_step is None) == (not inside):
                warning.last = i
                continue
            else:
                warning = None
        if glossary:
            entry = _term_of(line)
            if entry is not None:
                term = _Open("term", i, i, {"term": entry[0], "definition": entry[1]})
                found.append(term)
                continue
            definition = _DEFINITION.match(text)
            if definition is not None and i > body_first:
                before = scanned[i - 1]
                named = (not before.dropped and not before.fence
                         and before.visible.strip() and term is None)
                if named:
                    term = _Open("term", i - 1, i, {
                        "term": before.visible.strip(),
                        "definition": definition.group(1).strip()})
                    found.append(term)
                    continue
            if term is not None:
                term.last = i
    return found


def _extract(text: str, doc_id: str, title: Optional[str]) -> list[Piece]:
    scanned = _scan(text)
    pieces: list[Piece] = []

    def piece(kind: str, piece_id: str, parent: str, section: dict,
              first: int, last: int, attrs: dict) -> Piece:
        body = span_text(scanned, first + 1, last + 1)
        made = Piece(kind=kind, piece_id=piece_id, parent_id=parent,
                     section_id=section["id"], heading_path=section["path"],
                     first_line=first + 1, last_line=last + 1, text=body,
                     text_sha256=_sha(body), attrs=attrs)
        pieces.append(made)
        return made

    for section in _sections(text, doc_id, title, scanned):
        span = _trim(scanned, section["first"], section["end"])
        if span is None:
            continue
        sid = section["id"]
        has_heading = bool(section["heading"])
        piece("section", sid, section["parent"], section, span[0], span[1],
              {"heading": section["heading"]})
        body_first = section["first"] + 1 if has_heading else section["first"]
        glossary = section["heading"].strip().casefold() in GLOSSARY_HEADINGS
        found = _walk(scanned, body_first, section["end"], glossary)

        steps = [f for f in found if f.kind == "step"]
        procedure_id = f"{sid}__procedure"
        if steps:
            piece("procedure", procedure_id, sid, section, span[0], span[1],
                  {"step_count": len(steps)})
        step_ids: dict[int, str] = {}
        counters = {"warning": 0, "term": 0}
        for item in found:
            if item.kind == "step":
                ordinal = len(step_ids) + 1
                step_ids[id(item)] = f"{procedure_id}__step-{ordinal:03d}"
                piece("step", step_ids[id(item)], procedure_id, section,
                      item.first, item.last, {"ordinal": ordinal, **item.attrs})
                continue
            counters[item.kind] += 1
            number = counters[item.kind]
            if item.kind == "warning":
                if item.in_step is not None:
                    parent, on = step_ids[id(item.in_step)], "step"
                elif steps:
                    parent, on = procedure_id, "procedure"
                else:
                    parent, on = sid, "section"
                piece("warning", f"{sid}__warning-{number:03d}", parent, section,
                      item.first, item.last, {**item.attrs, "attached_to": on})
            else:
                piece("term", f"{sid}__term-{number:03d}", sid, section,
                      item.first, item.last, dict(item.attrs))
    return pieces


def check_conservation(text: str, pieces: list[Piece]) -> list[Violation]:
    """Recount from the source. An empty list means every check holds.

    * ``warning_count``: marker lines in the file == warning pieces.
    * ``step_count``: ordered-list items under each procedure == its steps,
      and items in the whole file == steps in the whole file.
    * ``term_count``: glossary entries == term pieces.
    * ``text_hash``: each piece's text is the lines it cites.
    * ``parent``: a step belongs to a procedure, a warning to a step, procedure
      or section that exists, and no id is used twice.
    """
    scanned = _scan(text)
    out: list[Violation] = []
    by_kind: dict[str, list[Piece]] = {}
    for p in pieces:
        by_kind.setdefault(p.kind, []).append(p)

    def of(kind: str) -> list[Piece]:
        return by_kind.get(kind, [])

    markers = sum(1 for l in scanned if marker_of(l) is not None)
    if markers != len(of("warning")):
        out.append(Violation("warning_count", 0, markers, len(of("warning"))))

    def items(first_line: int, last_line: int) -> int:
        base: Optional[int] = None
        count = 0
        for l in scanned[first_line - 1:last_line]:
            if l.dropped or l.fence:
                continue
            hit = _ORDERED.match(l.visible)
            if hit is None:
                continue
            if base is None:
                base = len(hit.group(1))
            if len(hit.group(1)) == base:
                count += 1
        return count

    sections = of("section")
    total = 0
    procedures = {p.section_id: p for p in of("procedure")}
    for section in sections:
        expected = items(section.first_line + (1 if section.attrs.get("heading") else 0),
                         section.last_line)
        total += expected
        got = sum(1 for s in of("step") if s.section_id == section.piece_id)
        if expected != got or (expected > 0) != (section.piece_id in procedures):
            out.append(Violation("step_count", section.first_line, expected, got))
    if total != len(of("step")):
        out.append(Violation("step_count", 0, total, len(of("step"))))

    entries = 0
    for section in sections:
        if str(section.attrs.get("heading", "")).strip().casefold() not in GLOSSARY_HEADINGS:
            continue
        lines = scanned[section.first_line:section.last_line]
        for n, l in enumerate(lines):
            if _term_of(l) is not None:
                entries += 1
            elif (not l.dropped and not l.fence and marker_of(l) is None
                  and _DEFINITION.match(l.visible.strip()) and n > 0
                  and lines[n - 1].visible.strip() and not lines[n - 1].fence
                  and _term_of(lines[n - 1]) is None
                  and not _DEFINITION.match(lines[n - 1].visible.strip())):
                entries += 1
    if entries != len(of("term")):
        out.append(Violation("term_count", 0, entries, len(of("term"))))

    for p in pieces:
        cited = span_text(scanned, p.first_line, p.last_line)
        if not (1 <= p.first_line <= p.last_line <= len(scanned)) \
                or _sha(cited) != p.text_sha256 or _sha(p.text) != p.text_sha256:
            out.append(Violation("text_hash", p.first_line, 1, 0))

    ids = [p.piece_id for p in pieces]
    if len(set(ids)) != len(ids):
        out.append(Violation("parent", 0, len(ids), len(set(ids))))
    kind_of = {p.piece_id: p.kind for p in pieces}
    allowed = {"step": ("procedure",), "warning": ("step", "procedure", "section"),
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
    pieces = _extract(text, doc_id, title)
    for p in pieces:
        if not p.piece_id.startswith(doc_id):
            raise StructureError(f"{doc_id}: a piece id does not start with the document id")
    violations = check_conservation(text, pieces)
    if violations:
        raise ConservationError(doc_id, violations)
    return pieces


def stamp(pieces: list[Piece], *, doc_id: str, source: str, path: str,
          revision: str, access_scope: str) -> list[dict]:
    """Rows carrying what every piece must carry: its source and its scope.

    Refuses an empty source, path, commit or scope. A source with no declared
    scope is not ingested as open (contract section 3). A structural piece
    needs no review, so ``review_required`` is False and no status is set.
    """
    missing = [name for name, value in (("source", source), ("path", path),
                                        ("revision", revision),
                                        ("access_scope", access_scope))
               if not str(value or "").strip()]
    if missing:
        raise StructureError(
            f"{doc_id}: every piece must carry a source and a scope; "
            f"missing {', '.join(missing)}")
    return [{
        "piece_id": p.piece_id, "kind": p.kind, "doc_id": doc_id,
        "parent_id": p.parent_id, "section_id": p.section_id,
        "heading_path": list(p.heading_path),
        "first_line": p.first_line, "last_line": p.last_line,
        "text": p.text, "text_sha256": p.text_sha256,
        "found_by": p.found_by, "review_required": False,
        "source": source, "path": path, "revision": revision,
        "access_scope": access_scope, **{f"attr_{k}": v for k, v in p.attrs.items()},
    } for p in pieces]


def counts_by_kind(pieces) -> dict:
    out: dict[str, int] = {}
    for p in pieces:
        kind = p["kind"] if isinstance(p, dict) else p.kind
        out[kind] = out.get(kind, 0) + 1
    return out

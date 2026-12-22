"""Chunk extraction from a markdown playbook for Weaviate ingest.

The only other chunker in the tree is ``xml_chunks.py`` (RDF graph -> chunks).
There was no markdown chunker and no heading splitter; this is it. The contract
is ``docs/contracts/playbook-kind.md`` section 3, and every strict choice below
is downstream of one consumer question -- *"how do we do this"* -- answered with
a citation of the form **repo + path + heading**. A citation that moves between
runs on the same bytes is worse than none, because it is checkable and wrong.

What is split, and what is a chunk
----------------------------------
ATX headings (``#`` .. ``######``) and setext titles are the structure. A
heading inside a fenced code block (three backticks or three tildes) is NOT
one: a shell comment in a runbook step is not a section.

RULED 2026-12-22: a setext title (a line underlined with ``=`` or ``-``) is a
title, the same as its ATX form: ``=`` is level 1, ``-`` is level 2. The
heading is the ONE line directly above the underline, and that line must be
paragraph text (not blank, indented at most three spaces, not an ATX heading,
not an underline, not a list item, block quote or rule across the page
(``***``), not in a fence, comment or
front matter, and still holding text once comments are cut). THIS BUILD'S
CHOICE, NOT RULED: the line above the heading line must not be paragraph text
either, so a paragraph of two or more lines followed by ``---`` stays prose
(CommonMark would read the whole paragraph as the heading; the verbatim rule
reads a heading from one line). The underline belongs to the heading: it is in
the chunk's text, and it is not the heading's own prose, so a setext heading
followed by nothing but its underline gets no chunk.

RULED 2026-12-22: line endings are normalised to LF before chunking
(``\\r\\n`` and a lone ``\\r`` both become ``\\n``), and spans count on the
normalised text. No heading, chunk text or id carries a carriage return.

RULED 2026-12-17, two more places a ``#`` line is never a heading:

  - Inside an HTML comment. A comment opens at ``<!--`` outside a fence and
    closes at the next ``-->``, which may share the opener's dashes
    (``<!-->`` and ``<!--->`` are whole comments, as in CommonMark); a line
    that BEGINS inside an open comment is
    not a heading.
    RULED 2026-12-17, later the same day: the comment's text is in NO chunk,
    so it is not searchable, and a comment that never closes REFUSES the file
    with an error naming the line it opened on. A chunk's text is therefore
    its line span with comments cut out, not the span verbatim; a line the
    cut leaves empty is dropped.
    RULED 2026-12-18: a comment on a heading line is cut from the HEADING
    too. The heading is the line's text with comments cut out; the line it
    is read from is still verbatim in the source.
  - Inside YAML front matter. Front matter is a first line of exactly ``---``
    and everything up to the next line of exactly ``---`` or ``...``. It holds
    no heading and is in NO chunk: the text before the first heading starts
    after it. A first ``---`` with no closing line is not front matter.

One chunk per LEAF heading -- a heading with no deeper heading under it. Its
ancestors are carried as the heading path. Consequences, stated because they
are choices and not accidents:

  - The text a NON-leaf heading carries between itself and its first child, and
    any text before the first heading, is in no chunk. It is still in the
    outline (the pass returns every heading), so it is not invisible, but it is
    not retrievable. Contract section 3 says leaf; widening it is a contract
    change (section 11).
  - A chunk's text is its own heading line plus the body beneath it up to the
    next heading, stripped. The heading line is included so BM25 sees it.

``chunk_id`` is derived from the heading PATH, never from position
------------------------------------------------------------------
``f"{doc_id}_{heading_path_slug}_{sha1(text)[:12]}"``, the same idea as
``xml_chunks.py``: ``_index_chunk`` hashes ``chunk_id`` into the Weaviate uuid,
so a re-ingest overwrites rather than duplicates, and a re-parse that REORDERS
two sections must not re-mint either id. Two chunks identical in path and text
are the same chunk; the second is dropped, deliberately.

Section ids are path-derived too. A heading that repeats an earlier sibling's
path gets a ``_2`` suffix: the one place an ordinal appears, and only on a
collision.

Two invariants, enforced in code
--------------------------------
1. A chunk's heading is read from a line that is a verbatim substring of the
   source text, and is that line's heading text with HTML comments cut out, or
   this module raises ``MarkdownChunkError``. Where the line holds no comment
   the heading itself is a verbatim substring. A heading that is not in the file it cites is
   the failure this design exists to prevent (compare
   ``passes/document.py::_verify``).
2. A file with NO heading gets exactly one chunk, marked ``synthetic: True`` with
   an empty heading -- never silently. An empty heading that looks read is
   indistinguishable from one that could not be read. A file with no text at all
   raises: there is nothing to cite.

Provenance
----------
Every chunk carries ``{source, path, heading}``. ``source`` is the repo URL and
``path`` the repo-relative file path; both are plain inputs here, because this
module reads no repo. ``page`` is ABSENT: a markdown file has no pages, and
``_page_property`` already maps anything that is not a clean integer to None.

NO MOCK CONTENT. Nothing here substitutes text for text it could not read; a
failure raises.
"""
from __future__ import annotations

import hashlib
import posixpath
import re
from dataclasses import dataclass, replace
from typing import Optional

_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
_CLOSING_HASHES = re.compile(r"(?:^|[ \t]+)#+[ \t]*$")
_UNDERLINE = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_PARA_TEXT = re.compile(r"^ {0,3}\S")
_LIST_OR_QUOTE = re.compile(r"^ {0,3}(?:[-*+]|\d{1,9}[.)])(?:[ \t]|$)|^ {0,3}>")
# A rule across the page: three or more of one of * _ - with only spaces between.
_THEMATIC_BREAK = re.compile(r"^ {0,3}([*_-])[ \t]*(?:\1[ \t]*){2,}$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_CODE_SPAN = re.compile(r"(`+)(?!`).*?(?<!`)\1(?!`)")
_COMMENT_OPEN = "<!--"
_COMMENT_CLOSE = "-->"
_FRONT_MATTER_OPEN = "---"
_FRONT_MATTER_CLOSE = ("---", "...")
_UNSAFE = re.compile(r"[^a-z0-9]+")
PATH_SEP = "__"


class MarkdownChunkError(RuntimeError):
    """An invariant broke, or there was nothing to chunk. Never swallowed."""


class UnclosedCommentError(MarkdownChunkError):
    """An HTML comment opens and never closes. ``line`` is 1-based.

    Its own type so a caller that logs no message text -- a message can quote
    the document -- can still report the line, which quotes nothing.
    """

    def __init__(self, line: int):
        self.line = line
        super().__init__(
            f"line {line}: an HTML comment opens with '<!--' and never "
            f"closes; refusing the file rather than hiding everything after it")


@dataclass(frozen=True)
class MdHeading:
    """One heading, ATX or setext, as read, with enough to verify it against the source."""

    level: int
    heading: str           # the text after the hashes, closing hashes removed
    heading_source: str    # the whole printed line, verbatim
    line: int              # 0-based line index in the source
    setext: bool = False   # read from a line plus an underline on the next line

    @property
    def body_start(self) -> int:
        """The first line that can be the heading's own prose: the underline
        of a setext heading belongs to the heading."""
        return self.line + (2 if self.setext else 1)


@dataclass(frozen=True)
class MdNode:
    """A heading placed in the tree: its path, its path-derived id, its parent."""

    heading: MdHeading
    path: tuple            # ancestor headings' text, ending with this one's
    section_id: str
    parent_id: str         # parent section id, or the doc_id at the top level
    is_leaf: bool


def playbook_doc_id(repo_name: str, repo_path: str) -> str:
    """``f"{repo_name}.{extension_stripped_repo_relative_path}"``.

    The DDS asset builds ``f"{repo_name}.{repo_path}"``; this is the same shape
    with the extension removed. A path-fragment doc_id is an already-known shape
    in this repo (``manifest-doc-id-can-be-a-path-fragment``), not a new one.
    """
    if not repo_name or not repo_path:
        raise MarkdownChunkError("a doc_id needs both a repo name and a path")
    norm = repo_path.replace("\\", "/").lstrip("/")
    stem, _ext = posixpath.splitext(norm)
    return f"{repo_name}.{stem}"


def slug(heading: str) -> str:
    """Lower-case ``[a-z0-9]`` runs joined by ``-``. Never empty."""
    return _UNSAFE.sub("-", heading.lower()).strip("-") or "untitled"


def document_title(doc_id: str) -> str:
    """The document's own name, for the text that is under no heading at all.

    RULED 2026-11-07: text before the first heading becomes a chunk under the
    DOCUMENT TITLE, and the title is the FILE -- ``playbook_doc_id`` mints
    ``f"{repo_name}.{stem}"``, so this is that stem's last path segment.

    Deriving it from the file and not from the first H1 is the deliberate half
    of that ruling. Under the non-leaf rule below the first H1 now gets a chunk
    of its OWN text, so titling the preamble with the H1 would put two
    different chunks at one citation path and leave ``section_id`` as the only
    thing separating them. The preamble belongs to the document, not to a
    section it is not inside, so it cites as the file.
    """
    tail = doc_id.rsplit("/", 1)[-1]
    if "/" not in doc_id and "." in tail:
        # No directory in the repo path, so the doc_id is "<repo>.<stem>".
        tail = tail.split(".", 1)[1]
    return tail or doc_id


def front_matter_lines(lines: list[str]) -> int:
    """How many leading lines are YAML front matter, closing line included.

    Zero unless line 1 is exactly ``---`` and a later line is exactly ``---``
    or ``...``. An opening line with no closing line is a thematic break and
    the file has no front matter: guessing where unclosed metadata ends would
    drop real text from every chunk.
    """
    if not lines or lines[0].lstrip("\ufeff").rstrip() != _FRONT_MATTER_OPEN:
        return 0
    for index in range(1, len(lines)):
        if lines[index].rstrip() in _FRONT_MATTER_CLOSE:
            return index + 1
    return 0


@dataclass(frozen=True)
class _Line:
    """One source line as the chunker sees it."""
    raw: str
    visible: str            # ``raw`` with HTML comment text cut out
    structural: bool        # may be a heading: not front matter, fence or comment
    dropped: bool           # front matter, or emptied by cutting a comment
    fence: str = ""         # "open", "in" or "close" for a fenced code block line
    setext: int = 0         # level, on the text line of a setext heading
    underline: bool = False  # the underline line of a setext heading


def normalise_newlines(text: str) -> str:
    """``\\r\\n`` and a lone ``\\r`` become ``\\n``. RULED 2026-12-22: every
    reader of the text starts here, so spans count on the same lines for LF
    and CRLF files and no carriage return reaches a heading or a chunk."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _cut_pieces(raw: str, inside: bool) -> tuple[list[str], bool]:
    """The runs of ``raw`` outside any comment, in order, and whether a
    comment is open after it. Two neighbouring runs had a comment between."""
    kept: list[str] = []
    at = 0
    while True:
        if inside:
            close = raw.find(_COMMENT_CLOSE, at)
            if close < 0:
                return kept, True
            inside, at = False, close + len(_COMMENT_CLOSE)
        else:
            # `<!--` quoted in an inline code span opens nothing.
            rest = _CODE_SPAN.sub(lambda m: " " * len(m.group(0)), raw[at:])
            opened = rest.find(_COMMENT_OPEN)
            if opened < 0:
                kept.append(raw[at:])
                return kept, False
            kept.append(raw[at:at + opened])
            # The close may share the opener's dashes: `<!-->` and `<!--->`
            # are whole comments in CommonMark, so look from the first dash.
            inside, at = True, at + opened + len(_COMMENT_OPEN) - 2


def _cut_comments(raw: str, inside: bool) -> tuple[str, bool]:
    """``raw`` without its comment text, and whether a comment is open after it."""
    kept, inside = _cut_pieces(raw, inside)
    return "".join(kept), inside


def _close_gaps(pieces: list[str]) -> str:
    """Join the runs around cut comments, for a HEADING only.

    Where a comment had whitespace on both sides, the two runs of whitespace
    become one space. Nothing else moves: spacing that no comment touched,
    and a cut with text hard against either side, stay as written.
    """
    out = pieces[0] if pieces else ""
    for piece in pieces[1:]:
        if out[-1:].isspace() and piece[:1].isspace():
            out = out.rstrip() + " " + piece.lstrip()
        else:
            out += piece
    return out


def _scan(text: str) -> list[_Line]:
    """Classify every line once, for the heading reader and the chunker alike.

    Raises on an HTML comment that never closes. Reading it as CommonMark does
    (open to the end of the file) would cut every later line out of every
    chunk and report nothing.
    """
    lines = normalise_newlines(text).splitlines()
    front = front_matter_lines(lines)
    out: list[_Line] = []
    fence: Optional[str] = None
    in_comment = False
    opened_on = 0
    for index, raw in enumerate(lines):
        if index < front:
            out.append(_Line(raw, "", False, True))
            continue
        if fence is None:
            began_in_comment = in_comment
            visible, in_comment = _cut_comments(raw, in_comment)
            if in_comment and not began_in_comment:
                opened_on = index
            if began_in_comment:
                # A fence marker in a comment opens nothing.
                out.append(_Line(raw, visible, False, not visible.strip()))
                continue
            marker = _FENCE.match(raw)
            if marker is None:
                emptied = bool(raw.strip()) and not visible.strip()
                out.append(_Line(raw, visible, True, emptied))
                continue
            # A fence opens here. Nothing on its line is a comment.
            run = marker.group(1)
            fence = run[0] * len(run)
            in_comment = False
            out.append(_Line(raw, raw, False, False, "open"))
            continue
        marker = _FENCE.match(raw)
        where = "in"
        if marker:
            run = marker.group(1)
            if run[0] == fence[0] and len(run) >= len(fence):
                fence = None
                where = "close"
        out.append(_Line(raw, raw, False, False, where))
    if in_comment:
        raise UnclosedCommentError(opened_on + 1)
    return _mark_setext(out)


def _is_paragraph_text(line: _Line) -> bool:
    """A line a paragraph, and so a setext heading, can be made of."""
    if not line.structural or line.dropped:
        return False
    for seen in (line.raw, line.visible):
        if (_ATX.match(seen) or _UNDERLINE.match(seen)
                or _LIST_OR_QUOTE.match(seen) or _THEMATIC_BREAK.match(seen)):
            return False
    return _PARA_TEXT.match(line.visible) is not None


def _mark_setext(lines: list[_Line]) -> list[_Line]:
    """Tag each setext heading's text line and underline line.

    The text line must be paragraph text and the line above it must not be:
    this build reads a heading from one line, so a longer paragraph followed
    by an underline stays prose.
    """
    out = list(lines)
    for i in range(1, len(lines)):
        under = _UNDERLINE.match(lines[i].raw)
        if under is None or not lines[i].structural or lines[i].dropped:
            continue
        if not _is_paragraph_text(lines[i - 1]):
            continue
        if i >= 2 and _is_paragraph_text(lines[i - 2]):
            continue
        out[i - 1] = replace(lines[i - 1], setext=1 if under.group(1)[0] == "=" else 2)
        out[i] = replace(lines[i], underline=True)
    return out


def _joined(scanned: list[_Line], start: int, end: int) -> str:
    return "\n".join(l.visible for l in scanned[start:end] if not l.dropped).strip()


def read_headings(text: str) -> list[MdHeading]:
    """Every ATX and setext heading in ``text``, in order.

    Not a heading: a ``#`` line inside a fenced code block, inside an HTML
    comment, or inside YAML front matter (the last two RULED 2026-12-17).
    Raises on an HTML comment that never closes.
    """
    found: list[MdHeading] = []
    for index, line in enumerate(_scan(text)):
        if not line.structural:
            continue
        raw = line.raw
        if line.setext:
            found.append(MdHeading(level=line.setext, heading=_setext_text(raw),
                                   heading_source=raw.rstrip(), line=index,
                                   setext=True))
            continue
        read = _heading_of(raw)
        if read is None:
            continue
        found.append(MdHeading(level=read[0], heading=read[1],
                               heading_source=raw.rstrip(), line=index))
    return found


def _setext_text(raw: str) -> str:
    """The text of a setext heading line: comments cut as an ATX heading's
    are (same pieces, same gap closing), then stripped."""
    pieces, _ = _cut_pieces(raw, False)
    return (_close_gaps(pieces) if len(pieces) > 1 else pieces[0]).strip()


def _heading_of(raw: str) -> Optional[tuple[int, str]]:
    """The level and text of the heading on ``raw``, a line that does not
    begin inside a comment; None when it holds no heading."""
    if _ATX.match(raw) is None:
        return None             # the RAW line decides whether this is a heading
    pieces, _ = _cut_pieces(raw, False)
    hit = _ATX.match(_close_gaps(pieces) if len(pieces) > 1 else pieces[0])
    if hit is None:
        return None
    body = _CLOSING_HASHES.sub("", hit.group(2) or "").strip()
    if not body:
        return None             # a bare hash names nothing and cannot be cited
    return len(hit.group(1)), body


def _verify(heading: MdHeading, text: str) -> None:
    source = heading.heading_source
    if _COMMENT_OPEN in source:
        # A comment may have been cut from the line, so the heading is not a
        # substring of it. It must be exactly what the line reads as: a
        # heading that still held the comment's text fails here.
        if heading.setext:
            found = _setext_text(source) == heading.heading
        else:
            read = _heading_of(source)
            found = read is not None and read[1] == heading.heading
    else:
        found = heading.heading in source
    if source not in text or not found:
        raise MarkdownChunkError(
            f"heading {heading.heading!r} (line {heading.line + 1}) is not a "
            f"verbatim substring of the source; a heading that cannot be found "
            f"in the file it cites cannot be cited")


def layout(text: str, doc_id: str) -> list[MdNode]:
    """Every heading placed in the tree, verified against ``text``.

    The one place ids are minted, shared by the chunker and the outline pass so
    they cannot disagree. A level that skips a depth nests under the deepest open
    heading rather than inventing an ancestor.
    """
    text = normalise_newlines(text)
    headings = read_headings(text)
    for h in headings:
        _verify(h, text)
    stack: list[tuple[MdHeading, str, tuple]] = []   # heading, section id, path
    seen: dict[str, int] = {}
    nodes: list[MdNode] = []
    for i, h in enumerate(headings):
        while stack and stack[-1][0].level >= h.level:
            stack.pop()
        path = (stack[-1][2] if stack else ()) + (h.heading,)
        base = f"{doc_id}_{PATH_SEP.join(slug(p) for p in path)}"
        n = seen.get(base, 0) + 1
        seen[base] = n
        sid = base if n == 1 else f"{base}_{n}"
        is_leaf = i + 1 >= len(headings) or headings[i + 1].level <= h.level
        nodes.append(MdNode(heading=h, path=path, section_id=sid,
                            parent_id=stack[-1][1] if stack else doc_id,
                            is_leaf=is_leaf))
        stack.append((h, sid, path))
    return nodes


def split_markdown(text: str, doc_id: str, title: str = "") -> list[dict]:
    """Chunk units of ``text``, without provenance.

    Each dict: ``text, doc_id, chunk_id, section_id, heading, heading_path,
    level, synthetic``.

    RULED 2026-11-07, AND IT MOVES CITATIONS (contract section 11), which is
    why it is taken before any production corpus exists. Two changes:

      * EVERY heading with prose of its own becomes a chunk, not only a leaf,
        carrying that heading's path.
      * Text before the first heading becomes a chunk under the document
        title (see ``document_title``).

    The leaf-only rule it replaces left text under a non-leaf heading, and text
    before the first heading, in NO chunk and therefore unretrievable -- in the
    fixture, the one sentence that says when to use the runbook at all.

    A HEADING WITH NO PROSE OF ITS OWN YIELDS NO CHUNK, leaf or not. A chunk
    holding only its own heading line retrieves nothing, and an empty node
    counted as coverage is worse than a missing one; two of the fixture's ten
    headings are in that state deliberately. If NO heading has prose this
    RAISES rather than returning an empty list -- zero chunks off a file with
    headings is the silent-success shape this repo has paid for before.
    """
    if not doc_id:
        raise MarkdownChunkError("doc_id is required: every chunk_id is prefixed with it")
    if not text.strip():
        raise MarkdownChunkError(f"{doc_id}: no text to chunk")

    text = normalise_newlines(text)
    nodes = layout(text, doc_id)
    scanned = _scan(text)
    if not nodes:
        body = _joined(scanned, 0, len(scanned))
        if not body:
            raise MarkdownChunkError(
                f"{doc_id}: nothing but front matter and HTML comments, so "
                f"there is nothing to chunk")
        return [{
            "text": body, "doc_id": doc_id,
            "chunk_id": _chunk_id(doc_id, "", body),
            "section_id": f"{doc_id}_synthetic", "heading": "",
            "heading_path": [], "level": 0, "synthetic": True,
        }]

    out: list[dict] = []
    seen_ids: set[str] = set()
    taken_sections = {n.section_id for n in nodes}

    # Text before the first heading. Its section id is minted here and not in
    # `layout`, because `layout` reads headings that are IN the source and this
    # one is not -- keeping the verbatim invariant exactly as strict as it was.
    lead = _joined(scanned, 0, nodes[0].heading.line)
    if lead:
        name = title or document_title(doc_id)
        path_slug = slug(name)
        base = f"{doc_id}_{path_slug}"
        section_id, n = base, 2
        while section_id in taken_sections:   # a heading already holds that id
            section_id, n = f"{base}_{n}", n + 1
        taken_sections.add(section_id)
        chunk_id = _chunk_id(doc_id, path_slug, lead)
        seen_ids.add(chunk_id)
        out.append({
            "text": lead, "doc_id": doc_id, "chunk_id": chunk_id,
            "section_id": section_id, "heading": name, "heading_path": [name],
            "level": 0, "synthetic": False,
        })

    for i, node in enumerate(nodes):
        h = node.heading
        end = nodes[i + 1].heading.line if i + 1 < len(nodes) else len(scanned)
        own = _joined(scanned, h.body_start, end)
        if not own:
            continue            # no prose of its own, so nothing to retrieve
        body = _joined(scanned, h.line, end)
        path_slug = PATH_SEP.join(slug(p) for p in node.path)
        chunk_id = _chunk_id(doc_id, path_slug, body)
        if chunk_id in seen_ids:
            continue            # same path, same text: the same chunk
        seen_ids.add(chunk_id)
        out.append({
            "text": body, "doc_id": doc_id, "chunk_id": chunk_id,
            "section_id": node.section_id, "heading": h.heading,
            "heading_path": list(node.path), "level": h.level,
            "synthetic": False,
        })

    if not out:
        raise MarkdownChunkError(
            f"{doc_id}: {len(nodes)} heading(s) and no prose under any of "
            f"them, so there is nothing to retrieve; refusing rather than "
            f"returning zero chunks")
    return out


def chunk_markdown(text: str, doc_id: str, source: str, path: str) -> list[dict]:
    """Chunk dicts ready for ``_index_chunk``, with the citation triple.

    ``source`` (repo URL) and ``path`` (repo-relative file path) are required and
    non-empty: a chunk that cites a heading but not where it lives is half a
    citation. No ``page`` key is emitted.
    """
    if not source or not path:
        raise MarkdownChunkError(
            "source and path are required: a citation is repo + path + heading")
    # The title comes from the REAL path here, rather than being read back out
    # of the doc_id: this is the one caller that has the path in hand.
    stem, _ext = posixpath.splitext(path.replace("\\", "/").rstrip("/"))
    chunks = split_markdown(text, doc_id,
                            title=posixpath.basename(stem) or document_title(doc_id))
    for chunk in chunks:
        chunk["source"] = source
        chunk["path"] = path
    return chunks


def _chunk_id(doc_id: str, path_slug: str, text: str) -> str:
    text_key = hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]
    return f"{doc_id}_{path_slug}_{text_key}"

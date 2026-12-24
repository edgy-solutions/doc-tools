"""The playbook extraction-quality fixtures agree with themselves.

`tests/fixtures/playbook_quality/` holds synthetic playbooks, each with a
hand-written `<stem>.expected.json` (see the README there). This file does NOT
run the extractor; that comparison is the later quality check. It checks only
that every expectation is consistent with the bytes it describes, so a later
mismatch is a finding about extraction and never a typo in the fixture.

Nothing here imports doc_tools.
"""
import hashlib
import json
import re
from pathlib import Path

import pytest

HERE = Path(__file__).parent / "fixtures" / "playbook_quality"
ATX = re.compile(r"^ {0,3}(#{1,6})[ \t]+\S")
ATX_MARKER = re.compile(r"^ {0,3}#{1,6}(.*)$")
CLOSING_HASHES = re.compile(r"(?:^|[ \t]+)#+[ \t]*$")
SETEXT_UNDERLINE = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
LIST_ITEM = re.compile(r"^ {0,3}([-*+]|\d+[.)])[ \t]")
BLOCK_QUOTE = re.compile(r"^ {0,3}>")
PAGE_RULE = re.compile(r"^ {0,3}([*_-])(?:[ \t]*\1){2,}[ \t]*$")
BASES = {
    "contract §3",
    "md_chunks module docstring (code, not the contract)",
    "UNRULED: proposed by tr",
}
STEMS = sorted(p.name[: -len(".expected.json")] for p in HERE.glob("*.expected.json"))


def _load(stem):
    raw = (HERE / f"{stem}.md").read_bytes()
    exp = json.loads((HERE / f"{stem}.expected.json").read_text(encoding="utf-8"))
    return raw, raw.decode("utf-8").splitlines(), exp


def _heading_text(src):
    """The heading a line names: the ATX marker and any closing run removed."""
    after_marker = ATX_MARKER.match(src).group(1)
    return CLOSING_HASHES.sub("", after_marker).strip()


def _span_text(lines, span):
    a, b = span
    return "\n".join(lines[a - 1:b]).strip()


def _comment_only_lines(lines):
    """The lines an HTML comment leaves empty once it is cut (contract §3).

    A comment opens at `<!--` outside a fenced block and closes at the next
    `-->`. A line counts when a comment touches it and nothing but whitespace
    is left after the cut. Code spans are not read: no fixture quotes `<!--`
    in one, and a fixture that does needs this reader extended first.
    """
    found, fence, in_comment = set(), None, False
    for n, line in enumerate(lines, 1):
        if not in_comment:
            m = FENCE.match(line)
            if fence:
                if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not m.group(2).strip():
                    fence = None
                continue
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                fence = m.group(1)
                continue
        left, pos, touched = "", 0, in_comment
        while True:
            if in_comment:
                end = line.find("-->", pos)
                if end < 0:
                    break
                pos, in_comment = end + 3, False
            else:
                start = line.find("<!--", pos)
                if start < 0:
                    left += line[pos:]
                    break
                left += line[pos:start]
                pos, in_comment, touched = start + 4, True, True
        if touched and not left.strip():
            found.add(n)
    assert not in_comment, "a fixture whose comment never closes must be a refused one"
    return found



def _front_matter_and_fenced_lines(lines):
    """Lines no heading can sit on: front matter (decided first) and fenced blocks."""
    out, start = set(), 1
    if lines and lines[0].rstrip() == "---":
        close = next((n for n in range(2, len(lines) + 1) if lines[n - 1].rstrip() == "---"), None)
        if close:
            out.update(range(1, close + 1))
            start = close + 1
    fence = None
    for n in range(start, len(lines) + 1):
        m = FENCE.match(lines[n - 1])
        if fence:
            out.add(n)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not m.group(2).strip():
                fence = None
        elif m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
            fence = m.group(1)
            out.add(n)
    return out


def _is_paragraph_text(src):
    return bool(
        src.strip()
        and not src.startswith("    ")
        and not src.lstrip().startswith("#")
        and not SETEXT_UNDERLINE.match(src)
        and not LIST_ITEM.match(src)
        and not BLOCK_QUOTE.match(src)
        and not PAGE_RULE.match(src)
    )


def _underlined(lines):
    """1-based lines directly above an underline-shaped line, outside front
    matter and fences: each one a setext rule either reads as a heading or not."""
    blocked = _front_matter_and_fenced_lines(lines)
    return [
        n for n in range(1, len(lines))
        if SETEXT_UNDERLINE.match(lines[n]) and n not in blocked and n + 1 not in blocked
    ]


def _setext_headings(lines):
    """{line: level} for the setext titles contract §3 rules (RULED 2026-12-22).

    The text line is the one line directly above an `=` (level 1) or `-` (level 2)
    underline, and is paragraph text outside front matter, fences and comments.
    Also applied: the build's unruled choice that the line above the text line is
    not paragraph text, so a paragraph of two or more lines over `---` is prose.
    """
    shaped = _underlined(lines)
    if not shaped:
        return {}
    blocked = _front_matter_and_fenced_lines(lines) | _comment_only_lines(lines)
    found = {}
    for n in shaped:
        above = lines[n - 2] if n > 1 else ""
        if n in blocked or not _is_paragraph_text(lines[n - 1]):
            continue
        if n > 1 and n - 1 not in blocked and _is_paragraph_text(above):
            continue
        found[n] = 1 if lines[n].strip()[0] == "=" else 2
    return found

def test_every_fixture_has_an_expectation_and_the_set_is_the_one_documented():
    mds = sorted(p.stem for p in HERE.glob("*.md") if p.name != "README.md")
    assert mds == STEMS
    assert len(STEMS) == 8
    readme = (HERE / "README.md").read_text(encoding="utf-8")
    for stem in STEMS:
        assert f"`{stem}`" in readme, stem


@pytest.mark.parametrize("stem", STEMS)
def test_the_expectation_pins_its_fixture_and_derives_its_ids(stem):
    raw, _lines, exp = _load(stem)
    assert exp["schema"] == "playbook-quality-fixture/1"
    assert exp["fixture"] == f"{stem}.md"
    assert exp["md_sha256"] == hashlib.sha256(raw).hexdigest()
    assert exp["repo_path"] == f"runbooks/{stem}.md"
    assert exp["doc_id"] == f"playbooks.runbooks/{stem}"
    assert exp["title"] == stem
    assert exp["outcome"] in {"chunks", "refused"}
    assert exp["probes"] and exp["rulings"]
    for r in exp["rulings"]:
        assert r["basis"] in BASES, r
        assert r["case"] and r["expected"]


@pytest.mark.parametrize("stem", STEMS)
def test_every_expected_heading_is_on_its_line_verbatim(stem):
    _raw, lines, exp = _load(stem)
    setext = _setext_headings(lines)
    by_line = {}
    for h in exp["headings"]:
        src = lines[h["line"] - 1]
        m = ATX.match(src)
        if m:
            assert len(m.group(1)) == h["level"], (stem, h["line"])
            # Equal, not contained: a shortened heading is a fixture error.
            assert h["heading"] == _heading_text(src), (stem, h["line"])
        else:
            assert setext.get(h["line"]) == h["level"], (stem, h["line"])
            assert h["heading"] == src.strip(), (stem, h["line"])
        assert h["path"] and h["path"][-1] == h["heading"]
        by_line[h["line"]] = h
    # A path's ancestors are the nearest earlier headings of lower level.
    ordered = sorted(by_line.values(), key=lambda h: h["line"])
    for i, h in enumerate(ordered):
        stack = []
        for prior in ordered[:i]:
            while stack and stack[-1]["level"] >= prior["level"]:
                stack.pop()
            stack.append(prior)
        while stack and stack[-1]["level"] >= h["level"]:
            stack.pop()
        assert h["path"] == [s["heading"] for s in stack] + [h["heading"]], (stem, h["line"])
    not_heads = set()
    for nh in exp["not_headings"]:
        assert nh["line"] not in by_line and nh["why"]
        assert 1 <= nh["line"] <= len(lines)
        # It must look like a heading, or listing it says nothing.
        src = lines[nh["line"] - 1]
        nxt = lines[nh["line"]] if nh["line"] < len(lines) else ""
        assert src.strip().startswith("#") or SETEXT_UNDERLINE.match(nxt), (stem, nh["line"])
        not_heads.add(nh["line"])
    # Complete: every line with an ATX heading's shape, and every setext title,
    # is accounted for, as an expected heading or as a line not read as one.
    for n, src in enumerate(lines, 1):
        if ATX.match(src) or n in setext:
            assert n in by_line or n in not_heads, (stem, n)
    # And every line directly above an underline is decided, as a heading or as
    # a line not read as one, so an entry the test's own setext reading does
    # not need (the build's choice, a rule, a blank line) is still held.
    for n in _underlined(lines):
        assert n in by_line or n in not_heads, (stem, n)


@pytest.mark.parametrize("stem", STEMS)
def test_the_chunk_spans_are_ordered_disjoint_and_match_the_headings(stem):
    _raw, lines, exp = _load(stem)
    heads = {h["line"]: h for h in exp["headings"]}
    head_lines = sorted(heads)
    chunks = exp["chunks"]

    if exp["outcome"] == "refused":
        assert chunks == []
        assert heads and not any(h["own_prose"] for h in heads.values())
        return
    assert chunks

    last_end = 0
    for c in chunks:
        a, b = c["lines"]
        assert last_end < a <= b <= len(lines), (stem, c["lines"])
        assert lines[a - 1].strip() and lines[b - 1].strip(), (stem, c["lines"])
        assert _span_text(lines, c["lines"])
        last_end = b
        # Nothing but blank lines between the span's end and the next heading
        # (or the end of the file): a narrowed span is a fixture error.
        stop = next((n for n in head_lines if n > a), len(lines) + 1)
        for n in range(b + 1, stop):
            assert not lines[n - 1].strip(), (stem, c["lines"], n)
        if c["kind"] == "heading":
            h = heads[a]
            assert c["heading"] == h["heading"] and c["heading_path"] == h["path"]
            after = [n for n in head_lines if n > a]
            assert not after or b < after[0], (stem, c["lines"])
        elif c["kind"] == "preamble":
            assert c["heading"] == exp["title"] and c["heading_path"] == [exp["title"]]
            assert not head_lines or b < head_lines[0]
        else:
            assert c["kind"] == "synthetic"
            assert head_lines == [] and len(chunks) == 1
            assert c["heading"] == "" and c["heading_path"] == []

    # own_prose and a heading chunk are the same fact, stated twice.
    chunk_starts = {c["lines"][0] for c in chunks if c["kind"] == "heading"}
    for line, h in heads.items():
        assert h["own_prose"] == (line in chunk_starts), (stem, line)


@pytest.mark.parametrize("stem", STEMS)
def test_excluded_lines_are_exactly_the_comment_lines_inside_each_span(stem):
    """A chunk's `excluded_lines` are the lines a comment leaves empty in its span.

    Every one lies inside the span, and every such line in the span is listed,
    so an exclusion that is narrowed, widened or moved to another chunk fails.
    """
    _raw, lines, exp = _load(stem)
    if exp["outcome"] == "refused":
        return
    cut = _comment_only_lines(lines)
    for c in exp["chunks"]:
        a, b = c["lines"]
        got = c.get("excluded_lines", [])
        assert got == sorted(set(got)) and (got or "excluded_lines" not in c), (stem, c["lines"])
        assert all(a <= n <= b for n in got), (stem, c["lines"], got)
        assert set(got) == {n for n in cut if a <= n <= b}, (stem, c["lines"], got)
        kept = [lines[n - 1] for n in range(a, b + 1) if n not in got]
        assert "\n".join(kept).strip(), (stem, c["lines"])

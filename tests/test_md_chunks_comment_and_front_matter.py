"""A ``#`` line inside an HTML comment or YAML front matter is never a heading.

RULED 2026-12-17 (contract section 3). The first half of this file runs the
chunker against every fixture in ``tests/fixtures/playbook_quality/``, which
lane tr wrote by hand from the contract; ``test_playbook_quality_fixtures.py``
checks those expectations against their own bytes and does not run the
chunker. The second half pins the edges of the two rules.
"""
import json
from pathlib import Path

import pytest

from doc_tools.utils.md_chunks import (
    MarkdownChunkError, UnclosedCommentError, front_matter_lines, layout, read_headings,
    split_markdown,
)

HERE = Path(__file__).parent / "fixtures" / "playbook_quality"
STEMS = sorted(p.name[: -len(".expected.json")] for p in HERE.glob("*.expected.json"))


def _load(stem):
    text = (HERE / f"{stem}.md").read_bytes().decode("utf-8")
    exp = json.loads((HERE / f"{stem}.expected.json").read_text(encoding="utf-8"))
    return text, exp


def test_the_fixture_set_is_present():
    assert len(STEMS) == 8


@pytest.mark.parametrize("stem", STEMS)
def test_the_headings_read_are_the_headings_expected(stem):
    text, exp = _load(stem)
    got = [{"line": n.heading.line + 1, "level": n.heading.level,
            "heading": n.heading.heading, "path": list(n.path)}
           for n in layout(text, exp["doc_id"])]
    want = [{k: h[k] for k in ("line", "level", "heading", "path")}
            for h in exp["headings"]]
    assert got == want
    read = {h.line + 1 for h in read_headings(text)}
    assert not read & {nh["line"] for nh in exp["not_headings"]}


@pytest.mark.parametrize("stem", STEMS)
def test_the_chunks_cut_are_the_chunks_expected(stem):
    text, exp = _load(stem)
    if exp["outcome"] == "refused":
        with pytest.raises(MarkdownChunkError):
            split_markdown(text, exp["doc_id"], title=exp["title"])
        return
    lines = text.splitlines()
    got = [(c["heading"], c["heading_path"], c["text"])
           for c in split_markdown(text, exp["doc_id"], title=exp["title"])]
    want = [(c["heading"], c["heading_path"], _expected_text(lines, c))
            for c in exp["chunks"]]
    assert got == want


def _expected_text(lines, chunk):
    """The chunk's line span, less the lines the fixture says are cut from it.

    ``excluded_lines`` is hand-written in the expected file: whole lines that
    lie inside the span and are in no chunk (an HTML comment).
    """
    first, last = chunk["lines"]
    cut = set(chunk.get("excluded_lines", []))
    assert all(first < n <= last for n in cut)
    return "\n".join(lines[n - 1] for n in range(first, last + 1) if n not in cut).strip()


def test_only_the_comment_fixture_excludes_lines_and_they_are_the_comment():
    excluded = {}
    for stem in STEMS:
        text, exp = _load(stem)
        for c in exp["chunks"]:
            if "excluded_lines" in c:
                excluded[stem] = [text.splitlines()[n - 1] for n in c["excluded_lines"]]
    assert list(excluded) == ["02_rebuild_index"]
    block = excluded["02_rebuild_index"]
    assert block[0] == "<!--" and block[-1] == "-->" and len(block) == 4


def test_the_two_ruled_fixtures_hold_the_cases_they_are_named_for():
    """So the parametrized runs above cannot pass by the cases going missing."""
    comment, _ = _load("02_rebuild_index")
    lines = comment.splitlines()
    opened = lines.index("<!--")
    assert lines[opened + 1].startswith("# ")
    front, _ = _load("06_recover_export")
    assert front.splitlines()[0] == "---" and front.splitlines()[2].startswith("# ")


# --- HTML comments -----------------------------------------------------------

def _headings(text):
    return [h.heading for h in read_headings(text)]


def test_a_hash_line_inside_a_comment_is_not_a_heading():
    text = "# A\n\nbody\n\n<!--\n# Hidden\nold text\n-->\n\n## B\n\nmore\n"
    assert _headings(text) == ["A", "B"]
    nodes = layout(text, "d")
    assert list(nodes[1].path) == ["A", "B"]


def test_the_comment_text_is_in_no_chunk():
    text = "# A\n\nbody\n\n<!--\n# Hidden\nold text\n-->\n\n## B\n\nmore\n"
    chunks = split_markdown(text, "d")
    assert [c["text"] for c in chunks] == ["# A\n\nbody", "## B\n\nmore"]
    assert not any("Hidden" in c["text"] or "old text" in c["text"] or "<!--" in c["text"]
                   or "-->" in c["text"] for c in chunks)


def test_a_comment_is_cut_out_of_the_middle_of_a_line():
    text = "# A\n\nkeep <!-- drop --> this <!-- and\nthis\n--> too\n"
    assert split_markdown(text, "d")[0]["text"] == "# A\n\nkeep  this \n too"


def test_a_line_the_cut_empties_is_dropped_and_blank_lines_are_kept():
    text = "# A\n\none\n<!-- gone -->\ntwo\n\nthree\n"
    assert split_markdown(text, "d")[0]["text"] == "# A\n\none\ntwo\n\nthree"


def test_a_heading_whose_only_prose_is_a_comment_gets_no_chunk():
    text = "# A\n\n<!-- nothing live -->\n\n## B\n\nmore\n"
    assert [c["heading"] for c in split_markdown(text, "d")] == ["B"]


def test_a_comment_before_the_first_heading_makes_no_preamble_chunk():
    text = "<!-- licence note -->\n\n# A\n\nbody\n"
    assert [c["heading"] for c in split_markdown(text, "d", title="file")] == ["A"]


def test_a_comment_in_a_heading_less_file_is_cut():
    chunks = split_markdown("Only prose.\n<!-- hidden -->\n", "d")
    assert chunks[0]["synthetic"] is True and chunks[0]["text"] == "Only prose."


def test_a_file_of_comments_alone_is_refused():
    with pytest.raises(MarkdownChunkError, match="nothing but front matter and HTML comments"):
        split_markdown("<!--\n# old\ntext\n-->\n", "d")


def test_comment_markers_in_a_fence_or_inline_code_stay_in_the_text():
    text = "# A\n\n```\n<!-- kept -->\n```\n\nUse `<!--` and `-->`.\n"
    body = split_markdown(text, "d")[0]["text"]
    assert "<!-- kept -->" in body and "Use `<!--` and `-->`." in body


def test_a_comment_on_a_heading_line_is_cut_from_the_heading_too():
    chunk = split_markdown("# A <!-- note -->\n\nbody\n", "d")[0]
    assert chunk["heading"] == "A"
    assert chunk["heading_path"] == ["A"]
    assert "note" not in chunk["section_id"] and "note" not in chunk["chunk_id"]
    assert chunk["text"] == "# A \n\nbody"


def test_a_comment_in_the_middle_of_a_heading_leaves_one_space():
    chunk = split_markdown("## Restart <!-- draft --> the queue ##\n\nbody\n", "d")[0]
    assert chunk["heading"] == "Restart the queue"


@pytest.mark.parametrize("line,heading", [
    # Only the space the cut leaves is closed; other spacing stays as written.
    ("# A  B <!-- c --> D", "A  B D"),
    ("# A <!-- c --> B  D", "A B  D"),
    ("# A   <!-- c -->   B", "A B"),
    ("# A\t<!-- c -->\tB", "A B"),
    # Text hard against the comment: there is no gap to close.
    ("# A<!-- c -->B", "AB"),
    ("# A <!-- c -->B", "A B"),
    ("# A<!-- c --> B", "A B"),
    ("# A   <!-- c -->B", "A   B"),
    ("# A<!-- c -->   B", "A   B"),
    # More than one comment, an empty one, and one that stays open.
    ("# A <!-- c --> B <!-- d --> D", "A B D"),
    ("# A <!--> B", "A B"),
    ("# <!-- c --> A", "A"),
    ("# A <!-- c --> ##", "A"),
    ("# Use `<!--` to open  one <!-- c --> here", "Use `<!--` to open  one here"),
])
def test_a_heading_holds_no_comment_and_only_the_cut_gap_is_closed(line, heading):
    got = read_headings(f"{line}\n\nbody\n")
    assert [h.heading for h in got] == [heading]
    assert got[0].heading_source == line        # the line cited is still verbatim
    chunk = split_markdown(f"{line}\n\nbody\n", "d")[0]
    assert chunk["heading"] == heading and chunk["heading_path"] == [heading]


def test_a_heading_that_opens_a_comment_holds_only_what_comes_before_it():
    got = read_headings("# A  B <!-- note\nstill -->\n\nbody\n")
    assert [h.heading for h in got] == ["A  B"]


@pytest.mark.parametrize("wrong", [
    "A <!-- note --> B",    # still holds the comment
    "A note B",             # holds the comment's words
    "A  B",                 # the gap left open
    "B",                    # words in order, one missing
])
def test_the_citation_check_refuses_a_heading_the_line_does_not_read_as(wrong):
    from doc_tools.utils.md_chunks import MdHeading, _verify
    text = "# A <!-- note --> B\n\nbody\n"
    _verify(MdHeading(level=1, heading="A B", heading_source="# A <!-- note --> B", line=0), text)
    with pytest.raises(MarkdownChunkError):
        _verify(MdHeading(level=1, heading=wrong, heading_source="# A <!-- note --> B", line=0), text)


def test_a_heading_without_a_comment_keeps_its_own_spacing():
    assert _headings("# A  B\n\nx\n") == ["A  B"]


def test_a_heading_line_holding_only_a_comment_is_not_a_heading():
    assert _headings("# <!-- gone -->\n\nx\n# A\n\ny\n") == ["A"]


def test_a_comment_before_the_hashes_does_not_make_a_heading():
    assert _headings("<!-- c --> # no\n# A\n\nx\n") == ["A"]


def test_a_heading_after_the_comment_closes_is_a_heading():
    assert _headings("<!-- one line -->\n# A\n\nx\n") == ["A"]
    assert _headings("<!--\n# no\n--> tail\n# A\n\nx\n") == ["A"]


def test_a_heading_line_that_opens_a_comment_is_still_a_heading():
    assert _headings("# A <!-- note\n# no\n-->\n## B\n\nx\n") == ["A", "B"]


def test_a_second_comment_on_the_closing_line_stays_open():
    assert _headings("<!-- a --> <!-- b\n# no\n-->\n# A\n\nx\n") == ["A"]


def test_a_comment_opener_on_a_fence_line_opens_nothing():
    assert _headings("# A\n\n```html <!--\ncode\n```\n\n## B\n\nx\n") == ["A", "B"]


@pytest.mark.parametrize("text,line", [
    ("# A\n\nbody\n\n<!--\n# no\n## neither\n", 5),
    ("# A\n\nbody <!-- starts here\nmore\n", 3),
    ("<!-- one --> fine\n\n# A\n\n<!-- two --> <!-- three\n", 5),
    ("no heading at all\n<!--\n", 2),
    ("---\nt: 1\n---\n<!--\n", 4),
])
def test_an_unclosed_comment_refuses_the_file_and_names_the_line(text, line):
    for call in (read_headings, lambda t: layout(t, "d"), lambda t: split_markdown(t, "d")):
        with pytest.raises(UnclosedCommentError, match=rf"^line {line}: an HTML comment") as caught:
            call(text)
        assert "never closes" in str(caught.value) and caught.value.line == line
        assert isinstance(caught.value, MarkdownChunkError)


def test_an_opener_that_is_not_a_comment_does_not_refuse_the_file():
    for text in ("# A\n\n```\n<!--\n```\n", "# A\n\nAn opener `<!--` alone.\n"):
        assert split_markdown(text, "d")


def test_a_close_in_backticks_on_a_line_inside_a_comment_still_closes_it():
    # Inside a comment a backtick is text, so the code-span mask is not applied.
    text = "# Top\n\n<!--\n`-->` x\n\n# After\n"
    assert [h.heading for h in read_headings(text)] == ["Top", "After"]


@pytest.mark.parametrize("comment", ["<!-->", "<!--->"])
def test_a_close_that_shares_the_openers_dashes_closes_the_comment(comment):
    # CommonMark reads both as whole, empty comments.
    text = f"# Top\n\n{comment}\n\n# After\n"
    assert [h.heading for h in read_headings(text)] == ["Top", "After"]


@pytest.mark.parametrize("opener", ["<!-", "<!- ->", "<!--  >", "<!-- ->"])
def test_only_the_two_short_forms_close_on_the_opener(opener):
    text = f"# Top\n\n{opener}\n\n# After\n"
    if opener.startswith("<!--"):
        # Opened and never closed: the file is refused, naming the line.
        with pytest.raises(UnclosedCommentError, match=r"^line 3: an HTML comment"):
            read_headings(text)
    else:
        assert [h.heading for h in read_headings(text)] == ["Top", "After"]


def test_a_close_in_backticks_closes_a_comment_opened_on_the_same_line():
    # A comment ends at its first `-->`, whatever surrounds it. The line after
    # is therefore outside the comment, and its heading is read.
    text = "# Top\n\nx <!-- `-->`\n\n# After\n\nbody\n"
    assert [h.heading for h in read_headings(text)] == ["Top", "After"]
    chunks = split_markdown(text, "d")
    assert [c["heading"] for c in chunks] == ["Top", "After"]
    assert chunks[0]["text"] == "# Top\n\nx `"


def test_a_hash_line_that_closes_a_comment_is_text_and_stays_in_the_chunk():
    # `# Y` after the close is not a heading, but it is live text: it stays in
    # the enclosing chunk, where it reads like a heading to a renderer.
    text = "# Top\n\nlead\n<!-- c\n--> # Y\ntail\n"
    assert [h.heading for h in read_headings(text)] == ["Top"]
    chunks = split_markdown(text, "d")
    assert len(chunks) == 1
    assert chunks[0]["text"] == "# Top\n\nlead\n # Y\ntail"


def test_a_comment_opener_inside_a_fence_opens_nothing():
    assert _headings("# A\n\n```\n<!--\n```\n\n## B\n\nx\n") == ["A", "B"]


def test_a_fence_marker_inside_a_comment_opens_nothing():
    assert _headings("# A\n\n<!--\n```\n-->\n\n## B\n\nx\n") == ["A", "B"]


def test_a_comment_opener_quoted_in_inline_code_opens_nothing():
    assert _headings("# A\n\nWrap it in `<!--` and `-->`.\nOr ``<!--``.\n\n## B\n\nx\n") == ["A", "B"]
    assert _headings("# A\n\nAn opener `<!--` alone.\n\n## B\n\nx\n") == ["A", "B"]


# --- YAML front matter -------------------------------------------------------

def test_a_hash_line_inside_front_matter_is_not_a_heading():
    text = "---\ntitle: t\n# owner: someone\n---\n\n# A\n\nbody\n"
    assert _headings(text) == ["A"]


def test_front_matter_is_in_no_chunk():
    text = "---\ntitle: t\n# owner: someone\n---\n\nLead text.\n\n# A\n\nbody\n"
    chunks = split_markdown(text, "d", title="file")
    assert [c["text"] for c in chunks] == ["Lead text.", "# A\n\nbody"]
    assert not any("owner" in c["text"] or "title: t" in c["text"] for c in chunks)


def test_front_matter_and_no_lead_text_gives_no_preamble_chunk():
    chunks = split_markdown("---\n# c\n---\n\n# A\n\nbody\n", "d")
    assert [c["heading"] for c in chunks] == ["A"]


def test_front_matter_is_left_out_of_a_heading_less_file():
    chunks = split_markdown("---\n# c\n---\n\nOnly prose.\n", "d")
    assert len(chunks) == 1 and chunks[0]["synthetic"] is True
    assert chunks[0]["text"] == "Only prose."


def test_a_file_of_front_matter_alone_is_refused():
    with pytest.raises(MarkdownChunkError, match="nothing but front matter and HTML comments"):
        split_markdown("---\ntitle: t\n# c\n---\n", "d")


@pytest.mark.parametrize("text,count", [
    ("---\na: 1\n---\nx\n", 3),
    ("---\na: 1\n...\nx\n", 3),
    ("---  \na: 1\n---\t\nx\n", 3),
    ("﻿---\na: 1\n---\nx\n", 3),
    ("---\n---\nx\n", 2),
    ("---\na: 1\nx\n", 0),          # never closed: a thematic break, not metadata
    ("\n---\na: 1\n---\n", 0),      # not on line 1
    ("----\na: 1\n---\n", 0),       # four dashes
    (" ---\na: 1\n---\n", 0),       # indented
    ("x\n---\na: 1\n---\n", 0),
    ("", 0),
])
def test_what_counts_as_front_matter(text, count):
    assert front_matter_lines(text.splitlines()) == count


def test_an_unclosed_opening_line_hides_nothing():
    text = "---\n# A\n\nbody\n"
    assert _headings(text) == ["A"]
    assert split_markdown(text, "d", title="file")[0]["text"] == "---"


def test_a_later_rule_pair_is_not_front_matter():
    text = "# A\n\nbody\n\n---\n# B\n---\n\nmore\n"
    assert _headings(text) == ["A", "B"]

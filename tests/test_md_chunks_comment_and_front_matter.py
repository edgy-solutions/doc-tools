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
    MarkdownChunkError, front_matter_lines, layout, read_headings, split_markdown,
)

HERE = Path(__file__).parent / "fixtures" / "playbook_quality"
STEMS = sorted(p.name[: -len(".expected.json")] for p in HERE.glob("*.expected.json"))


def _load(stem):
    text = (HERE / f"{stem}.md").read_bytes().decode("utf-8")
    exp = json.loads((HERE / f"{stem}.expected.json").read_text(encoding="utf-8"))
    return text, exp


def test_the_fixture_set_is_present():
    assert len(STEMS) == 7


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
    want = [(c["heading"], c["heading_path"],
             "\n".join(lines[c["lines"][0] - 1:c["lines"][1]]).strip())
            for c in exp["chunks"]]
    assert got == want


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


def test_the_comment_text_stays_in_the_enclosing_chunk():
    text = "# A\n\nbody\n\n<!--\n# Hidden\nold text\n-->\n\n## B\n\nmore\n"
    first = split_markdown(text, "d")[0]
    assert first["heading"] == "A" and "# Hidden\nold text" in first["text"]


def test_a_heading_after_the_comment_closes_is_a_heading():
    assert _headings("<!-- one line -->\n# A\n\nx\n") == ["A"]
    assert _headings("<!--\n# no\n--> tail\n# A\n\nx\n") == ["A"]


def test_a_heading_line_that_opens_a_comment_is_still_a_heading():
    assert _headings("# A <!-- note\n# no\n-->\n## B\n\nx\n") == ["A <!-- note", "B"]


def test_a_second_comment_on_the_closing_line_stays_open():
    assert _headings("<!-- a --> <!-- b\n# no\n-->\n# A\n\nx\n") == ["A"]


def test_an_unclosed_comment_runs_to_the_end_of_the_file():
    text = "# A\n\nbody\n\n<!--\n# no\n## neither\n"
    assert _headings(text) == ["A"]
    assert "## neither" in split_markdown(text, "d")[0]["text"]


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
    want = ["Top", "After"] if not opener.startswith("<!--") else ["Top"]
    assert [h.heading for h in read_headings(text)] == want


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
    with pytest.raises(MarkdownChunkError, match="front matter and no text"):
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

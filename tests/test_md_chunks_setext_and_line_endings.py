"""A setext title is a title, and line endings are normalised to LF.

RULED 2026-12-22 (contract section 3). Every example here is synthetic. The
one choice this build made that the contract does not rule -- a heading is read
from ONE line, so a paragraph of two lines or more followed by an underline
stays prose -- has its own tests, named for it.
"""
import pytest

from doc_tools.utils.md_chunks import (
    UnclosedCommentError, layout, read_headings, split_markdown,
)
from doc_tools.utils.md_structure import extract_structure

DOC = "repo.docs.guide"


def _heads(text):
    return [(h.level, h.heading, h.line) for h in read_headings(text)]


def _chunks(text):
    return split_markdown(text, DOC)


# --- R1: levels, text and lines ---------------------------------------------

def test_equals_underline_is_level_one_and_dashes_level_two():
    text = "Top\n===\n\nSub\n---\n\nbody\n"
    assert _heads(text) == [(1, "Top", 0), (2, "Sub", 3)]


def test_underline_may_be_short_indented_and_trailed():
    assert _heads("Top\n=\n") == [(1, "Top", 0)]
    assert _heads("Top\n   ======  \t\n") == [(1, "Top", 0)]
    assert _heads("Top\n    ===\n") == []        # four spaces is code, not an underline


def test_underline_with_other_characters_is_not_an_underline():
    assert _heads("Top\n=-=\n") == []
    assert _heads("Top\n== =\n") == []


def test_heading_is_stripped_and_its_line_is_the_text_line():
    text = "intro\n\n   Spaced out   \n---\n\nbody\n"
    assert _heads(text) == [(2, "Spaced out", 2)]


def test_setext_and_atx_nest_in_one_path():
    text = ("Guide\n=====\n\n## Part A\n\nbody a\n\nPart B\n------\n\nbody b\n\n"
            "### Deep\n\nbody c\n")
    paths = [list(n.path) for n in layout(text, DOC)]
    assert paths == [["Guide"], ["Guide", "Part A"], ["Guide", "Part B"],
                     ["Guide", "Part B", "Deep"]]


def test_a_level_two_setext_under_an_atx_level_three_is_a_sibling_of_its_parent():
    text = "# Top\n\n### Low\n\nx\n\nBack up\n-------\n\ny\n"
    paths = [list(n.path) for n in layout(text, DOC)]
    assert paths[-1] == ["Top", "Back up"]


# --- R1: what is not a heading ----------------------------------------------

def test_two_line_paragraph_then_dashes_is_prose():
    """This build's choice, not ruled: a heading is read from one line."""
    text = "# Top\n\nfirst line\nsecond line\n---\n\nmore\n"
    assert _heads(text) == [(1, "Top", 0)]
    body = _chunks(text)[0]["text"]
    assert "second line\n---" in body



def test_two_line_paragraph_then_dashes_opening_the_file_is_prose():
    """The same choice with nothing above the paragraph (rev-a P22)."""
    text = "first line\nsecond line\n---\n\nmore\n"
    assert _heads(text) == []
    assert "second line\n---" in _chunks(text)[0]["text"]

def test_one_line_paragraph_then_dashes_is_a_heading():
    assert _heads("# Top\n\nonly line\n---\n\nmore\n") == [(1, "Top", 0), (2, "only line", 2)]


def test_paragraph_after_a_heading_with_no_blank_line_is_a_setext_heading():
    # the line above the text line is a heading, which is not paragraph text
    assert _heads("# Top\nonly line\n---\n") == [(1, "Top", 0), (2, "only line", 1)]


def test_list_item_and_block_quote_are_not_setext_text():
    assert _heads("# T\n\n- item\n---\n") == [(1, "T", 0)]
    assert _heads("# T\n\n1. item\n---\n") == [(1, "T", 0)]
    assert _heads("# T\n\n2) item\n---\n") == [(1, "T", 0)]
    assert _heads("# T\n\n> quoted\n---\n") == [(1, "T", 0)]


def test_indented_four_spaces_is_not_setext_text():
    assert _heads("# T\n\n    code\n---\n") == [(1, "T", 0)]


def test_an_atx_heading_or_an_underline_is_not_setext_text():
    assert _heads("# T\n\n## Sub\n---\n") == [(1, "T", 0), (2, "Sub", 2)]
    assert _heads("Name\n===\n---\n") == [(1, "Name", 0)]


def test_a_fenced_block_holds_no_setext_heading():
    text = "# T\n\n```\nnot a title\n---\n```\n\nafter\n"
    assert _heads(text) == [(1, "T", 0)]
    text = "# T\n\n```\nfenced\n```\n---\n"
    assert _heads(text) == [(1, "T", 0)]       # a fence close is not text


def test_an_html_comment_holds_no_setext_heading():
    text = "# T\n\n<!--\nnot a title\n---\n-->\n\nafter\n"
    assert _heads(text) == [(1, "T", 0)]


def test_a_line_holding_only_a_comment_is_not_a_setext_heading():
    assert _heads("# T\n\n<!-- nothing -->\n---\n\nbody\n") == [(1, "T", 0)]


def test_front_matter_dashes_are_front_matter_not_an_underline():
    text = "---\ntitle: x\n---\n\nbody\n"
    assert _heads(text) == []
    # the closer right under a key line is not an underline for it either
    assert _heads("---\nkey: v\n---\nbody\n") == []


def test_an_unclosed_front_matter_opener_is_a_thematic_break_and_underlines_nothing():
    assert _heads("---\nbody\n") == []
    assert _heads("intro\n\n---\n\nbody\n") == []


def test_a_comment_is_cut_from_a_setext_heading():
    text = "Restart <!-- draft --> the queue\n---\n\nbody\n"
    assert _heads(text) == [(2, "Restart the queue", 0)]
    assert _chunks(text)[0]["heading"] == "Restart the queue"
    assert "<!--" not in _chunks(text)[0]["text"]


def test_a_comment_opening_on_a_setext_line_and_never_closing_refuses():
    with pytest.raises(UnclosedCommentError):
        _heads("Title <!-- open\n---\nbody\n")


def test_an_underline_inside_a_comment_opened_on_the_text_line_is_no_heading():
    """rev-a P9: the comment opens on the text line and swallows the dashes."""
    for text in ("Title <!-- a note\n---\n-->\n\nbody\n",
                 "# T\n\nTitle <!-- a note\n---\n-->\n\nbody\n"):
        assert [h for h in _heads(text) if h[1].startswith("Title")] == []
        assert "---" not in _chunks(text)[0]["text"]


# --- R1: chunks --------------------------------------------------------------

def test_underline_is_in_the_chunk_text_but_is_not_its_prose():
    text = "Title\n=====\n\nbody here\n"
    chunk = _chunks(text)[0]
    assert chunk["text"] == "Title\n=====\n\nbody here"
    assert chunk["heading"] == "Title" and chunk["level"] == 1


def test_a_setext_heading_with_only_its_underline_gets_no_chunk():
    text = "Empty\n=====\n\n# Real\n\nbody\n"
    assert [c["heading"] for c in _chunks(text)] == ["Real"]
    text = "Empty\n=====\n# Real\n\nbody\n"
    assert [c["heading"] for c in _chunks(text)] == ["Real"]


def test_a_file_of_setext_headings_with_no_prose_is_refused():
    from doc_tools.utils.md_chunks import MarkdownChunkError
    with pytest.raises(MarkdownChunkError):
        _chunks("Empty\n=====\n")


def test_text_before_a_setext_heading_is_the_lead_chunk():
    chunks = _chunks("lead in\n\nTitle\n=====\n\nbody\n")
    assert [c["level"] for c in chunks] == [0, 1]
    assert chunks[0]["text"] == "lead in"


# --- R1: the structure extractor reads the same headings ---------------------

MIXED = (
    "Guide\n=====\n\nintro line\n\n## Part A\n\n1. first\n2. second\n\n"
    "Part B\n------\n\n> [!WARNING] careful\n\n1. only step\n\n### Deep\n\ntext\n"
)


def test_structure_and_chunker_agree_on_headings():
    chunk_paths = [list(n.path) for n in layout(MIXED, DOC)]
    sections = [p for p in extract_structure(MIXED, DOC) if p.kind == "section"]
    assert [list(s.heading_path) for s in sections] == chunk_paths
    assert [s.attrs["heading"] for s in sections] == ["Guide", "Part A", "Part B", "Deep"]


def test_structure_section_spans_start_on_the_text_line_and_keep_the_underline():
    sections = {p.attrs["heading"]: p for p in extract_structure(MIXED, DOC)
                if p.kind == "section"}
    assert sections["Guide"].first_line == 1
    assert sections["Guide"].text.splitlines()[:2] == ["Guide", "====="]
    assert sections["Part B"].text.splitlines()[:2] == ["Part B", "------"]


def test_the_underline_is_not_a_step_warning_or_term_line():
    pieces = extract_structure(MIXED, DOC)
    for p in pieces:
        if p.kind in ("step", "warning", "term"):
            assert "---" not in p.text and "===" not in p.text
    assert sum(1 for p in pieces if p.kind == "step") == 3
    assert sum(1 for p in pieces if p.kind == "warning") == 1


def test_a_bold_warning_directly_under_an_underline_is_a_warning():
    """rev-a P13: no blank line between the underline and the marker."""
    pieces = extract_structure("# T\n\nPart\n----\n**Warning:** careful now\n\nmore\n", DOC)
    assert [p.attrs["heading"] for p in pieces if p.kind == "section"] == ["T", "Part"]
    warnings = [p for p in pieces if p.kind == "warning"]
    assert [w.attrs["type"] for w in warnings] == ["warning"]
    assert "----" not in warnings[0].text


def test_a_definition_line_directly_under_an_underline_names_no_term():
    """rev-a P15/P23: the underline is not a term, so ``: x`` under it is
    prose; a real term earlier in the file is still read."""
    lone = extract_structure("# Glossary\n\nPart\n----\n: a definition\n\nmore\n", DOC)
    assert [p for p in lone if p.kind == "term"] == []
    both = extract_structure("# T\n\nTerm\n: def one\n\nPart\n----\n: a definition\n", DOC)
    assert [p.attrs["term"] for p in both if p.kind == "term"] == ["Term"]


# --- R2: line endings --------------------------------------------------------

SAMPLE = ("Title\n=====\n\nintro <!-- c -->\nmore\n\n## Part\n\n1. step one\n"
          "2. step two\n\n> [!NOTE] mind\n\nTail\n----\n\nlast\n")


def _view(text):
    chunks = _chunks(text)
    return ([(h.level, h.heading, h.line) for h in read_headings(text)],
            [(c["chunk_id"], c["text"], c["heading"], c["heading_path"]) for c in chunks])


def test_lf_crlf_and_lone_cr_give_the_same_headings_chunks_and_ids():
    lf = SAMPLE
    crlf = SAMPLE.replace("\n", "\r\n")
    cr = SAMPLE.replace("\n", "\r")
    assert _view(crlf) == _view(lf)
    assert _view(cr) == _view(lf)


def test_no_carriage_return_survives_into_any_output():
    crlf = SAMPLE.replace("\n", "\r\n")
    heads, chunks = _view(crlf)
    assert not any("\r" in str(x) for x in heads + chunks)
    for h in read_headings(crlf):
        assert "\r" not in h.heading_source
    for p in extract_structure(crlf, DOC):
        assert "\r" not in p.text and "\r" not in p.piece_id


def test_structure_is_identical_for_lf_and_crlf():
    def view(text):
        return [(p.kind, p.piece_id, p.first_line, p.last_line, p.text)
                for p in extract_structure(text, DOC)]
    assert view(SAMPLE.replace("\n", "\r\n")) == view(SAMPLE)
    assert view(SAMPLE.replace("\n", "\r")) == view(SAMPLE)


def test_mixed_endings_in_one_file_count_lines_alike():
    mixed = "# A\r\nbody\r\n\r# B\nmore\r\n"
    assert _heads(mixed) == _heads("# A\nbody\n\n# B\nmore\n")


def test_normalise_newlines_turns_crlf_and_lone_cr_into_lf():
    """The one place the rule lives. (``str.splitlines`` alone would also keep
    line numbers equal today; this pins the rule itself so the text every
    reader sees, and every ``in`` check against it, is LF.)"""
    from doc_tools.utils.md_chunks import normalise_newlines
    assert normalise_newlines("a\r\nb\rc\nd\r\r\ne") == "a\nb\nc\nd\n\ne"
    assert "\r" not in normalise_newlines("\r\n\r\r\n")


@pytest.mark.parametrize("rule", ["***", "___", "* * *", " _ _ _ ", "*****"])
def test_a_rule_across_the_page_is_not_a_heading_line(rule):
    """``***`` over ``---`` is two rules, not a title made of asterisks."""
    text = f"# Top\n\nwords\n\n{rule}\n---\n\nmore words\n"
    assert [h.heading for h in read_headings(text)] == ["Top"]

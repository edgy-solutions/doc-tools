"""``manufacturing.*`` element passes: operations, occurrences, figure bindings.

All values are synthetic. Several tests pin spike behaviour that may look odd
(each names its quirk); a change to it is a deliberate change, not a refactor.
The deliberate deviations from the spike are D1 (a binding carries no
``step_snippet``), D2 (an unknown ``prefer`` raises ValueError) and D3 (a type
in both ``marker_types`` and ``step_types`` raises ValueError).
"""
from __future__ import annotations

import pytest

from doc_tools.passes import manufacturing as mfg

EN_DASH = "–"


def el(type_, text="", page=None, element_id=None, image_path=None):
    """One synthetic unstructured-style element."""
    out = {"type": type_, "text": text}
    if element_id is not None:
        out["element_id"] = element_id
    meta = {}
    if page is not None:
        meta["page_number"] = page
    if image_path is not None:
        meta["image_path"] = image_path
    if meta:
        out["metadata"] = meta
    return out


def img(path="figs/a.png", page=1):
    return el("Image", "", page=page, image_path=path)


def step(eid, page=1, type_="NarrativeText"):
    return el(type_, "synthetic step words", page=page, element_id=eid)


# --------------------------------------------------------------------------- #
# operations
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("text, index", [
    ("OPERATION 0010", 0),
    ("Op. 0020", 1),
    ("0030 - Inspect it", 2),
    ("0040", 3),
])
def test_operations_each_of_the_four_patterns_hits(text, index):
    res = mfg.operations([el("Title", text)])
    assert len(res.values) == 1
    assert res.values[0]["element_type"] == "Title"
    assert res.values[0]["pattern_index"] == index
    assert res.anomalies == ()


def test_operations_a_type_outside_the_title_types_is_ignored():
    assert mfg.operations([el("Image", "OPERATION 0010")]).values == ()


def test_operations_dedupe_keeps_the_first_hit_element_type_and_pattern_index():
    res = mfg.operations([el("Title", "OPERATION 0010"), el("Footer", "0010")])
    assert res.values == ({"id": "0010", "element_type": "Title", "pattern_index": 0},)


def test_operations_within_one_element_pattern_order_decides_the_first_hit():
    res = mfg.operations([el("Header", "0050\nOP 0050")])
    assert res.values[0]["pattern_index"] == 1


def test_operations_values_are_sorted_by_id():
    res = mfg.operations([el("Title", "OP 0030"), el("Title", "OP 0010"),
                          el("Title", "OP 0020")])
    assert [v["id"] for v in res.values] == ["0010", "0020", "0030"]


def test_operations_a_unicode_dash_is_folded_so_the_spaced_dash_pattern_hits():
    # The pattern lists en/em dashes, but folding turns them into '-' first.
    res = mfg.operations([el("Title", f"0020 {EN_DASH} Synthetic title")])
    assert res.values == ({"id": "0020", "element_type": "Title", "pattern_index": 2},)


@pytest.mark.parametrize("dash", ["−", "‒"])
def test_operations_a_dash_only_folding_knows_still_hits_the_spaced_dash_pattern(dash):
    # U+2212 (minus) and U+2012 (figure dash) are in _DASHES but not in the
    # pattern's own class, so only the fold makes these hit (rev-a, K5 on #301).
    assert dash not in mfg.OPERATION_PATTERNS[2]
    res = mfg.operations([el("Title", f"0020 {dash} Synthetic title")])
    assert res.values == ({"id": "0020", "element_type": "Title", "pattern_index": 2},)


@pytest.mark.parametrize("text", ["OPERATION 00201", "OP 00201", "Op. 00201"])
def test_operations_five_digits_after_the_keyword_is_no_operation(text):
    # The keyword patterns end in \b, so the first four of five digits are not
    # read as an operation number (rev-a, K8 on #301).
    assert mfg.operations([el("Title", text)]).values == ()


def test_operations_an_unspaced_dash_is_not_a_title_separator():
    # '7685-1234' (a part number) must not read as operation 7685.
    assert mfg.operations([el("Title", "7685-1234")]).values == ()


def test_operations_quirk_a_bare_four_digit_line_in_narrative_text_counts():
    res = mfg.operations([el("NarrativeText", "intro\n2024\nmore")])
    assert res.values == ({"id": "2024", "element_type": "NarrativeText",
                           "pattern_index": 3},)


def test_operations_missing_text_is_empty():
    assert mfg.operations([{"type": "Title"}]).values == ()


# --------------------------------------------------------------------------- #
# operation_occurrences
# --------------------------------------------------------------------------- #
def test_occurrences_repeats_are_kept_in_element_then_pattern_order():
    els = [el("Title", "OP 0010", page=1), el("Footer", "0010", page=2),
           el("Title", "OPERATION 0010", page=3)]
    res = mfg.operation_occurrences(els)
    assert [(o["page"], o["element_index"], o["pattern_index"]) for o in res.values] == [
        (1, 0, 1), (2, 1, 3), (3, 2, 0)]
    assert res.values[1] == {"id": "0010", "page": 2, "element_index": 1,
                             "element_type": "Footer", "pattern_index": 3}
    assert res.anomalies == ()


def test_occurrences_page_is_none_when_metadata_is_absent():
    assert mfg.operation_occurrences([el("Title", "OP 0010")]).values[0]["page"] is None


def test_occurrences_element_index_is_the_position_in_the_full_list():
    els = [el("Image"), el("Table", "OP 0099"), el("Title", "OP 0010")]
    assert [o["element_index"] for o in mfg.operation_occurrences(els).values] == [2]


def test_occurrences_two_matches_in_one_element_are_both_kept():
    res = mfg.operation_occurrences([el("Title", "OP 0010 then OP 0020")])
    assert [o["id"] for o in res.values] == ["0010", "0020"]


# --------------------------------------------------------------------------- #
# figure_bindings
# --------------------------------------------------------------------------- #
def test_binding_prefers_the_preceding_step():
    els = [step("s1"), img(), step("s2")]
    b = mfg.figure_bindings(els).values
    assert b == ({"figure": "a.png", "page_number": 1,
                  "step_element_id": "s1", "direction": "preceding"},)


def test_binding_falls_back_to_the_following_step():
    b = mfg.figure_bindings([img(), step("s2")]).values
    assert b[0]["step_element_id"] == "s2" and b[0]["direction"] == "following"


def test_binding_following_preference_picks_the_following_step():
    b = mfg.figure_bindings([step("s1"), img(), step("s2")], prefer="following").values
    assert b[0]["step_element_id"] == "s2" and b[0]["direction"] == "following"


def test_binding_following_preference_falls_back_to_preceding():
    b = mfg.figure_bindings([step("s1"), img()], prefer="following").values
    assert b[0]["step_element_id"] == "s1" and b[0]["direction"] == "preceding"


def test_binding_nearest_picks_the_closer_step():
    els = [step("far"), el("Title"), el("Title"), img(), step("near")]
    b = mfg.figure_bindings(els, prefer="nearest").values
    assert b[0]["step_element_id"] == "near"


def test_binding_quirk_nearest_tie_goes_to_the_preceding_step():
    b = mfg.figure_bindings([step("before"), img(), step("after")],
                            prefer="nearest").values
    assert b[0]["step_element_id"] == "before" and b[0]["direction"] == "preceding"


def test_binding_same_page_only_excludes_another_pages_step():
    res = mfg.figure_bindings([step("s1", page=1), img(page=2)])
    assert res.values == ()
    assert [a["kind"] for a in res.anomalies] == ["figure_unbound"]


def test_binding_same_page_only_false_allows_another_pages_step():
    b = mfg.figure_bindings([step("s1", page=1), img(page=2)], same_page_only=False).values
    assert b[0]["step_element_id"] == "s1" and b[0]["page_number"] == 2


def test_binding_unbound_figure_anomaly_names_the_figure_and_page():
    res = mfg.figure_bindings([img("x/cover.png", page=4)])
    assert res.values == ()
    assert res.anomalies == ({"kind": "figure_unbound",
                              "detail": "figure on page 4 has no step to bind to",
                              "figure": "cover.png"},)


def test_binding_unbound_figure_with_no_path_has_figure_none():
    res = mfg.figure_bindings([el("Image", page=1)])
    assert res.anomalies[0]["figure"] is None


def test_binding_quirk_a_figure_with_a_step_but_no_path_is_no_target_and_no_binding():
    res = mfg.figure_bindings([step("s1"), el("Image", page=1)])
    assert res.values == ()
    assert res.anomalies == ({"kind": "figure_no_target",
                              "detail": "[FIGURE] on page 1 has no resolvable filename"},)


def test_binding_no_target_does_not_fire_without_a_step():
    res = mfg.figure_bindings([el("Image", page=1)])
    assert [a["kind"] for a in res.anomalies] == ["figure_unbound"]


def test_binding_quirk_page_none_figure_and_step_bind_under_same_page_only():
    b = mfg.figure_bindings([step("s1", page=None), img(page=None)]).values
    assert b[0]["step_element_id"] == "s1" and b[0]["page_number"] is None


def test_binding_windows_backslash_path_gives_the_basename():
    b = mfg.figure_bindings([step("s1"), img("C:\\scratch\\figs\\f1.png")]).values
    assert b[0]["figure"] == "f1.png"


def test_binding_a_step_type_outside_step_types_is_ignored():
    res = mfg.figure_bindings([step("s1", type_="Title"), img()])
    assert res.values == () and res.anomalies[0]["kind"] == "figure_unbound"


def test_binding_custom_marker_and_step_types_are_honoured():
    els = [step("s1", type_="Title"), el("Picture", page=1, image_path="p.png")]
    assert mfg.figure_bindings(els).values == ()
    b = mfg.figure_bindings(els, marker_types=("Picture",), step_types=("Title",)).values
    assert b[0]["figure"] == "p.png" and b[0]["step_element_id"] == "s1"


def test_binding_defaults_are_the_module_constants():
    assert mfg.FIGURE_MARKER_TYPES == ("Image", "Figure")
    assert mfg.FIGURE_STEP_TYPES == ("NarrativeText", "ListItem")
    assert mfg.OPERATION_TITLE_TYPES == (
        "Title", "Header", "Footer", "NarrativeText", "UncategorizedText", "ListItem")
    assert len(mfg.OPERATION_PATTERNS) == 4


def test_binding_d1_no_step_snippet_and_no_step_text_in_the_value():
    s = el("NarrativeText", "UNIQUE-SYNTHETIC-STEP-WORDS", page=1, element_id="s1")
    b = mfg.figure_bindings([s, img()]).values[0]
    assert "step_snippet" not in b
    assert set(b) == {"figure", "page_number", "step_element_id", "direction"}
    assert "UNIQUE-SYNTHETIC-STEP-WORDS" not in repr(b)


def test_binding_d2_an_unknown_prefer_raises_naming_the_value():
    with pytest.raises(ValueError, match="nearst"):
        mfg.figure_bindings([step("s1"), img()], prefer="nearst")


@pytest.mark.parametrize("prefer", ["preceding", "following", "nearest"])
def test_binding_refuses_a_type_that_is_both_a_marker_and_a_step(prefer):
    # A figure would be its own candidate at distance 0: "nearest" bound it to
    # itself and the other two raised IndexError (rev-a, ask 1 on #301).
    with pytest.raises(ValueError, match="Image"):
        mfg.figure_bindings([img()], prefer=prefer,
                            marker_types=("Image",), step_types=("Image", "ListItem"))


def test_binding_overlap_is_refused_before_reading_elements():
    with pytest.raises(ValueError, match="Image"):
        mfg.figure_bindings(None, marker_types=("Image",), step_types=("Image",))


def test_binding_d2_raises_before_reading_elements():
    with pytest.raises(ValueError, match="nearst"):
        mfg.figure_bindings(None, prefer="nearst")

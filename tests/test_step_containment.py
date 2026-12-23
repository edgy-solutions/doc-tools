import pytest

from doc_tools.utils.step_containment import (
    containment, count_containment, plan_model_found_pieces)

SRC = "Remove the four bolts.\nLift the cover   clear.\n\tReplace the gasket."


def test_found():
    assert containment("Remove the four bolts.", SRC) == "found"


def test_found_after_folding_tabs_newlines_runs():
    assert containment("Lift the cover clear.", SRC) == "found_after_folding"
    assert containment("bolts. Lift the\ncover\tclear.", SRC) == "found_after_folding"
    assert containment("  Remove the four bolts.  ", "x Remove  the four\nbolts. y") == "found_after_folding"


def test_not_found():
    assert containment("Tighten the nuts.", SRC) == "not_found"


@pytest.mark.parametrize("s", ["", " ", "\n\t "])
def test_empty_or_blank_is_not_found(s):
    assert containment(s, SRC) == "not_found"
    assert containment(s, "") == "not_found"


def test_case_not_folded():
    assert containment("remove the four bolts.", SRC) == "not_found"


def test_punctuation_not_folded():
    assert containment("Remove the four bolts", SRC) == "found"  # prefix substring
    assert containment("Remove the four bolts!", SRC) == "not_found"
    assert containment("Replace the gasket;", SRC) == "not_found"


def test_count_keys_always_present():
    assert count_containment([]) == {"found": 0, "found_after_folding": 0, "not_found": 0}
    assert count_containment(["found", "found", "not_found"]) == {
        "found": 2, "found_after_folding": 0, "not_found": 1}


def test_count_unknown_raises():
    with pytest.raises(ValueError):
        count_containment(["found", "maybe"])


STEPS = [
    {"step_id": "s1", "instruction_text": "Remove the four bolts."},
    {"step_id": "s2", "instruction_text": "Tighten   the\nnuts."},
    {"step_id": "s3", "instruction_text": "Lift the cover clear."},
]


def test_plan_order_keeps_not_found_and_records_containment():
    ps = plan_model_found_pieces(STEPS, SRC, "doc1")
    assert [p.attrs["step_id"] for p in ps] == ["s1", "s2", "s3"]
    assert [p.attrs["containment"] for p in ps] == [
        "found", "not_found", "found_after_folding"]
    for p in ps:
        assert p.kind == "step"
        assert p.attrs["origin"] == "model"
        assert p.attrs["review"] == "unreviewed"
        assert p.piece_id.startswith("doc1")


def test_plan_text_is_step_only_and_folded():
    ps = plan_model_found_pieces(STEPS, SRC, "doc1")
    assert ps[1].text == "Tighten the nuts."
    for p in ps:
        assert "gasket" not in p.text


def test_plan_accepts_objects():
    class S:
        step_id = "a"
        instruction_text = "Replace the gasket."
    (p,) = plan_model_found_pieces([S()], SRC, "d")
    assert p.attrs["containment"] == "found"

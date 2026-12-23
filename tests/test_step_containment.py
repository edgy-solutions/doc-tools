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
    {"procedure_id": "p1", "step_id": "s1", "instruction_text": "Remove the four bolts."},
    {"procedure_id": "p1", "step_id": "s2", "instruction_text": "Tighten   the\nnuts."},
    {"procedure_id": "p1", "step_id": "s3", "instruction_text": "Lift the cover clear."},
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
        procedure_id = "p"
        step_id = "a"
        instruction_text = "Replace the gasket."
    (p,) = plan_model_found_pieces([S()], SRC, "d")
    assert p.attrs["containment"] == "found"


def test_plan_ids_name_the_procedure_and_number_repeats():
    # A model numbers steps again in each procedure, and overlapping chunks can
    # return the same step twice: neither may give two pieces one id.
    steps = [
        {"procedure_id": "p1", "step_id": "1", "instruction_text": "Remove the four bolts."},
        {"procedure_id": "p2", "step_id": "1", "instruction_text": "Lift the cover clear."},
        {"procedure_id": "p1", "step_id": "1", "instruction_text": "Remove the four bolts."},
    ]
    ps = plan_model_found_pieces(steps, SRC, "d")
    assert [p.piece_id for p in ps] == ["d#model-p1/1", "d#model-p2/1", "d#model-p1/1~2"]
    assert [p.attrs["procedure_id"] for p in ps] == ["p1", "p2", "p1"]
    # The same input gives the same ids: a review stays on its piece.
    assert [p.piece_id for p in plan_model_found_pieces(steps, SRC, "d")] == [
        p.piece_id for p in ps]


# ---- rev-a's survivors, one test each ---------------------------------------

def _one(text):
    (p,) = plan_model_found_pieces(
        [{"procedure_id": "p", "step_id": "1", "instruction_text": text}], SRC, "d")
    return p


def test_k3_the_piece_text_has_no_edge_whitespace():
    assert _one("\n  Remove the four bolts.\t").text == "Remove the four bolts."


def test_k11_containment_is_judged_on_the_step_as_returned_not_as_folded():
    # Folded, this step IS in the source word for word; as returned it is not.
    assert _one("Remove the four\nbolts.").attrs["containment"] == "found_after_folding"


def test_k13_the_hash_is_of_the_piece_text():
    import hashlib
    p = _one("Remove  the four\nbolts. ")
    assert p.text_sha256 == hashlib.sha256(p.text.encode("utf-8")).hexdigest()
    assert p.text_sha256 != hashlib.sha256("Remove  the four\nbolts. ".encode("utf-8")).hexdigest()


def test_k14_a_model_step_is_marked_found_by_the_model():
    from doc_tools.utils.step_containment import FOUND_BY_MODEL
    assert FOUND_BY_MODEL == "model"
    assert _one("Remove the four bolts.").found_by == FOUND_BY_MODEL

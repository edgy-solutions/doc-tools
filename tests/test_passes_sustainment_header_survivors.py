"""``sustainment.header_survivors``: identity fields left after a failed header pass.

Step 7, slice 6: no behaviour change. Three legs:
  a. the OLD-code leg: the pass and its projections agree with the inline code
     the plugin used to run;
  b. the plugin READS the pass (patched at the module the plugin looks it up in);
  c. the dispatcher resolves it by name, binding both arms through inputs.
All data is synthetic.
"""
import copy

import pytest

from doc_tools.baml_client import sync_client as sync_client_module
from doc_tools.passes import sustainment as sp
from doc_tools.passes.dispatch import PassContext, run_pass
from doc_tools.passes.manufacturing import RuleResult
from doc_tools.plugins.sustainment import SustainmentPlugin

_CASES = {
    "all_document": ({"field_a": {"origin": "document"},
                      "field_b": {"origin": "document"}},
                     {"origin": "document"}),
    "all_none": ({"field_a": {"origin": None}, "field_b": {}},
                 {"origin": None}),
    "mixed": ({"field_c": {"origin": "document"}, "field_a": {"origin": None},
               "field_b": {"origin": "model"}},
              {"origin": "document"}),
    "doc_id_model": ({"field_a": {"origin": "document"}}, {"origin": "model"}),
    "empty_arms": ({}, {"origin": None}),
    "doc_id_overridden": ({"doc_id": {"origin": "document"},
                           "field_a": {"origin": None}},
                          {"origin": None}),
}


def _old(arms, doc_id_arm):
    """What the plugin did inline: (reasons, needs_review)."""
    reasons = []
    needs_review = False
    _arms = dict(arms)
    _arms["doc_id"] = doc_id_arm
    _from_text = sorted(f for f, a in _arms.items()
                        if a.get("origin") == "document")
    _absent = sorted(f for f, a in _arms.items() if a.get("origin") is None)
    if _from_text:
        reasons.append(
            "the header pass failed, but these identity fields are the text "
            "layer's own reading and are not affected by it: "
            + ", ".join(_from_text)
        )
    if _absent:
        reasons.append(
            "the header pass failed and the text layer yields no value for: "
            + ", ".join(_absent) + " — absent, not defaulted"
        )
        needs_review = True
    return reasons, needs_review


@pytest.mark.parametrize("arms,doc_id_arm", _CASES.values(), ids=_CASES.keys())
def test_the_pass_agrees_with_the_old_code(arms, doc_id_arm):
    arms_in, doc_in = copy.deepcopy(arms), copy.deepcopy(doc_id_arm)
    old_reasons, old_review = _old(copy.deepcopy(arms), copy.deepcopy(doc_id_arm))
    r = sp.header_survivors(arms_in, doc_in)
    assert sp.survivor_reasons(r) == old_reasons
    assert sp.survivors_need_review(r) is old_review
    assert [k for k, _ in r.values] == ["from_text", "absent"]
    assert r.anomalies == ()
    assert arms_in == arms and doc_in == doc_id_arm, "an input was mutated"


def test_the_cases_exercise_each_branch():
    outs = {k: sp.header_survivors(*copy.deepcopy(v)) for k, v in _CASES.items()}
    assert dict(outs["all_document"].values)["absent"] == ()
    assert dict(outs["all_none"].values)["from_text"] == ()
    mixed = dict(outs["mixed"].values)
    assert mixed["from_text"] == ("doc_id", "field_c")
    assert mixed["absent"] == ("field_a",)
    assert dict(outs["doc_id_model"].values)["absent"] == ()
    assert dict(outs["empty_arms"].values)["absent"] == ("doc_id",)
    assert dict(outs["doc_id_overridden"].values)["absent"] == ("doc_id", "field_a")


# --------------------------------------------------------------------------- #
# The plugin reads the pass
# --------------------------------------------------------------------------- #
class _HeaderAborts:
    def ExtractHeader(self, doc, system_instructions, baml_options=None):
        raise RuntimeError("AbortError")


def test_the_plugin_reads_the_pass_not_the_old_calls(monkeypatch):
    seen = []

    def fake(identity_arms, doc_id_arm):
        seen.append((identity_arms, doc_id_arm))
        return RuleResult(values=(("from_text", ("sentinel_field",)),
                                  ("absent", ("other_sentinel",))),
                          anomalies=())

    monkeypatch.setenv("PROMPT_SOURCE", "file")
    monkeypatch.delenv("VISION_LLM_BASE_URL", raising=False)
    monkeypatch.setattr(sync_client_module, "b", _HeaderAborts())
    monkeypatch.setattr("doc_tools.passes.sustainment.header_survivors", fake)
    plugin = SustainmentPlugin(domain_type="sustainment")
    nodes = plugin._extract_fulltext("Synthetic notice text.", "Example_NOTICE_SYN_0001_pdf",
                                     elements=[])
    aug = nodes[0].domain_augmentation
    assert len(seen) == 1, "the plugin did not call the pass"
    assert isinstance(seen[0][0], dict)
    assert seen[0][1] == aug.stats["doc_id_arm"] and "origin" in seen[0][1]
    expected = sp.survivor_reasons(fake(*seen[0]))
    assert len(expected) == 2
    for reason in expected:
        assert reason in aug.review_reasons
    assert any("sentinel_field" in r for r in aug.review_reasons)
    assert aug.needs_review is True


# --------------------------------------------------------------------------- #
# The dispatcher
# --------------------------------------------------------------------------- #
def test_the_dispatcher_runs_the_pass_by_name():
    arms, doc_id_arm = _CASES["mixed"]
    out = run_pass("sustainment.header_survivors", PassContext(text=""),
                   inputs={"identity_arms": copy.deepcopy(arms),
                           "doc_id_arm": copy.deepcopy(doc_id_arm)})
    assert out.status == "ok"
    assert out.value == sp.header_survivors(copy.deepcopy(arms),
                                            copy.deepcopy(doc_id_arm))

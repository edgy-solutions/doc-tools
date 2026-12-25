"""``sustainment.text_layer``: the text-layer assessment as a rule pass.

Step 7, slice 2: no behaviour change. Three legs:
  a. the OLD-code leg: the pass and its projection agree with
     `text_layer_health.assess_elements` on every input, key order included;
  b. the plugin READS the pass (patched at the module the plugin looks it up in);
  c. the dispatcher resolves it by name.
All elements are synthetic and sized from the module's own baseline ratios.
"""
import pytest

from doc_tools.baml_client import sync_client as sync_client_module
from doc_tools.passes import sustainment as sp
from doc_tools.passes.dispatch import PassContext, run_pass
from doc_tools.passes.manufacturing import RuleResult
from doc_tools.plugins.sustainment import SustainmentPlugin
from doc_tools.utils import text_layer_health as tlh

_K = 100  # "ther " repeats: 2 control bigrams each


def _body(keep):
    """Prose whose ligature pairs are present at `keep` x their baseline rate."""
    control = 2 * _K
    words = ["ther"] * _K
    for pair in ("ti", "fi", "ff", "ct", "st", "tt"):
        words += [pair] * round(tlh.BASELINE_RATIOS[pair] * control * keep)
    return " ".join(words)


def _el(text, el_type="NarrativeText"):
    return {"type": el_type, "text": text,
            "metadata": {"page_number": 1,
                         "coordinates": {"points": [[0, 0], [100, 0], [100, 20], [0, 20]],
                                         "layout_width": 612, "layout_height": 792}}}


_CASES = {
    "none": None,
    "empty": [],
    "clean": [_el(_body(1.0))],
    "degraded": [_el(_body(0.0))],
    "just_above_threshold": [_el(_body(tlh.DEGRADED_THRESHOLD + 0.05))],
    "just_below_threshold": [_el(_body(tlh.DEGRADED_THRESHOLD - 0.05))],
    "no_text_key": [{"type": "Title"}, {"type": "Image", "text": None}],
    "short": [_el("Too short to judge.")],
}


@pytest.mark.parametrize("elements", _CASES.values(), ids=_CASES.keys())
def test_the_pass_agrees_with_the_old_call(elements):
    old = tlh.assess_elements(elements)
    r = sp.text_layer(elements)
    assert sp.assessment(r) == old
    assert [k for k, _ in r.values] == list(old)
    assert r.values == tuple(old.items())
    assert r.anomalies == ()


def test_the_cases_exercise_both_verdicts():
    verdicts = {name: sp.assessment(sp.text_layer(e))["text_layer_degraded"]
                for name, e in _CASES.items()}
    assert verdicts["clean"] is False and verdicts["just_above_threshold"] is False
    assert verdicts["degraded"] is True and verdicts["just_below_threshold"] is True
    assert sp.assessment(sp.text_layer(_CASES["short"]))["text_layer_retention"] is None


# --------------------------------------------------------------------------- #
# The plugin reads the pass
# --------------------------------------------------------------------------- #
class _HeaderAborts:
    def ExtractHeader(self, doc, system_instructions, baml_options=None):
        raise RuntimeError("AbortError")


def _run(monkeypatch, els):
    monkeypatch.setenv("PROMPT_SOURCE", "file")
    monkeypatch.delenv("VISION_LLM_BASE_URL", raising=False)
    monkeypatch.setattr(sync_client_module, "b", _HeaderAborts())
    plugin = SustainmentPlugin(domain_type="sustainment")
    nodes = plugin._extract_fulltext(" ".join(e["text"] for e in els),
                                     "Example_NOTICE_SYN_0001_pdf", elements=els)
    return nodes[0].domain_augmentation


def test_the_plugin_reads_the_pass_not_the_old_call(monkeypatch):
    els = [_el(_body(1.0))]  # really clean; the patched pass says otherwise
    seen = []

    def fake(elements):
        seen.append(elements)
        return RuleResult(values=(("text_layer_degraded", True),
                                  ("text_layer_retention", 0.0123),
                                  ("text_layer_detail", {"synthetic": True})),
                          anomalies=())

    monkeypatch.setattr("doc_tools.passes.sustainment.text_layer", fake)
    aug = _run(monkeypatch, els)

    assert seen == [els], "the plugin did not hand the pass its elements"
    assert aug.stats["text_layer_degraded"] is True
    assert aug.stats["text_layer_retention"] == 0.0123
    assert aug.stats["text_layer_detail"] == {"synthetic": True}
    assert any("text layer degraded (worst judged ligature retention 0.0123"
               in r for r in aug.review_reasons)
    assert aug.needs_review


def test_the_plugin_on_a_clean_layer_records_no_degradation(monkeypatch):
    aug = _run(monkeypatch, [_el(_body(1.0))])
    assert aug.stats["text_layer_degraded"] is False
    assert not any("text layer degraded" in r for r in aug.review_reasons)


# --------------------------------------------------------------------------- #
# The dispatcher
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("elements", [_CASES["clean"], _CASES["degraded"]])
def test_the_dispatcher_runs_the_pass_by_name(elements):
    out = run_pass("sustainment.text_layer", PassContext(text="", elements=elements))
    assert out.status == "ok"
    assert out.value == sp.text_layer(elements)

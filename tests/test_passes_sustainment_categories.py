"""``sustainment.categories``: the failed-header category recovery as a rule pass.

Step 7, slice 1: no behaviour change. Three legs:
  a. the OLD-code leg: the pass and its projections agree with the old
     `categories_from_text` / `category_signals` on every input;
  b. the plugin's failed-header arm CALLS the pass (patched at the module the plugin
     looks it up in);
  c. the dispatcher resolves it by name.
All texts are synthetic and built from the module's own term table.
"""
import pytest

from doc_tools.baml_client import sync_client as sync_client_module
from doc_tools.passes import sustainment as sp
from doc_tools.passes.dispatch import PassContext, run_pass
from doc_tools.passes.manufacturing import RuleResult
from doc_tools.plugins.sustainment import SustainmentPlugin
from doc_tools.utils import sustainment_header_trust as trust


def _first(cat):
    return trust._CATEGORY_TERMS[cat][0]


def _stem_term():
    return next(t for t in sorted(trust._STEM_TERMS))


def _multiword(cat=None):
    cats = [cat] if cat else list(trust.CATEGORY_ORDER)
    return next(t for c in cats for t in trust._CATEGORY_TERMS[c]
                if " " in t and t not in trust._STEM_TERMS)


_ORDER = list(trust.CATEGORY_ORDER)
_TEXTS = [
    "",
    "   ",
    "A paragraph that says nothing about any change.",
    f"Notice: {_first(_ORDER[0])} applies.",
    # several categories, in REVERSE of CATEGORY_ORDER
    " and ".join(_first(c) for c in reversed(_ORDER)),
    # hyphenated and line-wrapped forms of a multi-word term
    _multiword().replace(" ", "-"),
    _multiword().replace(" ", "\n"),
    # a plural
    _first(_ORDER[1]) + "s",
    # a stem term, extended
    _stem_term() + "ed",
]


@pytest.mark.parametrize("text", _TEXTS)
def test_the_pass_agrees_with_the_old_calls(text):
    r = sp.categories(text)
    old_list, old_source = trust.categories_from_text(text)
    assert sp.category_list(r) == old_list
    assert sp.category_source(r) == old_source
    assert dict(r.values) == trust.category_signals(text)
    assert r.values == tuple(trust.category_signals(text).items())
    assert r.anomalies == ()


def test_the_texts_exercise_both_sources():
    sources = {sp.category_source(sp.categories(t)) for t in _TEXTS}
    assert sources == {"text", "no-text-evidence"}
    assert len(sp.category_list(sp.categories(_TEXTS[4]))) == len(_ORDER)


# --------------------------------------------------------------------------- #
# The plugin calls the pass
# --------------------------------------------------------------------------- #
class _HeaderAborts:
    def ExtractHeader(self, doc, system_instructions, baml_options=None):
        raise RuntimeError("AbortError")


def _el(text, el_type="NarrativeText"):
    return {"type": el_type, "text": text,
            "metadata": {"page_number": 1,
                         "coordinates": {"points": [[0, 0], [100, 0], [100, 20], [0, 20]],
                                         "layout_width": 612, "layout_height": 792}}}


def _run_failed_header(monkeypatch, body):
    monkeypatch.setenv("PROMPT_SOURCE", "file")
    monkeypatch.delenv("VISION_LLM_BASE_URL", raising=False)
    monkeypatch.setattr(sync_client_module, "b", _HeaderAborts())
    els = [_el("Synthetic Notice", "Title"), _el("Example Maker Ltd", "Title"),
           _el(body)]
    plugin = SustainmentPlugin(domain_type="sustainment")
    nodes = plugin._extract_fulltext(" ".join(e["text"] for e in els),
                                     "Example_NOTICE_SYN_0001_pdf", elements=els)
    return nodes[0].domain_augmentation


def test_the_plugin_reads_the_pass_not_the_old_calls(monkeypatch):
    # The real text supports Material only; the patched pass says otherwise.
    real_term = _first("Material")
    seen = []

    def fake(text):
        seen.append(text)
        return RuleResult(values=(("Packaging", "synthetic-term"),), anomalies=())

    monkeypatch.setattr("doc_tools.passes.sustainment.categories", fake)
    aug = _run_failed_header(monkeypatch, f"Details: {real_term}.")

    assert seen, "the plugin never called the pass"
    assert aug.review["categories"] == ["Packaging"]
    assert aug.review["categories_source"] == "text"
    reason = next(r for r in aug.review_reasons if "keyword-derived" in r)
    assert "Packaging (term 'synthetic-term')" in reason
    assert any("(Packaging)" in f for f in aug.review["doc_review_reasons"])


def test_an_empty_pass_result_means_no_evidence(monkeypatch):
    monkeypatch.setattr("doc_tools.passes.sustainment.categories",
                        lambda text: RuleResult())
    aug = _run_failed_header(monkeypatch, f"Details: {_first('Material')}.")

    assert aug.review["categories"] == []
    assert aug.review["categories_source"] == "no-text-evidence"


# --------------------------------------------------------------------------- #
# The dispatcher
# --------------------------------------------------------------------------- #
def test_the_dispatcher_runs_the_pass_by_name():
    text = f"{_first('Material')} and {_first('Testing')}"
    out = run_pass("sustainment.categories", PassContext(text=text))
    assert out.status == "ok"
    assert out.value == sp.categories(text)
    assert [c for c, _ in out.value.values] == ["Material", "Testing"]

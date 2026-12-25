"""``sustainment.parts_normalize``: dequote, dedup, LTB reconcile, replacement clean-up.

Step 7, slice 3: no behaviour change. Three legs:
  a. the OLD-code leg: the old four-call sequence and the pass agree on parts,
     counts and in-place mutation of the input;
  b. the plugin READS the pass (patched at the module the plugin looks it up in);
  c. the dispatcher resolves it by name, binding both parameters through inputs.
All data is synthetic.
"""
import copy

import pytest

from doc_tools.baml_client import sync_client as sync_client_module
from doc_tools.passes import sustainment as sp
from doc_tools.passes.dispatch import PassContext, run_pass
from doc_tools.passes.manufacturing import RuleResult
from doc_tools.plugins.sustainment import SustainmentPlugin
from doc_tools.utils import sustainment_merge as sm


def _p(mpn, **kw):
    d = {"affected_mpn": mpn, "replacement_mpn": None, "customer_mpn": None,
         "replacement_mpn_source": None, "ltb_date": None}
    d.update(kw)
    return d


_DOC = "2030-01-31"
_CASES = {
    "empty": ([], None),
    "quoted": ([_p('"AAA-1"'), _p("BBB-2", replacement_mpn="'CCC-3'"),
                _p("DDD-4", customer_mpn='"EEE-5"')], None),
    "exact_duplicates": ([_p("AAA-1"), _p("BBB-2"), _p("AAA-1"), _p("AAA-1")], None),
    "quoted_and_plain_collapse": ([_p('"AAA-1"'), _p("AAA-1")], None),
    "no_mpn": ([_p(None), _p("  "), _p("AAA-1"), _p("")], None),
    "ltb_doc_fallback": ([_p("AAA-1"), _p("BBB-2", ltb_date="2029-06-30")], _DOC),
    "ltb_no_doc_date": ([_p("AAA-1"), _p("BBB-2", ltb_date=" 2029-06-30 ")], None),
    "replacement_list": ([_p("AAA-1", replacement_mpn="X-1, X-2",
                             replacement_mpn_source="x-1 x-2"),
                          _p("BBB-2", replacement_mpn="Y-1")], None),
    "everything": ([_p('"AAA-1"', replacement_mpn="R-1,R-2", replacement_mpn_source="snip"),
                    _p("AAA-1"), _p(None), _p("BBB-2", ltb_date="2029-06-30"),
                    _p("CCC-3")], _DOC),
}


def _old(parts, doc_ltb):
    n = sm.dequote_parts(parts)
    counts: dict = {}
    out = sm.clean_replacements(sm.reconcile_ltb(sm.dedup_parts(parts, counts=counts), doc_ltb))
    return out, n, counts


@pytest.mark.parametrize("parts,doc_ltb", _CASES.values(), ids=_CASES.keys())
def test_the_pass_agrees_with_the_old_calls(parts, doc_ltb):
    old_in, new_in = copy.deepcopy(parts), copy.deepcopy(parts)
    old_out, n, counts = _old(old_in, doc_ltb)
    r = sp.parts_normalize(new_in, doc_ltb)
    assert sp.normalized_parts(r) == old_out
    v = dict(r.values)
    assert (v["dequoted"], v["collapsed_duplicate"], v["collapsed_no_mpn"]) == \
        (n, counts["duplicate"], counts["no_mpn"])
    assert new_in == old_in, "in-place mutation of the input differs"
    assert r.anomalies == ()
    assert [k for k, _ in r.values] == ["parts", "dequoted", "collapsed_duplicate",
                                        "collapsed_no_mpn"]


def test_the_cases_exercise_every_effect():
    res = {k: sp.parts_normalize(copy.deepcopy(p), d) for k, (p, d) in _CASES.items()}
    assert dict(res["quoted"].values)["dequoted"] == 3
    assert dict(res["exact_duplicates"].values)["collapsed_duplicate"] == 2
    assert dict(res["no_mpn"].values)["collapsed_no_mpn"] == 3
    fb = sp.normalized_parts(res["ltb_doc_fallback"])
    assert fb[0]["ltb_date"] == _DOC and fb[0]["ltb_date_inherited"] is True
    assert fb[1]["ltb_date"] == "2029-06-30" and fb[1]["ltb_date_inherited"] is False
    nd = sp.normalized_parts(res["ltb_no_doc_date"])
    assert nd[0]["ltb_date"] is None and nd[1]["ltb_date_inherited"] is False
    rl = sp.normalized_parts(res["replacement_list"])
    assert rl[0]["replacement_mpn"] is None and rl[0]["replacement_mpn_source"] is None
    assert rl[1]["replacement_mpn"] == "Y-1"


def test_the_pass_mutates_its_input_like_the_utilities():
    parts = [_p('"AAA-1"')]
    sp.parts_normalize(parts, _DOC)
    assert parts[0]["affected_mpn"] == "AAA-1" and parts[0]["ltb_date"] == _DOC


def test_normalize_stats_omits_zero_counts_and_keeps_order():
    def r(a, b, c):
        return RuleResult(values=(("parts", ()), ("dequoted", a),
                                  ("collapsed_duplicate", b), ("collapsed_no_mpn", c)),
                          anomalies=())
    assert sp.normalize_stats(r(0, 0, 0)) == {}
    assert sp.normalize_stats(r(0, 2, 0)) == {"parts_collapsed_duplicate": 2}
    full = sp.normalize_stats(r(1, 2, 3))
    assert list(full) == ["parts_dequoted", "parts_collapsed_duplicate",
                          "parts_collapsed_no_mpn"]
    assert full == {"parts_dequoted": 1, "parts_collapsed_duplicate": 2,
                    "parts_collapsed_no_mpn": 3}


# --------------------------------------------------------------------------- #
# The plugin reads the pass
# --------------------------------------------------------------------------- #
class _HeaderAborts:
    def ExtractHeader(self, doc, system_instructions, baml_options=None):
        raise RuntimeError("AbortError")


def test_the_plugin_reads_the_pass_not_the_old_calls(monkeypatch):
    monkeypatch.setenv("PROMPT_SOURCE", "file")
    monkeypatch.delenv("VISION_LLM_BASE_URL", raising=False)
    monkeypatch.setattr(sync_client_module, "b", _HeaderAborts())
    seen = []
    distinct = [{"affected_mpn": "SYN-FAKE-1"}]

    def fake(parts, doc_level_ltb_date=None):
        seen.append((list(parts), doc_level_ltb_date))
        return RuleResult(values=(("parts", tuple(distinct)), ("dequoted", 7),
                                  ("collapsed_duplicate", 0), ("collapsed_no_mpn", 9)),
                          anomalies=())

    monkeypatch.setattr("doc_tools.passes.sustainment.parts_normalize", fake)
    plugin = SustainmentPlugin(domain_type="sustainment")
    nodes = plugin._extract_fulltext("Synthetic notice text.", "Example_NOTICE_SYN_0001_pdf",
                                     elements=[])
    aug = nodes[0].domain_augmentation
    assert len(seen) == 1, "the plugin did not call the pass"
    assert aug.stats["parts_dequoted"] == 7
    assert aug.stats["parts_collapsed_no_mpn"] == 9
    assert "parts_collapsed_duplicate" not in aug.stats
    assert [p.affected_mpn for p in aug.notice.impacted_parts] == ["SYN-FAKE-1"]


# --------------------------------------------------------------------------- #
# The dispatcher
# --------------------------------------------------------------------------- #
def test_the_dispatcher_runs_the_pass_by_name():
    parts, doc_ltb = _CASES["everything"]
    out = run_pass("sustainment.parts_normalize", PassContext(text=""),
                   inputs={"parts": copy.deepcopy(parts), "doc_level_ltb_date": doc_ltb})
    assert out.status == "ok"
    assert out.value == sp.parts_normalize(copy.deepcopy(parts), doc_ltb)

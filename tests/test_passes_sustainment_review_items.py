"""``sustainment.review_items``: the review items and the informational count check.

Step 7, slice 4: no behaviour change. Three legs:
  a. the OLD-code leg: the pass and its projections agree with calling
     build_review_items and validate_count directly, as the plugin used to;
  b. the plugin READS the pass (patched at the module the plugin looks it up in);
  c. the dispatcher resolves it by name, binding all four parameters through inputs.
All data is synthetic.
"""
import copy

import pytest

from doc_tools.baml_client import sync_client as sync_client_module
from doc_tools.passes import sustainment as sp
from doc_tools.passes.dispatch import PassContext, run_pass
from doc_tools.passes.manufacturing import RuleResult
from doc_tools.plugins.sustainment import SustainmentPlugin
from doc_tools.utils import provenance
from doc_tools.utils import sustainment_merge as sm


def _el(t, text, page, pts, html=""):
    return {"type": t, "text": text,
            "metadata": {"page_number": page,
                         "coordinates": {"points": pts, "layout_width": 612, "layout_height": 792},
                         "text_as_html": html}}


_ELS = [
    _el("Table", "SYN-AAA-1  SYN-BBB-2", 2, [[20, 100], [400, 100], [400, 300], [20, 300]],
        html="<table><tr><td>SYN-AAA-1</td><td>SYN-BBB-2</td></tr></table>"),
]
_IDX = provenance.build_positioned_index(_ELS)
_OCR = provenance._norm("SYN-AAA-1 SYN-BBB-2")
_GOOD = {"affected_mpn": "SYN-AAA-1", "affected_mpn_source": "SYN-AAA-1"}
_BAD = {"affected_mpn": "SYN-GHOST-9", "affected_mpn_source": "SYN-GHOST-9"}


def _hdr(summary):
    return {"pub_date": "2030-01-05", "pub_date_source": "05-Jan-2030", "mfr": "Synthco",
            "mfr_source": None, "doc_level_ltb_date": None, "summary": summary,
            "categories": ["Discontinuation"]}


_CASES = {
    "no_parts": (_hdr("a notice"), [], _IDX, _OCR),
    "no_parts_empty_index": (_hdr(None), [], [], ""),
    "provenance_found": (_hdr("~2 devices"), [dict(_GOOD)], _IDX, _OCR),
    "provenance_missing": (_hdr("1 device"), [dict(_BAD)], _IDX, _OCR),
    "mixed": (_hdr("a notice"), [dict(_GOOD), dict(_BAD)], _IDX, _OCR),
    "count_matches": (_hdr("~2 devices"), [dict(_GOOD), dict(_GOOD)], _IDX, _OCR),
    "count_mismatch": (_hdr("~19 devices"), [dict(_GOOD), dict(_BAD)], _IDX, _OCR),
    "no_summary": (_hdr(None), [dict(_GOOD)], _IDX, _OCR),
}


def _old(header, parts, index, ocr):
    """What the plugin did inline: items, then item reasons, then the count note."""
    items, item_reasons = sm.build_review_items(header, parts, index, ocr)
    reasons = list(item_reasons)
    cnt = sm.validate_count(header, len(parts))
    if cnt:
        reasons.append(cnt)
    return items, reasons, cnt


@pytest.mark.parametrize("case", _CASES.values(), ids=_CASES.keys())
def test_the_pass_agrees_with_the_old_calls(case):
    header, parts, index, ocr = case
    old_items, old_reasons, old_cnt = _old(copy.deepcopy(header), copy.deepcopy(parts),
                                           index, ocr)
    r = sp.review_items(copy.deepcopy(header), copy.deepcopy(parts), index, ocr)
    assert sp.review_item_list(r) == old_items
    assert sp.review_reasons(r) == old_reasons
    assert sp.count_note(r) == old_cnt
    assert r.anomalies == ()
    assert [k for k, _ in r.values] == ["items", "reasons", "count_note"]


def test_the_cases_exercise_every_effect():
    res = {k: sp.review_items(copy.deepcopy(h), copy.deepcopy(p), i, o)
           for k, (h, p, i, o) in _CASES.items()}
    assert any(sp.count_note(r) is not None for r in res.values())
    assert any(sp.count_note(r) is None for r in res.values())
    assert any(dict(r.values)["reasons"] for r in res.values())
    assert any(it["needs_review"] is True for r in res.values()
               for it in sp.review_item_list(r))
    assert any(it["needs_review"] is False for r in res.values()
               for it in sp.review_item_list(r))
    assert sp.count_note(res["count_matches"]) is None
    assert "implies" in sp.count_note(res["count_mismatch"])
    assert sp.count_note(res["no_summary"]) is None


def test_review_reasons_puts_the_count_note_last():
    r = RuleResult(values=(("items", ()), ("reasons", ("a", "b")), ("count_note", "c")),
                   anomalies=())
    assert sp.review_reasons(r) == ["a", "b", "c"]
    r = RuleResult(values=(("items", ()), ("reasons", ("a",)), ("count_note", None)),
                   anomalies=())
    assert sp.review_reasons(r) == ["a"]


# --------------------------------------------------------------------------- #
# The plugin reads the pass
# --------------------------------------------------------------------------- #
class _HeaderAborts:
    def ExtractHeader(self, doc, system_instructions, baml_options=None):
        raise RuntimeError("AbortError")


def _fake_item(needs_review):
    return {"field_path": "header.synthetic", "needs_review": needs_review,
            "review_reason": "synthetic", "page_number": None, "bboxes": [],
            "region": "derived"}


def _drive(monkeypatch, fake):
    monkeypatch.setenv("PROMPT_SOURCE", "file")
    monkeypatch.delenv("VISION_LLM_BASE_URL", raising=False)
    monkeypatch.setattr(sync_client_module, "b", _HeaderAborts())
    monkeypatch.setattr("doc_tools.passes.sustainment.review_items", fake)
    plugin = SustainmentPlugin(domain_type="sustainment")
    nodes = plugin._extract_fulltext("Synthetic notice text.", "Example_NOTICE_SYN_0001_pdf",
                                     elements=[])
    return nodes[0].domain_augmentation


def test_the_plugin_reads_the_pass_not_the_old_calls(monkeypatch):
    seen = []
    items = (_fake_item(False), _fake_item(True))

    def fake(header, parts, index, ocr_text_norm):
        seen.append((header, parts, index, ocr_text_norm))
        return RuleResult(values=(("items", items),
                                  ("reasons", ("SYN-ITEM-REASON-1", "SYN-ITEM-REASON-2")),
                                  ("count_note", "SYN-COUNT-NOTE")),
                          anomalies=())

    aug = _drive(monkeypatch, fake)
    assert len(seen) == 1, "the plugin did not call the pass"
    reasons = list(aug.review_reasons)
    i1, i2, i3 = (reasons.index(x) for x in
                  ("SYN-ITEM-REASON-1", "SYN-ITEM-REASON-2", "SYN-COUNT-NOTE"))
    assert i1 < i2 < i3
    assert aug.needs_review is True
    assert [it["needs_review"] for it in aug.review["review_items"]] == [False, True]


def test_a_count_note_alone_does_not_set_review(monkeypatch):
    def fake(header, parts, index, ocr_text_norm):
        return RuleResult(values=(("items", (_fake_item(False),)), ("reasons", ()),
                                  ("count_note", "SYN-COUNT-NOTE")), anomalies=())

    aug = _drive(monkeypatch, fake)
    assert "SYN-COUNT-NOTE" in aug.review_reasons


# --------------------------------------------------------------------------- #
# The dispatcher
# --------------------------------------------------------------------------- #
def test_the_dispatcher_runs_the_pass_by_name():
    header, parts, index, ocr = _CASES["mixed"]
    out = run_pass("sustainment.review_items", PassContext(text=""),
                   inputs={"header": copy.deepcopy(header), "parts": copy.deepcopy(parts),
                           "index": index, "ocr_text_norm": ocr})
    assert out.status == "ok"
    assert out.value == sp.review_items(copy.deepcopy(header), copy.deepcopy(parts), index, ocr)

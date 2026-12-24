"""``sustainment.identity``: the level-2 notice identity.

Step 7, slice 5: no behaviour change. Three legs:
  a. the OLD-code leg: the pass and its projection agree with the two inline
     statements the plugin used to run;
  b. the plugin READS the pass (patched at the module the plugin looks it up in);
  c. the dispatcher resolves it by name, binding the header through inputs.
All data is synthetic.
"""
import copy

import pytest

from doc_tools.baml_client import sync_client as sync_client_module
from doc_tools.passes import sustainment as sp
from doc_tools.passes.dispatch import PassContext, run_pass
from doc_tools.passes.manufacturing import RuleResult
from doc_tools.plugins.sustainment import SustainmentPlugin
from doc_tools.utils import notice_identity

_CASES = {
    "formed_from_document": {"mfr": "Example Mfr Inc", "doc_id": "SYN-0001",
                             "doc_id_origin": "document", "revision": "A"},
    "origin_none": {"mfr": "Example Mfr Inc", "doc_id": "SYN-0001",
                    "doc_id_origin": None, "revision": "A"},
    "origin_absent": {"mfr": "Example Mfr Inc", "doc_id": "SYN-0001", "revision": "A"},
    "mfr_missing": {"doc_id": "SYN-0001", "doc_id_origin": "document", "revision": "A"},
    "doc_id_missing": {"mfr": "Example Mfr Inc", "doc_id_origin": "document",
                       "revision": "A"},
    "revision_none": {"mfr": "Example Mfr Inc", "doc_id": "SYN-0001",
                      "doc_id_origin": "model", "revision": None},
    "empty_strings": {"mfr": "", "doc_id": "", "doc_id_origin": "document",
                      "revision": ""},
}


def _old(header_d):
    """What the plugin did inline."""
    _doc_id_claim = header_d.get("doc_id") if header_d.get("doc_id_origin") else None
    return _doc_id_claim, notice_identity.build_identity(
        header_d.get("mfr"), _doc_id_claim, header_d.get("revision"))


@pytest.mark.parametrize("header", _CASES.values(), ids=_CASES.keys())
def test_the_pass_agrees_with_the_old_statements(header):
    old_claim, old_record = _old(copy.deepcopy(header))
    r = sp.identity(copy.deepcopy(header))
    assert sp.identity_record(r) == old_record
    assert dict(r.values)["doc_id_claim"] == old_claim
    assert r.anomalies == ()
    assert [k for k, _ in r.values] == ["doc_id_claim", "identity"]


def test_the_cases_exercise_formed_and_absent_keys():
    recs = {k: sp.identity_record(sp.identity(copy.deepcopy(h)))
            for k, h in _CASES.items()}
    assert any(r["key"] is not None for r in recs.values())
    assert any(r["key"] is None for r in recs.values())
    assert recs["origin_none"]["key"] is None
    assert dict(sp.identity(_CASES["origin_none"]).values)["doc_id_claim"] is None
    assert recs["formed_from_document"]["key"] is not None
    assert recs["mfr_missing"]["key"] is None
    assert recs["doc_id_missing"]["key"] is None


# --------------------------------------------------------------------------- #
# The plugin reads the pass
# --------------------------------------------------------------------------- #
class _HeaderAborts:
    def ExtractHeader(self, doc, system_instructions, baml_options=None):
        raise RuntimeError("AbortError")


def test_the_plugin_reads_the_pass_not_the_old_calls(monkeypatch):
    seen = []
    record = {"key": "SYN-DISTINCT-KEY", "note": "synthetic", "complete": True}

    def fake(header):
        seen.append(header)
        return RuleResult(values=(("doc_id_claim", None), ("identity", record)),
                          anomalies=())

    monkeypatch.setenv("PROMPT_SOURCE", "file")
    monkeypatch.delenv("VISION_LLM_BASE_URL", raising=False)
    monkeypatch.setattr(sync_client_module, "b", _HeaderAborts())
    monkeypatch.setattr("doc_tools.passes.sustainment.identity", fake)
    plugin = SustainmentPlugin(domain_type="sustainment")
    nodes = plugin._extract_fulltext("Synthetic notice text.", "Example_NOTICE_SYN_0001_pdf",
                                     elements=[])
    aug = nodes[0].domain_augmentation
    assert len(seen) == 1, "the plugin did not call the pass"
    assert isinstance(seen[0], dict) and "mfr" in seen[0]
    assert aug.stats["notice_identity"] is record


# --------------------------------------------------------------------------- #
# The dispatcher
# --------------------------------------------------------------------------- #
def test_the_dispatcher_runs_the_pass_by_name():
    header = _CASES["formed_from_document"]
    out = run_pass("sustainment.identity", PassContext(text=""),
                   inputs={"header": copy.deepcopy(header)})
    assert out.status == "ok"
    assert out.value == sp.identity(copy.deepcopy(header))

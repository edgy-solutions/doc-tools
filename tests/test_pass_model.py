"""The dispatcher runs a model pass when the caller supplies the runner.

Every test is offline: the model is replaced by ``model_replay`` and a
hand-written recording of synthetic text. The real generated client is used for
its signatures and its offline parser only.
"""
from __future__ import annotations

import json

import pytest

import doc_tools.passes.dispatch as dispatch
from doc_tools.baml_client import sync_client
from doc_tools.passes.dispatch import (
    PassContext, PassContractError, run_pass, run_passes_for_kind)
from doc_tools.passes.model import ModelCallSetup
from doc_tools.utils import model_replay as mr
from doc_tools.utils.content_kind import KIND_MAPPING, ContentKindEntry, PassStep
from doc_tools.utils.model_replay import Recording

PASS = "compliance.baml::ExtractComplianceRules"
HEADER = "sustainment.baml::ExtractHeader"
RULE = {
    "manual_reference": "SYN-MANUAL 1-1 Section 2",
    "rule_type": "Storage",
    "applicable_hazard_class": None,
    "target_metric": "Max 3 Units",
    "rule_description": "Synthetic rule.",
}
RESPONSE = "```json\n" + json.dumps({"rules": [RULE]}) + "\n```"
HEADER_RESPONSE = "```json\n" + json.dumps(
    {"doc_id": "SYN 1", "doc_type": "PCN", "categories": [], "summary": "Synthetic."}) + "\n```"
PROMPT = "Synthetic instructions."


def recording(text="Section words.", response=RESPONSE, error=None):
    rec = Recording()
    if error is None:
        rec.add("ExtractComplianceRules", {"text": text, "system_instructions": PROMPT},
                response=response)
    else:
        rec.add("ExtractComplianceRules", {"text": text, "system_instructions": PROMPT},
                error=error)
    return rec


def runner(**arguments):
    seen = []

    def model(function):
        seen.append(function)
        return ModelCallSetup(arguments=arguments or {"system_instructions": PROMPT})
    model.seen = seen
    return model


def _kind(monkeypatch, steps, functions=None):
    functions = functions or {}
    monkeypatch.setattr(dispatch, "resolve_python_pass",
                        lambda dotted: [("fake.mod", functions[dotted])])
    monkeypatch.setattr(dispatch, "_lookup", lambda kind: ContentKindEntry(
        "k", "k", "", "", "http://example.invalid#K", None,
        passes=tuple(step.uses for step in steps), steps=tuple(steps)))


# ---- the opt-in -------------------------------------------------------------

def test_with_no_model_every_shipped_model_pass_is_baml_and_uncalled():
    seen = 0
    with mr.replaying(Recording()) as client:
        for kind, entry in KIND_MAPPING.items():
            ctx = PassContext(elements=() if "elements" in entry.supplies else None)
            only = [s.id for s in entry.pass_steps() if "::" in s.uses]
            if not only:
                continue
            seen += 1
            # no shipped model pass needs anything yet, so each can be asked for alone
            results = run_passes_for_kind(kind, ctx, only=only)
            assert {r.status for r in results} == {"baml"}, kind
        assert client.calls == [] and client.misses == []
    assert seen, "the shipped kinds should carry at least one model pass"


def test_with_no_model_a_model_pass_is_baml_and_the_client_sees_nothing():
    with mr.replaying(recording()) as client:
        result = run_pass(PASS, PassContext(text="Section words."))
    assert (result.status, result.value) == ("baml", None)
    assert client.calls == []


def test_a_model_pass_with_a_need_is_still_baml_when_there_is_no_model(monkeypatch):
    _kind(monkeypatch, [PassStep(id="a", uses="ns.a"),
                        PassStep(id="m", uses=HEADER, needs=(("doc", "a"),))],
          {"ns.a": lambda text: 1 / 0})
    with mr.replaying(Recording()) as client:
        results = run_passes_for_kind("k", PassContext())
    assert [(r.id, r.status) for r in results] == [("a", "refused"), ("m", "baml")]
    assert client.calls == []


# ---- the call ---------------------------------------------------------------

def test_a_model_pass_returns_the_parsed_value():
    from doc_tools.baml_client.types import ComplianceAugmentation
    model = runner()
    with mr.replaying(recording()):
        result = run_pass(PASS, PassContext(text="Section words."), model=model, id="rules")
    assert (result.status, result.id) == ("ok", "rules")
    assert isinstance(result.value, ComplianceAugmentation)
    assert result.value.rules[0].model_dump() == RULE
    assert model.seen == ["ExtractComplianceRules"]


def test_the_call_key_is_the_key_the_old_code_makes():
    with mr.replaying(recording()) as client:
        sync_client.b.ExtractComplianceRules(text="Section words.", system_instructions=PROMPT)
        old = client.calls[-1]
        run_pass(PASS, PassContext(text="Section words."), model=runner())
        assert client.calls[-1] == old
    assert old[1] == mr.call_key("ExtractComplianceRules",
                                 {"text": "Section words.", "system_instructions": PROMPT})


def test_one_recording_serves_an_old_leg_and_a_dispatcher_leg():
    def old():
        return sync_client.b.ExtractComplianceRules(
            text="Section words.", system_instructions=PROMPT)

    def new():
        return run_pass(PASS, PassContext(text="Section words."), model=runner()).value

    assert mr.compare_legs(recording(), old, new).unchanged


def test_a_recorded_error_is_refused_with_a_code_and_not_its_text():
    from doc_tools.utils.pass_failure import classify_pass_failure
    with mr.replaying(recording(error="RuntimeError: SYNTHETIC-MODEL-REPLY outage")):
        result = run_pass(PASS, PassContext(text="Section words."), model=runner())
    assert result.status == "refused" and result.value is None
    assert "SYNTHETIC-MODEL-REPLY" not in result.error
    assert result.error.startswith(classify_pass_failure(result.cause)[0])
    # the original is kept for an in-process caller, and shown nowhere else
    assert "SYNTHETIC-MODEL-REPLY" in str(result.cause)
    assert "SYNTHETIC-MODEL-REPLY" not in repr(result)


def test_the_cause_is_set_only_on_a_model_refusal_and_does_not_affect_equality():
    from doc_tools.passes.dispatch import PassResult
    assert PassResult(name="n", status="ok").cause is None
    a = PassResult(name="n", status="refused", error="e", cause=ValueError("x"))
    assert a == PassResult(name="n", status="refused", error="e")
    with mr.replaying(recording()):
        ok = run_pass(PASS, PassContext(text="Section words."), model=runner())
    assert ok.status == "ok" and ok.cause is None


def test_elements_from_the_setup_is_no_collision_when_the_kind_does_not_supply_it(monkeypatch):
    """No generated function takes ``elements``, so a stub signature stands in.
    A kind that does not supply elements must not see the context's, even when
    the context carries some: the caller's own ``elements`` argument is the one
    source."""
    import inspect
    import doc_tools.passes.model as model_module
    seen = {}

    def stub(text, elements, baml_options=None):
        seen.update(text=text, elements=elements)
        return "parsed"
    parameters = dict(inspect.signature(stub).parameters)
    monkeypatch.setattr(model_module, "_function_parameters", lambda function: parameters)
    monkeypatch.setattr(sync_client, "b", type("B", (), {"Stub": staticmethod(stub)})())
    ctx = PassContext(text="t", elements=({"from": "context"},))
    result = run_pass("x.baml::Stub", ctx, elements_supplied=False,
                      model=lambda f: ModelCallSetup(arguments={"elements": ("from setup",)}))
    assert (result.status, result.value) == ("ok", "parsed")
    assert seen == {"text": "t", "elements": ("from setup",)}


def test_a_miss_is_refused_and_remembered_on_the_client():
    with mr.replaying(recording()) as client:
        result = run_pass(PASS, PassContext(text="Other words."), model=runner())
    assert result.status == "refused"
    assert len(client.misses) == 1


def test_options_reach_the_call_and_none_are_sent_when_there_are_none(monkeypatch):
    calls = []

    class Stub:
        def ExtractComplianceRules(self, text, system_instructions, baml_options=None):
            calls.append(baml_options)
            return "parsed"

    monkeypatch.setattr(sync_client, "b", Stub())
    sentinel = object()
    ctx = PassContext(text="t")
    with_options = lambda f: ModelCallSetup(arguments={"system_instructions": PROMPT},
                                            options={"tb": sentinel})
    assert run_pass(PASS, ctx, model=with_options).value == "parsed"
    assert calls[-1] == {"tb": sentinel} and calls[-1]["tb"] is sentinel
    run_pass(PASS, ctx, model=runner())
    assert calls[-1] is None


def test_the_offline_parser_takes_a_type_builder():
    from doc_tools.baml_client.type_builder import TypeBuilder
    tb = TypeBuilder()
    with mr.replaying(recording()):
        result = run_pass(PASS, PassContext(text="Section words."),
                          model=lambda f: ModelCallSetup(
                              arguments={"system_instructions": PROMPT},
                              options={"tb": tb}))
    assert result.status == "ok"


# ---- needs ------------------------------------------------------------------

def _header_rec(doc):
    rec = Recording()
    rec.add("ExtractHeader", {"doc": doc, "system_instructions": PROMPT},
            response=HEADER_RESPONSE)
    return rec


def test_a_need_feeds_a_parameter_from_an_earlier_pass(monkeypatch):
    _kind(monkeypatch, [PassStep(id="a", uses="ns.a"),
                        PassStep(id="m", uses=HEADER, needs=(("doc", "a"),))],
          {"ns.a": lambda text: "built text"})
    model = runner()
    with mr.replaying(_header_rec("built text")) as client:
        results = run_passes_for_kind("k", PassContext(text="x"), model=model)
    assert [(r.id, r.status) for r in results] == [("a", "ok"), ("m", "ok")]
    assert results[1].value.doc_id == "SYN 1"
    assert client.misses == []


def test_a_model_pass_is_skipped_when_the_needed_pass_refused(monkeypatch):
    _kind(monkeypatch, [PassStep(id="a", uses="ns.a"),
                        PassStep(id="m", uses=HEADER, needs=(("doc", "a"),))],
          {"ns.a": lambda text: 1 / 0})
    model = runner()
    with mr.replaying(Recording()) as client:
        results = run_passes_for_kind("k", PassContext(), model=model)
    assert [(r.id, r.status) for r in results] == [("a", "refused"), ("m", "skipped")]
    assert model.seen == [] and client.calls == []


def test_only_and_model_compose(monkeypatch):
    _kind(monkeypatch, [PassStep(id="a", uses="ns.a"), PassStep(id="m", uses=PASS)],
          {"ns.a": lambda text: 1 / 0})
    with mr.replaying(recording()):
        results = run_passes_for_kind("k", PassContext(text="Section words."),
                                      only=["m"], model=runner())
    assert [(r.id, r.status) for r in results] == [("m", "ok")]


# ---- contract errors ---------------------------------------------------------

def test_a_name_the_document_and_the_setup_both_offer_raises_naming_both():
    model = runner(system_instructions=PROMPT, text="from the setup")
    with pytest.raises(PassContractError, match="'text'.*the model setup and the document"):
        run_pass(PASS, PassContext(text="t"), model=model)


def test_a_name_a_need_and_the_setup_both_offer_raises():
    with pytest.raises(PassContractError, match="'system_instructions'.*model setup and another pass"):
        run_pass(PASS, PassContext(text="t"), model=runner(),
                 inputs={"system_instructions": "x"})


def test_a_required_parameter_with_no_source_raises():
    with pytest.raises(PassContractError, match="'system_instructions' that no source"):
        run_pass(PASS, PassContext(text="t"),
                 model=lambda f: ModelCallSetup())


@pytest.mark.parametrize("where", ["arguments", "inputs", "baml_options"])
def test_a_supplied_name_the_function_lacks_raises(where):
    kw = {}
    model = runner()
    if where == "arguments":
        model = runner(system_instructions=PROMPT, nonesuch="x")
    elif where == "inputs":
        kw = {"inputs": {"nonesuch": "x"}}
    else:
        kw = {"inputs": {"baml_options": {}}}
    with pytest.raises(PassContractError, match="no such parameter"):
        run_pass(PASS, PassContext(text="t"), model=model, **kw)


def test_parameters_set_for_a_model_pass_raise():
    with pytest.raises(PassContractError, match="takes no parameters"):
        run_pass(PASS, PassContext(text="t"), model=runner(), params={"x": 1})


def test_a_runner_that_raises_propagates_and_is_not_refused():
    class Missing(Exception):
        pass

    def model(function):
        raise Missing("prompt file missing")

    with mr.replaying(recording()) as client:
        with pytest.raises(Missing):
            run_pass(PASS, PassContext(text="Section words."), model=model)
    assert client.calls == []

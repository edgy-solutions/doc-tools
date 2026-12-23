"""The manufacturing plugin's model call is made by the dispatcher, not by the plugin.

The behaviour is pinned by ``test_manufacturing_passes_replay.py`` against files
made from the old code; these tests pin WHO calls. Offline, synthetic text.
"""
import importlib.util
import inspect
import sys
from pathlib import Path

import pytest

import doc_tools.passes.dispatch as dispatch
from doc_tools.passes.dispatch import PassResult
from doc_tools.plugins import manufacturing
from doc_tools.plugins.manufacturing import ManufacturingPlugin
from doc_tools.utils import model_replay as mr

FIXTURES = Path(__file__).parent / "fixtures" / "manufacturing_passes"
ROOT = Path(__file__).parent.parent
_spec = importlib.util.spec_from_file_location("mfg_cases", FIXTURES / "cases.py")
cases = sys.modules.get("mfg_cases") or importlib.util.module_from_spec(_spec)
if "mfg_cases" not in sys.modules:
    sys.modules["mfg_cases"] = cases
    _spec.loader.exec_module(cases)


@pytest.fixture(autouse=True)
def _at_root(monkeypatch):
    monkeypatch.chdir(ROOT)


def _case(name):
    return next(c for c in cases.CASES if c.name == name)


def test_the_plugin_has_no_direct_call_to_the_generated_function():
    assert "ExtractWorkInstructions(" not in inspect.getsource(manufacturing)


def test_every_model_call_goes_through_run_passes_for_kind(monkeypatch):
    seen = []
    real = dispatch.run_passes_for_kind

    def spy(kind, ctx, **kw):
        setup = kw["model"]("ExtractWorkInstructions")
        seen.append((kind, ctx.text, dict(setup.arguments), sorted(setup.options)))
        return real(kind, ctx, **kw)

    monkeypatch.setattr(dispatch, "run_passes_for_kind", spy)
    case = _case("c2_elements_chunks_one_recorded_error")
    cases.run_case(case)
    assert [(k, t) for k, t, _, _ in seen] == [
        ("work-instruction", cases.P1), ("work-instruction", cases.P2),
        ("work-instruction", cases.P3)]
    assert all(list(a) == ["system_instructions"] and o == ["tb"] for _, _, a, o in seen)


def test_the_raw_text_fallback_goes_through_it_too(monkeypatch):
    seen = []
    real = dispatch.run_passes_for_kind
    monkeypatch.setattr(dispatch, "run_passes_for_kind",
                        lambda kind, ctx, **kw: (seen.append(ctx.text), real(kind, ctx, **kw))[1])
    cases.run_case(_case("c5_raw_text_too_large_one_chunk_fails"))
    assert seen == cases.SLICES


def test_the_type_builder_is_a_fresh_one_per_call_and_reaches_the_offline_parser(monkeypatch):
    """The call key leaves options out, so what proves the builder is passed is the
    parse: its enum values exist only on the builder (case 9 would fail to parse
    without them and the step would be dropped)."""
    from doc_tools.baml_client.type_builder import TypeBuilder
    got = []
    real = dispatch.run_passes_for_kind

    def spy(kind, ctx, **kw):
        got.append(kw["model"]("ExtractWorkInstructions").options["tb"])
        return real(kind, ctx, **kw)

    monkeypatch.setattr(dispatch, "run_passes_for_kind", spy)
    out = cases.run_case(_case("c8_assessment_merge"))
    assert len(got) == 3 and len({id(t) for t in got}) == 3
    assert all(isinstance(t, TypeBuilder) for t in got)
    assert len(out["output"][0]["domain_augmentation"]["steps"]) == 3


def _plugin_and_prompt():
    return ManufacturingPlugin("manufacturing"), "Synthetic instructions."


def _results(monkeypatch, *results):
    monkeypatch.setattr(dispatch, "run_passes_for_kind", lambda kind, ctx, **kw: tuple(results))


@pytest.mark.parametrize("status", ["baml", "skipped", "unbuilt"])
def test_any_status_but_ok_or_refused_is_a_disagreement_not_a_dropped_chunk(monkeypatch, status):
    plugin, prompt = _plugin_and_prompt()
    _results(monkeypatch, PassResult(name=ManufacturingPlugin._MODEL_PASS, status=status))
    with pytest.raises(RuntimeError, match=status):
        plugin._extract("text", prompt, object())


def test_no_result_for_the_function_is_a_disagreement(monkeypatch):
    plugin, prompt = _plugin_and_prompt()
    _results(monkeypatch)
    with pytest.raises(RuntimeError, match="disagree"):
        plugin._extract("text", prompt, object())


def test_a_renamed_pass_in_the_kind_file_is_a_disagreement(monkeypatch):
    from doc_tools.utils.content_kind import ContentKindEntry, PassStep
    plugin, prompt = _plugin_and_prompt()
    uses = "manufacturing.baml::ExtractSomethingElse"
    monkeypatch.setattr(dispatch, "_lookup", lambda kind: ContentKindEntry(
        "k", "k", "", "", "http://example.invalid#K", None,
        passes=(uses,), steps=(PassStep(id=uses, uses=uses),)))
    with mr.replaying(mr.Recording()):
        with pytest.raises((RuntimeError, dispatch.PassContractError)):
            plugin._extract("text", prompt, object())


def test_a_refused_result_is_raised_with_the_calls_own_text(monkeypatch):
    plugin, prompt = _plugin_and_prompt()
    _results(monkeypatch, PassResult(name=ManufacturingPlugin._MODEL_PASS, status="refused",
                                     error="TimeoutError: synthetic outage"))
    with pytest.raises(Exception) as caught:
        plugin._extract("text", prompt, object())
    assert str(caught.value) == "TimeoutError: synthetic outage"


def test_a_refused_result_with_a_cause_re_raises_the_original(monkeypatch):
    plugin, prompt = _plugin_and_prompt()
    original = TimeoutError("synthetic outage")
    _results(monkeypatch, PassResult(name=ManufacturingPlugin._MODEL_PASS, status="refused",
                                     error="call_cancelled - code only", cause=original))
    with pytest.raises(TimeoutError) as caught:
        plugin._extract("text", prompt, object())
    assert caught.value is original


def test_the_overlay_reaches_the_type_builder_passed_to_the_call(monkeypatch, tmp_path):
    """Every replay case pops MANUFACTURING_OVERLAY_SPEC, so none sees the overlay.
    Here a synthetic spec is set and the builder handed to the model call must
    carry its field on the step class."""
    import json
    spec = tmp_path / "overlay.json"
    spec.write_text(json.dumps({"fields": [
        {"name": "synthetic_overlay_field", "kind": "scalar", "proprietary": True}]}))
    monkeypatch.setenv("MANUFACTURING_OVERLAY_SPEC", str(spec))
    got = []
    monkeypatch.setattr(dispatch, "run_passes_for_kind", lambda kind, ctx, **kw: (
        got.append(kw["model"]("ExtractWorkInstructions").options["tb"]), ())[1])
    plugin = ManufacturingPlugin("manufacturing")
    with pytest.raises(RuntimeError, match="disagree"):
        plugin._extract("text", "prompt", plugin._type_builder(object()))
    (tb,) = got
    assert "synthetic_overlay_field" in [n for n, _ in tb.ManufacturingStep.list_properties()]
    monkeypatch.delenv("MANUFACTURING_OVERLAY_SPEC")
    assert "synthetic_overlay_field" not in [
        n for n, _ in plugin._type_builder(object()).ManufacturingStep.list_properties()]


def test_a_type_builder_that_raises_takes_the_global_pass_fallback_not_a_dropped_chunk(monkeypatch):
    """A failure to build the type builder is not a failed chunk: it must reach
    process_fulltext's handler, which falls back to the raw text."""
    plugin = ManufacturingPlugin("manufacturing")
    monkeypatch.setattr(plugin, "_get_dynamic_prompt", lambda *a, **k: "Synthetic instructions.")

    texts = []

    def extract(text, prompt, tb):
        texts.append(text)
        raise ValueError("stop here")
    monkeypatch.setattr(plugin, "_extract", extract)
    # the global pass tries first and its builder fails; the fallback gets a good one
    calls = {"n": 0}

    def builder(config):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("synthetic builder failure")
        return object()
    monkeypatch.setattr(plugin, "_type_builder", builder)
    # process_fulltext handles the stop itself; what matters is who was called
    plugin.process_fulltext("Whole synthetic text.", "DOC-1",
                            elements=[cases.element("Synthetic element text.")])
    assert texts == ["Whole synthetic text."]


def test_a_chunk_with_edge_whitespace_reaches_the_context_unaltered(monkeypatch):
    seen = []
    monkeypatch.setattr(dispatch, "run_passes_for_kind",
                        lambda kind, ctx, **kw: (seen.append(ctx.text), ())[1])
    plugin, prompt = _plugin_and_prompt()
    chunk = "\n  leading and trailing whitespace \t\n\n"
    with pytest.raises(RuntimeError, match="disagree"):
        plugin._extract(chunk, prompt, object())
    assert seen == [chunk]

"""``needs``: a pass that receives an earlier pass's value, and the fifth
status ``skipped`` (step 2 of the declared-passes plan, ADR-0104 as amended).

Synthetic passes and text only.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

import doc_tools.passes.dispatch as dispatch
from doc_tools.passes.dispatch import (
    PassContext, PassContractError, run_pass, run_passes_for_kind)
from doc_tools.utils import kind_files, pass_names
from doc_tools.utils.content_kind import KIND_MAPPING, ContentKindEntry, PassStep
from doc_tools.utils.kind_files import KindFileError, load_kind_file

GOOD = {
    "kind_source_value": "sample",
    "kind": "sample",
    "domain_type": None,
    "outputs": ["mesh:SampleArtifact"],
    "target_ontology_class": "http://example.invalid/ontology#Sample",
    "extractor_config": "",
    "baml_function": "",
}
MODEL_PASS = "sustainment.baml::ExtractHeader"

SOURCE = (
    "def first(text):\n"
    "    return text\n"
    "def second(text, upstream, *, label='plain', other=None):\n"
    "    return upstream\n"
    "def third(text, a, b):\n"
    "    return a\n")


@pytest.fixture
def passes(tmp_path, monkeypatch):
    directory = tmp_path / "passes"
    directory.mkdir()
    (directory / "sample.py").write_text(SOURCE, encoding="utf-8")
    monkeypatch.setattr(pass_names, "PASS_PACKAGES", (("fake.passes", directory),))
    kind_files._text.cache_clear()
    yield directory
    kind_files._text.cache_clear()


def _load(tmp_path: Path, entries, **kw):
    path = tmp_path / "sample.yaml"
    path.write_text(yaml.safe_dump({**GOOD, "passes": entries}, sort_keys=False),
                    encoding="utf-8")
    return load_kind_file(path, **kw)


def _refused(tmp_path: Path, entries, **kw) -> str:
    with pytest.raises(KindFileError) as info:
        _load(tmp_path, entries, **kw)
    return str(info.value)


FIRST = {"id": "one", "uses": "sample.first"}


# ---- the kind file ----------------------------------------------------------

def test_a_need_for_an_earlier_pass_is_accepted_and_carried(passes, tmp_path):
    row = _load(tmp_path, [FIRST, {"id": "two", "uses": "sample.second",
                                   "needs": {"upstream": "one"}}])
    assert row["steps"] == [
        {"id": "one", "uses": "sample.first", "with": {}, "needs": {}},
        {"id": "two", "uses": "sample.second", "with": {}, "needs": {"upstream": "one"}}]
    assert row["passes"] == ["sample.first", "sample.second"]


def test_a_pass_may_need_the_same_earlier_pass_for_two_parameters(passes, tmp_path):
    row = _load(tmp_path, [FIRST, {"uses": "sample.third", "needs": {"a": "one", "b": "one"}}])
    assert row["steps"][1]["needs"] == {"a": "one", "b": "one"}


def test_a_need_and_a_set_parameter_may_sit_on_one_pass(passes, tmp_path):
    row = _load(tmp_path, [FIRST, {"uses": "sample.second", "with": {"label": "x"},
                                   "needs": {"upstream": "one"}}])
    assert row["steps"][1]["with"] == {"label": "x"}
    assert row["steps"][1]["needs"] == {"upstream": "one"}


def test_an_empty_needs_is_no_needs(passes, tmp_path):
    assert _load(tmp_path, [{"uses": MODEL_PASS, "needs": {}}])["steps"][0]["needs"] == {}


@pytest.mark.parametrize("needs", [["upstream"], "upstream", 3])
def test_needs_must_be_a_mapping(passes, tmp_path, needs):
    assert "needs must be a mapping" in _refused(
        tmp_path, [FIRST, {"uses": "sample.second", "needs": needs}])


def test_a_need_for_a_later_pass_is_refused(passes, tmp_path):
    message = _refused(tmp_path, [
        {"id": "two", "uses": "sample.second", "needs": {"upstream": "one"}}, FIRST])
    assert "'upstream' needs 'one', which is not the id of an earlier pass (earlier: [])" in message


def test_a_pass_cannot_need_itself(passes, tmp_path):
    message = _refused(tmp_path, [FIRST, {"id": "two", "uses": "sample.second",
                                          "needs": {"upstream": "two"}}])
    assert "not the id of an earlier pass (earlier: ['one'])" in message


def test_a_need_names_an_id_not_a_pass_name(passes, tmp_path):
    message = _refused(tmp_path, [FIRST, {"uses": "sample.second",
                                          "needs": {"upstream": "sample.first"}}])
    assert "'upstream' needs 'sample.first', which is not the id of an earlier pass" in message
    # ...unless the earlier pass was written as a bare name, whose id IS its name.
    row = _load(tmp_path, ["sample.first", {"uses": "sample.second",
                                            "needs": {"upstream": "sample.first"}}])
    assert row["steps"][1]["needs"] == {"upstream": "sample.first"}


@pytest.mark.parametrize("source", [None, 3, ["one"]])
def test_a_need_that_is_not_text_is_refused(passes, tmp_path, source):
    assert "not the id of an earlier pass" in _refused(
        tmp_path, [FIRST, {"uses": "sample.second", "needs": {"upstream": source}}])


def test_a_need_for_a_parameter_the_pass_does_not_have_is_refused(passes, tmp_path):
    message = _refused(tmp_path, [FIRST, {"uses": "sample.second", "needs": {"upstrem": "one"}}])
    assert "'upstrem' is not a parameter of the pass (it has ['label', 'other', 'upstream'])" in (
        message)


@pytest.mark.parametrize("name", pass_names.VOCABULARY)
def test_a_name_the_document_supplies_cannot_come_from_a_pass(passes, tmp_path, name):
    message = _refused(tmp_path, [FIRST, {"uses": "sample.second", "needs": {name: "one"}}])
    assert f"{name!r} comes from the document, not from another pass" in message


def test_one_parameter_cannot_be_both_set_and_needed(passes, tmp_path):
    message = _refused(tmp_path, [FIRST, {"uses": "sample.second", "with": {"other": 1},
                                          "needs": {"other": "one", "upstream": "one"}}])
    assert "'other' is set by with and cannot also come from a pass" in message


def test_a_need_name_that_is_not_text_is_refused(passes, tmp_path):
    assert "3 is not a parameter name" in _refused(
        tmp_path, [FIRST, {"uses": "sample.second", "needs": {3: "one"}}])


def test_a_model_pass_takes_no_needs_yet(passes, tmp_path):
    message = _refused(tmp_path, [FIRST, {"uses": MODEL_PASS, "needs": {"x": "one"}}])
    assert "needs: a model pass takes no input from another pass yet" in message


def test_an_unbuilt_pass_takes_no_needs(passes, tmp_path):
    message = _refused(tmp_path, [FIRST, {"uses": "sample.absent", "needs": {"x": "one"}}],
                       unbuilt=["sample.absent"])
    assert "needs: the pass is unbuilt, so its parameters cannot be checked" in message


def test_a_pass_that_is_not_one_plain_function_takes_no_needs(passes, tmp_path):
    (passes / "sample.py").write_text(SOURCE + "alias = second\n", encoding="utf-8")
    kind_files._text.cache_clear()
    message = _refused(tmp_path, [FIRST, {"uses": "sample.alias", "needs": {"upstream": "one"}}])
    assert "needs: the pass is not one plain function" in message


def test_a_pass_may_need_a_model_pass_that_this_dispatcher_does_not_run(passes, tmp_path):
    # Accepted by the file; at dispatch the dependent pass is skipped.
    row = _load(tmp_path, [{"id": "model", "uses": MODEL_PASS},
                           {"uses": "sample.second", "needs": {"upstream": "model"}}])
    assert row["steps"][1]["needs"] == {"upstream": "model"}


# ---- the dispatcher ----------------------------------------------------------

def _kind(monkeypatch, steps, functions):
    monkeypatch.setattr(dispatch, "resolve_python_pass",
                        lambda dotted: [("fake.mod", functions[dotted])])
    monkeypatch.setattr(dispatch, "_lookup", lambda kind: ContentKindEntry(
        "k", "k", "", "", "http://example.invalid#K", None,
        passes=tuple(step.uses for step in steps), steps=tuple(steps)))


def _summary(results):
    return [(r.id, r.status, r.value, r.error) for r in results]


def test_an_input_reaches_the_pass_by_parameter_name(monkeypatch):
    monkeypatch.setattr(dispatch, "resolve_python_pass",
                        lambda dotted: [("fake.mod", lambda text, upstream, label="p":
                                         (text, upstream, label))])
    ctx = PassContext(text="t")
    assert run_pass("ns.fn", ctx, inputs={"upstream": 7}).value == ("t", 7, "p")
    assert run_pass("ns.fn", ctx, inputs={"upstream": None}, params={"label": "x"}).value == (
        "t", None, "x")
    with pytest.raises(PassContractError, match="required parameter 'upstream'"):
        run_pass("ns.fn", ctx)


def test_the_dispatcher_refuses_an_input_the_function_cannot_take(monkeypatch):
    monkeypatch.setattr(dispatch, "resolve_python_pass",
                        lambda dotted: [("fake.mod", lambda text, upstream=None, /, label="p": 1)])
    with pytest.raises(PassContractError, match="has no parameter 'missing'"):
        run_pass("ns.fn", PassContext(), inputs={"missing": 1})
    with pytest.raises(PassContractError, match="has no parameter 'upstream'"):
        run_pass("ns.fn", PassContext(), inputs={"upstream": 1})   # positional-only
    with pytest.raises(PassContractError, match="'label' is both set and taken"):
        run_pass("ns.fn", PassContext(), inputs={"label": 1}, params={"label": "x"})


@pytest.mark.parametrize("name", pass_names.VOCABULARY)
def test_the_dispatcher_refuses_an_input_for_a_name_the_document_supplies(monkeypatch, name):
    monkeypatch.setattr(dispatch, "resolve_python_pass", lambda dotted: [(
        "fake.mod", lambda pages=(), text="", raw_bytes=b"", doc_id="": 1)])
    with pytest.raises(PassContractError, match="comes from the document, not from another"):
        run_pass("ns.fn", PassContext(), inputs={name: 1})


@pytest.mark.parametrize("name", [MODEL_PASS, "xml.xml_document_identity"])
def test_an_input_for_a_pass_the_dispatcher_does_not_run_is_refused(name):
    assert run_pass(name, PassContext()).status in ("baml", "unbuilt")
    with pytest.raises(PassContractError, match=r"\['upstream'\] set for it would be dropped"):
        run_pass(name, PassContext(), inputs={"upstream": 1})


def test_a_needed_value_is_handed_on_through_a_chain(monkeypatch):
    _kind(monkeypatch,
          [PassStep(id="a", uses="ns.a"),
           PassStep(id="b", uses="ns.b", needs=(("upstream", "a"),)),
           PassStep(id="c", uses="ns.c", params=(("label", "set"),),
                    needs=(("left", "a"), ("right", "b")))],
          {"ns.a": lambda text: text + "!",
           "ns.b": lambda upstream: upstream * 2,
           "ns.c": lambda left, right, label="plain": (left, right, label)})
    assert _summary(run_passes_for_kind("k", PassContext(text="t"))) == [
        ("a", "ok", "t!", ""), ("b", "ok", "t!t!", ""), ("c", "ok", ("t!", "t!t!", "set"), "")]


def test_a_needed_value_of_none_is_still_a_value(monkeypatch):
    _kind(monkeypatch,
          [PassStep(id="a", uses="ns.a"), PassStep(id="b", uses="ns.b", needs=(("x", "a"),))],
          {"ns.a": lambda text: None, "ns.b": lambda x: ("got", x)})
    assert _summary(run_passes_for_kind("k", PassContext()))[1] == ("b", "ok", ("got", None), "")


def _boom(text):
    raise ValueError("synthetic refusal")


def test_a_pass_whose_need_was_refused_is_skipped_and_never_called(monkeypatch):
    called = []
    _kind(monkeypatch,
          [PassStep(id="a", uses="ns.a"),
           PassStep(id="b", uses="ns.b", needs=(("x", "a"),)),
           PassStep(id="c", uses="ns.c")],
          {"ns.a": _boom, "ns.b": lambda x: called.append(x), "ns.c": lambda text: "ran"})
    assert _summary(run_passes_for_kind("k", PassContext(text="t"))) == [
        ("a", "refused", None, "synthetic refusal"),
        ("b", "skipped", None, "needs 'a', which was refused"),
        ("c", "ok", "ran", "")]
    assert called == []


def test_a_skip_passes_down_a_chain(monkeypatch):
    _kind(monkeypatch,
          [PassStep(id="a", uses="ns.a"),
           PassStep(id="b", uses="ns.b", needs=(("x", "a"),)),
           PassStep(id="c", uses="ns.c", needs=(("x", "b"),))],
          {"ns.a": _boom, "ns.b": lambda x: 1, "ns.c": lambda x: 1})
    assert _summary(run_passes_for_kind("k", PassContext()))[1:] == [
        ("b", "skipped", None, "needs 'a', which was refused"),
        ("c", "skipped", None, "needs 'b', which was skipped")]


@pytest.mark.parametrize("uses, status", [(MODEL_PASS, "baml"),
                                          ("xml.xml_document_identity", "unbuilt")])
def test_a_pass_that_needs_one_the_dispatcher_does_not_run_is_skipped(monkeypatch, uses, status):
    _kind(monkeypatch,
          [PassStep(id="m", uses=uses), PassStep(id="b", uses="ns.b", needs=(("x", "m"),))],
          {"ns.b": lambda x: 1})
    results = run_passes_for_kind("k", PassContext())
    assert _summary(results) == [("m", status, None, ""),
                                 ("b", "skipped", None, f"needs 'm', which was {status}")]
    assert results[1].name == "ns.b"


def test_the_first_unmet_need_is_the_one_named(monkeypatch):
    _kind(monkeypatch,
          [PassStep(id="a", uses="ns.a"), PassStep(id="m", uses=MODEL_PASS),
           PassStep(id="c", uses="ns.c", needs=(("l", "m"), ("r", "a")))],
          {"ns.a": _boom, "ns.c": lambda l, r: 1})
    assert run_passes_for_kind("k", PassContext())[2].error == "needs 'm', which was baml"


def test_one_met_and_one_unmet_need_is_a_skip(monkeypatch):
    _kind(monkeypatch,
          [PassStep(id="a", uses="ns.a"), PassStep(id="m", uses=MODEL_PASS),
           PassStep(id="c", uses="ns.c", needs=(("l", "a"), ("r", "m")))],
          {"ns.a": lambda text: 1, "ns.c": lambda l, r: 1})
    assert run_passes_for_kind("k", PassContext())[2].status == "skipped"


def test_a_need_that_names_no_earlier_pass_raises_at_dispatch(monkeypatch):
    # The kind file refuses this; a row built by hand must not get past either.
    _kind(monkeypatch,
          [PassStep(id="b", uses="ns.b", needs=(("x", "a"),)), PassStep(id="a", uses="ns.a")],
          {"ns.a": lambda text: 1, "ns.b": lambda x: 1})
    with pytest.raises(PassContractError, match="needs 'a', which is not the id of an earlier"):
        run_passes_for_kind("k", PassContext())


def test_two_steps_with_one_id_raise_at_dispatch(monkeypatch):
    _kind(monkeypatch, [PassStep(id="a", uses="ns.a"), PassStep(id="a", uses="ns.b")],
          {"ns.a": lambda text: 1, "ns.b": lambda text: 2})
    with pytest.raises(PassContractError, match="gives two passes the id 'a'"):
        run_passes_for_kind("k", PassContext())


# ---- the real table ----------------------------------------------------------

def test_no_shipped_kind_uses_needs_yet():
    # Course is the kind this was built for, and its passes take inputs that
    # neither the vocabulary nor an earlier pass can supply. Until that is
    # ruled, the mechanism has no shipped user, and this test says so out loud.
    assert {key for key, entry in KIND_MAPPING.items()
            if any(step.needs for step in entry.steps)} == set()


def test_a_step_from_a_kind_file_carries_its_needs(passes, tmp_path, monkeypatch):
    from doc_tools.utils.content_kind import _entry_from_file
    row = _load(tmp_path, [FIRST, {"id": "two", "uses": "sample.second",
                                   "needs": {"upstream": "one"}}])
    entry = _entry_from_file(row)
    assert entry.steps == (PassStep(id="one", uses="sample.first"),
                           PassStep(id="two", uses="sample.second",
                                    needs=(("upstream", "one"),)))

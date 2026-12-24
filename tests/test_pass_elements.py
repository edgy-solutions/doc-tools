"""The fifth name of the pass vocabulary, ``elements`` (declared-passes step 2,
course part, ruled 2026-12-22), the ``only`` keyword of the dispatcher, and
course's outline pass run through its row.

Synthetic passes and decks only.
"""
from __future__ import annotations

import pytest

import doc_tools.passes.dispatch as dispatch
from doc_tools.passes.dispatch import (
    PassContext, PassContractError, run_pass, run_passes_for_kind)
from doc_tools.passes.structural import (
    NO_DECK_SECTIONS, OutlineBuildError, build_outline, outline_from_deck)
from doc_tools.plugins.training import TrainingPlugin
from doc_tools.utils import kind_files, pass_names
from doc_tools.utils.content_kind import KIND_MAPPING, ContentKindEntry, PassStep
from doc_tools.utils.kind_files import KindFileError, load_kind_file

GOOD = {
    "kind_source_value": "sample", "kind": "sample", "domain_type": None,
    "outputs": ["mesh:SampleArtifact"],
    "target_ontology_class": "http://example.invalid/ontology#Sample",
    "extractor_config": "", "baml_function": "",
}

DECK = (  # one section slide, then a content slide
    [{"type": "Title", "text": "1 Hydraulics", "metadata": {"page_number": 1, "category_depth": 0}},
     {"type": "Title", "text": "Overview", "metadata": {"page_number": 2, "category_depth": 0}},
     {"type": "NarrativeText", "text": "Some body text.", "metadata": {"page_number": 2}}])
PLAIN = DECK[1:]   # no section slide


def _kind(monkeypatch, steps, functions, supplies=()):
    def resolve(dotted):
        return [("fake.mod", functions[dotted])]
    monkeypatch.setattr(dispatch, "resolve_python_pass", resolve)
    monkeypatch.setattr(dispatch, "_lookup", lambda kind: ContentKindEntry(
        "k", "k", "", "", "http://example.invalid#K", None,
        passes=tuple(s.uses for s in steps), steps=tuple(steps), supplies=tuple(supplies)))


def _wants(elements, text=""):
    return ("got", elements)


# ---- the binding rule ------------------------------------------------------

def test_a_supplying_kind_binds_elements(monkeypatch):
    _kind(monkeypatch, [PassStep(id="a", uses="ns.a")], {"ns.a": _wants}, supplies=["elements"])
    (result,) = run_passes_for_kind("k", PassContext(elements=({"x": 1},)))
    assert (result.status, result.value) == ("ok", ("got", ({"x": 1},)))


def test_a_kind_that_does_not_supply_elements_refuses_a_pass_that_asks(monkeypatch):
    _kind(monkeypatch, [PassStep(id="a", uses="ns.a")], {"ns.a": _wants})
    with pytest.raises(PassContractError, match="required parameter 'elements'"):
        run_passes_for_kind("k", PassContext(elements=({"x": 1},)))


def test_a_pass_with_a_default_elements_is_left_alone_when_not_supplied(monkeypatch):
    _kind(monkeypatch, [PassStep(id="a", uses="ns.a")],
          {"ns.a": lambda text, elements="default": elements})
    (result,) = run_passes_for_kind("k", PassContext(elements=({"x": 1},)))
    assert result.value == "default"


def test_a_supplying_kind_with_no_elements_is_a_contract_error(monkeypatch):
    _kind(monkeypatch, [PassStep(id="a", uses="ns.a")], {"ns.a": _wants}, supplies=["elements"])
    with pytest.raises(PassContractError, match="supplies 'elements'"):
        run_passes_for_kind("k", PassContext())


def test_a_bare_pass_binds_elements_when_the_context_carries_them(monkeypatch):
    monkeypatch.setattr(dispatch, "resolve_python_pass",
                        lambda dotted: [("fake.mod", _wants)])
    assert run_pass("ns.a", PassContext(elements=(1,))).value == ("got", (1,))
    with pytest.raises(PassContractError, match="required parameter 'elements'"):
        run_pass("ns.a", PassContext())


def test_the_vocabulary_grows_by_exactly_one_supplied_name():
    assert pass_names.SUPPLIED == ("elements",)
    assert "elements" not in pass_names.VOCABULARY
    assert PassContext().elements is None


# ---- the loader's reading of the fifth name -----------------------------------

SOURCE = "def takes(text, elements):\n    return elements\n"


@pytest.fixture
def passes(tmp_path, monkeypatch):
    directory = tmp_path / "passes"
    directory.mkdir()
    (directory / "sample.py").write_text(SOURCE, encoding="utf-8")
    monkeypatch.setattr(pass_names, "PASS_PACKAGES", (("fake.passes", directory),))
    kind_files._text.cache_clear()
    yield directory
    kind_files._text.cache_clear()


def _load(tmp_path, entries, **extra):
    import yaml
    path = tmp_path / "sample.yaml"
    path.write_text(yaml.safe_dump({**GOOD, "passes": entries, **extra}, sort_keys=False),
                    encoding="utf-8")
    return load_kind_file(path)


def test_elements_cannot_be_set_or_needed_by_a_kind_that_supplies_it(passes, tmp_path):
    with pytest.raises(KindFileError, match="'elements' comes from the document and cannot be set"):
        _load(tmp_path, [{"uses": "sample.takes", "with": {"elements": []}}],
              supplies=["elements"])
    with pytest.raises(KindFileError, match="'elements' comes from the document, not from another"):
        _load(tmp_path, [{"id": "one", "uses": "sample.takes"},
                         {"id": "two", "uses": "sample.takes", "needs": {"elements": "one"}}],
              supplies=["elements"])


def test_elements_is_an_ordinary_parameter_for_a_kind_that_does_not_supply_it(passes, tmp_path):
    row = _load(tmp_path, [{"uses": "sample.takes", "with": {"elements": []}}])
    assert row["steps"][0]["with"] == {"elements": []}


@pytest.mark.parametrize("value", [["nope"], ["elements", "elements"], "elements", ["text"]])
def test_a_bad_supplies_is_refused(tmp_path, value):
    with pytest.raises(KindFileError) as info:
        _load(tmp_path, ["identity.document_identity"], supplies=value)
    assert "sample.yaml" in str(info.value) and "supplies" in str(info.value)


# ---- only -----------------------------------------------------------------------

def _three(monkeypatch, bad=None):
    calls = []

    def make(name):
        def fn(text, upstream=None):
            calls.append(name)
            return name
        return fn
    functions = {f"ns.{n}": make(n) for n in "abc"}
    steps = [PassStep(id="a", uses="ns.a"), PassStep(id="b", uses="ns.b"),
             PassStep(id="c", uses="ns.c", needs=(("upstream", "a"),))]
    _kind(monkeypatch, steps, functions)
    return calls


def test_only_runs_just_the_listed_steps_in_declared_order(monkeypatch):
    calls = _three(monkeypatch)
    results = run_passes_for_kind("k", PassContext(), only=("b", "a"))
    assert [r.id for r in results] == ["a", "b"] and calls == ["a", "b"]


def test_a_step_not_listed_is_not_even_resolved(monkeypatch):
    _three(monkeypatch)
    resolved = []

    def resolve(dotted):
        resolved.append(dotted)
        if dotted != "ns.b":
            raise AssertionError("an unlisted pass was resolved")
        return [("fake.mod", lambda text: 1)]
    monkeypatch.setattr(dispatch, "resolve_python_pass", resolve)
    (result,) = run_passes_for_kind("k", PassContext(), only=["b"])
    assert result.id == "b" and resolved == ["ns.b"]


def test_an_unknown_id_in_only_raises(monkeypatch):
    _three(monkeypatch)
    with pytest.raises(PassContractError, match="no pass with the id"):
        run_passes_for_kind("k", PassContext(), only=("a", "zzz"))


def test_a_listed_step_that_needs_an_unlisted_one_raises(monkeypatch):
    calls = _three(monkeypatch)
    with pytest.raises(PassContractError, match="needs 'a'"):
        run_passes_for_kind("k", PassContext(), only=("c",))
    assert calls == []


def test_the_refusal_comes_before_any_listed_step_runs(monkeypatch):
    # c needs a, a is not listed, b is listed and comes first: only an up-front
    # check keeps b from running before the refusal.
    calls = _three(monkeypatch)
    with pytest.raises(PassContractError, match="needs 'a'"):
        run_passes_for_kind("k", PassContext(), only=("b", "c"))
    assert calls == []


def test_without_only_every_step_runs(monkeypatch):
    calls = _three(monkeypatch)
    assert len(run_passes_for_kind("k", PassContext())) == 3 and calls == ["a", "b", "c"]


# ---- course's outline pass, through its real row -----------------------------------

def test_course_supplies_elements_and_its_first_pass_is_named_by_its_name():
    entry = KIND_MAPPING["course"]
    assert entry.supplies == ("elements",)
    assert entry.pass_steps()[0].id == "structural.outline"


def test_a_deck_with_sections_gives_the_decks_own_outline():
    (result,) = run_passes_for_kind(
        "course", PassContext(elements=tuple(DECK)), only=("structural.outline",))
    assert result.status == "ok"
    assert result.value == outline_from_deck(list(DECK)) and result.value


def test_a_deck_without_sections_is_refused_with_a_fixed_message():
    (result,) = run_passes_for_kind(
        "course", PassContext(elements=tuple(PLAIN)), only=("structural.outline",))
    assert (result.status, result.error) == ("refused", NO_DECK_SECTIONS)
    assert "Overview" not in result.error


def test_the_outline_pass_raises_its_own_error_for_a_bare_call():
    from doc_tools.passes.structural import outline
    with pytest.raises(OutlineBuildError):
        outline(PLAIN)


# ---- the plugin ---------------------------------------------------------------------

def _never(*a, **k):
    raise AssertionError("the model path was taken")


def test_a_deck_with_sections_never_touches_the_model(monkeypatch):
    monkeypatch.setattr(TrainingPlugin, "execute_global_pass", _never)
    monkeypatch.setattr(TrainingPlugin, "_extract_raw_text_outlines", _never)
    plugin = TrainingPlugin(domain_type="training")
    (node,) = plugin.process_fulltext("t", "C", {}, elements=list(DECK))
    aug = node.domain_augmentation
    assert aug.outline_source == "deck"
    assert aug.sections == build_outline(list(DECK), _never)[0]
    assert [r.status for r in plugin._pass_results] == ["ok"]


def test_a_deck_without_sections_falls_to_the_model_path(monkeypatch):
    seen = []

    def fake(self, els, max_chars):
        seen.append(len(els))
        return [], []
    monkeypatch.setattr(TrainingPlugin, "execute_global_pass", fake)
    plugin = TrainingPlugin(domain_type="training")
    (node,) = plugin.process_fulltext("t", "C", {}, elements=list(PLAIN))
    expected = build_outline(list(PLAIN), lambda: ([], []))
    aug = node.domain_augmentation
    assert (aug.sections, aug.outline_source) == expected and seen == [len(PLAIN)]
    assert [r.status for r in plugin._pass_results] == ["refused"]


def test_the_raw_text_path_is_unchanged(monkeypatch):
    monkeypatch.setattr(TrainingPlugin, "execute_global_pass", _never)
    monkeypatch.setattr(TrainingPlugin, "_extract_raw_text_outlines",
                        lambda self, text, m, o: ([], []))
    plugin = TrainingPlugin(domain_type="training")
    (node,) = plugin.process_fulltext("text", "C", {}, elements=None)
    assert (node.domain_augmentation.sections, node.domain_augmentation.outline_source) == (
        [], "llm")
    assert plugin._pass_results == ()


def test_another_domain_reaching_the_training_plugin_dispatches_nothing(monkeypatch):
    monkeypatch.setattr(TrainingPlugin, "execute_global_pass", _never)
    plugin = TrainingPlugin(domain_type="other")
    (node,) = plugin.process_fulltext("t", "C", {}, elements=list(DECK))
    assert node.domain_augmentation.outline_source == "deck"
    assert plugin._pass_results == ()

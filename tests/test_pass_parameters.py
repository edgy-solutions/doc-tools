"""Declared pass parameters: a kind file sets them with ``with`` (step 1).

Three things are held here.

* The loader refuses a parameter the pass does not have, one that comes from
  the document, one whose name is reserved, a value that is not a literal, and
  a value of the wrong type. Each refusal names the file, the pass and the
  parameter.
* The dispatcher binds what was set, and refuses the same things again against
  the imported function.
* The two kinds that use the new form, ``document`` and ``playbook``, give the
  results they gave before: the old-code leg is the same pass run under its
  bare name with nothing set.
"""
from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
import yaml

import doc_tools.passes.dispatch as dispatch
from doc_tools.passes.dispatch import (
    PassContext, PassContractError, run_pass, run_passes_for_kind)
from doc_tools.utils import kind_files, pass_names
from doc_tools.utils.content_kind import (
    KIND_MAPPING, ContentKindEntry, PassStep, _entry_from_file)
from doc_tools.utils.kind_files import KindFileError, load_kind_file

IDENTITY = "identity.document_identity"
MODEL_PASS = "sustainment.baml::ExtractHeader"

GOOD = {
    "kind_source_value": "sample",
    "kind": "sample",
    "domain_type": None,
    "passes": [IDENTITY],
    "outputs": ["mesh:SampleArtifact"],
    "target_ontology_class": "http://example.invalid/ontology#Sample",
    "extractor_config": "",
    "baml_function": "",
}

PAGES = ("Document No: SYN-0001\nRevision: B\n\n1 Scope\nSynthetic text only.\n",
         "2 Method\nMore synthetic text.\n")
PLAYBOOK = "# Restart the sample service\n\nSynthetic prose.\n\n## Steps\n\n1. Stop it.\n"


def _write(directory: Path, passes) -> Path:
    path = directory / "sample.yaml"
    path.write_text(yaml.safe_dump({**GOOD, "passes": passes}, sort_keys=False),
                    encoding="utf-8")
    return path


def _refused(path: Path, **kw) -> KindFileError:
    with pytest.raises(KindFileError) as info:
        load_kind_file(path, **kw)
    return info.value


@pytest.fixture
def pass_dir(tmp_path, monkeypatch):
    directory = tmp_path / "passes"
    directory.mkdir()
    monkeypatch.setattr(pass_names, "PASS_PACKAGES", (("fake.passes", directory),))
    kind_files._text.cache_clear()
    yield directory
    kind_files._text.cache_clear()


SAMPLE_PASS = (
    "def thing(text, doc_id='', *, label='plain', limit=3, ratio=0.5,\n"
    "          strict=False, names=None, table=DEFAULTS, must):\n"
    "    return label\n")


def _sample(pass_dir, tmp_path, params, source=SAMPLE_PASS):
    (pass_dir / "sample.py").write_text(source, encoding="utf-8")
    return _write(tmp_path, [{"uses": "sample.thing", "with": params}])


# ---- the written form -------------------------------------------------------

def test_a_pass_written_as_a_name_gets_its_name_as_id_and_no_parameters(tmp_path):
    row = load_kind_file(_write(tmp_path, [IDENTITY]))
    assert row["passes"] == [IDENTITY]
    assert row["steps"] == [{"id": IDENTITY, "uses": IDENTITY, "with": {}, "needs": {}}]


def test_a_pass_written_as_a_mapping_carries_its_id_and_parameters(tmp_path):
    row = load_kind_file(_write(tmp_path, [
        {"id": "identity", "uses": IDENTITY, "with": {"region": "preamble"}}]))
    assert row["passes"] == [IDENTITY]
    assert row["steps"] == [
        {"id": "identity", "uses": IDENTITY, "with": {"region": "preamble"}, "needs": {}}]
    entry = _entry_from_file(row)
    assert entry.passes == (IDENTITY,)
    assert entry.steps == (
        PassStep(id="identity", uses=IDENTITY, params=(("region", "preamble"),)),)


def test_a_mapping_without_an_id_takes_the_pass_name(tmp_path):
    row = load_kind_file(_write(tmp_path, [{"uses": IDENTITY}]))
    assert row["steps"] == [{"id": IDENTITY, "uses": IDENTITY, "with": {}, "needs": {}}]


def test_names_and_mappings_keep_their_written_order(tmp_path):
    row = load_kind_file(_write(tmp_path, [
        "document.document_outline", {"id": "identity", "uses": IDENTITY}]))
    assert row["passes"] == ["document.document_outline", IDENTITY]
    assert [s["id"] for s in row["steps"]] == ["document.document_outline", "identity"]


@pytest.mark.parametrize("entry, message", [
    ({"id": "a"}, "a pass written as a mapping needs uses"),
    ({"uses": IDENTITY, "when": "x"}, "unknown key 'when' in a pass"),
    ({"uses": IDENTITY, "params": {}}, "unknown key 'params' in a pass"),
    ({"uses": IDENTITY, "with": ["region"]}, "with must be a mapping"),
    ({"uses": IDENTITY, "with": "region"}, "with must be a mapping"),
    ({"uses": 7}, "a pass must be its name, or a mapping with uses; none blank or padded"),
    ({"uses": IDENTITY, "id": "Identity"},
     "id 'Identity' must be lowercase letters, digits and underscores, starting with a letter"),
    ({"uses": IDENTITY, "id": "1st"},
     "id '1st' must be lowercase letters, digits and underscores, starting with a letter"),
    ({"uses": IDENTITY, "id": "a-b"},
     "id 'a-b' must be lowercase letters, digits and underscores, starting with a letter"),
    ({"uses": IDENTITY, "id": "a b"},
     "id 'a b' must be lowercase letters, digits and underscores, starting with a letter"),
    ({"uses": IDENTITY, "id": "a.b"},
     "id 'a.b' must be lowercase letters, digits and underscores, starting with a letter"),
    ({"uses": IDENTITY, "id": ""},
     "id '' must be lowercase letters, digits and underscores, starting with a letter"),
    ({"uses": IDENTITY, "id": 3},
     "id 3 must be lowercase letters, digits and underscores, starting with a letter"),
    ({"uses": IDENTITY, "id": None},
     "id None must be lowercase letters, digits and underscores, starting with a letter"),
])
def test_a_badly_written_pass_mapping_is_refused(tmp_path, entry, message):
    err = _refused(_write(tmp_path, [entry]))
    assert (err.file, err.key, err.message) == ("sample.yaml", "passes", message)


def test_two_passes_may_not_share_an_id(tmp_path):
    err = _refused(_write(tmp_path, [
        {"id": "one", "uses": IDENTITY}, {"id": "one", "uses": "document.document_outline"}]))
    assert (err.key, err.message) == ("passes", "gives two passes the same id")


def test_one_pass_may_not_be_used_twice_even_under_two_ids(tmp_path):
    err = _refused(_write(tmp_path, [
        {"id": "one", "uses": IDENTITY}, {"id": "two", "uses": IDENTITY}]))
    assert (err.key, err.message) == ("passes", "lists the same pass twice")


def test_a_mapping_pass_must_still_exist(tmp_path):
    err = _refused(_write(tmp_path, [{"uses": "identity.no_such_pass"}]))
    assert err.message == "'identity.no_such_pass' does not exist and is not listed as unbuilt"


# ---- what ``with`` may set --------------------------------------------------

@pytest.mark.parametrize("params", [
    {"label": "other"}, {"limit": 9}, {"ratio": 2}, {"ratio": 0.25}, {"strict": True},
    {"names": ["a", "b"]}, {"names": {"a": ["b", 1, None, True, 0.5]}}, {"names": None},
    {"table": {"k": "v"}}, {"must": "x"}, {"must": 4},
    {"label": "other", "limit": 1, "strict": False},
])
def test_a_literal_for_a_parameter_the_pass_has_is_accepted(pass_dir, tmp_path, params):
    row = load_kind_file(_sample(pass_dir, tmp_path, params))
    assert row["steps"] == [{"id": "sample.thing", "uses": "sample.thing", "with": params,
                             "needs": {}}]


def test_an_empty_with_is_no_parameters(pass_dir, tmp_path):
    assert load_kind_file(_sample(pass_dir, tmp_path, {}))["steps"][0]["with"] == {}


def test_a_parameter_the_pass_does_not_have_is_refused_and_the_real_ones_listed(
        pass_dir, tmp_path):
    err = _refused(_sample(pass_dir, tmp_path, {"lable": "x"}))
    assert (err.file, err.key) == ("sample.yaml", "passes: sample.thing: with")
    assert err.message == ("'lable' is not a parameter of the pass (it has "
                           "['label', 'limit', 'must', 'names', 'ratio', 'strict', 'table'])")


@pytest.mark.parametrize("name", pass_names.VOCABULARY)
def test_a_name_the_document_supplies_cannot_be_set(pass_dir, tmp_path, name):
    source = f"def thing(text='', doc_id='', pages=(), raw_bytes=b''):\n    return 1\n"
    err = _refused(_sample(pass_dir, tmp_path, {name: "x"}, source))
    assert err.message == f"{name!r} comes from the document and cannot be set"


def test_the_vocabulary_is_the_dispatchers_context():
    # The four names every document has, then the names a kind may supply.
    assert pass_names.VOCABULARY + pass_names.SUPPLIED == tuple(
        f.name for f in dataclasses.fields(PassContext))


@pytest.mark.parametrize("word", sorted(pass_names.RESERVED_PARAMETER_WORDS))
def test_every_reserved_word_is_refused_alone_and_inside_a_longer_name(
        pass_dir, tmp_path, word):
    for name in (word, f"page_{word}", f"{word}_value", f"max_{word}_x", word.upper()):
        source = f"def thing(text, {name}=1):\n    return 1\n"
        err = _refused(_sample(pass_dir, tmp_path, {name: 2}, source))
        assert err.key == "passes: sample.thing: with"
        assert err.message == (
            f"{name!r} is reserved ({word!r}); a kind file cannot set geometry, "
            f"a tolerance or the evidence crop"), name
        kind_files._text.cache_clear()


def test_the_reserved_words_cover_the_two_mechanisms_by_name():
    # Page-coordinate coherence: a coordinate space, a scale, a resolution, a
    # tolerance. The evidence-crop seal: the crop, its evidence, a threshold.
    for word in ("coordinate", "space", "pixels", "points", "scale", "dpi",
                 "resolution", "aspect", "tolerance", "threshold", "crop",
                 "bbox", "evidence", "seal"):
        assert pass_names.reserved_word(word) == word
    for name in ("region", "aliases", "label", "title", "cropped", "spacing",
                 "pointer", "rescaled"):
        assert pass_names.reserved_word(name) is None, name


def test_a_reserved_name_is_refused_before_the_pass_is_asked_whether_it_has_it(
        pass_dir, tmp_path):
    err = _refused(_sample(pass_dir, tmp_path, {"dpi": 300}))
    assert err.message.startswith("'dpi' is reserved ('dpi')")


@pytest.mark.parametrize("params, name, default", [
    ({"label": 3}, "label", "str"), ({"label": True}, "label", "str"),
    ({"label": None}, "label", "str"), ({"label": ["x"]}, "label", "str"),
    ({"limit": "3"}, "limit", "int"), ({"limit": 3.5}, "limit", "int"),
    ({"limit": True}, "limit", "int"),
    ({"ratio": "0.5"}, "ratio", "float"), ({"ratio": True}, "ratio", "float"),
    ({"strict": 1}, "strict", "bool"), ({"strict": "true"}, "strict", "bool"),
    ({"strict": None}, "strict", "bool"),
])
def test_a_value_of_another_type_than_the_default_is_refused(
        pass_dir, tmp_path, params, name, default):
    err = _refused(_sample(pass_dir, tmp_path, params))
    assert err.message == (
        f"{name!r} must be the same type as the pass's default ({default})")


def test_a_value_that_is_not_a_literal_is_refused(pass_dir, tmp_path):
    (pass_dir / "sample.py").write_text(SAMPLE_PASS, encoding="utf-8")
    path = tmp_path / "sample.yaml"
    for written in ("2026-01-01", "[2026-01-01]", "{when: 2026-01-01}", "{1: x}"):
        text = yaml.safe_dump({**GOOD, "passes": []}, sort_keys=False).replace(
            "passes: []",
            f"passes:\n  - uses: sample.thing\n    with:\n      names: {written}")
        path.write_text(text, encoding="utf-8")
        err = _refused(path)
        assert err.message == ("'names' must be text, a number, true, false, null, "
                               "or a list or mapping of those"), written


def test_a_parameter_name_that_is_not_text_is_refused(pass_dir, tmp_path):
    err = _refused(_sample(pass_dir, tmp_path, {7: "x"}))
    assert err.message == "7 is not a parameter name"


def test_a_model_pass_takes_no_parameters_yet(tmp_path):
    err = _refused(_write(tmp_path, [{"uses": MODEL_PASS, "with": {"x": 1}}]))
    assert (err.key, err.message) == (
        f"passes: {MODEL_PASS}: with", "a model pass takes no parameters yet")
    assert load_kind_file(_write(tmp_path, [{"uses": MODEL_PASS, "with": {}, "needs": {}}]))


def test_an_unbuilt_pass_takes_no_parameters(tmp_path):
    name = "xml.not_built_yet"
    path = _write(tmp_path, [{"uses": name, "with": {"x": 1}}])
    err = _refused(path, unbuilt=[name])
    assert err.message == "the pass is unbuilt, so its parameters cannot be checked"
    assert load_kind_file(_write(tmp_path, [{"uses": name}]), unbuilt=[name])


@pytest.mark.parametrize("source", [
    "from elsewhere import thing\n",
    "thing = other\n",
    "class thing:\n    def __init__(self, label=''):\n        pass\n",
    "async def thing(text, label=''):\n    return 1\n",
    "def thing(text, label=''):\n    return 1\n\n\ndef thing(text, label=''):\n    return 2\n",
])
def test_a_pass_that_is_not_one_plain_function_cannot_take_parameters(
        pass_dir, tmp_path, source):
    err = _refused(_sample(pass_dir, tmp_path, {"label": "x"}, source))
    assert err.message == ("the pass is not one plain function, so its "
                           "parameters cannot be read")


def test_a_function_defined_in_two_modules_cannot_take_parameters(pass_dir, tmp_path):
    (pass_dir / "sample_more.py").write_text(SAMPLE_PASS, encoding="utf-8")
    err = _refused(_sample(pass_dir, tmp_path, {"label": "x"}))
    assert err.message.startswith("the pass is not one plain function")


def test_a_nested_function_of_the_same_name_is_not_the_pass(pass_dir, tmp_path):
    source = ("def outer():\n    def thing(text, label=''):\n        return 1\n"
              "    return thing\n\n\nthing = outer()\n")
    err = _refused(_sample(pass_dir, tmp_path, {"label": "x"}, source))
    assert err.message.startswith("the pass is not one plain function")


def test_the_parameters_read_from_source_are_the_signatures(pass_dir):
    (pass_dir / "sample.py").write_text(SAMPLE_PASS, encoding="utf-8")
    read = kind_files.python_pass_parameters("sample.thing")
    assert list(read) == ["text", "doc_id", "label", "limit", "ratio", "strict",
                          "names", "table", "must"]
    assert read["text"] is kind_files._NO_DEFAULT
    assert read["must"] is kind_files._NO_DEFAULT
    assert read["table"] is kind_files._UNREADABLE
    assert (read["doc_id"], read["label"], read["limit"], read["ratio"],
            read["strict"], read["names"]) == ("", "plain", 3, 0.5, False, None)


def test_a_positional_only_parameter_does_not_shift_the_defaults_after_it(pass_dir):
    """Python counts the defaults over the names before and after the slash
    together, so the names before it must be counted too. Here only ``limit``
    has a default; ``pages`` and ``text`` have none."""
    (pass_dir / "sample.py").write_text(
        "def p(pages, /, text, limit=3):\n    return limit\n", encoding="utf-8")
    read = kind_files.python_pass_parameters("sample.p")
    assert list(read) == ["pages", "text", "limit"]
    assert read["pages"] is kind_files._NO_DEFAULT
    assert read["text"] is kind_files._NO_DEFAULT
    assert read["limit"] == 3


def test_a_default_before_the_slash_is_not_read_as_the_default_after_it(pass_dir):
    (pass_dir / "sample.py").write_text(
        "def p(flag=False, /, label=''):\n    return label\n", encoding="utf-8")
    read = kind_files.python_pass_parameters("sample.p")
    assert (read["flag"], read["label"]) == (False, "")


# ---- the dispatcher binds what was set --------------------------------------

def _patch(monkeypatch, fn):
    monkeypatch.setattr(dispatch, "resolve_python_pass", lambda dotted: [("fake.mod", fn)])


def test_a_set_parameter_reaches_the_pass_and_an_unset_one_keeps_its_default(monkeypatch):
    def fn(text, *, label="plain", limit=3):
        return (text, label, limit)
    _patch(monkeypatch, fn)
    ctx = PassContext(text="t")
    assert run_pass("ns.fn", ctx).value == ("t", "plain", 3)
    assert run_pass("ns.fn", ctx, params={"label": "set"}).value == ("t", "set", 3)
    assert run_pass("ns.fn", ctx, params={"limit": 9, "label": "x"}).value == ("t", "x", 9)


def test_a_required_parameter_outside_the_vocabulary_is_satisfied_by_with(monkeypatch):
    def fn(text, must):
        return must
    _patch(monkeypatch, fn)
    assert run_pass("ns.fn", PassContext(), params={"must": "given"}).value == "given"
    with pytest.raises(PassContractError, match="required parameter 'must'"):
        run_pass("ns.fn", PassContext())


def test_the_result_carries_the_id_and_defaults_to_the_name(monkeypatch):
    _patch(monkeypatch, lambda text: 1)
    assert run_pass("ns.fn", PassContext()).id == "ns.fn"
    assert run_pass("ns.fn", PassContext(), id="mine").id == "mine"
    assert run_pass("ns.fn", PassContext(), id="mine").name == "ns.fn"

    def refuses(text):
        raise ValueError("no")
    _patch(monkeypatch, refuses)
    result = run_pass("ns.fn", PassContext(), id="mine")
    assert (result.status, result.id) == ("refused", "mine")
    assert run_pass(MODEL_PASS, PassContext(), id="m").id == "m"


def test_the_dispatcher_refuses_a_parameter_the_function_does_not_have(monkeypatch):
    _patch(monkeypatch, lambda text, label="": 1)
    with pytest.raises(PassContractError, match="has no parameter 'lable'"):
        run_pass("ns.fn", PassContext(), params={"lable": "x"})


def test_the_dispatcher_refuses_a_positional_only_parameter(monkeypatch):
    def fn(label="", /, text=""):
        return label
    _patch(monkeypatch, fn)
    with pytest.raises(PassContractError, match="has no parameter 'label'"):
        run_pass("ns.fn", PassContext(), params={"label": "x"})


@pytest.mark.parametrize("name", pass_names.VOCABULARY)
def test_the_dispatcher_refuses_to_set_a_name_the_document_supplies(monkeypatch, name):
    _patch(monkeypatch, lambda text="", doc_id="", pages=(), raw_bytes=b"": 1)
    with pytest.raises(PassContractError, match="comes from the document"):
        run_pass("ns.fn", PassContext(), params={name: "x"})


def test_the_dispatcher_refuses_a_reserved_parameter_even_if_the_pass_has_it(monkeypatch):
    def fn(text, dpi=150, crop_margin=4):
        return dpi
    _patch(monkeypatch, fn)
    with pytest.raises(PassContractError, match=r"'dpi' is reserved \('dpi'\)"):
        run_pass("ns.fn", PassContext(), params={"dpi": 300})
    with pytest.raises(PassContractError, match=r"'crop_margin' is reserved \('crop'\)"):
        run_pass("ns.fn", PassContext(), params={"crop_margin": 0})
    assert run_pass("ns.fn", PassContext()).value == 150


@pytest.mark.parametrize("name", [MODEL_PASS, "xml.xml_document_identity"])
def test_parameters_on_a_pass_the_dispatcher_does_not_run_are_refused(name):
    with pytest.raises(PassContractError, match="would be dropped"):
        run_pass(name, PassContext(), params={"x": 1})
    assert run_pass(name, PassContext()).status in ("baml", "unbuilt")


def test_a_kinds_steps_are_run_with_their_ids_and_parameters(monkeypatch):
    seen = []

    def fn(text, label="plain"):
        seen.append(label)
        return label
    _patch(monkeypatch, fn)
    steps = (PassStep(id="a", uses="ns.one", params=(("label", "set"),)),
             PassStep(id="b", uses="ns.two"))
    monkeypatch.setattr(dispatch, "_lookup", lambda kind: ContentKindEntry(
        "k", "k", "", "", "http://example.invalid#K", None,
        passes=("ns.one", "ns.two"), steps=steps))
    results = run_passes_for_kind("k", PassContext(text="t"))
    assert [(r.id, r.name, r.value) for r in results] == [
        ("a", "ns.one", "set"), ("b", "ns.two", "plain")]
    assert seen == ["set", "plain"]


def test_a_row_built_without_steps_runs_each_pass_under_its_own_name():
    entry = ContentKindEntry("k", "k", "", "", "http://example.invalid#K", None,
                             passes=("ns.one", "ns.two"))
    assert entry.pass_steps() == (PassStep(id="ns.one", uses="ns.one"),
                                  PassStep(id="ns.two", uses="ns.two"))


# ---- the real table ---------------------------------------------------------

def test_every_rows_steps_restate_its_passes_in_order():
    for key, entry in KIND_MAPPING.items():
        assert tuple(step.uses for step in entry.steps) == entry.passes, key
        assert entry.pass_steps() == entry.steps or not entry.passes, key


def test_only_document_playbook_and_s1000d_use_the_new_form():
    plain = {key for key, entry in KIND_MAPPING.items()
             if all(step.id == step.uses and step.params == () for step in entry.steps)}
    assert set(KIND_MAPPING) - plain == {"document", "playbook", "s1000d-data-module"}
    assert KIND_MAPPING["s1000d-data-module"].steps == (
        PassStep(id="graph", uses="s1000d.data_module_graph"),)
    assert KIND_MAPPING["document"].steps == (
        PassStep(id="identity", uses=IDENTITY, params=(("region", "title_block"),)),
        PassStep(id="outline", uses="document.document_outline"))
    assert KIND_MAPPING["playbook"].steps == (
        PassStep(id="outline", uses="playbook.playbook_outline"),)


def test_the_parameter_document_sets_is_the_default_it_had():
    import inspect
    from doc_tools.passes.identity import document_identity
    assert inspect.signature(document_identity).parameters["region"].default == "title_block"


def _values(results):
    return [(r.name, r.status, r.value, r.error) for r in results]


def test_document_gives_what_it_gave_before_its_passes_were_written_as_mappings():
    ctx = PassContext(pages=PAGES, text="\n".join(PAGES), doc_id="syn-doc-1")
    old = tuple(run_pass(name, ctx) for name in KIND_MAPPING["document"].passes)
    new = run_passes_for_kind("document", ctx)
    assert _values(new) == _values(old)
    assert [r.status for r in new] == ["ok", "ok"]
    assert [r.id for r in new] == ["identity", "outline"]
    assert new[0].value.region == "title_block"
    assert all(f.region == "title_block" for f in new[0].value.fields.values())
    assert new[0].value.fields


def test_playbook_gives_what_it_gave_before_its_pass_was_written_as_a_mapping():
    ctx = PassContext(text=PLAYBOOK, doc_id="syn-playbook-1")
    old = tuple(run_pass(name, ctx) for name in KIND_MAPPING["playbook"].passes)
    new = run_passes_for_kind("playbook", ctx)
    assert _values(new) == _values(old)
    assert [(r.id, r.status) for r in new] == [("outline", "ok")]


def test_the_document_plugin_finds_its_results_by_id():
    from doc_tools.plugins.document import DocumentPlugin
    plugin = DocumentPlugin("document")
    plugin.process_fulltext("\n".join(PAGES), "syn-doc-1")
    assert plugin._outline is not None and plugin._identity is not None
    by_id = {r.id: r.value for r in plugin._pass_results}
    assert plugin._outline is by_id["outline"]
    assert plugin._identity is by_id["identity"]


def test_the_playbook_plugin_finds_its_result_by_id():
    from doc_tools.plugins.playbook import PlaybookPlugin
    plugin = PlaybookPlugin("playbook")
    plugin.process_fulltext(PLAYBOOK, "syn-playbook-1")
    assert plugin._outline is not None
    assert plugin._outline is {r.id: r.value for r in plugin._pass_results}["outline"]


def test_a_changed_parameter_does_change_what_the_pass_returns(monkeypatch):
    """The parameter is live: the same kind with another value reads otherwise."""
    entry = KIND_MAPPING["document"]
    other = dataclasses.replace(entry, steps=(
        PassStep(id="identity", uses=IDENTITY, params=(("region", "preamble"),)),
        entry.steps[1]))
    monkeypatch.setattr(dispatch, "_lookup", lambda kind: other)
    ctx = PassContext(pages=PAGES, text="\n".join(PAGES), doc_id="syn-doc-1")
    assert run_passes_for_kind("document", ctx)[0].value.region == "preamble"


# ---- a pass cannot change the kind table ------------------------------------

def test_a_pass_that_changes_its_list_parameter_does_not_change_the_next_run(monkeypatch):
    def fn(text, items=None, table=None):
        items.append("added")
        table["k"].append(1)
        return (list(items), dict(table))
    _patch(monkeypatch, fn)
    steps = (PassStep(id="a", uses="ns.one",
                      params=(("items", ["first"]), ("table", {"k": []}))),)
    monkeypatch.setattr(dispatch, "_lookup", lambda kind: ContentKindEntry(
        "k", "k", "", "", "http://example.invalid#K", None,
        passes=("ns.one",), steps=steps))
    first = run_passes_for_kind("k", PassContext(text="t"))
    second = run_passes_for_kind("k", PassContext(text="t"))
    assert first[0].value == (["first", "added"], {"k": [1]})
    assert second[0].value == first[0].value
    assert steps[0].params == (("items", ["first"]), ("table", {"k": []}))


def test_a_step_with_a_list_or_mapping_value_can_be_hashed():
    step = PassStep(id="a", uses="ns.one",
                    params=(("items", ["x"]), ("table", {"k": 1})))
    same = PassStep(id="a", uses="ns.one",
                    params=(("items", ["x"]), ("table", {"k": 1})))
    other = PassStep(id="b", uses="ns.one", params=step.params)
    assert step == same and hash(step) == hash(same)
    assert step != other
    assert len({step, same}) == 1
    assert dataclasses.asdict(step)["params"] == (("items", ["x"]), ("table", {"k": 1}))

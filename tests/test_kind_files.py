"""The kind files are the source, and a bad one stops the load.

Three things are pinned here:

- the 15 files under ``doc_tools/kinds/`` load, and the table built from them
  is, row for row and field for field, the table the Python source held before
  the files replaced it (the snapshot was taken from that source at
  ``a03657d2``);
- every check the loader makes refuses the file it is for, naming the file
  and the key;
- a bad file stops ``content_kind`` importing at all.

Every bad file here is written to a temporary directory. No test edits a real
kind file.
"""
from __future__ import annotations

import dataclasses
import importlib.util
import json
from pathlib import Path

import pytest
import yaml

from doc_tools.utils import content_kind, kind_files, pass_names
from doc_tools.utils.content_kind import (
    KIND_MAPPING, UNBUILT_PASSES, ContentKindEntry, PassStep, RefreshDecl,
    _entry_from_file)
from doc_tools.utils.kind_files import (
    KINDS_DIR, KindFileError, load_kind_file, load_kind_files)

REPO_ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = REPO_ROOT / "tests" / "fixtures" / "kinds" / "kind_mapping_before_kind_files.json"

#: A pass that exists, of each shape, and one of each that does not.
PY_PASS = "identity.document_identity"
MODEL_PASS = "sustainment.baml::ExtractHeader"

GOOD = {
    "kind_source_value": "sample",
    "kind": "sample",
    "domain_type": None,
    "passes": [PY_PASS],
    "outputs": ["mesh:SampleArtifact"],
    "target_ontology_class": "http://example.invalid/ontology#Sample",
    "extractor_config": "",
    "baml_function": "",
}


def _write(directory: Path, name: str = "sample", **changes) -> Path:
    row = {**GOOD, "kind_source_value": name, "kind": name, **changes}
    row = {k: v for k, v in row.items() if v is not ...}
    path = directory / f"{name}.yaml"
    path.write_text(yaml.safe_dump(row, sort_keys=False), encoding="utf-8")
    return path


def _refused(path: Path, **kw) -> KindFileError:
    with pytest.raises(KindFileError) as info:
        load_kind_file(path, **kw)
    return info.value


# ---- the real files ---------------------------------------------------------

def test_the_table_is_the_table_the_python_source_held():
    old = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    new = json.loads(json.dumps(
        {key: dataclasses.asdict(entry) for key, entry in KIND_MAPPING.items()}))
    # ``maintenance-procedure`` is a row added after the snapshot (ADR-0104
    # step 4, 2026-12-22); the snapshot is history and is not edited, so the
    # row is set aside here and pinned by tests/test_maintenance_procedure_kind.py.
    new.pop("maintenance-procedure")
    assert sorted(new) == sorted(old)
    # The one row that has moved since the snapshot, and the one field of it:
    # declared-passes step 2 renamed the S1000D pass from the class to the
    # function. Everything else in that row is still compared.
    assert old["s1000d-data-module"]["passes"] == ["s1000d.S1000dGraphBuilder"]
    assert new["s1000d-data-module"]["passes"] == ["s1000d.data_module_graph"]
    old["s1000d-data-module"]["passes"] = ["s1000d.data_module_graph"]
    # Eleven rows have moved in one field since the snapshot: the namespace of
    # ``target_ontology_class`` for the mesh and pcn rows, which named IRIs no
    # platform ontology declares. tests/test_kind_target_namespaces.py pins the
    # new values; here the old value is checked and then set aside.
    moved = {"http://edgy-solutions.com/ontology/mesh#": "http://invincible-agent/mesh#",
             "http://edgy-solutions.com/ontology/pcn#": "http://internal/sustainment/pcn#"}
    changed = []
    for key in old:
        for was, now in moved.items():
            if old[key]["target_ontology_class"].startswith(was):
                old[key]["target_ontology_class"] = (
                    now + old[key]["target_ontology_class"][len(was):])
                changed.append(key)
    assert changed == ["cad", "document", "doors-export", "dxf", "engineering-document",
                       "pcn", "pdf", "pdn", "playbook", "step-ap242", "xml"]
    # Five rows named an ``extractor_config`` that resolves to nothing; the
    # architect ruled 2026-12-22 (option A) to clear all five. The snapshot is
    # history: each old value is checked, then set aside.
    cleared = {"course": "training_default", "pcn": "sustainment_default",
               "pdn": "sustainment_default", "s1000d-data-module": "s1000d_default",
               "work-instructions": "manufacturing_default"}
    for key, name in cleared.items():
        assert old[key]["extractor_config"] == name, key
        old[key]["extractor_config"] = ""
    for key in old:
        # ``steps`` came after the snapshot: it restates ``passes`` with each
        # pass's id and parameters. tests/test_pass_parameters.py pins it.
        new[key].pop("steps")
        # ``supplies`` came after it too: only course supplies a name.
        if new[key].pop("supplies") != []:
            assert key == "course"
        assert new[key] == old[key], key
    assert {k: e.supplies for k, e in KIND_MAPPING.items() if e.supplies} == {
        "course": ("elements",)}


def test_there_is_one_file_per_row_and_one_row_per_file():
    assert len(KIND_MAPPING) == 15
    assert sorted(p.stem for p in KINDS_DIR.iterdir()) == sorted(KIND_MAPPING)


def test_the_table_is_built_from_the_files_and_nothing_else():
    rows = load_kind_files(unbuilt=UNBUILT_PASSES)
    assert KIND_MAPPING == {key: _entry_from_file(row) for key, row in rows.items()}
    assert all(isinstance(e, ContentKindEntry) for e in KIND_MAPPING.values())


def test_the_table_is_in_file_name_order():
    assert list(KIND_MAPPING) == sorted(KIND_MAPPING)


def test_every_real_file_writes_its_domain_even_when_it_has_none():
    for path in sorted(KINDS_DIR.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert "domain_type" in raw, path.name


def test_a_row_holds_tuples_not_lists():
    for entry in KIND_MAPPING.values():
        assert isinstance(entry.passes, tuple)
        assert isinstance(entry.outputs, tuple)
        assert isinstance(entry.file_suffixes, tuple)


# ---- a good file ------------------------------------------------------------

def test_a_minimal_file_loads_and_takes_the_row_defaults(tmp_path):
    row = load_kind_file(_write(tmp_path))
    entry = _entry_from_file(row)
    assert entry == ContentKindEntry(
        kind_source_value="sample", kind="sample", extractor_config="",
        baml_function="", target_ontology_class=GOOD["target_ontology_class"],
        domain_type=None, passes=(PY_PASS,), outputs=("mesh:SampleArtifact",),
        steps=(PassStep(id=PY_PASS, uses=PY_PASS),))


def test_a_model_pass_that_exists_loads(tmp_path):
    assert load_kind_file(_write(tmp_path, passes=[MODEL_PASS]))["passes"] == [MODEL_PASS]


def test_a_function_may_be_empty_or_named(tmp_path):
    assert load_kind_file(_write(tmp_path))["baml_function"] == ""
    assert load_kind_file(_write(tmp_path, baml_function="Fn"))["baml_function"] == "Fn"


# ---- extractor_config: absent, or a name the loader can resolve --------------

def test_an_extractor_config_may_be_left_out_or_empty(tmp_path):
    assert load_kind_file(_write(tmp_path))["extractor_config"] == ""
    assert load_kind_file(_write(tmp_path, extractor_config=...))["extractor_config"] == ""


def test_an_extractor_config_the_loader_cannot_resolve_is_refused(tmp_path):
    err = _refused(_write(tmp_path, extractor_config="x_default"))
    assert err.key == "extractor_config"
    assert "'x_default'" in err.message and "cannot resolve" in err.message


def test_a_resolvable_extractor_config_loads(tmp_path, monkeypatch):
    monkeypatch.setattr(kind_files, "EXTRACTOR_CONFIGS", frozenset({"x_default"}))
    row = load_kind_file(_write(tmp_path, extractor_config="x_default"))
    assert row["extractor_config"] == "x_default"


@pytest.mark.parametrize("stem, name", [
    ("course", "training_default"),
    ("pcn", "sustainment_default"),
    ("pdn", "sustainment_default"),
    ("s1000d-data-module", "s1000d_default"),
    ("work-instructions", "manufacturing_default"),
])
def test_a_former_legacy_name_is_refused_even_on_its_old_row(tmp_path, stem, name):
    # The old tolerance keyed on the file stem; this is the case that used to
    # pass. Ruled 2026-12-22 (option A): the five were cleared and the list deleted.
    path = _write(tmp_path, name=stem, extractor_config=name)
    assert path.stem == stem
    assert _refused(path).key == "extractor_config"


def test_no_extractor_config_resolves_and_no_row_names_one():
    assert kind_files.EXTRACTOR_CONFIGS == frozenset()
    rows = load_kind_files(unbuilt=UNBUILT_PASSES)
    assert [k for k, r in rows.items() if r["extractor_config"]] == []
    assert not hasattr(kind_files, "LEGACY_EXTRACTOR_CONFIGS")


def test_an_empty_pass_list_is_left_to_the_registration_model(tmp_path):
    # Whether a kind may have no pass is the SDK model's rule, not restated here.
    assert load_kind_file(_write(tmp_path, passes=[]))["passes"] == []


def test_a_refresh_becomes_a_refresh_declaration(tmp_path):
    row = load_kind_file(_write(
        tmp_path, refresh={"url_template": "https://example.invalid/{id}", "method": "POST"}))
    assert _entry_from_file(row).refresh == RefreshDecl(
        url_template="https://example.invalid/{id}", method="POST")


# ---- a file that is not a mapping -------------------------------------------

@pytest.mark.parametrize("body, fragment", [
    ("kind: [unclosed\n", "is not readable YAML"),
    ("- a\n- b\n", "must be one mapping"),
    ("just text\n", "must be one mapping"),
    ("", "must be one mapping"),
])
def test_a_file_that_is_not_one_mapping_is_refused(tmp_path, body, fragment):
    path = tmp_path / "sample.yaml"
    path.write_text(body, encoding="utf-8")
    err = _refused(path)
    assert (err.file, err.key) == ("sample.yaml", "")
    assert fragment in err.message


def test_bytes_that_are_not_utf8_are_refused(tmp_path):
    path = tmp_path / "sample.yaml"
    path.write_bytes(b"kind: \xff\xfe\n")
    assert "is not readable YAML" in _refused(path).message


def test_a_key_written_twice_is_refused_with_its_line(tmp_path):
    path = _write(tmp_path)
    path.write_text(path.read_text(encoding="utf-8") + "kind: other\n", encoding="utf-8")
    err = _refused(path)
    assert err.key == ""
    assert "key 'kind' is written twice at line 11" in err.message


# ---- keys -------------------------------------------------------------------

@pytest.mark.parametrize("key", ["with", "needs", "when", "extends", "review_shape", "label"])
def test_an_unknown_key_is_refused(tmp_path, key):
    err = _refused(_write(tmp_path, **{key: "x"}))
    assert (err.file, err.key, err.message) == ("sample.yaml", key, "unknown key")


@pytest.mark.parametrize("key", [k for k, (required, _) in kind_files.KEYS.items() if required])
def test_a_missing_required_key_is_refused(tmp_path, key):
    err = _refused(_write(tmp_path, **{key: ...}))
    assert (err.key, err.message) == (key, "is missing")


def test_the_required_keys_are_these_seven():
    assert [k for k, (required, _) in kind_files.KEYS.items() if required] == [
        "kind_source_value", "kind", "domain_type", "passes", "outputs",
        "target_ontology_class", "baml_function"]


def test_every_field_of_a_row_is_a_key_a_file_may_carry():
    # ``steps`` is the one field no file writes: the loader builds it from
    # ``passes``.
    assert set(kind_files.KEYS) | {"steps"} == {
        f.name for f in dataclasses.fields(ContentKindEntry)}
    assert "steps" not in kind_files.KEYS


@pytest.mark.parametrize("key, value", [
    ("kind", 7), ("kind", ""), ("kind", "  "), ("kind", " padded"), ("kind", None),
    ("target_ontology_class", ""), ("target_ontology_class", ["x"]),
    ("extractor_config", None), ("extractor_config", 1), ("extractor_config", " x"),
    ("baml_function", None),
    ("domain_type", ""), ("domain_type", 3), ("domain_type", "x "),
    ("ingress_prefix", ""), ("ingress_prefix", 1),
    ("identity_field", ""), ("seeds_workflow", 2),
    ("branch", None),
    ("passes", PY_PASS), ("passes", {"uses": PY_PASS}),
    ("outputs", "mesh:X"), ("outputs", [None]), ("outputs", ["a", "a"]),
    ("file_suffixes", ".pdf"), ("file_suffixes", [1]),
    ("refresh", "x"), ("refresh", ["x"]),
])
def test_a_value_of_the_wrong_type_is_refused_at_its_key(tmp_path, key, value):
    err = _refused(_write(tmp_path, **{key: value}))
    assert err.key == key
    assert err.message.startswith(("must be", "lists the same value twice"))


@pytest.mark.parametrize("key, value, message", [
    ("kind", 7, "must be text, not blank and not padded"),
    ("domain_type", 3, "must be text or null, not blank and not padded"),
    ("outputs", "mesh:X", "must be a list of text, none blank or padded"),
    ("outputs", ["a", "a"], "lists the same value twice"),
    ("passes", PY_PASS, "must be a list"),
    ("refresh", "x", "must be a mapping or null"),
])
def test_each_kind_of_wrong_type_has_its_own_message(tmp_path, key, value, message):
    err = _refused(_write(tmp_path, **{key: value}))
    assert (err.file, err.key, err.message) == ("sample.yaml", key, message)


@pytest.mark.parametrize("value, message", [
    ([7], "a pass must be its name, or a mapping with uses; none blank or padded"),
    ([""], "a pass must be its name, or a mapping with uses; none blank or padded"),
    ([" " + PY_PASS], "a pass must be its name, or a mapping with uses; none blank or padded"),
    ([None], "a pass must be its name, or a mapping with uses; none blank or padded"),
    ([PY_PASS, PY_PASS], "lists the same pass twice"),
])
def test_a_pass_that_is_not_a_name_is_refused(tmp_path, value, message):
    err = _refused(_write(tmp_path, passes=value))
    assert (err.key, err.message) == ("passes", message)


def test_a_null_domain_is_a_value_and_a_missing_one_is_not(tmp_path):
    assert load_kind_file(_write(tmp_path, domain_type=None))["domain_type"] is None
    assert _refused(_write(tmp_path, domain_type=...)).key == "domain_type"


def test_the_file_name_is_the_kind_source_value(tmp_path):
    path = _write(tmp_path)
    path = path.rename(tmp_path / "other.yaml")
    err = _refused(path)
    assert (err.file, err.key) == ("other.yaml", "kind_source_value")
    assert err.message == "must be the file's own name"


def test_the_kind_may_differ_from_the_file_name(tmp_path):
    # work-instructions / work-instruction is the real case.
    assert load_kind_file(_write(tmp_path, kind="sample-singular"))["kind"] == "sample-singular"


@pytest.mark.parametrize("branch", ["Document", "events", "x"])
def test_an_unknown_branch_is_refused(tmp_path, branch):
    err = _refused(_write(tmp_path, branch=branch))
    assert err.key == "branch" and "must be one of" in err.message


@pytest.mark.parametrize("branch", ["document", "event"])
def test_both_branches_load(tmp_path, branch):
    assert load_kind_file(_write(tmp_path, branch=branch))["branch"] == branch


@pytest.mark.parametrize("suffix", ["pdf", ".PDF", ".", "x.pdf"])
def test_a_suffix_must_be_lowercase_and_start_with_a_dot(tmp_path, suffix):
    err = _refused(_write(tmp_path, file_suffixes=[suffix]))
    assert err.key == "file_suffixes" and "lowercase and start with a dot" in err.message


@pytest.mark.parametrize("suffixes", [..., []])
def test_an_ingress_prefix_needs_suffixes(tmp_path, suffixes):
    err = _refused(_write(tmp_path, ingress_prefix="sample", file_suffixes=suffixes))
    assert (err.key, err.message) == (
        "file_suffixes", "is required when ingress_prefix is set")


def test_suffixes_without_a_prefix_are_allowed(tmp_path):
    assert load_kind_file(_write(tmp_path, file_suffixes=[".md"]))["file_suffixes"] == [".md"]


# ---- pass names -------------------------------------------------------------

@pytest.mark.parametrize("name", [
    "nodot", "a.b.c", "Upper.name", "x.baml::", "x.baml::Fn::More", "x::Fn",
    "x.baml:Fn", "a.b c", ".symbol", "ns.",
])
def test_a_pass_name_of_neither_shape_is_refused(tmp_path, name):
    err = _refused(_write(tmp_path, passes=[name]))
    assert err.key == "passes"
    assert "is neither <namespace>.<symbol> nor <file>.baml::<Function>" in err.message


@pytest.mark.parametrize("name", [
    "identity.no_such_pass", "nosuchnamespace.thing",
    "sustainment.baml::NoSuchFunction", "nosuchfile.baml::NoSuchFunction",
])
def test_a_pass_that_does_not_exist_is_refused(tmp_path, name):
    err = _refused(_write(tmp_path, passes=[PY_PASS, name]))
    assert err.key == "passes"
    assert err.message == f"{name!r} does not exist and is not listed as unbuilt"


@pytest.mark.parametrize("name", ["nosuchnamespace.thing", "nosuchfile.baml::NoSuchFunction"])
def test_a_pass_listed_as_unbuilt_is_exempt(tmp_path, name):
    assert load_kind_file(_write(tmp_path, passes=[name]), unbuilt=[name])["passes"] == [name]


def test_being_listed_as_unbuilt_does_not_excuse_a_bad_shape(tmp_path):
    err = _refused(_write(tmp_path, passes=["nodot"]), unbuilt=["nodot"])
    assert "is neither" in err.message


def test_every_unbuilt_pass_is_exempt_in_the_real_load_and_refused_without_the_list():
    assert UNBUILT_PASSES
    with pytest.raises(KindFileError, match="does not exist and is not listed as unbuilt"):
        load_kind_files()


@pytest.fixture
def pass_dir(tmp_path, monkeypatch):
    directory = tmp_path / "passes"
    directory.mkdir()
    monkeypatch.setattr(pass_names, "PASS_PACKAGES", (("fake.passes", directory),))
    kind_files._text.cache_clear()
    yield directory
    kind_files._text.cache_clear()


@pytest.mark.parametrize("line", [
    "def thing(pages):\n    return 1\n",
    "async def thing(pages):\n    return 1\n",
    "class thing:\n    pass\n",
    "thing = other\n",
    "thing: int = 3\n",
    "from elsewhere import other, thing\n",
    "import thing\n",
])
def test_a_python_pass_exists_when_its_module_binds_the_name(pass_dir, line):
    (pass_dir / "sample.py").write_text(line, encoding="utf-8")
    assert kind_files.python_pass_exists("sample.thing")


@pytest.mark.parametrize("line", [
    "# thing = 1\n",
    "def things(pages):\n    return 1\n",
    "def a_thing(pages):\n    return 1\n",
    "x = thing\n",
    "    def thing(self):\n        pass\n",
    "",
])
def test_a_python_pass_does_not_exist_when_the_name_is_only_mentioned(pass_dir, line):
    (pass_dir / "sample.py").write_text(line, encoding="utf-8")
    assert not kind_files.python_pass_exists("sample.thing")


def test_a_python_pass_is_found_in_a_module_named_namespace_underscore(pass_dir):
    (pass_dir / "sample_rdf.py").write_text("def thing():\n    pass\n", encoding="utf-8")
    (pass_dir / "samples.py").write_text("def other():\n    pass\n", encoding="utf-8")
    assert kind_files.python_pass_exists("sample.thing")
    assert not kind_files.python_pass_exists("sample.other")


def test_the_real_class_pass_and_function_pass_both_exist():
    assert kind_files.python_pass_exists("s1000d.S1000dGraphBuilder")
    assert kind_files.python_pass_exists(PY_PASS)
    assert kind_files.model_pass_exists(MODEL_PASS)
    assert not kind_files.model_pass_exists("sustainment.baml::Extract")


def test_no_model_pass_exists_without_the_generated_client(tmp_path, monkeypatch):
    monkeypatch.setattr(kind_files, "BAML_CLIENT", tmp_path / "absent.py")
    assert not kind_files.model_pass_exists(MODEL_PASS)


def test_the_dispatcher_and_the_loader_share_one_list_of_pass_packages():
    from doc_tools.passes import dispatch
    assert dispatch.PASS_PACKAGES is pass_names.PASS_PACKAGES
    assert dispatch.candidate_modules is pass_names.candidate_modules
    assert "doc_tools.parsers.s1000d_rdf" in pass_names.candidate_modules("s1000d")
    assert pass_names.candidate_modules("nosuchnamespace") == []


# ---- refresh ----------------------------------------------------------------

@pytest.mark.parametrize("refresh, fragment", [
    ({"url_template": "https://example.invalid/{id}", "extra": "x"}, "unknown key 'extra'"),
    ({"method": "GET"}, "url_template is missing"),
    ({"url_template": ""}, "url_template must be text"),
    ({"url_template": "https://example.invalid/{id}", "method": 1}, "method must be text"),
    ({"url_template": "https://example.invalid/{id}", "auth": None}, "auth must be text"),
])
def test_a_bad_refresh_is_refused(tmp_path, refresh, fragment):
    err = _refused(_write(tmp_path, refresh=refresh))
    assert (err.key, err.message) == ("refresh", fragment)


# ---- the directory ----------------------------------------------------------

def test_a_missing_directory_is_refused(tmp_path):
    with pytest.raises(KindFileError, match="the kinds directory is missing"):
        load_kind_files(tmp_path / "absent")


def test_an_empty_directory_is_refused(tmp_path):
    with pytest.raises(KindFileError, match="the kinds directory holds no kind file"):
        load_kind_files(tmp_path)


@pytest.mark.parametrize("stray", ["sample.yml", "sample.yaml.bak", "README.md", "sample"])
def test_a_file_that_is_not_dot_yaml_is_refused_not_skipped(tmp_path, stray):
    _write(tmp_path, "good")
    (tmp_path / stray).write_text("kind: x\n", encoding="utf-8")
    with pytest.raises(KindFileError) as info:
        load_kind_files(tmp_path)
    assert info.value.file == stray and "is not a .yaml file" in info.value.message


def test_a_subdirectory_is_refused_not_skipped(tmp_path):
    _write(tmp_path, "good")
    (tmp_path / "nested.yaml").mkdir()
    with pytest.raises(KindFileError) as info:
        load_kind_files(tmp_path)
    assert info.value.file == "nested.yaml"


def test_two_files_declaring_one_kind_are_refused(tmp_path):
    _write(tmp_path, "alpha", kind="shared")
    _write(tmp_path, "beta", kind="shared")
    with pytest.raises(KindFileError) as info:
        load_kind_files(tmp_path)
    err = info.value
    assert (err.file, err.key, err.message) == (
        "beta.yaml", "kind", "is also declared by alpha.yaml")


def test_one_bad_file_among_good_ones_refuses_the_whole_load(tmp_path):
    _write(tmp_path, "alpha")
    _write(tmp_path, "beta", passes=["identity.no_such_pass"])
    _write(tmp_path, "gamma")
    with pytest.raises(KindFileError) as info:
        load_kind_files(tmp_path)
    assert info.value.file == "beta.yaml"


def test_files_load_in_name_order_whatever_order_they_were_written_in(tmp_path):
    for name in ("gamma", "alpha", "beta"):
        _write(tmp_path, name)
    assert list(load_kind_files(tmp_path)) == ["alpha", "beta", "gamma"]


def test_the_loader_sorts_the_files_itself_rather_than_trusting_the_filesystem(
        tmp_path, monkeypatch):
    """Some filesystems list names in sorted order and some do not. Here the
    directory listing is handed back reversed, and the table and the
    duplicate-kind error must still follow file-name order."""
    for name in ("alpha", "beta", "gamma"):
        _write(tmp_path, name)
    real_glob = Path.glob
    monkeypatch.setattr(
        Path, "glob", lambda self, pattern: iter(sorted(real_glob(self, pattern), reverse=True)))
    assert list(load_kind_files(tmp_path)) == ["alpha", "beta", "gamma"]
    _write(tmp_path, "delta", kind="alpha")
    with pytest.raises(KindFileError) as info:
        load_kind_files(tmp_path)
    assert (info.value.file, info.value.message) == ("delta.yaml", "is also declared by alpha.yaml")


def test_the_error_names_the_file_and_the_key():
    assert str(KindFileError("a.yaml", "kind", "is missing")) == "kind file a.yaml: kind: is missing"
    assert str(KindFileError("a.yaml", "", "must be one mapping")) == (
        "kind file a.yaml: must be one mapping")


# ---- a bad file stops the import --------------------------------------------

def _import_content_kind_afresh():
    spec = importlib.util.spec_from_file_location(
        "content_kind_under_test", content_kind.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_content_kind_imports_afresh_from_the_real_files():
    assert sorted(_import_content_kind_afresh().KIND_MAPPING) == sorted(KIND_MAPPING)


def test_a_bad_kind_file_stops_content_kind_importing(tmp_path, monkeypatch):
    for path in KINDS_DIR.glob("*.yaml"):
        (tmp_path / path.name).write_bytes(path.read_bytes())
    (tmp_path / "pcn.yaml").write_text(
        (tmp_path / "pcn.yaml").read_text(encoding="utf-8") + "with: {x: 1}\n",
        encoding="utf-8")
    monkeypatch.setattr(kind_files, "KINDS_DIR", tmp_path)
    with pytest.raises(KindFileError) as info:
        _import_content_kind_afresh()
    assert (info.value.file, info.value.key) == ("pcn.yaml", "with")


def test_the_kind_files_ship_in_the_wheel():
    text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"kinds/*.yaml"' in text


# ---- supplies ---------------------------------------------------------------

def test_supplies_is_accepted_and_carried(tmp_path):
    row = load_kind_file(_write(tmp_path, supplies=["elements"]))
    assert row["supplies"] == ["elements"]
    assert _entry_from_file(row).supplies == ("elements",)


def test_a_kind_with_no_supplies_supplies_nothing(tmp_path):
    assert _entry_from_file(load_kind_file(_write(tmp_path))).supplies == ()


@pytest.mark.parametrize("value, message", [
    (["pages_x"], "'pages_x' is not a name a kind can supply (allowed: ['elements'])"),
    (["elements", "elements"], "'elements' is listed twice"),
    ("elements", "must be a list, not 'elements'"),
    ({"elements": 1}, "must be a list, not {'elements': 1}"),
    (["text"], "'text' is one of the four names every document has; "
               "only ['elements'] can be supplied"),
    (["doc_id"], "'doc_id' is one of the four names every document has; "
                 "only ['elements'] can be supplied"),
])
def test_a_bad_supplies_is_refused_naming_the_file_and_the_value(tmp_path, value, message):
    err = _refused(_write(tmp_path, supplies=value))
    assert (err.file, err.key, err.message) == ("sample.yaml", "supplies", message)
    assert "sample.yaml" in str(err)


# ---- needs on a model pass ----------------------------------------------------
# The needed parameter must exist on the generated function, read as text.

def _model_needs(tmp_path, needs, passes=None):
    passes = passes or [{"id": "one", "uses": PY_PASS},
                        {"id": "m", "uses": MODEL_PASS, "needs": needs}]
    return _refused(_write(tmp_path, passes=passes)).message


def test_a_model_pass_may_need_a_parameter_the_function_has(tmp_path):
    row = load_kind_file(_write(tmp_path, passes=[
        {"id": "one", "uses": PY_PASS},
        {"id": "m", "uses": MODEL_PASS, "needs": {"doc": "one"}}]))
    assert row["steps"][1]["needs"] == {"doc": "one"}
    assert kind_files.model_pass_parameters(MODEL_PASS).keys() == {
        "doc", "system_instructions", "baml_options"}


def test_a_model_pass_cannot_need_a_parameter_the_function_lacks(tmp_path):
    assert "'nonesuch' is not a parameter of the pass" in _model_needs(
        tmp_path, {"nonesuch": "one"})


def test_a_model_pass_cannot_need_baml_options(tmp_path):
    assert "baml_options belongs to the caller" in _model_needs(
        tmp_path, {"baml_options": "one"})


def test_a_model_pass_cannot_need_a_name_the_document_supplies(tmp_path):
    assert "'text' comes from the document" in _model_needs(tmp_path, {"text": "one"})


def test_a_model_pass_cannot_need_itself_or_a_later_pass(tmp_path):
    message = _model_needs(tmp_path, {"doc": "m"})
    assert "'doc' needs 'm', which is not the id of an earlier pass" in message


def test_a_model_pass_still_takes_no_with(tmp_path):
    message = _refused(_write(tmp_path, passes=[
        {"uses": MODEL_PASS, "with": {"doc": "x"}}])).message
    assert "a model pass takes no parameters yet" in message

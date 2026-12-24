"""The replay goldens under tests/fixtures/model_replay/ check themselves.

Each case is an input, a recording of the model calls that input makes, and
what the plugin returns when it is run against that recording
(``expected.json``, the plugin's return value through
``model_replay.canonical``, which is what ``run_leg`` keeps). A declared-pass
step runs its new code against the same recording and must return the same.

These tests prove the goldens are what they say they are, so that a step that
passes against them has passed against something:

* the recording is a record of the input: every recorded key is the key of a
  call the input makes, worked out here from the input and the prompt file and
  not by running the plugin;
* the plugin, run against the recording, returns ``expected.json`` exactly,
  makes every recorded call once and no other;
* each case shows what its name says (a clean response is strict JSON, a
  coerced one is not, a recorded error comes back as the plugin's fallback
  or is skipped, the same call is made twice and served in order, a field the
  type builder adds is read only through the builder, an incomplete recording
  is refused).

Every response is authored, synthetic text. No test here calls a model: the
generated client is used only for its offline parser.
"""
import hashlib
import json
import os
import tempfile
from collections import Counter
from pathlib import Path

import pytest

from doc_tools.utils import model_replay as mr

ROOT = Path(__file__).parent / "fixtures" / "model_replay"
CASES = ("clean", "coerced", "recorded_error", "same_call_twice", "incomplete_recording")
COMMON_INPUT_KEYS = {"schema", "plugin", "case", "says", "prompt"}
SECTION_KEYS = {"title", "level", "page_start", "content"}
ELEMENT_KEYS = {"type", "text"}


# --------------------------------------------------------------------------
# What each plugin's case runs, and which call each section makes
# --------------------------------------------------------------------------

def _prompt_text(case):
    return (Path(case["prompt"]["file"])).read_text(encoding="utf-8").strip()


# compliance: one call per section, one node per section.

def _compliance_leg(case):
    from doc_tools.plugins.compliance import CompliancePlugin
    from doc_tools.plugins.models import BaseSection

    def leg():
        plugin = CompliancePlugin("compliance")
        return [plugin.augment(BaseSection(**section)) for section in case["sections"]]
    return leg


def _compliance_calls(case):
    prompt = _prompt_text(case)
    return [("ExtractComplianceRules",
             {"text": section["content"], "system_instructions": prompt})
            for section in case["sections"]]


def _compliance_check_input(case):
    assert case["sections"]
    for section in case["sections"]:
        assert set(section) == SECTION_KEYS
        assert all(isinstance(section[key], str) and section[key].strip()
                   for key in ("title", "content"))
        assert all(type(section[key]) is int for key in ("level", "page_start"))


def _compliance_bases(case):
    return [{**section, "node_id": ""} for section in case["sections"]]


def _compliance_answer_to_error(case, index, error):
    section = case["sections"][index]
    return {"rules": [{
        "manual_reference": f"ERROR-FALLBACK derived from {section['title']}",
        "rule_type": "Error", "applicable_hazard_class": None, "target_metric": None,
        "rule_description": f"Extraction failed due to error: {error}"}]}


def _compliance_merge(answers):
    # One node per call, in call order.
    return list(answers)


# maintenance: the whole document in chunks, one call per chunk, ONE node.

# The plugin's own formats when the metadata names none, pinned here as
# literals: `no_formats_given` is keyed on a prompt compiled with them.
DEFAULT_FORMATS = {"procedure_id_format": ".*", "step_id_format": ".*"}


def _maintenance_prompt(case):
    formats = dict(DEFAULT_FORMATS, **(case["metadata"] or {}))
    return (_prompt_text(case)
            .replace("{{ procedure_id_format }}", formats["procedure_id_format"])
            .replace("{{ step_id_format }}", formats["step_id_format"]))


def _maintenance_max_chars(case):
    return (int(case["env"]["LLM_NUM_CTX"]) - 4000) * 3


def _maintenance_leg(case):
    from doc_tools.plugins.maintenance import MaintenancePlugin

    def leg():
        # The chunk size is read from LLM_NUM_CTX at call time; each case fixes it.
        before = os.environ.get("LLM_NUM_CTX")
        os.environ["LLM_NUM_CTX"] = case["env"]["LLM_NUM_CTX"]
        try:
            return MaintenancePlugin("maintenance").process_fulltext(
                case["full_text"], case["doc_id"], case["metadata"], case["elements"])
        finally:
            if before is None:
                os.environ.pop("LLM_NUM_CTX", None)
            else:
                os.environ["LLM_NUM_CTX"] = before
    return leg


def _maintenance_calls(case):
    prompt = _maintenance_prompt(case)
    return [("ExtractMaintenanceProcedures", {"text": chunk, "system_instructions": prompt})
            for chunk in case["chunks"]]


def _maintenance_check_input(case):
    assert set(case["env"]) == {"LLM_NUM_CTX"} and case["env"]["LLM_NUM_CTX"].isdigit()
    # max_chars = (LLM_NUM_CTX - 4000) * 3, and the raw chunker steps by
    # max_chars - max(1000, max_chars // 10). At max_chars <= 1000 it never
    # advances: a leg that fell back to raw text would hang, not fail.
    assert (int(case["env"]["LLM_NUM_CTX"]) - 4000) * 3 > 1000
    # Both formats, or no metadata at all (`no_formats_given`).
    assert (case["metadata"] is None
            or set(case["metadata"]) == {"procedure_id_format", "step_id_format"})
    assert isinstance(case["doc_id"], str) and case["doc_id"].strip()
    assert isinstance(case["full_text"], str) and case["full_text"].strip()
    assert case["chunks"] and all(isinstance(c, str) and c.strip() for c in case["chunks"])
    assert case["path"] in {"elements", "raw_text"}
    if case["path"] == "elements":
        _check_element_chunks(case)
    else:
        _maintenance_check_raw_chunks(case)


def _check_element_chunks(case):
    texts = []
    assert case["elements"]
    for element in case["elements"]:
        assert set(element) == ELEMENT_KEYS
        assert element["type"] in {"Title", "NarrativeText", "ListItem"}, (
            "plain element types only: they reach the chunk as their text")
        assert isinstance(element["text"], str) and element["text"].strip()
        texts.append(element["text"])
    assert case["full_text"] == "\n\n".join(texts)
    # The chunks are typed by hand: each is whole consecutive elements, joined
    # as the plugin joins them, and together they are the document once.
    assert "\n\n".join(case["chunks"]) == case["full_text"]
    at = 0
    for chunk in case["chunks"]:
        taken = []
        while "\n\n".join(taken) != chunk:
            assert at < len(texts) and len("\n\n".join(taken + [texts[at]])) <= len(chunk), (
                "a chunk boundary falls inside an element")
            taken.append(texts[at])
            at += 1
    assert at == len(texts)


def _maintenance_check_raw_chunks(case):
    # No elements, or elements the global pass cannot pack (one with no text),
    # so the calls are made on the raw text: one call if it fits, else
    # overlapping slices from the start of the text to its end.
    if case["elements"] is not None:
        assert any(element.get("text") is None for element in case["elements"])
    full, chunks = case["full_text"], case["chunks"]
    starts = []
    for index, chunk in enumerate(chunks):
        if index == 0:
            assert full.startswith(chunk)
            start = 0
        else:
            start = full.find(chunk, starts[-1] + 1)
            assert start != -1 and start < starts[-1] + len(chunks[index - 1]), (
                "each raw chunk overlaps the one before")
        starts.append(start)
    assert starts[-1] + len(chunks[-1]) == len(full)


def _maintenance_bases(case):
    return [{"title": "Full Procedure Outline", "level": 0, "page_start": 0,
             "content": "", "node_id": case["doc_id"]}]


def _maintenance_answer_to_error(case, index, error):
    # A failed chunk is skipped: its steps are lost, the rest go on.
    return None


def _maintenance_merge(answers):
    return [{"steps": [step for answer in answers for step in answer["steps"]]}]


# manufacturing: the whole document in chunks, one call per chunk, ONE node.
# Only what 7f's cases in tests/fixtures/manufacturing_passes/ do not cover.

MANUFACTURING_FORMATS = {"procedure_id_format": r"^\d{4}$",
                         "step_id_format": r"^\d+(?:\.\d+)*$"}


def _manufacturing_prompt(case):
    # The plugin compiles its own MockConfig formats, not the document's metadata.
    return (_prompt_text(case)
            .replace("{{ procedure_id_format }}", MANUFACTURING_FORMATS["procedure_id_format"])
            .replace("{{ step_id_format }}", MANUFACTURING_FORMATS["step_id_format"]))


def _manufacturing_leg(case, overlay="from the case"):
    from doc_tools.plugins.manufacturing import ManufacturingPlugin
    spec = case["overlay"] if overlay == "from the case" else overlay

    def leg():
        # The chunk size and the overlay are read from the environment at call
        # time; each case fixes the one and gives the other (or none).
        names = ("LLM_NUM_CTX", "MANUFACTURING_OVERLAY_SPEC")
        before = {name: os.environ.get(name) for name in names}
        with tempfile.TemporaryDirectory() as folder:
            os.environ["LLM_NUM_CTX"] = case["env"]["LLM_NUM_CTX"]
            if spec is None:
                os.environ.pop("MANUFACTURING_OVERLAY_SPEC", None)
            else:
                path = Path(folder) / "overlay.json"
                path.write_text(json.dumps(spec), encoding="utf-8")
                os.environ["MANUFACTURING_OVERLAY_SPEC"] = str(path)
            try:
                return ManufacturingPlugin("manufacturing").process_fulltext(
                    case["full_text"], case["doc_id"], elements=case["elements"])
            finally:
                for name, value in before.items():
                    if value is None:
                        os.environ.pop(name, None)
                    else:
                        os.environ[name] = value
    return leg


def _manufacturing_calls(case):
    prompt = _manufacturing_prompt(case)
    return [("ExtractWorkInstructions", {"text": chunk, "system_instructions": prompt})
            for chunk in case["chunks"]]


def _manufacturing_check_input(case):
    assert set(case["env"]) == {"LLM_NUM_CTX"} and case["env"]["LLM_NUM_CTX"].isdigit()
    assert (int(case["env"]["LLM_NUM_CTX"]) - 4000) * 3 > 1000
    assert isinstance(case["doc_id"], str) and case["doc_id"].strip()
    assert case["chunks"] and all(isinstance(c, str) and c.strip() for c in case["chunks"])
    _check_element_chunks(case)
    if case["overlay"] is not None:
        assert set(case["overlay"]) == {"fields"} and case["overlay"]["fields"]


def _manufacturing_bases(case):
    return [{"title": "Full Manufacturing Plan", "level": 0, "page_start": 0,
             "content": "", "node_id": case["doc_id"]}]


def _manufacturing_merge(answers):
    # Steps in chunk order; the highest score; outsourceable if any chunk says so.
    return [{"steps": [step for answer in answers for step in answer["steps"]],
             "assessment": {
                 "proprietary_score": max(
                     [0.0] + [answer["assessment"]["proprietary_score"] for answer in answers]),
                 "outsourceable": any(answer["assessment"]["outsourceable"]
                                      for answer in answers)}}]


PLUGINS = {
    "compliance": {"cases": CASES, "input_keys": {"sections"},
                   "leg": _compliance_leg, "calls": _compliance_calls,
                   "check_input": _compliance_check_input, "bases": _compliance_bases,
                   "answer_to_error": _compliance_answer_to_error,
                   "merge": _compliance_merge,
                   "prompt": "prompts/compliance_instructions.md",
                   "parse": "ExtractComplianceRules"},
    "maintenance": {"cases": CASES + ("builder_field", "fallback_to_raw_text", "raw_text_fits",
                                      "raw_text_chunked_one_error", "raw_text_call_fails",
                                      "element_chunk_at_the_limit", "raw_text_at_the_limit",
                                      "no_formats_given"),
                    "input_keys": {"path", "env", "doc_id", "metadata", "elements",
                                   "full_text", "chunks"},
                    "leg": _maintenance_leg, "calls": _maintenance_calls,
                    "check_input": _maintenance_check_input, "bases": _maintenance_bases,
                    "answer_to_error": _maintenance_answer_to_error,
                    "merge": _maintenance_merge,
                    "prompt": "prompts/maintenance_instructions.md",
                    "parse": "ExtractMaintenanceProcedures"},
    "manufacturing": {"cases": ("coerced", "same_call_twice", "builder_field"),
                      "input_keys": {"env", "doc_id", "elements", "full_text", "chunks",
                                     "overlay"},
                      "leg": _manufacturing_leg, "calls": _manufacturing_calls,
                      "check_input": _manufacturing_check_input,
                      "bases": _manufacturing_bases,
                      "answer_to_error": None,
                      "merge": _manufacturing_merge,
                      "prompt": "prompts/manufacturing_instructions.md",
                      "parse": "ExtractWorkInstructions"},
}

ALL = [(plugin, name) for plugin in sorted(PLUGINS) for name in PLUGINS[plugin]["cases"]]


def _having(name):
    """The plugins that carry the case ``name``: manufacturing carries only
    the cases 7f's own manufacturing cases do not cover."""
    return [plugin for plugin in sorted(PLUGINS) if name in PLUGINS[plugin]["cases"]]

REPLAYED = [(plugin, name) for plugin, name in ALL if name != "incomplete_recording"]
# Named, not found by reading the recordings: a fault that removes the error
# must fail a test, not drop the case from it.
ERROR_CASES = [("compliance", "recorded_error"), ("maintenance", "recorded_error"),
               ("maintenance", "raw_text_chunked_one_error")]
EMPTY_OUTPUT = [("maintenance", "raw_text_call_fails")]
MAINTENANCE_ENUMS = ("inspection_type", "maintenance_level")


@pytest.fixture(autouse=True)
def file_prompts(monkeypatch):
    # The recordings are keyed on the canonical prompt FILE. A Langfuse prompt
    # would change every key, and every call would be a miss.
    monkeypatch.setenv("PROMPT_SOURCE", "file")


def _dir(plugin, name):
    return ROOT / plugin / name


def _input(plugin, name):
    return json.loads((_dir(plugin, name) / "input.json").read_text(encoding="utf-8"))


def _expected(plugin, name):
    return json.loads((_dir(plugin, name) / "expected.json").read_text(encoding="utf-8"))


def _recording(plugin, name):
    return mr.Recording.load(_dir(plugin, name) / "recording.json")


def _strictly_json(text):
    try:
        json.loads(text)
    except ValueError:
        return False
    return True


# --------------------------------------------------------------------------
# Inventory and form
# --------------------------------------------------------------------------

def test_every_plugin_has_exactly_the_agreed_cases():
    assert sorted(p.name for p in ROOT.iterdir() if p.is_dir()) == sorted(PLUGINS)
    for plugin in PLUGINS:
        assert sorted(p.name for p in (ROOT / plugin).iterdir()) == sorted(
            PLUGINS[plugin]["cases"]), plugin


@pytest.mark.parametrize("plugin,name", ALL)
def test_a_case_holds_exactly_its_three_files(plugin, name):
    last = "raises.json" if name == "incomplete_recording" else "expected.json"
    assert sorted(p.name for p in _dir(plugin, name).iterdir()) == sorted(
        ["input.json", "recording.json", last])


@pytest.mark.parametrize("plugin,name", ALL)
def test_every_file_is_lf_ascii_json_in_the_one_layout(plugin, name):
    for path in sorted(_dir(plugin, name).iterdir()):
        raw = path.read_bytes()
        assert b"\r" not in raw and raw.endswith(b"\n"), path.name
        text = raw.decode("ascii")
        data = json.loads(text)
        assert text == json.dumps(data, indent=2, sort_keys=True, ensure_ascii=True) + "\n", \
            path.name


@pytest.mark.parametrize("plugin,name", ALL)
def test_the_input_names_its_plugin_and_case_and_holds_its_material(plugin, name):
    case = _input(plugin, name)
    assert set(case) == COMMON_INPUT_KEYS | PLUGINS[plugin]["input_keys"]
    assert case["schema"] == "model-replay-case/1"
    assert (case["plugin"], case["case"]) == (plugin, name)
    assert isinstance(case["says"], str) and case["says"].strip()
    PLUGINS[plugin]["check_input"](case)


@pytest.mark.parametrize("plugin,name", ALL)
def test_the_prompt_the_recording_was_keyed_on_is_the_prompt_file_today(plugin, name):
    case = _input(plugin, name)
    assert case["prompt"]["file"] == PLUGINS[plugin]["prompt"]
    sha = hashlib.sha256(_prompt_text(case).encode("utf-8")).hexdigest()
    assert sha == case["prompt"]["sha256"], (
        f"{case['prompt']['file']} changed since these recordings were keyed on it. "
        f"Every call would now miss. A prompt change is a change of expected output: "
        f"the goldens are re-keyed by their author, on a packet naming the change.")


# --------------------------------------------------------------------------
# The recording is a record of the input
# --------------------------------------------------------------------------

@pytest.mark.parametrize("plugin,name", ALL)
def test_every_recorded_call_is_a_call_the_input_makes_in_input_order(plugin, name):
    case = _input(plugin, name)
    made = PLUGINS[plugin]["calls"](case)
    recorded = _recording(plugin, name).calls
    if name == "incomplete_recording":
        assert 0 < len(recorded) < len(made)
        made = made[:len(recorded)]
    else:
        assert len(recorded) == len(made)
    for call, (function, arguments) in zip(recorded, made):
        assert call.function == function
        assert call.key == mr.call_key(function, arguments)
        assert dict(call.arguments) == mr.argument_digests(arguments)


# --------------------------------------------------------------------------
# The plugin, against the recording, returns expected.json
# --------------------------------------------------------------------------

@pytest.mark.parametrize("plugin,name", REPLAYED)
def test_the_plugin_against_the_recording_returns_expected_exactly(plugin, name):
    case = _input(plugin, name)
    recording = _recording(plugin, name)
    leg = mr.run_leg(recording, PLUGINS[plugin]["leg"](case))
    assert leg.misses == () and leg.unused == ()
    assert list(leg.calls) == [(call.function, call.key) for call in recording.calls]
    # differing_paths, not ==: Python calls 1, 1.0 and True equal.
    assert mr.differing_paths(_expected(plugin, name), leg.output) == []


@pytest.mark.parametrize("plugin,name", REPLAYED)
def test_the_plugin_compared_with_itself_is_unchanged(plugin, name):
    case = _input(plugin, name)
    leg = PLUGINS[plugin]["leg"](case)
    comparison = mr.compare_legs(_recording(plugin, name), leg, leg)
    assert comparison.unchanged and comparison.differences() == []


@pytest.mark.parametrize("plugin,name", REPLAYED)
def test_every_expected_node_carries_the_base_its_input_gives(plugin, name):
    case = _input(plugin, name)
    expected = _expected(plugin, name)
    if (plugin, name) in EMPTY_OUTPUT:
        assert expected == []
        return
    assert [set(node) for node in expected] == [
        {"base_extraction", "domain_augmentation"}] * len(expected)
    assert [node["base_extraction"] for node in expected] == PLUGINS[plugin]["bases"](case)


@pytest.mark.parametrize("plugin", _having("incomplete_recording"))
def test_an_incomplete_recording_is_refused_by_compare_legs(plugin):
    case = _input(plugin, "incomplete_recording")
    want = json.loads((_dir(plugin, "incomplete_recording") / "raises.json")
                      .read_text(encoding="utf-8"))
    assert set(want) == {"error", "message"} and want["error"] == "RecordingMismatch"
    leg = PLUGINS[plugin]["leg"](case)
    with pytest.raises(mr.RecordingMismatch) as raised:
        mr.compare_legs(_recording(plugin, "incomplete_recording"), leg, leg)
    assert str(raised.value) == want["message"]


# --------------------------------------------------------------------------
# Each case shows what its name says
# --------------------------------------------------------------------------

@pytest.mark.parametrize("plugin", _having("clean"))
def test_clean_responses_are_strict_json_and_are_the_output_as_given(plugin):
    recording = _recording(plugin, "clean")
    expected = _expected(plugin, "clean")
    assert all(call.error is None for call in recording.calls)
    assert all(_strictly_json(call.response) for call in recording.calls)
    answers = [json.loads(call.response) for call in recording.calls]
    assert PLUGINS[plugin]["merge"](answers) == [node["domain_augmentation"] for node in expected]


@pytest.mark.parametrize("plugin", _having("coerced"))
def test_coerced_responses_are_never_strict_json(plugin):
    recording = _recording(plugin, "coerced")
    assert all(call.error is None for call in recording.calls)
    assert not any(_strictly_json(call.response) for call in recording.calls)


def test_compliance_coerced_third_section_is_emptied_by_its_trailing_sentence():
    # The trap the third section pins: a fenced block with one item the parser
    # must drop, then a sentence after the block, comes out with NO rules, the
    # complete item included. Without the sentence the complete item survives.
    # This is the parser's scoring as installed, not a rule anyone wrote.
    from doc_tools.baml_client import sync_client
    response = _recording("compliance", "coerced").calls[2].response
    block, sentence = response.rsplit("```", 1)
    assert sentence.strip() and _expected("compliance", "coerced")[2]["domain_augmentation"] == {
        "rules": []}
    parse = getattr(sync_client.b.parse, PLUGINS["compliance"]["parse"])
    assert parse(response).rules == []
    assert len(parse(block + "```").rules) == 1


def test_compliance_clean_section_is_keyed_as_given_edge_whitespace_included():
    # The section in `clean` starts with an indent and ends with a newline, so
    # the key pins the text exactly as the plugin passes it: a plugin that
    # strips or re-wraps the section before the call misses (rev-a, R3).
    case = _input("compliance", "clean")
    content = case["sections"][0]["content"]
    assert content.startswith("  ") and content.endswith("\n")
    prompt = _prompt_text(case)
    key = _recording("compliance", "clean").calls[0].key
    assert key == mr.call_key("ExtractComplianceRules",
                              {"text": content, "system_instructions": prompt})
    assert key != mr.call_key("ExtractComplianceRules",
                              {"text": content.strip(), "system_instructions": prompt})
    assert _expected("compliance", "clean")[0]["base_extraction"]["content"] == content


@pytest.mark.parametrize("plugin,name", ERROR_CASES)
def test_a_recorded_error_comes_back_as_the_plugins_answer_to_it(plugin, name):
    # compliance: each failed section gets the fallback rule.
    # maintenance: a failed chunk is skipped and the other chunks' steps go on.
    case = _input(plugin, name)
    recording = _recording(plugin, name)
    expected = _expected(plugin, name)
    assert any(call.error for call in recording.calls)
    answers = []
    for index, call in enumerate(recording.calls):
        if call.error:
            answer = PLUGINS[plugin]["answer_to_error"](case, index, call.error)
        else:
            assert _strictly_json(call.response)
            answer = json.loads(call.response)
        if answer is not None:
            answers.append(answer)
    assert PLUGINS[plugin]["merge"](answers) == [node["domain_augmentation"] for node in expected]


@pytest.mark.parametrize("plugin", _having("same_call_twice"))
def test_the_same_call_is_made_twice_and_served_in_recorded_order(plugin):
    recording = _recording(plugin, "same_call_twice")
    expected = _expected(plugin, "same_call_twice")
    twice = [key for key, count in Counter(call.key for call in recording.calls).items()
             if count == 2]
    assert len(twice) == 1
    at = [index for index, call in enumerate(recording.calls) if call.key == twice[0]]
    first, second = (recording.calls[index] for index in at)
    # Two different answers to one call, so serving them out of order, or
    # serving the first twice, changes the output.
    assert first.response != second.response
    assert at[1] - at[0] > 1, "another call sits between the two"
    assert all(_strictly_json(call.response) for call in recording.calls)
    answers = [json.loads(call.response) for call in recording.calls]
    want = [node["domain_augmentation"] for node in expected]
    merge = PLUGINS[plugin]["merge"]
    assert merge(answers) == want
    swapped = list(answers)
    swapped[at[0]], swapped[at[1]] = answers[at[1]], answers[at[0]]
    assert merge(swapped) != want
    repeated = list(answers)
    repeated[at[1]] = answers[at[0]]
    assert merge(repeated) != want


def test_maintenance_builder_field_is_read_only_through_the_type_builder():
    # InspectionType and MaintenanceLevel are dynamic enums with no values of
    # their own: the plugin's type builder adds them. The values in this case
    # reach the output only because the builder reaches the parser (the replay
    # passes it on, PASSED_TO_PARSE). Without it every one of them is null.
    from doc_tools.baml_client import sync_client
    response = _recording("maintenance", "builder_field").calls[0].response
    steps = _expected("maintenance", "builder_field")[0]["domain_augmentation"]["steps"]
    assert _strictly_json(response) and json.loads(response)["steps"] == steps
    fields = ("inspection_type", "maintenance_level")
    assert steps and all(step[field] for step in steps for field in fields)
    bare = getattr(sync_client.b.parse, PLUGINS["maintenance"]["parse"])(response)
    assert len(bare.steps) == len(steps)
    assert all(getattr(step, field) is None for step in bare.steps for field in fields)


@pytest.mark.parametrize("name", ["fallback_to_raw_text", "raw_text_fits"])
def test_maintenance_raw_text_path_passes_no_type_builder(name):
    # The raw-text call passes no baml_options, so the dynamic enums have no
    # values and the parser reads every one as null, whatever the model said.
    from doc_tools.baml_client import sync_client
    recording = _recording("maintenance", name)
    assert len(recording.calls) == 1 and recording.calls[0].error is None
    response = recording.calls[0].response
    said = json.loads(response)["steps"]
    steps = _expected("maintenance", name)[0]["domain_augmentation"]["steps"]
    assert len(said) == len(steps)
    assert any(step[field] for step in said for field in MAINTENANCE_ENUMS)
    assert all(step[field] is None for step in steps for field in MAINTENANCE_ENUMS)
    assert [{k: v for k, v in step.items() if k not in MAINTENANCE_ENUMS} for step in said] == [
        {k: v for k, v in step.items() if k not in MAINTENANCE_ENUMS} for step in steps]
    bare = getattr(sync_client.b.parse, PLUGINS["maintenance"]["parse"])(response)
    assert all(getattr(step, field) is None for step in bare.steps for field in MAINTENANCE_ENUMS)


def test_maintenance_fallback_is_taken_because_the_global_pass_raises_before_a_call():
    from doc_tools.plugins.maintenance import MaintenancePlugin
    case = _input("maintenance", "fallback_to_raw_text")
    max_chars = (int(case["env"]["LLM_NUM_CTX"]) - 4000) * 3

    def leg():
        try:
            MaintenancePlugin("maintenance").execute_global_pass(
                case["elements"], max_chars, case["metadata"]["procedure_id_format"],
                case["metadata"]["step_id_format"])
        except Exception as error:  # what the plugin catches before it falls back
            return type(error).__name__
        return "no error"
    leg_run = mr.run_leg(mr.Recording(), leg)
    assert leg_run.output == "TypeError" and leg_run.calls == () and leg_run.misses == ()
    assert _recording("maintenance", "fallback_to_raw_text").calls[0].key == mr.call_key(
        "ExtractMaintenanceProcedures",
        {"text": case["full_text"], "system_instructions": _maintenance_prompt(case)})


def test_maintenance_a_failed_raw_call_that_fits_returns_nothing_and_raises_nothing():
    # The one raw call failed; the error reaches the plugin's outer handler,
    # which returns [] where any other failure is skipped chunk by chunk.
    recording = _recording("maintenance", "raw_text_call_fails")
    assert len(recording.calls) == 1 and recording.calls[0].error
    assert _expected("maintenance", "raw_text_call_fails") == []
    assert len(_input("maintenance", "raw_text_call_fails")["chunks"]) == 1


def test_maintenance_element_chunk_at_the_limit_splits_at_max_chars_and_joins_under_it():
    # The packer adds an element while len(chunk) + len(element) < max_chars,
    # and does not count the two-character join (rev-a, W1).
    case = _input("maintenance", "element_chunk_at_the_limit")
    limit = _maintenance_max_chars(case)
    first, second, third = (element["text"] for element in case["elements"])
    assert len(first) + len(second) == limit
    assert len(second) + len(third) == limit - 1
    assert case["chunks"] == [first, second + "\n\n" + third]
    assert len(case["chunks"][1]) == limit + 1


def test_maintenance_raw_text_at_the_limit_fits_in_one_call():
    # The raw path makes one call while len(full_text) <= max_chars (rev-a, W5).
    case = _input("maintenance", "raw_text_at_the_limit")
    assert case["elements"] is None
    assert len(case["full_text"]) == _maintenance_max_chars(case)
    assert case["chunks"] == [case["full_text"]]


def test_maintenance_no_formats_given_is_keyed_on_the_default_formats():
    # With no metadata the plugin compiles its prompt with its own formats
    # (rev-a, W19); the key is made here from the literals, not from the code.
    case = _input("maintenance", "no_formats_given")
    assert case["metadata"] is None
    template = _prompt_text(case)
    assert "{{ procedure_id_format }}" in template and "{{ step_id_format }}" in template
    compiled = (template.replace("{{ procedure_id_format }}", ".*")
                .replace("{{ step_id_format }}", ".*"))
    key = _recording("maintenance", "no_formats_given").calls[0].key
    args = {"text": case["chunks"][0], "system_instructions": compiled}
    assert key == mr.call_key("ExtractMaintenanceProcedures", args)
    named = _input("maintenance", "clean")["metadata"]
    assert key != mr.call_key("ExtractMaintenanceProcedures", dict(
        args, system_instructions=_maintenance_prompt(dict(case, metadata=named))))


def test_manufacturing_builder_field_is_read_only_through_the_overlay():
    # The case's overlay spec adds one step field and one document field to the
    # plugin's type builder (MANUFACTURING_OVERLAY_SPEC). Run against the same
    # recording without the overlay, the same steps come out without either
    # field: they reach the output only through the builder and the overlay.
    case = _input("manufacturing", "builder_field")
    fields = case["overlay"]["fields"]
    assert sorted(field["scope"] for field in fields) == ["document", "step"]
    step_field = next(field["name"] for field in fields if field["scope"] == "step")
    document_field = next(field["name"] for field in fields if field["scope"] == "document")
    expected = _expected("manufacturing", "builder_field")
    augmentation = expected[0]["domain_augmentation"]
    assert augmentation["steps"] and all(step[step_field] for step in augmentation["steps"])
    assert augmentation[document_field]
    # The plugin puts every overlay field on every step, the document field
    # included, where it is always null: the step class has no such property.
    assert all(step[document_field] is None for step in augmentation["steps"])
    recording = _recording("manufacturing", "builder_field")
    assert _strictly_json(recording.calls[0].response)
    said = json.loads(recording.calls[0].response)
    assert said[document_field] == augmentation[document_field]
    assert said["steps"] == [{k: v for k, v in step.items() if k != document_field}
                             for step in augmentation["steps"]]
    bare = mr.run_leg(recording, _manufacturing_leg(case, overlay=None))
    assert bare.misses == () and bare.unused == ()
    without = json.loads(json.dumps(expected))
    del without[0]["domain_augmentation"][document_field]
    for step in without[0]["domain_augmentation"]["steps"]:
        del step[step_field], step[document_field]
    assert mr.differing_paths(without, bare.output) == []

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
  coerced one is not, a recorded error comes back as the plugin's fallback,
  the same call is made twice and served in order, an incomplete recording is
  refused).

Every response is authored, synthetic text. No test here calls a model: the
generated client is used only for its offline parser.
"""
import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest

from doc_tools.utils import model_replay as mr

ROOT = Path(__file__).parent / "fixtures" / "model_replay"
CASES = ("clean", "coerced", "recorded_error", "same_call_twice", "incomplete_recording")
INPUT_KEYS = {"schema", "plugin", "case", "says", "prompt", "sections"}
SECTION_KEYS = {"title", "level", "page_start", "content"}


# --------------------------------------------------------------------------
# What each plugin's case runs, and which call each section makes
# --------------------------------------------------------------------------

def _prompt_text(case):
    return (Path(case["prompt"]["file"])).read_text(encoding="utf-8").strip()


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


def _compliance_fallback(section, error):
    return {"rules": [{
        "manual_reference": f"ERROR-FALLBACK derived from {section['title']}",
        "rule_type": "Error", "applicable_hazard_class": None, "target_metric": None,
        "rule_description": f"Extraction failed due to error: {error}"}]}


PLUGINS = {
    "compliance": {"leg": _compliance_leg, "calls": _compliance_calls,
                   "fallback": _compliance_fallback,
                   "prompt": "prompts/compliance_instructions.md",
                   "parse": "ExtractComplianceRules"},
}

ALL = [(plugin, name) for plugin in sorted(PLUGINS) for name in CASES]
REPLAYED = [(plugin, name) for plugin, name in ALL if name != "incomplete_recording"]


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
        assert sorted(p.name for p in (ROOT / plugin).iterdir()) == sorted(CASES), plugin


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
def test_the_input_names_its_plugin_and_case_and_holds_sections(plugin, name):
    case = _input(plugin, name)
    assert set(case) == INPUT_KEYS
    assert case["schema"] == "model-replay-case/1"
    assert (case["plugin"], case["case"]) == (plugin, name)
    assert isinstance(case["says"], str) and case["says"].strip()
    assert case["sections"]
    for section in case["sections"]:
        assert set(section) == SECTION_KEYS
        assert all(isinstance(section[key], str) and section[key].strip()
                   for key in ("title", "content"))
        assert all(type(section[key]) is int for key in ("level", "page_start"))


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
def test_every_expected_node_carries_its_input_section_unchanged(plugin, name):
    case = _input(plugin, name)
    expected = _expected(plugin, name)
    assert [node["base_extraction"] for node in expected] == [
        {**section, "node_id": ""} for section in case["sections"]]


@pytest.mark.parametrize("plugin", sorted(PLUGINS))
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

@pytest.mark.parametrize("plugin", sorted(PLUGINS))
def test_clean_responses_are_strict_json_and_are_the_output_as_given(plugin):
    recording = _recording(plugin, "clean")
    expected = _expected(plugin, "clean")
    assert all(call.error is None for call in recording.calls)
    for call, node in zip(recording.calls, expected):
        assert _strictly_json(call.response)
        assert json.loads(call.response) == node["domain_augmentation"]


@pytest.mark.parametrize("plugin", sorted(PLUGINS))
def test_coerced_responses_are_never_strict_json(plugin):
    recording = _recording(plugin, "coerced")
    assert all(call.error is None for call in recording.calls)
    assert not any(_strictly_json(call.response) for call in recording.calls)


def test_compliance_coerced_third_section_keeps_its_complete_rule_and_the_plugin_drops_the_other():
    # The third section: a fenced block of two items, the second without a
    # rule_description, then a sentence after the block. The parser keeps both
    # items, sentence or no sentence; the plugin, not the parser, drops the one
    # without a description and keeps the complete one. (Before #295 the
    # parser dropped BOTH when the sentence was there.)
    from doc_tools.baml_client import sync_client
    response = _recording("compliance", "coerced").calls[2].response
    block, sentence = response.rsplit("```", 1)
    assert sentence.strip()
    parse = getattr(sync_client.b.parse, PLUGINS["compliance"]["parse"])
    for text in (response, block + "```"):
        rules = parse(text).rules
        assert [rule.rule_description is None for rule in rules] == [False, True]
    kept = _expected("compliance", "coerced")[2]["domain_augmentation"]["rules"]
    assert len(kept) == 1
    assert kept[0]["manual_reference"] == parse(response).rules[0].manual_reference
    assert kept[0]["rule_description"] is not None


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


@pytest.mark.parametrize("plugin", sorted(PLUGINS))
def test_a_recorded_error_comes_back_as_the_plugins_fallback(plugin):
    case = _input(plugin, "recorded_error")
    recording = _recording(plugin, "recorded_error")
    expected = _expected(plugin, "recorded_error")
    assert recording.calls and all(call.error for call in recording.calls)
    for section, call, node in zip(case["sections"], recording.calls, expected):
        assert node["domain_augmentation"] == PLUGINS[plugin]["fallback"](section, call.error)


@pytest.mark.parametrize("plugin", sorted(PLUGINS))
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
    assert expected[at[0]]["domain_augmentation"] != expected[at[1]]["domain_augmentation"]
    assert at[1] - at[0] > 1, "another call sits between the two"

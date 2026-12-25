"""The recorded-response replay harness (doc_tools/utils/model_replay.py).

Every response here is authored, synthetic text. No test calls a model: the
real generated client is used only for its offline parser.
"""
import dataclasses
import enum
import json

import baml_py
import pytest

from doc_tools.utils import model_replay as mr
from doc_tools.utils.model_replay import (
    Recording, RecordingClient, RecordingFormatError, RecordingMismatch,
    ReplayClient, ReplayError, ReplayedModelError, ReplayMiss,
)

# Taken when this module is imported, before any test runs: a replay that
# leaked its stand-in would otherwise be the "original" a later test reads.
REAL_COLLECTOR = baml_py.Collector

RULE = {
    "manual_reference": "SYN-MANUAL 1-1 Section 2",
    "rule_type": "Storage",
    "applicable_hazard_class": None,
    "target_metric": "Max 3 Units",
    "rule_description": "Synthetic rule for the replay tests.",
}
RESPONSE = "Here is the result:\n```json\n" + json.dumps({"rules": [RULE]}) + "\n```"


# --------------------------------------------------------------------------
# A stand-in for the generated client, where the test needs to see inside
# --------------------------------------------------------------------------

class FakeParser:
    def __init__(self):
        self.seen = []

    def Extract(self, llm_response, baml_options={}):
        self.seen.append((llm_response, dict(baml_options)))
        return {"parsed": llm_response}


class FakeReal:
    """Two model functions; calling either one counts as a model call."""

    def __init__(self, answer="raw answer", fail=None, capture=True):
        self.parse = FakeParser()
        self.model_calls = []
        self._answer, self._fail, self._capture = answer, fail, capture
        self.stream = object()

    def Extract(self, text, system_instructions="", baml_options={}):
        self.model_calls.append(("Extract", text, system_instructions, dict(baml_options)))
        if self._fail is not None:
            raise self._fail
        collectors = baml_options.get("collector")
        for collector in collectors if isinstance(collectors, list) else [collectors]:
            if self._capture:
                collector.last = FakeLog(self._answer)
        return {"parsed": self._answer}

    def Other(self, text, baml_options={}):
        self.model_calls.append(("Other", text))
        return None

    not_callable = 3


@dataclasses.dataclass
class FakeLog:
    raw_llm_response: str


class FakeCollector:
    last = None


def recording_of(*calls):
    rec = Recording()
    for function, arguments, response in calls:
        rec.add(function, arguments, response=response)
    return rec


# --------------------------------------------------------------------------
# call_key and canonical
# --------------------------------------------------------------------------

def test_the_same_call_has_the_same_key_whatever_the_argument_order():
    a = mr.call_key("F", {"text": "x", "system_instructions": "y"})
    b = mr.call_key("F", {"system_instructions": "y", "text": "x"})
    assert a == b and len(a) == 64


@pytest.mark.parametrize("other", [
    ("G", {"text": "x"}),
    ("F", {"text": "x "}),
    ("F", {"text": "x", "extra": None}),
    ("F", {"txt": "x"}),
    ("F", {"text": ["x"]}),
])
def test_a_different_function_or_argument_is_a_different_key(other):
    assert mr.call_key(*other) != mr.call_key("F", {"text": "x"})


def test_a_number_and_its_text_are_different_keys():
    assert mr.call_key("F", {"n": 1}) != mr.call_key("F", {"n": "1"})
    assert mr.call_key("F", {"n": 1.0}) != mr.call_key("F", {"n": 1})


def test_an_image_is_keyed_by_its_content_and_never_held():
    from baml_py import Image
    one = mr.canonical(Image.from_base64("image/png", "QUJD"))
    assert one == mr.canonical(Image.from_base64("image/png", "QUJD"))
    assert one != mr.canonical(Image.from_base64("image/png", "QUJE"))
    assert one != mr.canonical(Image.from_base64("image/jpeg", "QUJD"))
    assert set(one) == {"$image"} and "QUJD" not in json.dumps(one)
    url = mr.canonical(Image.from_url("https://example.invalid/a.png"))
    assert set(url) == {"$image_url"} and "example" not in json.dumps(url)


def test_bytes_models_dataclasses_and_enums_are_canonical():
    from doc_tools.plugins.models import BaseSection

    class Colour(enum.Enum):
        RED = "red"

    @dataclasses.dataclass
    class Point:
        x: int

    section = BaseSection(title="t", level=1, page_start=1, content="c")
    assert mr.canonical(section) == {"content": "c", "level": 1, "node_id": "",
                                     "page_start": 1, "title": "t"}
    assert mr.canonical(Point(2)) == {"x": 2}
    assert mr.canonical(Colour.RED) == "red"
    assert mr.canonical((1, [2])) == [1, [2]]
    assert mr.canonical(b"ab") == mr.canonical(bytearray(b"ab")) != mr.canonical(b"ac")
    assert "ab" not in json.dumps(mr.canonical(b"ab"))


def test_a_type_with_no_stable_form_is_refused_not_given_its_repr():
    with pytest.raises(ReplayError, match="stable call key from a object"):
        mr.call_key("F", {"x": object()})
    with pytest.raises(ReplayError, match="mapping key must be text"):
        mr.canonical({1: "a"})


def test_argument_digests_name_each_argument_and_show_no_value():
    digests = mr.argument_digests({"text": "secret words", "n": 1})
    assert sorted(digests) == ["n", "text"]
    assert all(len(d) == 12 for d in digests.values())
    assert digests["text"] == mr.argument_digests({"text": "secret words"})["text"]
    assert digests["text"] != mr.argument_digests({"text": "secret word"})["text"]


# --------------------------------------------------------------------------
# The recording and its file
# --------------------------------------------------------------------------

def test_a_recording_round_trips_through_its_file(tmp_path):
    rec = Recording()
    rec.add("F", {"text": "a"}, response="one")
    rec.add("F", {"text": "a"}, response="two")
    rec.add("G", {"text": "b"}, error="TimeoutError: slow")
    path = tmp_path / "rec.json"
    rec.save(path)
    assert path.read_bytes().endswith(b"}\n") and b"\r" not in path.read_bytes()
    again = Recording.load(path)
    assert again.calls == rec.calls
    assert [c.response for c in again.calls] == ["one", "two", None]
    assert again.calls[2].error == "TimeoutError: slow"


def test_a_recording_file_holds_no_argument_value(tmp_path):
    rec = Recording()
    rec.add("F", {"text": "the document words"}, response="r")
    path = tmp_path / "rec.json"
    rec.save(path)
    assert "the document words" not in path.read_text()


def test_a_recorded_call_carries_exactly_one_of_response_and_error():
    with pytest.raises(ReplayError, match="exactly one"):
        Recording().add("F", {}, response="r", error="e")
    with pytest.raises(ReplayError, match="exactly one"):
        Recording().add("F", {})


GOOD = {"key": "a" * 64, "function": "F", "arguments": {"text": "0" * 12}, "response": "r"}


@pytest.mark.parametrize("data, message", [
    ([], "must be a mapping"),
    ({"version": 1, "calls": [], "extra": 1}, "unknown field 'extra'"),
    ({"version": 2, "calls": []}, "version must be 1, got 2"),
    ({"calls": []}, "version must be 1, got None"),
    ({"version": True, "calls": []}, "version must be 1"),
    ({"version": 1, "calls": {}}, "'calls' must be a list"),
    ({"version": 1}, "'calls' must be a list"),
    ({"version": 1, "calls": ["x"]}, "call 1: a call must be a mapping"),
    ({"version": 1, "calls": [GOOD, {**GOOD, "note": 1}]}, "call 2: unknown field 'note'"),
    ({"version": 1, "calls": [{**GOOD, "key": "A" * 64}]}, "'key' must be 64 lowercase hex"),
    ({"version": 1, "calls": [{**GOOD, "key": "a" * 65}]}, "'key' must be 64 lowercase hex"),
    ({"version": 1, "calls": [{**GOOD, "key": "a" * 63}]}, "'key' must be 64 lowercase hex"),
    ({"version": 1, "calls": [{**GOOD, "key": 5}]}, "'key' must be 64 lowercase hex"),
    ({"version": 1, "calls": [{**GOOD, "function": ""}]}, "'function' must be a non-empty text"),
    ({"version": 1, "calls": [{**GOOD, "function": 3}]}, "'function' must be a non-empty text"),
    ({"version": 1, "calls": [{**GOOD, "arguments": []}]}, "'arguments' must map"),
    ({"version": 1, "calls": [{**GOOD, "arguments": {"text": "the words"}}]},
     "'arguments' must map"),
    ({"version": 1, "calls": [{**GOOD, "arguments": {"text": "0" * 13}}]}, "'arguments' must map"),
    ({"version": 1, "calls": [{**GOOD, "error": "e"}]}, "exactly one of 'response' and 'error'"),
    ({"version": 1, "calls": [{k: v for k, v in GOOD.items() if k != "response"}]},
     "exactly one of 'response' and 'error'"),
    ({"version": 1, "calls": [{**GOOD, "response": None}]}, "'response' must be text"),
    ({"version": 1, "calls": [{**{k: v for k, v in GOOD.items() if k != "response"},
                               "error": 4}]}, "'error' must be text"),
])
def test_a_malformed_recording_is_refused(data, message):
    with pytest.raises(RecordingFormatError, match=message):
        Recording.from_json(data)


def test_a_well_formed_recording_loads():
    rec = Recording.from_json({"version": 1, "calls": [GOOD]})
    assert rec.calls[0].function == "F" and rec.calls[0].response == "r"


def test_a_file_that_is_not_json_is_refused_by_name(tmp_path):
    path = tmp_path / "broken.json"
    path.write_bytes(b"{not json")
    with pytest.raises(RecordingFormatError, match="broken.json: not readable as JSON"):
        Recording.load(path)
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(RecordingFormatError, match="not readable as JSON"):
        Recording.load(path)


# --------------------------------------------------------------------------
# ReplayClient
# --------------------------------------------------------------------------

def test_replay_parses_the_recorded_text_and_never_calls_the_model():
    real = FakeReal()
    client = ReplayClient(recording_of(("Extract", {"text": "a", "system_instructions": "s"},
                                        "recorded")), real=real)
    assert client.Extract(text="a", system_instructions="s") == {"parsed": "recorded"}
    assert real.model_calls == []
    assert real.parse.seen == [("recorded", {})]
    assert client.calls == [("Extract", mr.call_key(
        "Extract", {"text": "a", "system_instructions": "s"}))]
    assert client.misses == [] and client.unused() == []


def test_a_positional_argument_finds_the_same_recording_as_a_named_one():
    real = FakeReal()
    client = ReplayClient(recording_of(("Extract", {"text": "a", "system_instructions": "s"},
                                        "recorded")), real=real)
    assert client.Extract("a", "s") == {"parsed": "recorded"}


def test_only_the_type_builder_option_reaches_the_parser_and_none_is_in_the_key():
    real = FakeReal()
    rec = recording_of(("Extract", {"text": "a"}, "recorded"))
    client = ReplayClient(rec, real=real)
    builder = object()
    client.Extract(text="a", baml_options={"tb": builder, "collector": mr.ReplayCollector(),
                                           "client_registry": object(), "tags": {"k": "v"}})
    assert real.parse.seen == [("recorded", {"tb": builder})]


def test_the_same_call_twice_is_served_in_recorded_order_then_misses():
    real = FakeReal()
    rec = recording_of(("Extract", {"text": "a"}, "first"), ("Extract", {"text": "a"}, "second"))
    client = ReplayClient(rec, real=real)
    assert client.Extract(text="a") == {"parsed": "first"}
    assert len(client.unused()) == 1 and client.unused()[0].response == "second"
    assert client.Extract(text="a") == {"parsed": "second"}
    with pytest.raises(ReplayMiss, match=r"more often than it was recorded .*\(2 recorded\)"):
        client.Extract(text="a")
    assert len(client.misses) == 1 and len(client.calls) == 3
    assert real.model_calls == []


def test_a_miss_names_the_argument_that_changed_and_shows_no_value():
    real = FakeReal()
    rec = recording_of(("Extract", {"text": "a", "system_instructions": "s"}, "r"),
                       ("Extract", {"text": "zz", "system_instructions": "other"}, "r"))
    client = ReplayClient(rec, real=real)
    with pytest.raises(ReplayMiss) as exc:
        client.Extract(text="CHANGED WORDS", system_instructions="s")
    assert str(exc.value).endswith("these differ: text")
    assert "CHANGED WORDS" not in str(exc.value)
    assert client.misses == [str(exc.value)]
    assert real.model_calls == [] and real.parse.seen == []


def test_a_miss_for_a_function_never_recorded_says_so():
    client = ReplayClient(recording_of(("Extract", {"text": "a"}, "r")), real=FakeReal())
    with pytest.raises(ReplayMiss, match="holds no call of Other"):
        client.Other(text="a")


def test_a_recorded_failure_is_raised_again():
    rec = Recording()
    rec.add("Extract", {"text": "a"}, error="TimeoutError: slow")
    real = FakeReal()
    client = ReplayClient(rec, real=real)
    with pytest.raises(ReplayedModelError, match="TimeoutError: slow"):
        client.Extract(text="a")
    assert client.misses == [] and client.unused() == [] and real.parse.seen == []


@pytest.mark.parametrize("name", list(mr.NOT_REPLAYABLE) + ["_private"])
def test_streaming_and_raw_access_is_refused(name):
    client = ReplayClient(Recording(), real=FakeReal())
    with pytest.raises(ReplayError, match="not a model function"):
        getattr(client, name)


@pytest.mark.parametrize("make", [
    lambda: ReplayClient(Recording(), real=FakeReal()),
    lambda: mr.RecordingClient(FakeReal(), Recording(), collector_factory=lambda: None),
])
def test_a_dunder_name_is_an_attribute_error_so_the_client_can_be_inspected(make):
    client = make()
    assert not hasattr(client, "__wrapped__")
    with pytest.raises(AttributeError):
        client.__wrapped__


def test_an_unknown_function_is_an_attribute_error_as_on_the_real_client():
    client = ReplayClient(Recording(), real=FakeReal())
    with pytest.raises(AttributeError, match="no function 'Missing'"):
        client.Missing
    with pytest.raises(AttributeError, match="no function 'not_callable'"):
        client.not_callable


def test_a_wrong_argument_name_is_a_type_error_naming_the_function():
    client = ReplayClient(Recording(), real=FakeReal())
    with pytest.raises(TypeError, match="^Extract: "):
        client.Extract(txt="a")
    assert client.calls == []


def test_options_that_are_not_a_mapping_are_refused():
    client = ReplayClient(Recording(), real=FakeReal())
    with pytest.raises(ReplayError, match="baml_options must be a mapping"):
        client.Extract(text="a", baml_options=[1])


# --------------------------------------------------------------------------
# RecordingClient
# --------------------------------------------------------------------------

def test_recording_passes_the_call_on_and_keeps_the_raw_text():
    real = FakeReal(answer="the raw text")
    rec = Recording()
    client = RecordingClient(real, rec, collector_factory=FakeCollector)
    assert client.Extract("a", system_instructions="s") == {"parsed": "the raw text"}
    assert len(real.model_calls) == 1 and real.model_calls[0][1:3] == ("a", "s")
    assert [(c.function, c.response, c.error) for c in rec.calls] == [
        ("Extract", "the raw text", None)]
    assert rec.calls[0].key == mr.call_key("Extract", {"text": "a", "system_instructions": "s"})


def test_what_was_recorded_replays():
    real = FakeReal(answer="the raw text")
    rec = Recording()
    RecordingClient(real, rec, collector_factory=FakeCollector).Extract(text="a")
    fresh = FakeReal()
    assert ReplayClient(rec, real=fresh).Extract(text="a") == {"parsed": "the raw text"}
    assert fresh.model_calls == []


@pytest.mark.parametrize("theirs", ["none", "one", "list"])
def test_recording_keeps_the_callers_own_collector(theirs):
    real = FakeReal()
    own = FakeCollector()
    given = {"none": {}, "one": {"collector": own}, "list": {"collector": [own]}}[theirs]
    options = {"tags": {"k": "v"}, **given}
    RecordingClient(real, Recording(), collector_factory=FakeCollector).Extract(
        text="a", baml_options=options)
    passed = real.model_calls[0][3]
    assert passed["tags"] == {"k": "v"}
    if theirs == "none":
        assert isinstance(passed["collector"], FakeCollector)
    else:
        assert passed["collector"][0] is own and len(passed["collector"]) == 2
        assert own.last.raw_llm_response == "raw answer"
    assert options == {"tags": {"k": "v"}, **given}, "the caller's options are not changed"


def test_a_failed_call_is_recorded_and_still_raises():
    real = FakeReal(fail=TimeoutError("slow"))
    rec = Recording()
    with pytest.raises(TimeoutError, match="slow"):
        RecordingClient(real, rec, collector_factory=FakeCollector).Extract(text="a")
    assert [(c.response, c.error) for c in rec.calls] == [(None, "TimeoutError: slow")]


def test_a_call_whose_raw_text_was_not_captured_is_not_recorded():
    real = FakeReal(capture=False)
    rec = Recording()
    with pytest.raises(ReplayError, match="raw response text was not captured"):
        RecordingClient(real, rec, collector_factory=FakeCollector).Extract(text="a")
    assert rec.calls == []


def test_recording_refuses_streaming_too():
    with pytest.raises(ReplayError, match="not a model function"):
        RecordingClient(FakeReal(), Recording()).stream


# --------------------------------------------------------------------------
# The real generated client: offline parsing, and the patch point
# --------------------------------------------------------------------------

def compliance_recording(content="Section words.", response=RESPONSE):
    from doc_tools.plugins.compliance import CompliancePlugin
    prompt = CompliancePlugin("compliance")._get_dynamic_prompt(
        prompt_name="compliance_instructions",
        fallback_file="prompts/compliance_instructions.md")
    return recording_of(("ExtractComplianceRules",
                         {"text": content, "system_instructions": prompt}, response))


def augment(content="Section words."):
    from doc_tools.plugins.compliance import CompliancePlugin
    from doc_tools.plugins.models import BaseSection
    section = BaseSection(title="Synthetic", level=1, page_start=1, content=content)
    return lambda: CompliancePlugin("compliance").augment(section)


@pytest.fixture(autouse=True)
def file_prompts(monkeypatch):
    monkeypatch.setenv("PROMPT_SOURCE", "file")


def test_replaying_swaps_the_client_and_puts_it_back_even_on_an_error():
    from doc_tools.baml_client import sync_client
    original = sync_client.b
    with mr.replaying(Recording()) as client:
        assert sync_client.b is client
    assert sync_client.b is original
    with pytest.raises(RuntimeError):
        with mr.replaying(Recording()):
            raise RuntimeError("boom")
    assert sync_client.b is original


def test_the_real_parser_makes_the_typed_object_from_recorded_text():
    from doc_tools.baml_client.types import ComplianceAugmentation
    rec = recording_of(("ExtractComplianceRules", {"text": "t", "system_instructions": "s"},
                        RESPONSE))
    with mr.replaying(rec) as client:
        out = client.ExtractComplianceRules(text="t", system_instructions="s")
    assert isinstance(out, ComplianceAugmentation)
    assert out.rules[0].model_dump() == RULE


def test_the_compliance_plugin_runs_against_a_recording():
    leg = mr.run_leg(compliance_recording(), augment())
    assert leg.misses == () and leg.unused == ()
    assert [name for name, _ in leg.calls] == ["ExtractComplianceRules"]
    assert leg.output["domain_augmentation"]["rules"] == [RULE]


def test_a_miss_the_plugin_swallows_is_still_reported():
    # compliance catches every exception and invents a rule. The output alone
    # would look like an extraction; the leg must still say it missed.
    leg = mr.run_leg(compliance_recording(), augment("Different words."))
    assert leg.output["domain_augmentation"]["rules"][0]["rule_type"] == "Error"
    assert len(leg.misses) == 1 and leg.misses[0].endswith("these differ: text")
    assert len(leg.unused) == 1


# --------------------------------------------------------------------------
# compare_legs
# --------------------------------------------------------------------------

def test_the_same_code_on_both_legs_is_unchanged():
    result = mr.compare_legs(compliance_recording(), augment(), augment())
    assert result.unchanged and result.same_output and result.same_calls
    assert result.differences() == []


def test_new_code_that_changes_the_output_is_reported_by_path_only():
    def new():
        node = augment()()
        node.domain_augmentation.rules[0].target_metric = "CHANGED VALUE"
        return node

    result = mr.compare_legs(compliance_recording(), augment(), new)
    assert result.same_calls and not result.same_output and not result.unchanged
    assert result.differences() == [
        "output differs at $.domain_augmentation.rules[0].target_metric"]
    assert "CHANGED VALUE" not in " ".join(result.differences())


def test_new_code_that_sends_different_text_is_a_miss_not_a_clean_run():
    result = mr.compare_legs(compliance_recording(), augment(), augment("Different words."))
    assert not result.unchanged and not result.same_calls
    found = result.differences()
    assert found[0].startswith("new code: ExtractComplianceRules was called with arguments")
    assert "new code never made a recorded call of ExtractComplianceRules" in found
    assert any(line.startswith("output differs at $.base_extraction.content") for line in found)


def test_new_code_that_makes_no_call_is_reported():
    result = mr.compare_legs(compliance_recording(), augment(), lambda: None)
    assert not result.unchanged
    assert "calls made: 1 by old code, 0 by new code, or in a different order" in (
        result.differences())


def test_new_code_that_swallows_a_miss_but_returns_the_same_output_is_not_unchanged():
    real = FakeReal()
    rec = recording_of(("Extract", {"text": "a"}, "r"))

    def old():
        from doc_tools.baml_client import sync_client
        sync_client.b.Extract(text="a")
        return "same"

    def new():
        from doc_tools.baml_client import sync_client
        sync_client.b.Extract(text="a")
        try:
            sync_client.b.Extract(text="a")
        except Exception:
            pass
        return "same"

    result = mr.compare_legs(rec, old, new, real=real)
    assert result.same_output and not result.same_calls and not result.unchanged
    assert real.model_calls == []


def test_new_code_that_skips_a_call_but_returns_the_same_output_is_not_unchanged():
    real = FakeReal()
    rec = recording_of(("Extract", {"text": "a"}, "r"))

    def old():
        from doc_tools.baml_client import sync_client
        sync_client.b.Extract(text="a")
        return "same"

    result = mr.compare_legs(rec, old, lambda: "same", real=real)
    assert result.same_output and not result.new.misses
    assert not result.same_calls and not result.unchanged
    assert result.differences() == [
        "calls made: 1 by old code, 0 by new code, or in a different order",
        "new code never made a recorded call of Extract"]


def test_a_recording_the_old_code_misses_is_refused():
    with pytest.raises(RecordingMismatch, match=r"old code made 1 call\(s\) the recording "
                                                r"does not hold"):
        mr.compare_legs(compliance_recording("Stale words."), augment(), augment())


def test_a_recording_with_calls_the_old_code_never_makes_is_refused():
    rec = compliance_recording()
    rec.add("ExtractComplianceRules", {"text": "never sent", "system_instructions": "s"},
            response=RESPONSE)
    with pytest.raises(RecordingMismatch, match=r"holds 1 call\(s\) the old code never made; "
                                                r"first: ExtractComplianceRules"):
        mr.compare_legs(rec, augment(), augment())


@pytest.mark.parametrize("old, new", [
    ({"n": 1}, {"n": 1.0}),
    ({"n": True}, {"n": 1}),
    ([1, 2], [1.0, 2.0]),
])
def test_outputs_python_calls_equal_but_of_another_type_are_a_change(old, new):
    assert old == new                      # the trap: ``==`` sees no difference
    def leg(output):
        return mr.Leg(output=output, calls=(), misses=(), unused=())
    result = mr.Comparison(old=leg(old), new=leg(new))
    assert not result.same_output
    assert not result.unchanged
    assert result.differences()
    assert all(line.startswith("output differs at $") for line in result.differences())


@pytest.mark.parametrize("old, new, expected", [
    ({"a": 1}, {"a": 1}, []),
    ({"a": 1}, {"a": 2}, ["$.a"]),
    ({"a": 1}, {"a": "1"}, ["$.a"]),
    ({"a": 1}, {"a": True}, ["$.a"]),
    ({"a": 1}, {}, ["$.a (only in old)"]),
    ({}, {"a": 1}, ["$.a (only in new)"]),
    ([1, 2], [1], ["$ (length 2 in old, 1 in new)"]),
    ([1, 2], [1, 3], ["$[1]"]),
    ({"a": [{"b": 1}]}, {"a": [{"b": 2}]}, ["$.a[0].b"]),
    ({"a": []}, {"a": {}}, ["$.a"]),
    (None, None, []),
])
def test_differing_paths(old, new, expected):
    assert mr.differing_paths(old, new) == expected


# --------------------------------------------------------------------------
# The output token count: recorded, and replayed into a stand-in collector
# --------------------------------------------------------------------------

@dataclasses.dataclass
class FakeUsage:
    output_tokens: object


@dataclasses.dataclass
class FakeLogWithUsage:
    raw_llm_response: str
    usage: FakeUsage


class TokenReal(FakeReal):
    """Answers like FakeReal, and its collector log carries a token count."""

    def __init__(self, tokens, **kwargs):
        super().__init__(**kwargs)
        self._tokens = tokens

    def Extract(self, text, system_instructions="", baml_options={}):
        self.model_calls.append(("Extract", text, system_instructions, dict(baml_options)))
        collectors = baml_options.get("collector")
        for collector in collectors if isinstance(collectors, list) else [collectors]:
            collector.last = FakeLogWithUsage(self._answer, FakeUsage(self._tokens))
        return {"parsed": self._answer}


def test_a_token_count_round_trips_and_a_recording_without_one_is_byte_unchanged(tmp_path):
    rec = Recording()
    rec.add("Extract", {"text": "a"}, response="r1", output_tokens=17)
    rec.add("Extract", {"text": "b"}, response="r2")
    rec.save(tmp_path / "rec.json")
    loaded = Recording.load(tmp_path / "rec.json")
    assert [c.output_tokens for c in loaded.calls] == [17, None]
    entries = json.loads((tmp_path / "rec.json").read_text())["calls"]
    assert entries[0]["output_tokens"] == 17
    assert "output_tokens" not in entries[1]
    assert loaded.to_json() == rec.to_json()


def _entry(**extra):
    base = {"key": "0" * 64, "function": "Extract", "arguments": {"text": "0" * 12}}
    return {"version": mr.FORMAT_VERSION, "calls": [{**base, **extra}]}


@pytest.mark.parametrize("extra, message", [
    ({"response": "r", "output_tokens": True}, "whole number"),
    ({"response": "r", "output_tokens": -1}, "whole number"),
    ({"response": "r", "output_tokens": "12"}, "whole number"),
    ({"response": "r", "output_tokens": 1.5}, "whole number"),
    ({"error": "E: x", "output_tokens": 3}, "not to an error"),
])
def test_a_bad_token_count_is_refused(extra, message):
    with pytest.raises(RecordingFormatError, match=message):
        Recording.from_json(_entry(**extra))


def test_a_token_count_of_zero_loads():
    assert Recording.from_json(_entry(response="r", output_tokens=0)).calls[0].output_tokens == 0


@pytest.mark.parametrize("bad", [True, -1, "3", 2.0])
def test_add_refuses_a_bad_token_count(bad):
    with pytest.raises(ReplayError, match="output_tokens"):
        Recording().add("Extract", {"text": "a"}, response="r", output_tokens=bad)


def test_add_refuses_a_token_count_on_an_error():
    with pytest.raises(ReplayError, match="output_tokens"):
        Recording().add("Extract", {"text": "a"}, error="E: x", output_tokens=3)


def test_recording_keeps_the_token_count_its_collector_saw():
    rec = Recording()
    RecordingClient(TokenReal(41), rec, collector_factory=FakeCollector).Extract(text="a")
    assert rec.calls[0].output_tokens == 41


@pytest.mark.parametrize("tokens", [None, "41", True, -2])
def test_recording_with_no_usable_token_count_records_none_and_does_not_raise(tokens):
    rec = Recording()
    RecordingClient(TokenReal(tokens), rec, collector_factory=FakeCollector).Extract(text="a")
    assert rec.calls[0].output_tokens is None


@pytest.mark.parametrize("shape", ["one", "list"])
def test_replay_sets_the_recorded_count_on_a_stand_in_collector(shape):
    rec = Recording()
    rec.add("Extract", {"text": "a"}, response="r", output_tokens=1900)
    collector = mr.ReplayCollector(name="vision")
    other = mr.ReplayCollector(name="theirs")
    given = collector if shape == "one" else [other, collector]
    ReplayClient(rec, real=FakeReal()).Extract(text="a", baml_options={"collector": given})
    assert collector.last.usage.output_tokens == 1900
    if shape == "list":
        assert other.last.usage.output_tokens == 1900


@pytest.mark.parametrize("shape", ["one", "beside_a_stand_in"])
def test_a_collector_built_outside_replaying_is_refused_and_nothing_is_served(shape):
    rec = Recording()
    rec.add("Extract", {"text": "a"}, response="r", output_tokens=1900)
    foreign, stand_in = FakeCollector(), mr.ReplayCollector()
    given = foreign if shape == "one" else [stand_in, foreign]
    client = ReplayClient(rec, real=FakeReal())
    with pytest.raises(ReplayError, match=r"Extract was handed a collector that is not a "
                                          r"ReplayCollector \(FakeCollector\)"):
        client.Extract(text="a", baml_options={"collector": given})
    assert foreign.last is None and stand_in.last is None
    assert len(client.unused()) == 1 and len(client.misses) == 1


def test_replay_sets_none_when_no_count_was_recorded():
    rec = recording_of(("Extract", {"text": "a"}, "r"))
    collector = mr.ReplayCollector()
    ReplayClient(rec, real=FakeReal()).Extract(text="a", baml_options={"collector": collector})
    assert collector.last is not None and collector.last.usage.output_tokens is None


def test_each_call_sets_its_own_count_in_recorded_order():
    rec = Recording()
    rec.add("Extract", {"text": "a"}, response="r1", output_tokens=10)
    rec.add("Extract", {"text": "a"}, response="r2", output_tokens=2048)
    client = ReplayClient(rec, real=FakeReal())
    seen = []
    for _ in range(2):
        collector = mr.ReplayCollector()
        client.Extract(text="a", baml_options={"collector": collector})
        seen.append(collector.last.usage.output_tokens)
    assert seen == [10, 2048]


def test_a_replayed_error_leaves_the_collector_untouched():
    rec = Recording()
    rec.add("Extract", {"text": "a"}, error="RuntimeError: down")
    collector = mr.ReplayCollector()
    with pytest.raises(ReplayedModelError):
        ReplayClient(rec, real=FakeReal()).Extract(text="a", baml_options={"collector": collector})
    assert collector.last is None


def test_the_token_count_is_not_part_of_the_key():
    with_count, without = Recording(), Recording()
    with_count.add("Extract", {"text": "a"}, response="r", output_tokens=5)
    without.add("Extract", {"text": "a"}, response="r")
    assert with_count.calls[0].key == without.calls[0].key


def test_replaying_swaps_the_collector_class_and_puts_it_back_even_on_an_error():
    assert REAL_COLLECTOR is not mr.ReplayCollector
    assert baml_py.Collector is REAL_COLLECTOR
    with pytest.raises(RuntimeError):
        with mr.replaying(Recording(), real=FakeReal()):
            from baml_py import Collector
            assert Collector is mr.ReplayCollector
            raise RuntimeError("inside")
    assert baml_py.Collector is REAL_COLLECTOR


def test_replaying_puts_the_collector_class_back_on_a_clean_exit():
    with mr.replaying(Recording(), real=FakeReal()):
        assert baml_py.Collector is mr.ReplayCollector
    assert baml_py.Collector is REAL_COLLECTOR


def test_sustainments_own_token_read_sees_the_recorded_count_on_replay():
    # The plugin builds its collector itself and reads it back itself. Replay
    # reaches that read with no patch on the plugin, so a pass that moves the
    # read keeps it under test.
    import base64
    from baml_py import Image
    from doc_tools.plugins import sustainment
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16).decode("ascii")
    images = [Image.from_base64("image/png", png)]
    arguments = {"ocr_text": "SYN-OCR", "html_table": "<table></table>",
                 "table_images": images, "system_instructions": "SYN-PROMPT"}
    rec = Recording()
    rec.add("ExtractParts", arguments, response="[]", output_tokens=sustainment.VISION_MAX_TOKENS)
    with mr.replaying(rec) as client:
        res, collector = sustainment._extract_parts_once(
            client, "SYN-OCR", "<table></table>", images, "SYN-PROMPT")
    assert res == []
    assert sustainment._vision_output_tokens(collector) == sustainment.VISION_MAX_TOKENS
    assert client.misses == [] and client.unused() == []

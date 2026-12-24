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
import contextlib
import hashlib
import json
import os
import re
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


def _check_element_chunks(case, keys=ELEMENT_KEYS):
    texts = []
    assert case["elements"]
    for element in case["elements"]:
        assert set(element) == keys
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


# training: two entry points, named by the input's `entry`. `process_fulltext`
# builds the course outline (one ExtractOutline call per chunk of the elements,
# or of the raw text; none when the deck marks its own sections).
# `augment_course` makes one ExtractSectionConcepts call per planned group of
# slides, retried once.

TRAINING_OUTLINE_KEYS = {"entry", "path", "env", "doc_id", "metadata", "elements",
                         "full_text", "chunks"}
TRAINING_CONCEPT_KEYS = {"entry", "env", "course_id", "sections", "texts", "chunk_ids", "calls"}
TRAINING_ELEMENT_KEYS = {"type", "text", "metadata"}
TRAINING_PROMPTS = {"process_fulltext": "prompts/core_instructions.md",
                    "augment_course": "prompts/training_section_instructions.md"}
# From the contract (section 4.6): a call holds at most this many slides.
TRAINING_MAX_SLIDES = 8


@contextlib.contextmanager
def _pinned_env(values):
    before = {name: os.environ.get(name) for name in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for name, value in before.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _training_input_keys(case):
    return TRAINING_OUTLINE_KEYS if case["entry"] == "process_fulltext" else TRAINING_CONCEPT_KEYS


def _training_prompt_file(case):
    return TRAINING_PROMPTS[case["entry"]]


def _training_max_chars(case):
    return (int(case["env"]["LLM_NUM_CTX"]) - 4000) * 3


def _training_leg(case):
    from doc_tools.passes.structural import CourseSection
    from doc_tools.plugins.training import TrainingPlugin

    def leg():
        plugin = TrainingPlugin("training")
        # The context size is read at call time and the concept calls are
        # serial only when asked: each case fixes the one and the leg the other.
        with _pinned_env(dict(case["env"], TRAINING_CONCEPT_CONCURRENCY="1")):
            if case["entry"] == "process_fulltext":
                return plugin.process_fulltext(
                    case["full_text"], case["doc_id"], case["metadata"], case["elements"])
            result = plugin.augment_course(
                {int(page): text for page, text in case["texts"].items()},
                {int(page): node_id for page, node_id in case["chunk_ids"].items()},
                [CourseSection(**section) for section in case["sections"]],
                case["course_id"])
        # The only two departures from canonical(return value), both here
        # because canonical() refuses an int key and `seconds` is wall-clock:
        # the int page keys of `nodes` and `failures` become strings, and
        # `calls[*].seconds` is dropped. Nothing else is projected.
        return {"nodes": {str(page): node for page, node in result.nodes.items()},
                "failures": {str(page): text for page, text in result.failures.items()},
                "section_notes": result.section_notes,
                "calls": [{key: value for key, value in made.items() if key != "seconds"}
                          for made in result.calls]}
    return leg


def _training_calls(case):
    prompt = _prompt_text(case)
    if case["entry"] == "process_fulltext":
        return [("ExtractOutline", {"document_text": chunk, "system_instructions": prompt})
                for chunk in case["chunks"]]
    # A call that is retried is made again at once, so its attempts are adjacent.
    return [("ExtractSectionConcepts", {"section_text": made["text"], "system_instructions": prompt})
            for made in case["calls"] for _ in range(made["attempts"])]


def _deck_marks_a_section(elements):
    """A page whose only element is a numbered Title (restated here from the
    pass's description, so the check does not run the pass)."""
    by_page = {}
    for element in elements:
        by_page.setdefault(element["metadata"]["page_number"], []).append(element)
    return any(len(page) == 1 and page[0]["type"] == "Title"
               and re.match(r"^\s*\d+(?:\.\d+)*\.?\s+\S", page[0]["text"])
               for page in by_page.values())


def _training_check_input(case):
    if case["entry"] == "process_fulltext":
        _training_check_outline_input(case)
    else:
        _training_check_concept_input(case)


def _training_check_outline_input(case):
    assert set(case["env"]) == {"LLM_NUM_CTX"} and case["env"]["LLM_NUM_CTX"].isdigit()
    assert isinstance(case["doc_id"], str) and case["doc_id"].strip()
    assert case["metadata"] is None or (isinstance(case["metadata"], dict) and case["metadata"])
    assert isinstance(case["full_text"], str) and case["full_text"].strip()
    assert case["path"] in {"deck", "elements", "raw_text"}
    if case["path"] == "raw_text":
        assert case["elements"] is None
        assert case["chunks"] and all(isinstance(c, str) and c.strip() for c in case["chunks"])
        _training_check_raw_chunks(case)
        return
    # Plain element types only: Title, NarrativeText and ListItem reach the
    # chunk as their own text, unchanged (convert_element_to_markdown turns
    # only a Table or an Image into something else).
    for element in case["elements"]:
        assert set(element) == TRAINING_ELEMENT_KEYS
        assert element["type"] in {"Title", "NarrativeText", "ListItem"}
        assert isinstance(element["text"], str) and element["text"].strip()
        assert set(element["metadata"]) == {"page_number"}
        assert type(element["metadata"]["page_number"]) is int
    if case["path"] == "deck":
        assert _deck_marks_a_section(case["elements"])
        assert case["chunks"] == []
        assert case["full_text"] == "\n\n".join(e["text"] for e in case["elements"])
        return
    assert not _deck_marks_a_section(case["elements"]), "the deck would answer without a call"
    assert case["chunks"] and all(isinstance(c, str) and c.strip() for c in case["chunks"])
    _check_element_chunks(case, TRAINING_ELEMENT_KEYS)


def _training_check_raw_chunks(case):
    # Raw text: one call if it fits. Else overlapping slices from the start to
    # the end, unless max_chars is at most the 1000-character overlap: then the
    # chunker's next start is not past the first, and it stops after ONE slice.
    full, chunks, limit = case["full_text"], case["chunks"], _training_max_chars(case)
    if len(full) <= limit:
        assert chunks == [full]
    elif limit <= 1000:
        assert chunks == [full[:limit]]
    else:
        _maintenance_check_raw_chunks(case)


def _training_check_concept_input(case):
    assert case["env"] == {}
    assert isinstance(case["course_id"], str) and case["course_id"].strip()
    texts, chunk_ids = case["texts"], case["chunk_ids"]
    assert texts and set(chunk_ids) == set(texts) and all(key.isdigit() for key in texts)
    assert all(isinstance(t, str) and t.strip() and "\n\n" not in t for t in texts.values())
    assert all(isinstance(i, str) and i.strip() for i in chunk_ids.values())
    # Flat outlines only: then the section a page belongs to is the one whose
    # page range holds it, and a call's markers are checked without the planner.
    sections = case["sections"]
    assert sections
    for section in sections:
        assert set(section) == {"title", "level", "start_page", "end_page", "subsections"}
        assert section["subsections"] == []
    titles = [section["title"] for section in sections]
    assert len(set(titles)) == len(titles)

    def section_of(page):
        held = [s for s in sections if s["start_page"] <= page <= s["end_page"]]
        assert len(held) == 1, "every page is in exactly one section"
        return held[0]["title"]

    pages = []
    for made in case["calls"]:
        assert set(made) == {"pages", "text", "attempts"} and made["attempts"] in (1, 2)
        assert 0 < len(made["pages"]) <= TRAINING_MAX_SLIDES
        pages.extend(made["pages"])
        # The text is a section marker whenever the section changes, then each
        # slide's marker and its own text, blocks joined by a blank line.
        blocks, at, previous = made["text"].split("\n\n"), 0, None
        for page in made["pages"]:
            if section_of(page) != previous:
                previous = section_of(page)
                assert blocks[at] == f"=== Section: {previous} ==="
                at += 1
            assert blocks[at] == f"=== Slide {page} ===\n{texts[str(page)]}"
            at += 1
        assert at == len(blocks)
    # Every slide once, in page order, in groups of consecutive pages.
    assert pages == sorted(int(page) for page in texts)


def _training_bases(case):
    if case["entry"] == "process_fulltext":
        return [{"title": "Course Outline", "level": 0, "page_start": 0, "content": "",
                 "node_id": case["doc_id"]}]
    return [{"title": f"Page {page}", "level": 1, "page_start": page,
             "content": case["texts"][str(page)], "node_id": case["chunk_ids"][str(page)]}
            for page in sorted(int(page) for page in case["texts"])]


def _training_nodes(expected):
    # augment_course: the `nodes` values in page order (the keys are text).
    if isinstance(expected, dict):
        return [expected["nodes"][page] for page in sorted(expected["nodes"], key=int)]
    return expected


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
    "training": {"cases": ("outline_deck_marked", "outline_elements_packed",
                           "outline_elements_at_the_limit", "outline_elements_one_oversize",
                           "outline_one_pack_of_two_raises", "outline_raw_one_call",
                           "outline_raw_at_the_limit", "outline_raw_at_the_limit_call_raises",
                           "outline_raw_chunked",
                           "outline_raw_chunk_loop_breaks_on_overlap", "outline_call_raises",
                           "concepts_clean", "concepts_missing_page_retried",
                           "concepts_call_raises", "concepts_reply_names_a_foreign_slide"),
                 "input_keys": _training_input_keys,
                 "leg": _training_leg, "calls": _training_calls,
                 "check_input": _training_check_input, "bases": _training_bases,
                 "nodes": _training_nodes,
                 "answer_to_error": None, "merge": None,
                 "prompt": _training_prompt_file, "parse": None},
}

ALL = [(plugin, name) for plugin in sorted(PLUGINS) for name in PLUGINS[plugin]["cases"]]


def _having(name):
    """The plugins that carry the case ``name``: manufacturing carries only
    the cases 7f's own manufacturing cases do not cover."""
    return [plugin for plugin in sorted(PLUGINS) if name in PLUGINS[plugin]["cases"]]

# Named, not found by reading the files: a case whose run RAISES holds a
# raises.json in place of an expected.json. (`incomplete_recording` also holds
# one, but what it holds is the error compare_legs raises on a short recording.)
RAISING = [("training", "outline_one_pack_of_two_raises"), ("training", "outline_call_raises"),
           ("training", "outline_raw_at_the_limit_call_raises")]
REPLAYED = [(plugin, name) for plugin, name in ALL
            if name != "incomplete_recording" and (plugin, name) not in RAISING]
# Named, not found by reading the recordings: a fault that removes the error
# must fail a test, not drop the case from it.
ERROR_CASES = [("compliance", "recorded_error"), ("maintenance", "recorded_error"),
               ("maintenance", "raw_text_chunked_one_error")]
EMPTY_OUTPUT = [("maintenance", "raw_text_call_fails"), ("training", "concepts_call_raises")]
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


def _nodes(plugin, expected):
    """The list of nodes an expected output holds (the output itself, unless
    the plugin returns something that holds them, as training's concepts do)."""
    return PLUGINS[plugin].get("nodes", lambda value: value)(expected)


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
    last = ("raises.json" if name == "incomplete_recording" or (plugin, name) in RAISING
            else "expected.json")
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
    keys = PLUGINS[plugin]["input_keys"]
    assert set(case) == COMMON_INPUT_KEYS | (keys(case) if callable(keys) else keys)
    assert case["schema"] == "model-replay-case/1"
    assert (case["plugin"], case["case"]) == (plugin, name)
    assert isinstance(case["says"], str) and case["says"].strip()
    PLUGINS[plugin]["check_input"](case)


@pytest.mark.parametrize("plugin,name", ALL)
def test_the_prompt_the_recording_was_keyed_on_is_the_prompt_file_today(plugin, name):
    case = _input(plugin, name)
    wanted = PLUGINS[plugin]["prompt"]
    assert case["prompt"]["file"] == (wanted(case) if callable(wanted) else wanted)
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
    expected = _nodes(plugin, _expected(plugin, name))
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


@pytest.mark.parametrize("plugin,name", RAISING)
def test_a_case_that_raises_raises_what_its_raises_json_says(plugin, name):
    case = _input(plugin, name)
    recording = _recording(plugin, name)
    want = json.loads((_dir(plugin, name) / "raises.json").read_text(encoding="utf-8"))
    assert set(want) == {"error", "message"}
    # Twice, so that the leg compared with itself is the same error and the
    # same calls. Each run uses every recorded call once and no other.
    for _ in range(2):
        with mr.replaying(recording) as client:
            with pytest.raises(Exception) as raised:
                PLUGINS[plugin]["leg"](case)()
        assert type(raised.value).__name__ == want["error"]
        assert str(raised.value) == want["message"]
        assert client.misses == [] and client.unused() == []
        assert client.calls == [(call.function, call.key) for call in recording.calls]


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


# --------------------------------------------------------------------------
# training
# --------------------------------------------------------------------------

TRAINING_OUTLINE = [name for name in PLUGINS["training"]["cases"] if name.startswith("outline_")]
TRAINING_CONCEPTS = [name for name in PLUGINS["training"]["cases"] if name.startswith("concepts_")]
TRAINING_RAW = ["outline_raw_one_call", "outline_raw_at_the_limit", "outline_raw_chunked",
                "outline_raw_chunk_loop_breaks_on_overlap"]


@pytest.mark.parametrize("name", PLUGINS["training"]["cases"])
def test_training_a_case_runs_the_entry_its_name_gives(name):
    entry = "process_fulltext" if name.startswith("outline_") else "augment_course"
    assert _input("training", name)["entry"] == entry


@pytest.mark.parametrize("name", TRAINING_CONCEPTS)
def test_training_concepts_expected_has_text_page_keys_and_no_seconds(name):
    # The two departures from canonical(return value), written in the README.
    expected = _expected("training", name)
    assert set(expected) == {"nodes", "failures", "section_notes", "calls"}
    assert all(key.isdigit() for key in list(expected["nodes"]) + list(expected["failures"]))
    assert all(set(made) == {"pages", "attempts", "ok"} for made in expected["calls"])


def test_training_deck_marked_makes_no_call_and_its_sections_are_the_decks():
    from doc_tools.passes.structural import outline
    case = _input("training", "outline_deck_marked")
    assert _recording("training", "outline_deck_marked").calls == []
    augmentation = _expected("training", "outline_deck_marked")[0]["domain_augmentation"]
    assert augmentation["outline_source"] == "deck"
    assert augmentation["sections"] == [s.model_dump() for s in outline(case["elements"])]


@pytest.mark.parametrize("name", ["outline_elements_packed", "outline_elements_at_the_limit",
                                  "outline_elements_one_oversize", "outline_one_pack_of_two_raises"])
def test_training_the_deck_pass_refuses_the_elements_so_the_model_is_asked(name):
    from doc_tools.passes.structural import OutlineBuildError, outline
    with pytest.raises(OutlineBuildError):
        outline(_input("training", name)["elements"])
    assert _input("training", name)["path"] == "elements"
    assert len(_recording("training", name).calls) == 2


def test_training_elements_chunk_at_the_limit_splits_at_max_chars_and_joins_under_it():
    # The packer adds an element while len(chunk) + len(element) < max_chars,
    # and does not count the two-character join.
    case = _input("training", "outline_elements_at_the_limit")
    limit = _training_max_chars(case)
    first, body, second, rest = (element["text"] for element in case["elements"])
    assert len(first + "\n\n" + body) + len(second) == limit
    assert len(second) + len(rest) == limit - 1
    assert case["chunks"] == [first + "\n\n" + body, second + "\n\n" + rest]
    assert len(case["chunks"][1]) == limit + 1


def test_training_one_oversize_element_is_sent_whole_in_a_chunk_of_its_own():
    case = _input("training", "outline_elements_one_oversize")
    limit = _training_max_chars(case)
    short, big = (element["text"] for element in case["elements"])
    assert len(short) < limit < len(big)
    assert case["chunks"] == [short, big]
    assert _recording("training", "outline_elements_one_oversize").calls[1].key == mr.call_key(
        "ExtractOutline", {"document_text": big, "system_instructions": _prompt_text(case)})


def test_training_a_failed_chunk_is_named_by_its_place_and_no_partial_outline_comes_back():
    recording = _recording("training", "outline_one_pack_of_two_raises")
    assert [bool(call.error) for call in recording.calls] == [False, True]
    assert "chunk 2/2" in json.loads((_dir("training", "outline_one_pack_of_two_raises")
                                      / "raises.json").read_text(encoding="utf-8"))["message"]
    every = _recording("training", "outline_call_raises")
    assert len(every.calls) == 3 and all(call.error for call in every.calls)


@pytest.mark.parametrize("name", TRAINING_RAW)
def test_training_the_raw_text_outline_is_empty_whatever_the_model_said(name):
    # Current behaviour, pinned as it is: with no elements there is no Title to
    # anchor an entry to a page, so every entry the model names is dropped and
    # the outline is empty. The reply is still parsed (a reply that does not
    # parse fails the chunk), and the calls are still made.
    case = _input("training", name)
    assert case["elements"] is None
    said = [json.loads(call.response)["sections"] for call in _recording("training", name).calls]
    assert all(said)
    augmentation = _expected("training", name)[0]["domain_augmentation"]
    assert augmentation["sections"] == [] and augmentation["outline_source"] == "llm"


def test_training_raw_text_that_fits_is_one_call_on_the_whole_text():
    case = _input("training", "outline_raw_one_call")
    assert len(case["full_text"]) < _training_max_chars(case)
    assert case["chunks"] == [case["full_text"]]


def test_training_raw_text_at_the_limit_fits_in_one_call():
    case = _input("training", "outline_raw_at_the_limit")
    assert len(case["full_text"]) == _training_max_chars(case)
    assert case["chunks"] == [case["full_text"]]


def test_training_raw_text_at_the_limit_is_told_from_a_one_chunk_split_only_by_its_failure():
    # On success the raw limit cannot be seen: at exactly max_chars a one-chunk
    # split sends the same single call on the same text, and the outline is
    # empty either way. A failure tells the two paths apart, because
    # build_outline names them differently: the fits path's error is "outline
    # extraction failed: ...", a chunk's is "1 outline chunk(s) failed: chunk
    # 1/1: ...". This case is the at-the-limit text with its one call raising,
    # so its raises.json decides `<=` against `<` (rev-a's T6 on #306).
    ok = _input("training", "outline_raw_at_the_limit")
    case = _input("training", "outline_raw_at_the_limit_call_raises")
    assert case["full_text"] == ok["full_text"] and case["env"] == ok["env"]
    assert len(case["full_text"]) == _training_max_chars(case)
    assert case["chunks"] == [case["full_text"]]
    recording = _recording("training", "outline_raw_at_the_limit_call_raises")
    assert len(recording.calls) == 1 and recording.calls[0].error
    raised = json.loads((_dir("training", "outline_raw_at_the_limit_call_raises")
                         / "raises.json").read_text(encoding="utf-8"))
    assert raised["error"] == "OutlineBuildError"
    assert raised["message"].startswith("outline extraction failed: ")
    assert "chunk" not in raised["message"]


def test_training_raw_chunked_overlaps_and_its_last_chunk_lies_wholly_inside_the_one_before():
    # max_chars 2400, overlap max(1000, 240): the chunks start at 0, 1400 and
    # 2800. The text is 3300 long, so the second chunk already reaches the end;
    # the loop goes on (2800 < 3300) and emits its tail as a third chunk. That
    # chunk adds nothing the second did not send, and costs a call.
    case = _input("training", "outline_raw_chunked")
    full, chunks = case["full_text"], case["chunks"]
    assert _training_max_chars(case) == 2400 and len(full) == 3300
    assert [full.find(chunk, at) for chunk, at in zip(chunks, (0, 1, 1401))] == [0, 1400, 2800]
    assert chunks[1] == full[1400:]
    assert chunks[2] == full[2800:] and chunks[1].endswith(chunks[2])


def test_training_raw_chunker_that_cannot_advance_stops_after_one_chunk_and_drops_the_rest():
    # max_chars 900 is under the 1000-character overlap, so the next start is
    # not past the first and the loop breaks after ONE chunk. The text from
    # character 900 on is NEVER SENT to the model, and no error says so: the
    # outline is built from the first 900 characters alone. This is today's
    # behaviour, recorded as it is, not as it should be.
    case = _input("training", "outline_raw_chunk_loop_breaks_on_overlap")
    limit = _training_max_chars(case)
    assert limit == 900 and limit < 1000 <= max(1000, limit // 10)
    assert len(case["full_text"]) > limit
    assert case["chunks"] == [case["full_text"][:limit]]
    recording = _recording("training", "outline_raw_chunk_loop_breaks_on_overlap")
    assert len(recording.calls) == 1
    assert recording.calls[0].key == mr.call_key(
        "ExtractOutline", {"document_text": case["full_text"][:limit],
                           "system_instructions": _prompt_text(case)})


def test_training_concepts_clean_plans_three_calls_and_answers_each_once():
    case = _input("training", "concepts_clean")
    recording, expected = _recording("training", "concepts_clean"), _expected("training", "concepts_clean")
    assert [made["pages"] for made in case["calls"]] == [[1, 2], list(range(3, 11)), [11]]
    assert [call.error for call in recording.calls] == [None] * 3
    assert all(_strictly_json(call.response) for call in recording.calls)
    assert sorted(expected["nodes"], key=int) == [str(page) for page in range(1, 12)]
    assert expected["failures"] == {}
    assert [made["attempts"] for made in expected["calls"]] == [1, 1, 1]
    assert all(made["ok"] for made in expected["calls"])
    # One note per section, each from the call that held its marker.
    assert sorted(expected["section_notes"]) == [f"{case['course_id']}_s{i}" for i in range(4)]
    said = [note for call in recording.calls for note in json.loads(call.response)["sections"]]
    assert [note["section"] for note in said] == [s["title"] for s in case["sections"]]


def test_training_concepts_missing_page_is_retried_and_the_second_reply_is_the_one_used():
    case = _input("training", "concepts_missing_page_retried")
    recording = _recording("training", "concepts_missing_page_retried")
    expected = _expected("training", "concepts_missing_page_retried")
    first, second = recording.calls
    assert first.key == second.key and first.error is None and second.error is None
    assert case["calls"][0]["attempts"] == 2
    assert [s["slide"] for s in json.loads(first.response)["slides"]] == [1, 3]
    assert [s["slide"] for s in json.loads(second.response)["slides"]] == [1, 2, 3]
    assert expected["calls"] == [{"pages": [1, 2, 3], "attempts": 2, "ok": True}]
    assert expected["failures"] == {} and sorted(expected["nodes"]) == ["1", "2", "3"]
    # Served in recorded order: the complete reply first would end the call at
    # the first attempt, and the incomplete one second would be the one kept.
    swapped = mr.Recording([second, first])
    leg = mr.run_leg(swapped, PLUGINS["training"]["leg"](case))
    assert leg.misses == () and len(leg.unused) == 1
    assert mr.differing_paths(expected, leg.output) != []


def test_training_concepts_call_that_raises_twice_fails_every_page_and_raises_nothing():
    case = _input("training", "concepts_call_raises")
    recording = _recording("training", "concepts_call_raises")
    expected = _expected("training", "concepts_call_raises")
    assert len(recording.calls) == 2 and all(call.error for call in recording.calls)
    assert recording.calls[0].key == recording.calls[1].key
    assert sorted(expected["failures"]) == sorted(case["texts"])
    assert expected["nodes"] == {} and expected["section_notes"] == {}
    assert expected["calls"] == [{"pages": [1, 2, 3], "attempts": 2, "ok": False}]


def test_training_concepts_a_slide_the_call_did_not_ask_for_is_ignored():
    case = _input("training", "concepts_reply_names_a_foreign_slide")
    recording = _recording("training", "concepts_reply_names_a_foreign_slide")
    expected = _expected("training", "concepts_reply_names_a_foreign_slide")
    asked = case["calls"][0]["pages"]
    said = [s["slide"] for s in json.loads(recording.calls[0].response)["slides"]]
    assert set(said) - set(asked) == {7} and set(asked) <= set(said)
    assert sorted(expected["nodes"], key=int) == [str(page) for page in asked]
    assert expected["failures"] == {}
    assert expected["calls"] == [{"pages": asked, "attempts": 1, "ok": True}]

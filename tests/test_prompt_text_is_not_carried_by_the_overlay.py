"""ADR-0175: proprietary prompt text goes through PROMPT_SOURCE, not the repo
and not the overlay spec.

The record cannot be tested for "proprietary": nothing in the tree says which
wording is. What it decides, and what these tests pin, is the SEPARATION:

* the overlay spec (MANUFACTURING_OVERLAY_SPEC) is a field registry, not a
  prompt store: text placed anywhere in it but a field's own `description`
  reaches nothing, and no part of it reaches the system instructions;
* the two environment variables stay in their two modules: only
  plugins/base.py reads PROMPT_SOURCE / LANGFUSE_PROMPT_LABEL, and only the
  overlay module reads MANUFACTURING_OVERLAY_SPEC;
* a committed prompt is complete text: no conditional block, and no
  placeholder beyond the two id-format patterns it already takes, so nothing
  can be spliced into a committed prompt by configuration.

The PROMPT_SOURCE route itself (file default, langfuse opt-in, fallback) is
tests/test_prompt_source.py's. The drift check that walks prompts/*.md
(ADR-0172) is not touched here.
"""
import ast
import json
import re
from pathlib import Path

import pytest

from doc_tools.plugins import manufacturing_overlay as ov

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "doc_tools"
PROMPTS = ROOT / "prompts"

# Invented marker strings: if one turns up where it must not, the spec carried it.
IN_THE_SPEC = "MARKER-0175-SPEC-LEVEL-TEXT"
IN_A_FIELD = "MARKER-0175-FIELD-LEVEL-TEXT"
DESCRIPTION = "MARKER-0175-FIELD-DESCRIPTION"

FIELD = {"name": "marker_field", "kind": "scalar", "description": DESCRIPTION}
# Every name a pass's instructions could plausibly be filed under.
TEXT_KEYS = ("prompt", "prompts", "instructions", "system_instructions", "text", "template")


def _spec(with_text: bool) -> dict:
    field = dict(FIELD)
    spec = {"fields": [field]}
    if with_text:
        field.update({k: IN_A_FIELD for k in TEXT_KEYS})
        spec.update({k: IN_THE_SPEC for k in TEXT_KEYS})
    return spec


def _load(tmp_path, monkeypatch, spec, name="overlay.json"):
    path = tmp_path / name
    path.write_text(json.dumps(spec), encoding="utf-8")
    monkeypatch.setenv("MANUFACTURING_OVERLAY_SPEC", str(path))
    return ov.load_proprietary_overlay()


def test_the_overlay_spec_carries_fields_and_nothing_else(tmp_path, monkeypatch):
    with_text = _load(tmp_path, monkeypatch, _spec(True), "with.json")
    without = _load(tmp_path, monkeypatch, _spec(False), "without.json")

    # The field's own description is the one text the spec does carry: it is
    # the BAML @description of that field, injected through the TypeBuilder.
    assert [f.description for f in with_text] == [DESCRIPTION]
    assert with_text == without
    for marker in (IN_THE_SPEC, IN_A_FIELD):
        assert marker not in repr(with_text)


def test_no_part_of_the_overlay_spec_reaches_the_system_instructions(tmp_path, monkeypatch):
    from doc_tools.baml_client import sync_client
    from doc_tools.plugins.manufacturing import ManufacturingPlugin

    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("PROMPT_SOURCE", "file")
    sent, injected = [], []

    class _B:
        def ExtractWorkInstructions(self, *, text, system_instructions, baml_options):
            sent.append(system_instructions)
            return {"steps": []}

    real_inject = ov.inject_proprietary_properties

    def inject(tb, fields):
        injected.append(list(fields))
        return real_inject(tb, fields)

    monkeypatch.setattr(sync_client, "b", _B())
    monkeypatch.setattr(ov, "inject_proprietary_properties", inject)
    elements = [{"type": "NarrativeText", "text": "Fit the guard before the wheel is started."}]

    def run(spec):
        if spec is None:
            monkeypatch.delenv("MANUFACTURING_OVERLAY_SPEC", raising=False)
        else:
            _load(tmp_path, monkeypatch, spec, f"run{len(sent)}.json")
        ManufacturingPlugin("manufacturing").execute_global_pass(elements, 10_000, object())
        return sent[-1], injected[-1]

    bare_prompt, bare_fields = run(None)
    prompt, fields = run(_spec(True))

    # Not vacuous: the spec WAS loaded, and its field reached the schema route.
    assert FIELD["name"] not in [f.name for f in bare_fields]
    assert FIELD["name"] in [f.name for f in fields]
    # ...and the instructions are the committed prompt, unchanged by it.
    assert prompt == bare_prompt
    for marker in (IN_THE_SPEC, IN_A_FIELD, DESCRIPTION):
        assert marker not in prompt


def _reads(module_source: str, name: str) -> int:
    """How many times a module names the environment variable ``name`` as a
    string constant (os.getenv / os.environ / a constant, all the same here)."""
    return sum(isinstance(node, ast.Constant) and node.value == name
               for node in ast.walk(ast.parse(module_source)))


@pytest.mark.parametrize("variable,owner", [
    ("PROMPT_SOURCE", "plugins/base.py"),
    ("LANGFUSE_PROMPT_LABEL", "plugins/base.py"),
    ("MANUFACTURING_OVERLAY_SPEC", "plugins/manufacturing_overlay.py"),
])
def test_each_route_variable_is_read_in_one_module_only(variable, owner):
    # Code only: docstrings and comments may name the variable anywhere. A
    # second reader would be a second route, the very thing the ADR separates.
    readers = sorted(str(path.relative_to(PACKAGE)) for path in PACKAGE.rglob("*.py")
                     if "baml_client" not in path.parts
                     and _reads(path.read_text(encoding="utf-8"), variable))
    assert readers == [owner]


def test_the_reader_census_counts_a_constant_and_not_a_comment():
    assert _reads('import os\nx = os.getenv("PROMPT_SOURCE")\n', "PROMPT_SOURCE") == 1
    assert _reads('# PROMPT_SOURCE\nx = 1\n', "PROMPT_SOURCE") == 0
    assert _reads('x = "PROMPT_SOURCE is described here"\n', "PROMPT_SOURCE") == 0


# The only placeholders a committed prompt takes: the id-format patterns, which
# come from config (doc_tools/config.py) and are regexes, not wording.
PLACEHOLDERS = {"procedure_id_format", "step_id_format"}
CONDITIONAL = re.compile(r"\{%|\{\{\s*[#/^]")
PLACEHOLDER = re.compile(r"\{\{\s*([^}]*?)\s*\}\}")


def test_a_committed_prompt_is_complete_text():
    prompts = sorted(PROMPTS.glob("*.md"))
    assert len(prompts) >= 10, "the census found too few prompts to mean anything"
    found = {}
    for path in prompts:
        text = path.read_text(encoding="utf-8")
        assert not CONDITIONAL.search(text), f"{path.name}: a conditional block"
        found[path.name] = set(PLACEHOLDER.findall(text))
    extra = {name: sorted(names - PLACEHOLDERS) for name, names in found.items()
             if names - PLACEHOLDERS}
    assert extra == {}
    # Not vacuous: the two that take the patterns are seen to take them.
    assert found["manufacturing_instructions.md"] == PLACEHOLDERS
    assert found["maintenance_instructions.md"] == PLACEHOLDERS


def test_the_prompt_census_sees_both_forms():
    assert CONDITIONAL.search("{% if overlay %}x{% endif %}")
    assert CONDITIONAL.search("{{#if overlay}}x{{/if}}")
    assert not CONDITIONAL.search("{{ step_id_format }}")
    assert PLACEHOLDER.findall("a {{ step_id_format }} b {{extra}}") == ["step_id_format", "extra"]

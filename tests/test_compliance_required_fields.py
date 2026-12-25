"""A required field in the BAML class makes the parser drop an item, and with a
fenced block followed by a sentence that empties the whole list. The class is
optional on those fields and the plugin drops incomplete items itself."""
import logging

import pytest

from doc_tools.baml_client import sync_client
from doc_tools.plugins.compliance import CompliancePlugin
from doc_tools.plugins.models import BaseSection

FIELDS = ("manual_reference", "rule_type", "rule_description")


def _item(n, omit=None):
    d = {
        "manual_reference": f"REF-{n}",
        "rule_type": "Safety",
        "applicable_hazard_class": "1.1D",
        "target_metric": "Max 5 Units",
        "rule_description": f"Synthetic rule number {n}.",
    }
    if omit:
        del d[omit]
    return d


def _raw(items):
    import json
    body = json.dumps({"rules": items}, indent=2)
    return f"```json\n{body}\n```\nThat is every rule I found in the section."


def _parse(raw):
    return sync_client.b.parse.ExtractComplianceRules(raw)


def _run_plugin(monkeypatch, raw):
    parsed = _parse(raw)
    monkeypatch.setattr(sync_client.b, "ExtractComplianceRules", lambda **kw: parsed)
    monkeypatch.setattr(CompliancePlugin, "_get_dynamic_prompt", lambda self, **kw: "x")
    section = BaseSection(title="Synthetic", level=1, page_start=1, content="synthetic text")
    node = CompliancePlugin(domain_type="compliance").augment(section)
    return node.domain_augmentation.rules


def test_parser_keeps_both_items_with_trailing_sentence():
    res = _parse(_raw([_item(1), _item(2, omit="rule_description")]))
    assert len(res.rules) == 2
    assert res.rules[0].rule_description is not None
    assert res.rules[1].rule_description is None


def test_plugin_keeps_only_the_complete_rule_and_warns_once(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING):
        rules = _run_plugin(monkeypatch, _raw([_item(1), _item(2, omit="rule_description")]))
    assert [r.manual_reference for r in rules] == ["REF-1"]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "1 of 2" in warnings[0].getMessage()


@pytest.mark.parametrize("field", FIELDS)
def test_each_required_field_drops_its_item(monkeypatch, field):
    rules = _run_plugin(monkeypatch, _raw([_item(1, omit=field), _item(2)]))
    assert [r.manual_reference for r in rules] == ["REF-2"]


def test_all_complete_yields_every_rule_without_warning(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING):
        rules = _run_plugin(monkeypatch, _raw([_item(1), _item(2), _item(3)]))
    assert [r.manual_reference for r in rules] == ["REF-1", "REF-2", "REF-3"]
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


# ---- the BAML source and the generated client stay in step (rev-a C8) -------

def _baml_source():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    return (root / "baml_src" / "compliance.baml").read_text(encoding="utf-8")


@pytest.mark.parametrize("field", FIELDS)
def test_the_required_fields_are_optional_in_the_baml_source(field):
    import re
    assert re.search(rf"^\s*{field}\s+string\?\s", _baml_source(), re.M), (
        f"{field} is required again in baml_src/compliance.baml: the parser will "
        f"drop a rule missing it, and with a trailing sentence empty the list")


def test_the_generated_client_was_built_from_this_baml_source():
    from doc_tools.baml_client.inlinedbaml import _file_map
    assert _file_map["compliance.baml"] == _baml_source(), (
        "doc_tools/baml_client is stale against baml_src/compliance.baml: "
        "run baml-cli generate")

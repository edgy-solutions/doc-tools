"""The manufacturing plugin's model calls, proven unchanged by replay.

``tests/fixtures/manufacturing_passes/<case>.expected.json`` was generated
from the plugin as it stood BEFORE its model call moved to the dispatcher (the
commit is recorded in each file) and is never regenerated for the move. Each
case runs the plugin now, against the same hand-written recording, and must
return the same output, make the same calls in the same order with the same
call keys, miss the same calls, and print the same lines.

Everything is offline and synthetic. See ``cases.py`` for the cases.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures" / "manufacturing_passes"
ROOT = Path(__file__).parent.parent

_spec = importlib.util.spec_from_file_location("mfg_cases", FIXTURES / "cases.py")
cases = importlib.util.module_from_spec(_spec)
sys.modules["mfg_cases"] = cases
_spec.loader.exec_module(cases)


@pytest.fixture(autouse=True)
def _at_root(monkeypatch):
    monkeypatch.chdir(ROOT)   # the prompt path is relative


def _expected(case):
    data = json.loads((FIXTURES / f"{case.name}.expected.json").read_text(encoding="utf-8"))
    data.pop("generated_from_commit")
    data.pop("case")
    data.pop("describe")
    return data


@pytest.mark.parametrize("case", cases.CASES, ids=lambda c: c.name)
def test_the_plugin_returns_what_the_old_code_returned(case):
    now = cases.run_case(case)
    want = _expected(case)
    assert now["calls"] == want["calls"], "calls or their order or their keys changed"
    assert now["misses"] == want["misses"]
    assert now["unused"] == want["unused"]
    assert now["printed"] == want["printed"]
    assert now["output"] == want["output"]


def test_every_case_has_an_expected_file_and_each_names_a_commit():
    names = {c.name for c in cases.CASES}
    files = {p.name.removesuffix(".expected.json") for p in FIXTURES.glob("*.expected.json")}
    assert names == files
    for name in names:
        sha = json.loads((FIXTURES / f"{name}.expected.json").read_text())["generated_from_commit"]
        assert len(sha) == 40


def test_the_cases_reach_the_paths_they_are_named_for():
    """A case that stopped reaching its path would pass against a stale file."""
    def run(name):
        return cases.run_case(next(c for c in cases.CASES if c.name == name))
    c2, c3, c4 = (run("c2_elements_chunks_one_recorded_error"),
                  run("c3_elements_chunk_never_recorded"), run("c4_raw_text_fits"))
    assert len(c2["calls"]) == 3 and c2["misses"] == []
    assert len(c3["calls"]) == 3 and len(c3["misses"]) == 1
    assert any("falling back to raw text" in line for line in c4["printed"])
    assert len(run("c5_raw_text_too_large_one_chunk_fails")["calls"]) == 3
    assert run("c6_raw_text_fits_call_fails")["output"] == []
    assert run("c7_no_elements")["calls"] == []
    assert run("c8_assessment_merge")["output"][0]["domain_augmentation"]["assessment"] == {
        "proprietary_score": 0.9, "outsourceable": True}
    c9 = run("c9_enum_fields")["output"][0]["domain_augmentation"]["steps"]
    assert [s["hazard_class"] for s in c9] == ["1.3C", None]
    assert [s["process_category"] for s in c9] == ["Critical Safety Hold", "Inspection"]

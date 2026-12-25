"""Synthetic cases for the manufacturing plugin's model calls, and how to run one.

Shared by ``regenerate.py`` (which writes ``<case>.expected.json`` from the plugin
as it is NOW) and ``tests/test_manufacturing_passes_replay.py`` (which runs the
plugin again and compares to the file). All text is invented. The model is never
reached: every call goes through ``model_replay`` against a hand-written
recording, parsed by the generated client's real offline parser.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
from dataclasses import dataclass, field
from typing import Callable

from doc_tools.utils import model_replay as mr
from doc_tools.utils.model_replay import Recording

DOC_ID = "toy-doc-1"
PROMPT_NAME = "manufacturing_instructions"
PROMPT_FILE = "prompts/manufacturing_instructions.md"
ID_FORMAT = r"^\d{4}$"
STEP_FORMAT = r"^\d+(?:\.\d+)*$"
#: max_chars = (LLM_NUM_CTX - 4000) * 3
SMALL_CTX = "4100"    # max_chars 300: every 160-character element is its own chunk
LARGE_CTX = "5000"    # max_chars 3000, overlap 1000: step 2000


def step(step_id="1.1", **over):
    base = {
        "procedure_id": "1000", "step_id": step_id,
        "instruction_text": f"Wipe the toy housing with a lint-free cloth ({step_id}).",
        "action_verb": "Wipe", "tooling": ["Cloth Gripper"], "consumables": ["Solvent Q"],
        "hazard_class": None, "required_cert": None, "standard_ref": None,
        "is_value_added": False, "is_safety_critical": False,
        "process_category": "Transformation", "justification": "Cleaning only.",
        "estimated_duration_minutes": None,
        "military_and_industry_standards": [], "internal_part_numbers": [],
        "material_and_hardware_slang": [], "figure_references": [],
    }
    base.update(over)
    return base


def response(steps, score=0.2, outsourceable=False):
    return "```json\n" + json.dumps({
        "steps": steps,
        "assessment": {"proprietary_score": score, "outsourceable": outsourceable},
    }) + "\n```"


def element(text):
    return {"type": "NarrativeText", "text": text}


def para(tag, n=160):
    """A synthetic paragraph of exactly ``n`` characters."""
    text = f"{tag}: seat the toy flange, then tighten the four widget screws in a cross pattern. "
    return (text * (n // len(text) + 1))[:n]


def big_text(n):
    unit = "Toy step: seat the flange and tighten the widget screws. "
    return (unit * (n // len(unit) + 1))[:n]


@dataclass
class Case:
    name: str
    describe: str
    elements: list
    full_text: str
    ctx: str
    recording: Callable[[str], Recording]    # prompt -> recording
    #: the prompt lookup raises on its first call only (reaches the raw-text path)
    prompt_fails_once: bool = False


def _rec(prompt, items):
    """items: (chunk text, response text | None, error text | None)"""
    rec = Recording()
    for text, resp, err in items:
        kw = {"response": resp} if err is None else {"error": err}
        rec.add("ExtractWorkInstructions",
                {"text": text, "system_instructions": prompt}, **kw)
    return rec


P1, P2, P3 = para("Alpha"), para("Beta"), para("Gamma")
FALL = big_text(4500)
SLICES = [FALL[0:3000], FALL[2000:5000], FALL[4000:7000]]
FITS = big_text(900)

CASES = [
    Case("c1_elements_one_chunk_two_steps",
         "one chunk, a response with two steps", [element(P1)], P1, "8192",
         lambda pr: _rec(pr, [(P1, response([step("1.1"), step("1.2", action_verb="Seat")]), None)])),
    Case("c2_elements_chunks_one_recorded_error",
         "three chunks, the second a recorded error: dropped, rest merge",
         [element(P1), element(P2), element(P3)], P1 + P2 + P3, SMALL_CTX,
         lambda pr: _rec(pr, [(P1, response([step("1.1")]), None),
                              (P2, None, "TimeoutError: synthetic outage"),
                              (P3, response([step("3.1")]), None)])),
    Case("c3_elements_chunk_never_recorded",
         "three chunks, the second has no recording: a miss, dropped",
         [element(P1), element(P2), element(P3)], P1 + P2 + P3, SMALL_CTX,
         lambda pr: _rec(pr, [(P1, response([step("1.1")]), None),
                              (P3, response([step("3.1")]), None)])),
    Case("c4_raw_text_fits",
         "global pass raises once (prompt lookup), the document fits: one call on full_text",
         [element(P1)], FITS, "8192",
         lambda pr: _rec(pr, [(FITS, response([step("2.1")], 0.5, True), None)]),
         prompt_fails_once=True),
    Case("c5_raw_text_too_large_one_chunk_fails",
         "raw-text fallback, three overlapping chunks, the second fails",
         [element(P1)], FALL, LARGE_CTX,
         lambda pr: _rec(pr, [(SLICES[0], response([step("1.1")]), None),
                              (SLICES[1], None, "TimeoutError: synthetic outage"),
                              (SLICES[2], response([step("4.1")]), None)]),
         prompt_fails_once=True),
    Case("c6_raw_text_fits_call_fails",
         "raw-text fallback, document fits, the call fails: the outer handler returns []",
         [element(P1)], FITS, "8192",
         lambda pr: _rec(pr, [(FITS, None, "TimeoutError: synthetic outage")]),
         prompt_fails_once=True),
    Case("c7_no_elements", "elements empty: [] and no call", [], FITS, "8192",
         lambda pr: Recording()),
    Case("c8_assessment_merge",
         "three chunks: max score, any outsourceable",
         [element(P1), element(P2), element(P3)], P1 + P2 + P3, SMALL_CTX,
         lambda pr: _rec(pr, [(P1, response([step("1.1")], 0.4, False), None),
                              (P2, response([step("2.1")], 0.9, True), None),
                              (P3, response([step("3.1")], 0.6, False), None)])),
    Case("c9_enum_fields",
         "enum-typed fields from the type builder's values (hazard, cert, category)",
         [element(P1)], P1, "8192",
         lambda pr: _rec(pr, [(P1, response([
             step("1.1", hazard_class="1.3C", required_cert="Safety Officer",
                  process_category="Critical Safety Hold", is_safety_critical=True,
                  estimated_duration_minutes=15, standard_ref="TOY-STD-1",
                  figure_references=["3"]),
             step("1.2", hazard_class=None, required_cert="Journeyman",
                  process_category="Inspection")]), None)])),
]


def run_case(case: Case) -> dict:
    """Run the plugin on one case under replay. Returns plain JSON data.

    Env and the prompt lookup are patched by hand and restored. The working
    directory must be the repository root (the prompt path is relative).
    """
    from doc_tools.plugins.manufacturing import ManufacturingPlugin

    saved_env = {k: os.environ.get(k) for k in ("LLM_NUM_CTX", "PROMPT_SOURCE",
                                                "MANUFACTURING_OVERLAY_SPEC")}
    real_lookup = ManufacturingPlugin._get_dynamic_prompt
    try:
        os.environ["LLM_NUM_CTX"] = case.ctx
        os.environ["PROMPT_SOURCE"] = "file"
        os.environ.pop("MANUFACTURING_OVERLAY_SPEC", None)
        plugin = ManufacturingPlugin("manufacturing")
        prompt = real_lookup(plugin, prompt_name=PROMPT_NAME, fallback_file=PROMPT_FILE,
                             procedure_id_format=ID_FORMAT, step_id_format=STEP_FORMAT)
        if case.prompt_fails_once:
            calls = {"n": 0}

            def lookup(self, *a, **kw):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise RuntimeError("synthetic prompt lookup failure")
                return real_lookup(self, *a, **kw)
            ManufacturingPlugin._get_dynamic_prompt = lookup
        out = io.StringIO()
        with mr.replaying(case.recording(prompt)) as client, contextlib.redirect_stdout(out):
            result = plugin.process_fulltext(case.full_text, DOC_ID,
                                             elements=list(case.elements))
        return {
            "output": mr.canonical(result),
            "calls": [list(c) for c in client.calls],
            "misses": list(client.misses),
            "unused": len(client.unused()),
            "printed": out.getvalue().splitlines(),
        }
    finally:
        ManufacturingPlugin._get_dynamic_prompt = real_lookup
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

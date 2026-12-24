"""Golden: the Cypher statements the training plugin emits, pinned as they are.

WHAT THIS PINS. For each case under tests/fixtures/graph_statements/training/,
``TrainingPlugin.to_graph_queries`` and ``TrainingPlugin.execute_pass2_rollup``
are run on nodes rebuilt from input.json, and everything they emit (query text,
params, order, count) must equal statements.json. It is a refactor guard, not a
behaviour test: it records the output of the code AS IT IS, quirks included.

A PR that moves the graph-write code (the write-split) must leave every
statements.json byte-identical. A diff in those files is not part of that PR.

Query text is compared whitespace-normalized (``" ".join(q.split())``), because
moving an f-string to another module changes only its indentation. Params are
compared as they are.

Labels. The plugin is handed ``config`` by the graph asset
(doc_tools/assets/semantic_assets.py:1380) and training is not relabelled there,
so it gets the labels of the component that parses its drops:
``graph_node_label="WorkInstruction"``, ``graph_child_label="Page"``
(doc_tools/definitions.py:27-28; the training sensor targets that component's job,
definitions.py:130-137). The Course/Slide overlay (utils/graph_overlay.py:25) is
added ON TOP of those labels when semantic_assets.py writes the baseline nodes
(``SET n:Course``; ``MERGE (child:Page:Slide:...)``), so a live course node
carries both WorkInstruction and Course, and these statements' MATCHes find it.
tests/test_training_workbench_golden.py uses Document/Slide, a test convenience
that is not what runs.
"""
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from doc_tools.plugins.models import BaseSection, DocumentNode
from doc_tools.plugins.training import (
    OutlineAugmentation, SlideAugmentation, TrainingPlugin)
from doc_tools.utils.concept_identity import concept_node_id

ROOT = Path(__file__).parent / "fixtures" / "graph_statements" / "training"
CASES = ["course_outline_and_slides", "slides_only_no_outline", "no_nodes"]

INPUT_KEYS = {"schema", "plugin", "case", "says", "domain_type", "config",
              "doc_id", "image_prefix", "nodes"}
STATEMENT_KEYS = {"to_graph_queries", "execute_pass2_rollup"}
NODE_KEYS = {"base_extraction", "augmentation"}
META_KEYS = {"business_unit", "version", "current_delivery_method", "duration_hours",
             "audience", "level_of_material", "engineering_discipline"}


def norm(q):
    return " ".join(q.split())


def _load(name, fname):
    return json.loads((ROOT / name / fname).read_text(encoding="ascii"))


def build_nodes(case):
    nodes = []
    for n in case["nodes"]:
        aug = dict(n["augmentation"])
        kind = aug.pop("kind")
        if kind == "outline":
            model = OutlineAugmentation(**aug)
        elif kind == "slide":
            model = SlideAugmentation(**aug)
        else:
            model = None
        nodes.append(DocumentNode(base_extraction=BaseSection(**n["base_extraction"]),
                                  domain_augmentation=model))
    return nodes


class _Client:
    def __init__(self):
        self.calls = []

    def execute_query(self, query, params=None):
        self.calls.append({"query": query, "params": params})


def run_raw(case):
    """Both methods, query text untouched."""
    plugin = TrainingPlugin(domain_type=case["domain_type"])
    config = SimpleNamespace(**case["config"])
    cypher, sparql = plugin.to_graph_queries(
        build_nodes(case), config, doc_id=case["doc_id"], image_prefix=case["image_prefix"])
    client = _Client()
    plugin.execute_pass2_rollup(client, case["doc_id"], config)
    return {"to_graph_queries": {"cypher": cypher, "sparql": sparql},
            "execute_pass2_rollup": client.calls}


def normalize(raw):
    def q(items):
        return [{"query": norm(i["query"]), "params": i["params"]} for i in items]
    return {"to_graph_queries": {"cypher": q(raw["to_graph_queries"]["cypher"]),
                                 "sparql": list(raw["to_graph_queries"]["sparql"])},
            "execute_pass2_rollup": q(raw["execute_pass2_rollup"])}


def _cypher(name):
    return _load(name, "statements.json")["to_graph_queries"]["cypher"]


def _find(items, needle):
    return [i for i in items if needle in i["query"]]


# ---------------------------------------------------------------- (a) the golden

@pytest.mark.parametrize("name", CASES)
def test_the_emitted_statements_equal_the_golden(name):
    got = normalize(run_raw(_load(name, "input.json")))
    want = _load(name, "statements.json")
    assert got == want


# ------------------------------------------------------------ (b) input checks

@pytest.mark.parametrize("name", CASES)
def test_every_file_is_lf_ascii_json_in_the_one_layout(name):
    assert sorted(p.name for p in (ROOT / name).iterdir()) == ["input.json", "statements.json"]
    for path in sorted((ROOT / name).iterdir()):
        raw = path.read_bytes()
        assert b"\r" not in raw and raw.endswith(b"\n"), path.name
        text = raw.decode("ascii")
        data = json.loads(text)
        assert text == json.dumps(data, indent=2, sort_keys=True) + "\n", path.name


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)


@pytest.mark.parametrize("name", CASES)
def test_the_input_has_exactly_its_keys_and_plain_ascii_text(name):
    case = _load(name, "input.json")
    assert set(case) == INPUT_KEYS
    assert case["schema"] == "graph-statements-case/1"
    assert (case["plugin"], case["case"]) == ("training", name)
    assert isinstance(case["says"], str) and case["says"].strip()
    assert case["domain_type"] == "training"
    assert case["config"] == {"graph_node_label": "WorkInstruction",
                              "graph_child_label": "Page"}
    for n in case["nodes"]:
        assert set(n) == NODE_KEYS
        assert set(n["base_extraction"]) == {"title", "level", "page_start", "content", "node_id"}
        assert n["augmentation"]["kind"] in ("outline", "slide", None)
    for s in _strings(case):
        assert s.isascii() and s.isprintable(), s
    assert set(_load(name, "statements.json")) == STATEMENT_KEYS


def test_the_outline_input_fills_all_seven_metadata_keys():
    case = _load("course_outline_and_slides", "input.json")
    outline = [n for n in case["nodes"]
               if n["augmentation"]["kind"] == "outline"]
    assert len(outline) == 1
    assert set(outline[0]["augmentation"]["metadata"]) == META_KEYS
    assert outline[0]["augmentation"]["outline_source"] == "deck"


# ------------------------------------------------- (c) each case shows its name

def test_course_case_writes_the_outline_first_and_one_alias_for_the_duplicated_pair():
    cy = _cypher("course_outline_and_slides")
    assert "SET c.business_unit" in cy[0]["query"]
    assert "UNWIND $sections" in cy[1]["query"]
    aliases = _find(cy, "MERGE (a)-[r:ALIAS_OF]->(b)")
    assert len(aliases) == 1
    p = aliases[0]["params"]
    assert p["from_id"] == concept_node_id("TRAINING", "Torque Control")
    assert p["to_id"] == concept_node_id("TRAINING", "Bolt Tension")
    # the alias merges sit after every TEACHES merge, the ALIAS_OF prune is last
    last_teaches = max(i for i, q in enumerate(cy) if "MERGE (s)-[t:TEACHES]->(c)" in q["query"])
    assert cy.index(aliases[0]) > last_teaches
    prune = cy[-1]
    assert "DELETE r" in prune["query"] and prune["params"]["keep"] == [[p["from_id"], p["to_id"]]]


def test_course_case_outline_rows_carry_derived_ids_and_notes_where_given():
    case = _load("course_outline_and_slides", "input.json")
    rows = _cypher("course_outline_and_slides")[1]["params"]["sections"]
    cid = case["doc_id"]
    assert [r["id"] for r in rows] == [
        f"{cid}_s0", f"{cid}_s1", f"{cid}_s1_s0", f"{cid}_s1_s1", f"{cid}_s2"]
    by = {r["id"]: r for r in rows}
    assert by[f"{cid}_s0"]["summary"] and by[f"{cid}_s0"]["objectives"]
    assert by[f"{cid}_s1_s1"]["summary"] is None and by[f"{cid}_s1_s1"]["objectives"]
    for sid in (f"{cid}_s1", f"{cid}_s1_s0", f"{cid}_s2"):
        assert by[sid]["summary"] is None and by[sid]["objectives"] == []


def test_course_case_empty_concepts_slide_prunes_to_an_empty_keep():
    cy = _cypher("course_outline_and_slides")
    prunes = {q["params"]["section_id"]: q["params"]["keep"]
              for q in _find(cy, "DELETE t")}
    assert prunes["course-1_p3"] == []
    assert len(prunes["course-1_p1"]) == 2
    assert not [q for q in cy if q["params"].get("section_id") == "course-1_p3"
                and "MERGE (s)-[t:TEACHES]" in q["query"]]


def test_course_case_the_fallback_section_id_appears():
    cy = _cypher("course_outline_and_slides")
    assert [q for q in cy if q["params"].get("section_id") == "section_5_Pump Care"]


def test_course_case_the_none_node_contributes_nothing():
    case = _load("course_outline_and_slides", "input.json")
    nones = [n for n in case["nodes"] if n["augmentation"]["kind"] is None]
    assert len(nones) == 1
    needle = nones[0]["base_extraction"]["title"]
    ids = {nones[0]["base_extraction"]["node_id"], f"section_{nones[0]['base_extraction']['page_start']}_{needle}"}
    for q in _cypher("course_outline_and_slides"):
        assert q["params"].get("section_id") not in ids
        assert q["params"].get("title") != needle


def test_course_case_figures_use_the_fig_prefix_and_the_image_prefix():
    cy = _cypher("course_outline_and_slides")
    figs = _find(cy, "REFERENCES_FIGURE")
    assert len(figs) == 1
    assert '"fig_" + fig_ref' in figs[0]["query"]
    assert figs[0]["params"]["figures"] and figs[0]["params"]["image_prefix"]


def test_slides_only_case_has_no_outline_statement_and_one_alias_kept():
    cy = _cypher("slides_only_no_outline")
    assert not _find(cy, "SET c.business_unit")
    assert not _find(cy, "UNWIND $sections")
    assert len(_find(cy, "TEACHES")) >= 2
    assert "DELETE r" in cy[-1]["query"]
    assert cy[-1]["params"]["keep"] == [[concept_node_id("TRAINING", "Gate Valve"),
                                         concept_node_id("TRAINING", "Sluice Valve")]]


def test_no_nodes_case_emits_only_the_alias_prune_and_the_rollup_is_three_statements():
    want = _load("no_nodes", "statements.json")
    cy = want["to_graph_queries"]["cypher"]
    assert len(cy) == 1 and "ALIAS_OF" in cy[0]["query"] and cy[0]["params"]["keep"] == []
    assert want["to_graph_queries"]["sparql"] == []
    for name in CASES:
        roll = _load(name, "statements.json")["execute_pass2_rollup"]
        assert len(roll) == 3
        assert "avg(t.salience)" in roll[1]["query"]
        assert "HAS_SLIDE" in roll[0]["query"]


# ------------------------------------------- (d) normalization is the only gap

@pytest.mark.parametrize("name", CASES)
def test_whitespace_normalization_is_the_only_departure_from_the_raw_output(name):
    raw = run_raw(_load(name, "input.json"))
    want = _load(name, "statements.json")
    raws = raw["to_graph_queries"]["cypher"] + raw["execute_pass2_rollup"]
    wants = want["to_graph_queries"]["cypher"] + want["execute_pass2_rollup"]
    assert len(raws) == len(wants)
    for r, w in zip(raws, wants):
        assert r["params"] == w["params"]                  # params are not touched
        assert r["query"].split() == w["query"].split()    # same tokens, same order
        assert w["query"] == norm(w["query"])              # stored form is normalized
        # no quoted literal holds a whitespace run that normalization would alter
        for lit in re.findall(r"\"[^\"]*\"|'[^']*'", r["query"]):
            assert norm(lit) == lit

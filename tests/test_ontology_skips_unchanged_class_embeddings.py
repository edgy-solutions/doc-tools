"""An ontology class whose content has not changed must not be re-embedded.

THE COST. `sync_ontology_to_weaviate` embedded every declared class on every
re-drive -- one LiteLLM /embeddings call per class, in series. The 2026-12-07
dispatch puts the pool at 1,082 classes (their figure; nothing here measures
it), every one of them re-embedded to store a vector identical to the one
already in Weaviate.

WHAT THE SKIP IS ALLOWED TO ASSUME, and this is the whole safety argument:
nothing. A class is skipped only when THIS run read the stored row, recomputed
its content hash from the row's own properties, found it equal to the hash of
the row it was about to write, AND saw that the stored row carries a vector.
Anything else -- no stored row, an unreadable chunk, a changed definition, a
row whose vector is absent -- embeds and writes exactly as before. So every
failure of the mechanism costs WORK, never correctness.

TWO CONTROLS THAT MATTER MORE THAN THE SAVING:

  * `test_an_unchanged_row_WITHOUT_a_vector_is_still_embedded` -- rows written
    thin by an embed-gateway blip, and rows predating the named-space fix of
    2026-09-19, have matching content and no vector. They are precisely what a
    re-drive exists to repair; a content-only skip would freeze them
    unsearchable for ever.
  * `test_the_round_trip_agrees_with_what_the_writer_WROTE` -- the hash is
    computed over the planned row and compared against a hash recomputed from
    the STORED row. Two hash sites that can disagree would skip a row whose
    content did change, or re-embed everything for ever. This test feeds run
    one's own written properties back in as run two's stored row, so the two
    sides are proven to agree rather than assumed to.

WHAT THE HASH CANNOT SEE is not a defect of these tests but a stated limit of
the design: the stored hash is RECOMPUTED with the code of the current run, so
a change to the embedding model, the task prefix or `_humanize_label` is
invisible to it. `ONTOLOGY_EMBED_REFRESH_ALL` is how that is closed, and
`test_refresh_all_skips_nothing_and_reads_nothing` holds it.

NO MODEL HOST AND NO STORE. Loaded by AST like the sibling ontology tests, so
the file never imports the `doc_tools` package, and the embedder is a counting
stub -- the number of calls it receives is the measurement.
"""
from __future__ import annotations

import ast
import os
import pathlib
import sys
import types
from unittest.mock import MagicMock

import pytest

_SRC = (pathlib.Path(__file__).resolve().parents[1]
        / "doc_tools" / "assets" / "ontology_assets.py")

EX = "http://example.com/ontology#"
A = EX + "AaaFirst"      # sorts first, so it is also the deterministic probe
B = EX + "BbbSecond"

_CLASSES = [
    {"uri": A, "label": "Aaa First", "definition": "The first one."},
    {"uri": B, "label": "Bbb Second", "definition": "The second one."},
]

_NAMES = (
    "sync_ontology_to_weaviate", "_vectorless_write_verdict",
    "partition_ontology_classes", "_is_meta_ontology_iri",
    "_META_ONTOLOGY_IRI_PREFIXES", "EXCLUSION_META_ONTOLOGY",
    "EXCLUSION_RESPONSE_SHAPE", "_ROW_CONTENT_FIELDS", "_REFRESH_ALL_ENV",
    "ontology_row_content_hash", "_refresh_all_requested",
    "_fetch_stored_row_state",
)


def _load(*names: str) -> dict:
    """Exec named top-level nodes of the module in an isolated namespace."""
    from weaviate.util import generate_uuid5

    tree = ast.parse(_SRC.read_text(encoding="utf-8"))
    ns: dict = {
        "os": os,
        "generate_uuid5": generate_uuid5,
        # Only needed so the `def` line evaluates; never called.
        "AssetExecutionContext": object,
    }
    wanted = set(names)
    for node in tree.body:
        got = None
        if isinstance(node, ast.FunctionDef):
            got = node.name
        elif isinstance(node, ast.Assign) and node.targets and isinstance(node.targets[0], ast.Name):
            got = node.targets[0].id
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            got = node.target.id
        if got in wanted:
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(_SRC), "exec"), ns)
    missing = wanted - set(ns)
    assert not missing, f"could not load {missing} from {_SRC.name}"
    return ns


_HASH = _load("_ROW_CONTENT_FIELDS", "ontology_row_content_hash")[
    "ontology_row_content_hash"
]


def _ctx():
    ctx = MagicMock()
    ctx.log = MagicMock()
    return ctx


def _stored_object(props: dict, vector):
    obj = MagicMock()
    obj.properties = dict(props)
    obj.vector = vector
    return obj


class _Result:
    def __init__(self, objects):
        self.objects = objects


def _run_writer(classes, *, stored, embed=None, fetch_raises=False, domain="mesh"):
    """Run the real `sync_ontology_to_weaviate` against fakes.

    `stored` maps uri -> (properties dict, vector) for rows the store already
    holds. Returns a dict of observations: the tally, the written rows by uri,
    the embed inputs received, the uris handed to the retrievability seal, the
    number of bulk stored-row reads, and the context.
    """
    ns = _load(*_NAMES)

    added: list[dict] = []
    batch = MagicMock()
    batch.add_object.side_effect = lambda **kw: added.append(kw)

    fetch_calls: list[dict] = []

    def _fetch_objects(**kwargs):
        fetch_calls.append(kwargs)
        if fetch_raises:
            raise RuntimeError("connection reset")
        return _Result([
            _stored_object(props, vector) for props, vector in stored.values()
        ])

    collection = MagicMock()
    collection.batch.dynamic.return_value.__enter__.return_value = batch
    collection.batch.failed_objects = []
    collection.query.fetch_objects.side_effect = _fetch_objects

    client = MagicMock()
    client.collections.exists.return_value = True      # skip the create path
    client.collections.get.return_value = collection

    probed: list[list[dict]] = []
    ns["get_weaviate_client"] = lambda: client
    ns["wvc"] = MagicMock()
    ns["seal_declared_classes_are_rows"] = lambda c, rows, d, ctx: len(rows)
    ns["seal_a_written_row_is_RETRIEVABLE"] = (
        lambda c, to_write, d, ctx: (probed.append(list(to_write)),
                                     to_write[0]["uri"] if to_write else "")[1]
    )

    embed_inputs: list[str] = []

    def _embed(text):
        embed_inputs.append(text)
        return (embed or (lambda t: [0.1] * 768))(text)

    # The writer imports embed_document INSIDE the function body, so the stub
    # has to be a module in sys.modules rather than a namespace entry.
    fake = types.ModuleType("doc_tools.utils.embed")
    fake.embed_document = _embed
    saved = {k: sys.modules.get(k) for k in
             ("doc_tools", "doc_tools.utils", "doc_tools.utils.embed")}
    try:
        sys.modules.setdefault("doc_tools", types.ModuleType("doc_tools"))
        sys.modules.setdefault("doc_tools.utils", types.ModuleType("doc_tools.utils"))
        sys.modules["doc_tools.utils.embed"] = fake
        ctx = _ctx()
        tally = ns["sync_ontology_to_weaviate"](
            classes, domain, ctx, source_ontology="ont/test.ttl",
        )
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v

    return {
        "tally": tally,
        "written": {kw["properties"]["uri"]: kw for kw in added},
        "embedded": embed_inputs,
        "probed": [c["uri"] for c in (probed[0] if probed else [])],
        "reads": len(fetch_calls),
        "ctx": ctx,
    }


def _row_as_written(cls, domain="MESH", source_ontology="ont/test.ttl"):
    """The properties the writer stores for `cls` -- spelled out here so the
    tests fix the shape independently of the writer that produces it. The
    round-trip test below proves the two agree."""
    return {
        "uri": cls["uri"],
        "label": cls["label"],
        "definition": cls["definition"],
        "domain": domain,
        "source_ontology": source_ontology,
    }


def _stored_unchanged(classes, vector=None):
    vector = {"default": [0.5] * 768} if vector is None else vector
    return {
        c["uri"]: (_row_as_written(c), vector) for c in classes
    }


# ---------------------------------------------------------------------------
# 1. THE HASH. What it covers, and what it refuses to confuse.
# ---------------------------------------------------------------------------

def test_the_hash_is_stable_for_the_same_content():
    props = _row_as_written(_CLASSES[0])
    assert _HASH(props) == _HASH(dict(props))


@pytest.mark.parametrize("field", [
    "uri", "label", "definition", "domain", "source_ontology",
])
def test_every_written_field_moves_the_hash(field):
    """A field outside the hash is a change the skip cannot see, which is a
    stale row that nothing will ever refresh."""
    props = _row_as_written(_CLASSES[0])
    changed = dict(props)
    changed[field] = str(changed[field]) + "-x"
    assert _HASH(changed) != _HASH(props), f"{field} does not reach the hash"


def test_a_value_moving_between_fields_moves_the_hash():
    """Field names are part of the digest. Without them, swapping label and
    definition would read as no change at all."""
    props = _row_as_written(_CLASSES[0])
    swapped = dict(props)
    swapped["label"], swapped["definition"] = props["definition"], props["label"]
    assert _HASH(swapped) != _HASH(props)


def test_a_separator_inside_a_value_cannot_forge_another_row():
    """Values are length-prefixed, so no value can impersonate the boundary
    between two fields."""
    one = _row_as_written(_CLASSES[0])
    one["label"], one["definition"] = "a", "b"
    other = dict(one)
    other["label"], other["definition"] = "a\x1fb", ""
    assert _HASH(one) != _HASH(other)


def test_absent_and_empty_hash_ALIKE():
    """The writer stores "" for a missing definition, so a row re-read from the
    store cannot tell absent from empty either. A hash that distinguished them
    would report a change no instrument could show -- and would re-embed those
    rows on every single run."""
    props = _row_as_written(_CLASSES[0])
    empty = dict(props, definition="")
    absent = dict(props)
    absent.pop("definition")
    assert _HASH(empty) == _HASH(absent)


# ---------------------------------------------------------------------------
# 2. THE SKIP. The saving, and that it is a saving of MODEL CALLS.
# ---------------------------------------------------------------------------

def test_unchanged_vector_bearing_classes_are_NOT_embedded_or_written():
    """THE MUTATION CHECK for this commit. Delete the skip and this reds three
    ways: two embed calls, two writes, and a zero in the tally."""
    obs = _run_writer(_CLASSES, stored=_stored_unchanged(_CLASSES))

    assert obs["embedded"] == [], (
        "an unchanged class was embedded; the saving the change exists for is "
        "the model call, not the write"
    )
    assert obs["written"] == {}, (
        "an unchanged class was re-PUT with an identical vector"
    )
    assert obs["tally"] == {
        "written": 0,
        "written_without_vector": 0,
        "skipped_would_strip_vector": 0,
        "skipped_content_unchanged": 2,
        "declared": 2,
    }


def test_the_skip_is_RECORDED_not_silent():
    """A saving the run does not report is indistinguishable from a writer that
    quietly stopped working."""
    obs = _run_writer(_CLASSES, stored=_stored_unchanged(_CLASSES))
    said = " ".join(str(c) for c in obs["ctx"].log.info.call_args_list)
    assert "SKIPPED" in said and "2" in said


def test_one_bulk_read_decides_the_whole_partition():
    """One read per 100 classes, never one per class: deciding the skip with a
    per-class round-trip would trade a model call for an HTTP call instead of
    removing one."""
    obs = _run_writer(_CLASSES, stored=_stored_unchanged(_CLASSES))
    assert obs["reads"] == 1


def test_a_changed_definition_is_re_embedded_and_rewritten():
    stored = _stored_unchanged(_CLASSES)
    stale = dict(_row_as_written(_CLASSES[1]), definition="what it used to say")
    stored[B] = (stale, {"default": [0.5] * 768})

    obs = _run_writer(_CLASSES, stored=stored)

    assert len(obs["embedded"]) == 1 and "Bbb Second" in obs["embedded"][0]
    assert set(obs["written"]) == {B}
    assert "vector" in obs["written"][B]
    assert obs["tally"]["written"] == 1
    assert obs["tally"]["skipped_content_unchanged"] == 1


def test_an_unchanged_row_WITHOUT_a_vector_is_still_embedded():
    """THE ANTI-OVERREACH CONTROL. Rows written thin by a gateway blip, and
    rows predating the named-space fix of 2026-09-19, have matching content and
    no vector. Skipping them on content alone freezes them unsearchable for
    ever -- they are exactly what a re-drive exists to repair."""
    stored = _stored_unchanged(_CLASSES)
    stored[A] = (_row_as_written(_CLASSES[0]), None)
    stored[B] = (_row_as_written(_CLASSES[1]), {})

    obs = _run_writer(_CLASSES, stored=stored)

    assert len(obs["embedded"]) == 2
    assert set(obs["written"]) == {A, B}
    assert obs["tally"]["skipped_content_unchanged"] == 0


def test_a_class_with_no_stored_row_is_embedded_and_written():
    obs = _run_writer(_CLASSES, stored={})
    assert len(obs["embedded"]) == 2
    assert set(obs["written"]) == {A, B}
    assert obs["tally"]["skipped_content_unchanged"] == 0


def test_an_unreadable_store_costs_WORK_and_never_correctness():
    """Both outcomes of an unreadable read are wrong sometimes; they are not
    equally wrong. Embedding a class that did not need it wastes a call.
    Skipping one that did leaves a stale vector that nothing will refresh,
    because the next run will read the same unchanged content and skip it
    again."""
    obs = _run_writer(_CLASSES, stored=_stored_unchanged(_CLASSES),
                      fetch_raises=True)

    assert len(obs["embedded"]) == 2
    assert set(obs["written"]) == {A, B}
    assert obs["tally"]["skipped_content_unchanged"] == 0
    assert obs["ctx"].log.warning.called, "a degraded decision basis said nothing"


def test_refresh_all_skips_nothing_and_reads_nothing(monkeypatch):
    """The hash cannot see a change to the embedding model, the task prefix or
    the label humanizer: the stored side is recomputed with the current code,
    so both sides agree and every stale vector stays. This switch is how that
    is closed, and it must not pay for the read it is not going to use."""
    monkeypatch.setenv("ONTOLOGY_EMBED_REFRESH_ALL", "1")
    obs = _run_writer(_CLASSES, stored=_stored_unchanged(_CLASSES))

    assert len(obs["embedded"]) == 2
    assert set(obs["written"]) == {A, B}
    assert obs["reads"] == 0, "the read was paid for and then ignored"
    assert obs["tally"]["skipped_content_unchanged"] == 0


@pytest.mark.parametrize("value", ["0", "false", "no", "", "off"])
def test_a_falsey_refresh_all_leaves_the_skip_ON(monkeypatch, value):
    monkeypatch.setenv("ONTOLOGY_EMBED_REFRESH_ALL", value)
    obs = _run_writer(_CLASSES, stored=_stored_unchanged(_CLASSES))
    assert obs["tally"]["skipped_content_unchanged"] == 2


# ---------------------------------------------------------------------------
# 3. THE ROUND TRIP. The two hash sites agree, measured rather than assumed.
# ---------------------------------------------------------------------------

def test_the_round_trip_agrees_with_what_the_writer_WROTE():
    """Run one writes; run two is handed run one's OWN written properties back
    as the stored row and must skip every class.

    If the planned-side hash and the stored-side hash were ever computed over
    different shapes -- a field written but not hashed, `domain` upper-cased on
    one side only, a source_ontology default spelled differently -- the skip
    would never fire and nothing else in this file would notice, because every
    other test builds the stored row from the same helper the assertions use.
    This one builds it from the writer's output.
    """
    first = _run_writer(_CLASSES, stored={})
    assert set(first["written"]) == {A, B}

    stored = {
        uri: (kw["properties"], {"default": [0.1] * 768})
        for uri, kw in first["written"].items()
    }
    second = _run_writer(_CLASSES, stored=stored)

    assert second["embedded"] == [], (
        "the writer's own output did not hash equal to the row it plans to "
        "write: the two hash sites disagree and the skip can never fire"
    )
    assert second["tally"]["skipped_content_unchanged"] == 2


# ---------------------------------------------------------------------------
# 4. THE SEAL STAYS ALIVE. A skip must not silence an instrument.
# ---------------------------------------------------------------------------

def test_a_fully_skipped_run_STILL_probes_retrievability():
    """On a steady-state re-drive every class is skipped and nothing is
    vectorised THIS run. A retrievability seal handed only the rows this run
    vectorised would quietly stop measuring the index on exactly the runs that
    are now the common case -- an instrument going silent, which is the defect
    class the seal was written to catch one level up. A skipped row is a
    legitimate probe: this run read it and saw its vector."""
    obs = _run_writer(_CLASSES, stored=_stored_unchanged(_CLASSES))
    # Pinned so the assertion below cannot pass for the wrong reason: with
    # nothing written and nothing vectorised this run, every uri the seal was
    # handed can only have come from the skipped set.
    assert obs["tally"]["written"] == 0
    assert obs["tally"]["skipped_content_unchanged"] == 2
    assert obs["probed"] == [A, B], (
        f"the retrievability seal was handed {obs['probed']}; a fully skipped "
        f"run would never measure the collection's index again"
    )


def test_the_row_seal_still_sees_every_declared_class():
    """The skip's safety net. A skipped row is skipped because it is ALREADY
    there, and `seal_declared_classes_are_rows` is handed the declared list, so
    a skip that was wrong about presence fails the asset on read-back."""
    src = _SRC.read_text(encoding="utf-8")
    assert "seal_declared_classes_are_rows(\n            collection, domain_classes," in src, (
        "the row seal is no longer handed the DECLARED classes; a skipped row "
        "would then be proven present by nothing at all"
    )


def test_the_saving_reaches_the_runs_metadata():
    """A count only the logs know about is not reported. The asset puts this
    key in its MaterializeResult metadata."""
    src = _SRC.read_text(encoding="utf-8")
    assert "rows_skipped_content_unchanged" in src, (
        "the skip count never reaches MaterializeResult.metadata"
    )

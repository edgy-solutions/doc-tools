"""The per-object graph-only flag (ruled 2026-12-16).

An ontology object that carries ``x-amz-meta-vectorize: false`` is pushed to
the triple store and writes NO vector-store row and NO Neo4j node. The
readiness check expects no rows for it. With no flag, nothing changes.

Every test drives the real asset function with doubles at the clients, so the
skip is measured where the write would have been issued.
"""
import io
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from doc_tools.assets import ontology_assets as oa
from doc_tools.utils.ontology_readiness import (
    STATE_ABSENT,
    STATE_GRAPH_ONLY,
    STATE_GRAPH_ONLY_HAS_ROWS,
    STATE_INGESTED,
    format_posture,
    object_is_graph_only,
    ontology_ingest_posture,
)

TTL = b"""
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix ex: <http://example.org/core#> .
ex:Asset a owl:Class ; rdfs:label "Asset" .
ex:Pump a owl:Class ; rdfs:label "Pump" ; rdfs:subClassOf ex:Asset .
"""
KEY = "maintenance/core.ttl"


def _fn(asset_def):
    return asset_def.op.compute_fn.decorated_fn


def _s3(metadata):
    client = MagicMock()
    client.get_object.side_effect = lambda **k: {"Body": io.BytesIO(TTL), "Metadata": metadata}
    client.head_object.side_effect = lambda **k: {"Metadata": metadata}
    s3 = MagicMock()
    s3.get_client.return_value = client
    return s3


def _config(**extra):
    return SimpleNamespace(file_url=f"s3://ontologies/{KEY}",
                           extra_metadata={"domain": "MAINTENANCE", **extra})


def _run_jena(monkeypatch, metadata, **extra):
    posts, syncs = [], []

    class Client:
        def __init__(self, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, **k):
            posts.append(url)
            return MagicMock(status_code=200, text="ok")

    monkeypatch.setattr(oa.httpx, "Client", Client)

    def sync(classes, domain, context, **k):
        syncs.append((len(classes), domain, k.get("source_ontology")))
        return {"written": len(classes), "written_without_vector": 0,
                "skipped_would_strip_vector": 0, "skipped_content_unchanged": 0,
                "declared": len(classes)}

    monkeypatch.setattr(oa, "sync_ontology_to_weaviate", sync)
    monkeypatch.setattr(oa, "get_weaviate_client",
                        lambda: pytest.fail("the vector store was opened"))
    jena = SimpleNamespace(url="http://jena.example", dataset="ds", username="u", password="p")
    context = MagicMock()
    result = _fn(oa.ingest_ontology_to_jena)(context, _config(**extra), _s3(metadata), jena)
    result.warnings = [str(c.args[0]) for c in context.log.warning.call_args_list]
    return result, posts, syncs


def test_a_flagged_object_reaches_jena_and_writes_no_vector_row(monkeypatch):
    result, posts, syncs = _run_jena(monkeypatch, {"vectorize": "false"})
    assert len(posts) == 1 and "graph=http://internal/MAINTENANCE" in posts[0]
    assert syncs == []
    assert result.metadata["graph_only"] is True
    assert result.metadata["rows_written"] == 0


@pytest.mark.parametrize("metadata", [{}, {"vectorize": "true"}, {"vectorize": "no"}, {"graph-only": "true"}])
def test_the_default_is_unchanged(monkeypatch, metadata):
    result, posts, syncs = _run_jena(monkeypatch, metadata)
    assert len(posts) == 1
    assert syncs == [(2, "MAINTENANCE", KEY)]
    assert result.metadata["graph_only"] is False
    assert result.metadata["rows_written"] == 2


def _run_neo4j(metadata, context=None, **extra):
    neo4j = MagicMock()
    neo4j.get_client.return_value.execute_query.return_value = []
    context = context or MagicMock()
    context.partition_key = "maintenance__core.ttl"
    try:
        result = _fn(oa.sync_jena_ontologies_to_neo4j)(context, _config(**extra), _s3(metadata), neo4j)
    except Exception as e:  # the unflagged control fails its read-back against the double
        result = e
    return result, neo4j


def test_a_flagged_object_writes_nothing_to_neo4j():
    result, neo4j = _run_neo4j({"vectorize": "false"})
    assert neo4j.get_client.call_count == 0
    assert result.metadata["graph_only"] is True
    assert result.metadata["classes_merged"] == 0


def test_an_unflagged_object_still_opens_neo4j():
    _, neo4j = _run_neo4j({})
    assert neo4j.get_client.call_count == 1
    assert neo4j.get_client.return_value.mock_calls, "no statement reached the client"


def _warnings(context):
    return [str(c.args[0]) for c in context.log.warning.call_args_list]


def test_the_neo4j_sync_writes_on_an_undefined_value_and_says_so():
    context = MagicMock()
    _, neo4j = _run_neo4j({"vectorize": "no"}, context=context)
    assert neo4j.get_client.call_count == 1
    assert any("neither 'true' nor 'false'" in w for w in _warnings(context))

    quiet = MagicMock()
    _run_neo4j({"vectorize": "true"}, context=quiet)
    assert not any("neither" in w for w in _warnings(quiet))


def test_run_config_wins_over_the_object_in_both_directions(monkeypatch):
    result, _, syncs = _run_jena(monkeypatch, {}, vectorize="false")
    assert syncs == [] and result.metadata["graph_only"] is True
    result, _, syncs = _run_jena(monkeypatch, {"vectorize": "false"}, vectorize="true")
    assert len(syncs) == 1 and result.metadata["graph_only"] is False
    _, neo4j = _run_neo4j({}, vectorize="false")
    assert neo4j.get_client.call_count == 0
    _, neo4j = _run_neo4j({"vectorize": "false"}, vectorize="true")
    assert neo4j.get_client.call_count == 1


def test_an_undefined_value_writes_every_store_and_says_so(monkeypatch):
    result, _, syncs = _run_jena(monkeypatch, {"vectorize": "no"})
    assert len(syncs) == 1
    assert any("neither 'true' nor 'false'" in w for w in result.warnings)
    result, _, _ = _run_jena(monkeypatch, {"vectorize": "false"})
    assert not any("neither" in w for w in result.warnings)


@pytest.mark.parametrize("metadata,extra,expected", [
    (None, None, False), ({}, {}, False), ({"vectorize": "true"}, None, False),
    ({"vectorize": "false"}, None, True), ({"vectorize": "False "}, None, True),
    ({"Vectorize": "FALSE"}, None, True), ({"graph-only": "true"}, None, False),
    ({"vectorize": "false"}, {"domain": "X"}, True),
    ({"vectorize": "false"}, {"vectorize": "true"}, False),
    ({"vectorize": "true"}, {"vectorize": "false"}, True),
])
def test_the_one_reader_of_the_flag(metadata, extra, expected):
    assert object_is_graph_only(metadata, extra) == (expected, None)


@pytest.mark.parametrize("value", ["no", "0", "", "off", "falsee"])
def test_any_other_value_is_the_default_with_a_warning(value):
    flagged, warning = object_is_graph_only({"vectorize": value})
    assert flagged is False and "treated as unset" in warning


# ----- readiness -----------------------------------------------------------

_DECLARED = {"maintenance/IOF_Core.rdf": "MAINTENANCE", "sustainment/IOF_Core.rdf": "SUSTAINMENT"}


def test_today_the_first_written_twin_is_ABSENT():
    """The state the flag exists to end: one file listed twice, rows keyed by URI,
    so only the last writer's entry holds them and the other has none."""
    postures = ontology_ingest_posture(
        declared=_DECLARED, rows_by_source={"sustainment/IOF_Core.rdf": 91})
    states = {e.s3_key: e.state for p in postures for e in p.entries}
    assert states == {"maintenance/IOF_Core.rdf": STATE_ABSENT,
                      "sustainment/IOF_Core.rdf": STATE_INGESTED}


def test_a_flagged_entry_with_no_rows_is_ready():
    postures = ontology_ingest_posture(
        declared=_DECLARED, rows_by_source={"sustainment/IOF_Core.rdf": 91},
        graph_only_sources=frozenset({"maintenance/IOF_Core.rdf"}))
    assert all(p.ready for p in postures)
    maintenance = next(p for p in postures if p.domain == "MAINTENANCE")
    assert maintenance.entries[0].state == STATE_GRAPH_ONLY
    assert "GRAPH_ONLY" in format_posture(postures)


def test_a_flagged_entry_that_still_has_rows_is_NOT_ready():
    postures = ontology_ingest_posture(
        declared=_DECLARED, rows_by_source={"maintenance/IOF_Core.rdf": 91},
        graph_only_sources=frozenset({"maintenance/IOF_Core.rdf"}))
    maintenance = next(p for p in postures if p.domain == "MAINTENANCE")
    assert maintenance.entries[0].state == STATE_GRAPH_ONLY_HAS_ROWS
    assert not maintenance.ready


def test_a_flagged_entry_is_never_unattributed():
    postures = ontology_ingest_posture(
        declared=_DECLARED, rows_by_source={"sustainment/IOF_Core.rdf": 91},
        unattributed_rows_by_domain={"MAINTENANCE": 5},
        graph_only_sources=frozenset({"maintenance/IOF_Core.rdf"}))
    assert all(p.ready for p in postures)


def _run_readiness(monkeypatch, flags, rows_by_source, context=None):
    client = MagicMock()
    client.get_paginator.return_value.paginate.return_value = [
        {"Contents": [{"Key": k} for k in _DECLARED]}]
    client.head_object.side_effect = lambda Bucket, Key: {
        "Metadata": {"domain": _DECLARED[Key], **flags.get(Key, {})}}
    s3 = MagicMock()
    s3.get_client.return_value = client
    rows = [SimpleNamespace(properties={"domain": _DECLARED[k], "source_ontology": k})
            for k, n in rows_by_source.items() for _ in range(n)]
    wv = MagicMock()
    wv.collections.exists.return_value = True
    wv.collections.get.return_value.iterator.return_value = rows
    monkeypatch.setattr(oa, "get_weaviate_client", lambda: wv)
    return _fn(oa.weaviate_ontology_readiness)(context or MagicMock(), s3)


def test_the_readiness_asset_fails_today_on_the_unflagged_twin(monkeypatch):
    with pytest.raises(Exception, match="1 declared manifest entry/entries have ZERO rows"):
        _run_readiness(monkeypatch, {}, {"sustainment/IOF_Core.rdf": 3})


def test_the_readiness_asset_passes_when_the_twin_is_flagged(monkeypatch):
    result = _run_readiness(
        monkeypatch, {"maintenance/IOF_Core.rdf": {"vectorize": "false"}},
        {"sustainment/IOF_Core.rdf": 3})
    assert result.metadata["entries_graph_only"] == 1
    assert result.metadata["entries_declared"] == 2


def test_the_readiness_asset_fails_on_a_flagged_entry_with_rows(monkeypatch):
    with pytest.raises(Exception, match="1 graph-only entry/entries still have rows"):
        _run_readiness(
            monkeypatch, {"maintenance/IOF_Core.rdf": {"vectorize": "false"}},
            {"maintenance/IOF_Core.rdf": 3, "sustainment/IOF_Core.rdf": 3})


def test_the_readiness_asset_treats_an_undefined_value_as_unflagged(monkeypatch):
    context = MagicMock()
    with pytest.raises(Exception, match="1 declared manifest entry/entries have ZERO rows"):
        _run_readiness(
            monkeypatch, {"maintenance/IOF_Core.rdf": {"vectorize": "no"}},
            {"sustainment/IOF_Core.rdf": 3}, context=context)
    # The warning is the only line in this run's log that says why rows were expected.
    named = [w for w in _warnings(context) if "neither 'true' nor 'false'" in w]
    assert len(named) == 1 and "maintenance/IOF_Core.rdf" in named[0]

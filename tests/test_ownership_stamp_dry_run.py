"""The ownership-stamp dry run classifies by node, never writes, and agrees
with the wipe's own refusal rule."""
import importlib.util
import itertools
import re
from pathlib import Path

import pytest

from doc_tools.assets import semantic_assets

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "ownership_stamp_dry_run.py"
_spec = importlib.util.spec_from_file_location("ownership_stamp_dry_run", _PATH)
dry = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dry)

WRITE_CLAUSES = re.compile(
    r"\b(CREATE|MERGE|SET|DELETE|DETACH|REMOVE|DROP|CALL|LOAD|FOREACH)\b", re.I
)


def test_no_query_can_write():
    for name, text in dry.QUERIES.items():
        assert not WRITE_CLAUSES.search(text), name


def test_there_is_no_apply_flag():
    source = _PATH.read_text(encoding="utf-8")
    assert "add_argument(\"--apply\"" not in source
    assert "WRITE_ACCESS" not in source
    assert "execute_write" not in source


def test_the_session_is_opened_read_only():
    source = _PATH.read_text(encoding="utf-8")
    assert "default_access_mode=neo4j.READ_ACCESS" in source


def test_the_restated_constants_match_the_shipped_wipe():
    assert tuple(dry.FOREIGN_LABELS) == tuple(semantic_assets._WIPE_FOREIGN_LABELS)
    assert dry.ANSWER_STORE_NODE_KEYS == semantic_assets._ANSWER_STORE_NODE_KEYS


LABEL_SETS = [(), ("Resource",), ("Source",), ("AnswerArtifact",),
              ("Resource", "MAINTENANCE", "DataModule"), ("Source", "Resource")]
KEY_SETS = [("uri",), ("label", "type", "uri"), ("label", "type", "uri", "x"),
            ("uri", "last_ingested_at", "source_path")]


@pytest.mark.parametrize(
    "labels,keys,cites", itertools.product(LABEL_SETS, KEY_SETS, (0, 2))
)
def test_a_node_is_left_exactly_when_the_wipe_refuses_it(labels, keys, cites):
    shipped = semantic_assets._wipe_refusal_reason(labels, keys, cites)
    bucket, _, _ = dry.classify(labels, keys, cites > 0, False)
    assert (bucket == dry.LEAVE) == (shipped is not None)


def test_resource_alone_is_never_stamped():
    assert dry.classify(("Resource",), ("uri",), False, False)[0] == dry.UNDECIDED
    assert dry.classify(("Resource",), ("uri", "name"), False, False)[0] == dry.UNDECIDED


def test_the_three_fingerprints_stamp():
    assert dry.classify(("OntologyClass",), ("uri", "synced_by"), False, True)[0] == dry.STAMP
    assert dry.classify(
        ("DataModule",), ("uri", "last_ingested_at", "source_path"), False, False
    )[0] == dry.STAMP
    assert dry.classify(
        ("Resource", "MAINTENANCE"), ("uri",), False, False
    )[0] == dry.STAMP


def test_an_ontology_class_another_writer_synced_is_not_stamped():
    assert dry.classify(("OntologyClass",), ("uri", "synced_by"), False, False)[0] == dry.UNDECIDED


def test_a_fingerprint_under_a_refusal_is_left_and_flagged():
    bucket, _, conflict = dry.classify(
        ("Resource", "MAINTENANCE"), ("uri",), True, False
    )
    assert bucket == dry.LEAVE and conflict


def _row(labels, keys, nodes, cited=False, synced=False, twinned=False):
    return {"labels": list(labels), "keys": list(keys), "cited": cited,
            "ontology_synced": synced, "twinned": twinned, "nodes": nodes}


def test_the_report_counts_and_warns_and_names_no_address():
    rows = [
        _row(("OntologyClass",), ("uri", "synced_by"), 10, synced=True),
        _row(("Resource", "MAINTENANCE", "DataModule"), ("uri",), 3, twinned=True),
        _row(("Source",), ("label", "type", "uri"), 3, cited=True, twinned=True),
        _row(("Resource",), ("uri",), 4),
    ]
    counts = {"nodes_total": 50, "nodes_with_uri": 20, "already_stamped": 0}
    report = dry.build_report(counts, rows, [])
    assert report["would_stamp"] == 13
    assert report["would_leave"] == 3
    assert report["undecided_skipped_with_warning"] == 4
    assert report["nodes_without_uri_not_classified"] == 30
    assert report["sharing_a_uri"] == {"STAMP": 3, "LEAVE": 3, "UNDECIDED": 0}
    text = " ".join(report["warnings"])
    assert "4 node(s) UNDECIDED" in text
    assert "stamp by element id only" in text
    assert "approximate" not in text


def test_a_store_that_moved_between_reads_is_said_to_be_approximate():
    counts = {"nodes_total": 5, "nodes_with_uri": 9, "already_stamped": 2}
    report = dry.build_report(counts, [_row(("Resource",), ("uri",), 1)], [])
    text = " ".join(report["warnings"])
    assert "approximate" in text and "already carry" in text


def test_every_transaction_carries_a_server_side_time_limit():
    src = _PATH.read_text(encoding="utf-8")
    assert "@neo4j.unit_of_work(timeout=QUERY_TIMEOUT_SECONDS)" in src
    assert 0 < dry.QUERY_TIMEOUT_SECONDS <= 120


def test_the_pods_own_username_variable_is_read():
    assert 'os.environ.get("NEO4J_USERNAME")' in _PATH.read_text(encoding="utf-8")

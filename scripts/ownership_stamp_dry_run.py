#!/usr/bin/env python
"""What an ownership stamp WOULD do to the graph. Reads only; cannot write.

The deep wipe in `sync_jena_to_neo4j` decides by refusal today (#243): it knows
what doc-tools does not own, and deletes the rest. The proposal this script
serves turns that round: a node is deleted only if it carries doc-tools' own
stamp, and an unstamped node is skipped with a warning. Before any stamp is
written, somebody has to see which nodes would get one. This prints that.

THERE IS NO `--apply`. This script has no write path at all, not a disabled
one. Every statement it sends is a constant in `QUERIES`, each runs in a
session opened in READ access mode, which the server enforces, and
`tests/test_ownership_stamp_dry_run.py` fails if a write clause ever appears in
one. Applying a stamp is separate work and needs its own authorization.

WHAT IS CLASSIFIED. Only nodes that carry a `uri`. The wipe matches on `uri`,
so a node without one is outside anything the wipe can reach and is counted
once, as context, and otherwise left alone.

THREE BUCKETS, decided per NODE and never by its address:

  LEAVE      another writer's node. The same three refusals the wipe applies
             (`_wipe_refusal_reason`): a foreign label, a CITES edge at either
             end, or the answer store's exact key set. Never stamped.
  STAMP      a doc-tools writer's own fingerprint is on the node:
               - `:OntologyClass` whose `synced_by` names the ontology sync;
               - both `last_ingested_at` and `source_path`, which only the two
                 ingest parsers write;
               - `:Resource` together with a domain label, which only the
                 post-sync labelling step applies.
  UNDECIDED  neither. This includes a node that is `:Resource` and nothing
             else: that label alone never justifies a delete, so it never
             justifies a stamp either. Skipped, with a warning.

LEAVE is tested first. A node that shows a doc-tools fingerprint AND a refusal
is reported as a conflict and left.

WHAT IS PRINTED. Counts, label names and property KEY names. Never a uri, never
a property value, never an element id: a uri here is a document identifier.

Standalone on purpose: it imports only the Neo4j driver, so it runs against an
image that predates #243. The refusal rule is therefore restated below, and the
test pins it to the shipped `_wipe_refusal_reason` so the two cannot drift.

    NEO4J_URI, NEO4J_USERNAME (or NEO4J_USER), NEO4J_PASSWORD   read from the environment
    python scripts/ownership_stamp_dry_run.py [--out report.json]
"""
import argparse
import json
import os
import sys
from collections import Counter

STAMP_KEY = "dt_owner"

# Per-transaction limit, enforced by the server.
QUERY_TIMEOUT_SECONDS = 60
STAMP_VALUE = "doc-tools"

# Restated from doc_tools/assets/semantic_assets.py; pinned by the test.
FOREIGN_LABELS = ("AnswerArtifact", "Source")
ANSWER_STORE_NODE_KEYS = frozenset({"label", "type", "uri"})

ONTOLOGY_SYNC_NAME = "sync_jena_ontologies_to_neo4j"
PARSER_KEYS = frozenset({"last_ingested_at", "source_path"})
# Labels `_apply_post_sync_domain_labels` and the plugins put beside a node's
# type. A label missing from this tuple sends its nodes to UNDECIDED, which is
# the safe direction; the report lists them by label so the gap is visible.
DOMAIN_LABELS = ("MAINTENANCE", "SUSTAINMENT", "TRAINING", "MANUFACTURING",
                 "COMPLIANCE")

LEAVE, STAMP, UNDECIDED = "LEAVE", "STAMP", "UNDECIDED"

QUERIES = {
    "nodes_total": "MATCH (n) RETURN count(n) AS c",
    "nodes_with_uri": "MATCH (n) WHERE n.uri IS NOT NULL RETURN count(n) AS c",
    "already_stamped": (
        "MATCH (n) WHERE n[$stamp_key] IS NOT NULL RETURN count(n) AS c"
    ),
    # One row per SHAPE, not per node: labels, key names, whether a CITES edge
    # touches it, whether synced_by names the ontology sync, and whether its
    # uri is shared with another node. No uri and no value leaves the server.
    "shapes": (
        "MATCH (n) WHERE n.uri IS NOT NULL "
        "WITH n, COUNT { (n)-[:CITES]-() } AS cites, "
        "     COUNT { MATCH (m) WHERE m.uri = n.uri } AS same_uri "
        "RETURN labels(n) AS labels, keys(n) AS keys, cites > 0 AS cited, "
        "       coalesce(n.synced_by = $sync_name, false) AS ontology_synced, "
        "       same_uri > 1 AS twinned, count(*) AS nodes"
    ),
    "cites_pairs": (
        "MATCH (a)-[:CITES]->(b) "
        "RETURN labels(a) AS from_labels, labels(b) AS to_labels, count(*) AS c"
    ),
}


def refusal_reason(labels, keys, cited):
    """Why this node is another writer's, or None. Mirrors the wipe's rule."""
    foreign = sorted(set(labels or ()) & set(FOREIGN_LABELS))
    if foreign:
        return "foreign label " + "/".join(":" + label for label in foreign)
    if cited:
        return "CITES edge at it"
    if set(keys or ()) == ANSWER_STORE_NODE_KEYS:
        return "answer-store node shape {label, type, uri}"
    return None


def fingerprint(labels, keys, ontology_synced):
    """Which doc-tools writer left its mark on this node, or None."""
    labels, keys = set(labels or ()), set(keys or ())
    if "OntologyClass" in labels and ontology_synced:
        return "ontology sync (:OntologyClass, synced_by)"
    if PARSER_KEYS <= keys:
        return "ingest parser (last_ingested_at + source_path)"
    domains = sorted(labels & set(DOMAIN_LABELS))
    if "Resource" in labels and domains:
        return "n10s import with domain label :" + "/:".join(domains)
    return None


def classify(labels, keys, cited, ontology_synced):
    """(bucket, reason, conflict). Pure. Never sees a uri or a value."""
    refusal = refusal_reason(labels, keys, cited)
    mark = fingerprint(labels, keys, ontology_synced)
    if refusal:
        return LEAVE, refusal, bool(mark)
    if mark:
        return STAMP, mark, False
    if set(labels or ()) == {"Resource"}:
        return UNDECIDED, ":Resource alone", False
    return UNDECIDED, "no doc-tools fingerprint", False


def label_text(labels):
    return "/".join(":" + label for label in sorted(labels or ())) or "(no label)"


def build_report(counts, shape_rows, cites_rows):
    """Fold the shape rows into the report. Pure, so the test can drive it."""
    buckets = Counter()
    by_reason = Counter()
    twins = Counter()
    conflicts = Counter()
    for row in shape_rows:
        bucket, reason, conflict = classify(
            row["labels"], row["keys"], row["cited"], row["ontology_synced"]
        )
        n = row["nodes"]
        buckets[bucket] += n
        by_reason[(bucket, reason, label_text(row["labels"]))] += n
        if row["twinned"]:
            twins[bucket] += n
        if conflict:
            conflicts[label_text(row["labels"])] += n

    warnings = []
    if counts["already_stamped"]:
        warnings.append(
            "%d node(s) already carry `%s`; the key is not free"
            % (counts["already_stamped"], STAMP_KEY))
    if buckets[UNDECIDED]:
        warnings.append(
            "%d node(s) UNDECIDED: a stamp-gated wipe would skip them on every "
            "re-ingest, so they need a ruling before the gate ships"
            % buckets[UNDECIDED])
    if twins[STAMP]:
        warnings.append(
            "%d STAMP node(s) share a uri with another node: stamping by uri "
            "would also stamp the twin; stamp by element id only" % twins[STAMP])
    if twins[UNDECIDED]:
        warnings.append(
            "%d UNDECIDED node(s) share a uri with another node" % twins[UNDECIDED])
    for labels, n in sorted(conflicts.items()):
        warnings.append(
            "%d node(s) labelled %s show a doc-tools fingerprint AND a refusal; "
            "left, not stamped" % (n, labels))
    classified = sum(buckets.values())
    if classified != counts["nodes_with_uri"]:
        warnings.append(
            "classified %d node(s) but %d carry a uri: the store changed "
            "between two reads, so read these counts as approximate"
            % (classified, counts["nodes_with_uri"]))

    return {
        "mode": "dry run, read only, nothing written",
        "stamp": {"key": STAMP_KEY, "value": STAMP_VALUE},
        "nodes_total": counts["nodes_total"],
        "nodes_with_uri": counts["nodes_with_uri"],
        "nodes_without_uri_not_classified":
            counts["nodes_total"] - counts["nodes_with_uri"],
        "already_stamped": counts["already_stamped"],
        "would_stamp": buckets[STAMP],
        "would_leave": buckets[LEAVE],
        "undecided_skipped_with_warning": buckets[UNDECIDED],
        "sharing_a_uri": {k: twins[k] for k in (STAMP, LEAVE, UNDECIDED)},
        "by_bucket_reason_labels": [
            {"bucket": b, "reason": r, "labels": l, "nodes": n}
            for (b, r, l), n in sorted(by_reason.items())
        ],
        "cites_edges_by_label_pair": [
            {"from": label_text(r["from_labels"]), "to": label_text(r["to_labels"]),
             "edges": r["c"]}
            for r in cites_rows
        ],
        "warnings": warnings,
    }


def read_graph(driver):
    """Run the constant queries in READ access mode and return plain data."""
    import neo4j

    params = {"stamp_key": STAMP_KEY, "sync_name": ONTOLOGY_SYNC_NAME}

    # The server ends any of these transactions that runs past the limit, so a
    # slow query cannot sit on the live graph.
    @neo4j.unit_of_work(timeout=QUERY_TIMEOUT_SECONDS)
    def rows(tx, text):
        return [r.data() for r in tx.run(text, params)]

    with driver.session(default_access_mode=neo4j.READ_ACCESS) as session:
        counts = {
            name: session.execute_read(rows, QUERIES[name])[0]["c"]
            for name in ("nodes_total", "nodes_with_uri", "already_stamped")
        }
        shapes = session.execute_read(rows, QUERIES["shapes"])
        cites = session.execute_read(rows, QUERIES["cites_pairs"])
    return counts, shapes, cites


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", help="also write the JSON report to this path")
    args = ap.parse_args(argv)

    from neo4j import GraphDatabase

    driver = GraphDatabase.driver(
        os.environ["NEO4J_URI"],
        # The deployed pod carries NEO4J_USERNAME; a local shell may carry
        # NEO4J_USER. Neither value is ever printed.
        auth=(
            os.environ.get("NEO4J_USERNAME") or os.environ["NEO4J_USER"],
            os.environ["NEO4J_PASSWORD"],
        ),
    )
    try:
        report = build_report(*read_graph(driver))
    finally:
        driver.close()

    text = json.dumps(report, indent=2, sort_keys=True)
    print(text)
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text + "\n")
    for w in report["warnings"]:
        print("WARNING: " + w, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

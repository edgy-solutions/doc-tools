# The graph-only flag on an ontology object

Status: built 2026-12-16 on the architect's ruling. Requested by
`invincible-agent` Lane 1, which owns the manifest that sets it.

## What it is

An ontology object may be marked "graph only" with one key, `vectorize`, whose
flag value is `false`. The key name and value are Lane 1's contract. The flag
arrives by the same two paths that carry `domain`:

1. **Object metadata**: `x-amz-meta-vectorize: false` on the object in the
   ontology bucket.
2. **Run config**: `extra_metadata={"vectorize": "false"}` on
   `ingest_ontology_to_jena` and `sync_jena_ontologies_to_neo4j`.

Run config wins over the object, as it does for `domain`.

| Step | Unflagged object (default) | Flagged object |
| --- | --- | --- |
| `ingest_ontology_to_jena`: push to Jena | yes | yes, unchanged |
| `ingest_ontology_to_jena`: vector-store rows | written | **no write, no embed call, no hash read** |
| `sync_jena_ontologies_to_neo4j` | nodes and edges written | **nothing written** |
| `weaviate_ontology_readiness` | expects rows for the object | **expects no rows** |

## Values

- `false`: graph only. Case and surrounding space are ignored.
- key absent, or `true`: the default. Every store is written.
- anything else: also the default, with one warning in the run log. A value
  nobody defined never withholds a domain's rows.

All three assets use one reader,
`doc_tools.utils.ontology_readiness.object_is_graph_only`.

**The readiness check reads the object's metadata only.** It has no run config.
A flag sent in run config and not stamped on the object skips the writes, and
the readiness check then fails that object for having no rows. Set both, as the
prime does.

## What the flag does not do

- **It deletes nothing.** Rows and nodes written before an object was flagged
  stay where they are.
- **It does not change the domain rule.** A flagged object still needs its
  domain, because it still goes into that domain's Jena graph.

## Readiness states

Two states are added to the four in `doc_tools/utils/ontology_readiness.py`:

- `GRAPH_ONLY`: flagged on the object, no rows attributed to the object. Ready.
- `GRAPH_ONLY_HAS_ROWS`: flagged, and vector-store rows still name the object
  as their `source_ontology`. Not ready. Those rows were written before the
  flag. Re-ingesting the unflagged object that declares the same classes
  rewrites them under its own name, and the state clears.

## Changelog

**2026-12-16: flag added.**

- **Nobody is affected until an object is flagged.** No object carries the key
  today, and an unflagged object is handled exactly as before.
- **Lane 1 (`invincible-agent`, the prime manifest)** is the one writer. To use
  the flag, the prime stamps `vectorize: false` on the object at upload, beside
  `domain`, and sends the same value in run config.
- **Readers of the vector store and of Neo4j's ontology classes** are affected
  once an object is flagged: classes declared only by flagged objects get no
  row and no node. If another, unflagged object declares the same classes, as
  with a file listed under two domains, those readers see no change.
- **Readers of Jena** are never affected.
- **Whoever runs `ontology_readiness_job`**: a flagged object no longer fails
  the check for having no rows, and now fails it if rows are still attributed
  to it.

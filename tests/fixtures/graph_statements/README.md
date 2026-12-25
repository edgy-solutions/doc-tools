# graph_statements

Golden Cypher/SPARQL statements a plugin emits, pinned as they are.

Layout: `<plugin>/<case>/input.json` (nodes, config, doc id) and
`<plugin>/<case>/statements.json` (what `to_graph_queries` and
`execute_pass2_rollup` emit). Both are ASCII, LF, `json.dumps(indent=2, sort_keys=True)`.

Normalization: query text is stored as `" ".join(q.split())`, because moving an
f-string changes only its indentation. Params are stored exactly as emitted.

Tests: `tests/test_training_graph_statements_golden.py`.

7f never edits these files; a change to them is tr's PR. A write-split PR must
leave every statements.json byte-identical.

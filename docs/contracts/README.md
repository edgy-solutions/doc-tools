# Contracts index

The one place that lists which contract is at which version. A contract is listed
here when its `.md` file declares a version. `tests/test_contract_versions_listed.py`
reads every `docs/contracts/*.md` and fails if this table and the files disagree,
in either direction, or if a contract file is in neither this table nor the list
below, or in both.

Two declaring forms are in use today, and the test accepts only these:

- `**contract_version: N**` on a line of its own (batch column map);
- `**Contract version N.` opening a line (training workbench).

<!-- contract-versions:begin -->
| Contract | File | contract_version |
|---|---|---|
| batch-column-map | `batch-column-map.md` | 2 |
| training-workbench | `training-workbench.md` | 5 |
<!-- contract-versions:end -->

Contracts with no declared `contract_version` (their own change rules, if any, are in
the file): `document-kind`, `manuals-structure`, `ontology-graph-only-flag`,
`playbook-kind`, `playbook-structure`, `scrub-ledger` (its `LEDGER_VERSION` is a code
constant, not a `contract_version`).

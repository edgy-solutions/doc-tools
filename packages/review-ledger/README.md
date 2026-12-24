# doctools-review-ledger

The review ledger for playbook pieces: one immutable JSON entry per review
decision, keyed on hashes. Import package: `doctools_review_ledger` (read side:
`ReviewLedger`, `open_read_store`, ...) and `doctools_review_ledger.writer`
(write side: `LedgerWriter`, `open_store`).

It has **no dependency on doc-tools** and no required dependencies at all: it
imports the standard library only, plus `boto3` lazily when the location is an
`s3://` one (extra: `doctools-review-ledger[s3]`). Importing it never loads the
doc-tools ingest stack or Dagster. A test in doc-tools enforces that, and the
ingest must import only the read side.

## Pinning it

Pin a commit sha, never a branch:

```toml
[project]
dependencies = ["doctools-review-ledger"]

[tool.uv.sources]
doctools-review-ledger = { git = "https://github.com/edgy-solutions/doc-tools.git", subdirectory = "packages/review-ledger", rev = "<full commit sha>" }
```

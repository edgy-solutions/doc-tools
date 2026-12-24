"""Compatibility shim for ``doctools_review_ledger.writer`` (the WRITE side).
The ingest must not import this module (a test forbids it)."""
from doctools_review_ledger.writer import (  # noqa: F401
    DirectoryStore,
    LedgerWriter,
    S3Store,
    open_store,
)

__all__ = [
    "DirectoryStore",
    "LedgerWriter",
    "S3Store",
    "open_store",
]

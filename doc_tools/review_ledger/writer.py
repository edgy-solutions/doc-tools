"""The review ledger, WRITE side. Used by the reviewer tool only.

Entries are created, never overwritten and never deleted: there is no method
for either. The ingest must not import this module (a test forbids it).
"""
from datetime import datetime, timezone

from doc_tools.review_ledger import (
    DEFAULT_PREFIX, UNREVIEWED, DirectoryReadStore, Entry, LedgerError, ReviewLedger,
    S3ReadStore, _safe, _split, entry_key, piece_prefix, validate,
)


class DirectoryStore(DirectoryReadStore):
    def put_new(self, key: str, data: bytes) -> None:
        path = self.root / _safe(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(path, "xb") as f:
                f.write(data)
        except FileExistsError:
            raise LedgerError(f"entry already exists: {key}") from None


class S3Store(S3ReadStore):
    def put_new(self, key: str, data: bytes) -> None:
        from botocore.exceptions import ClientError
        try:
            self._client.put_object(Bucket=self.bucket, Key=self._full(key), Body=data,
                                    IfNoneMatch="*", ContentType="application/json")
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code")
            status = e.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if code == "PreconditionFailed" or status == 412:
                raise LedgerError(f"entry already exists: {key}") from None
            raise


def open_store(location: str):
    import os
    loc = _split(location)
    if loc.startswith("s3://"):
        import boto3
        bucket, _, prefix = loc[len("s3://"):].partition("/")
        if not bucket:
            raise LedgerError("s3 location has no bucket")
        client = boto3.client("s3", endpoint_url=os.getenv("S3_ENDPOINT_URL") or None)
        return S3Store(client, bucket, prefix or DEFAULT_PREFIX)
    if loc.startswith("file://"):
        loc = loc[len("file://"):]
    return DirectoryStore(loc)


class LedgerWriter:
    def __init__(self, store, clock=None):
        self._store = store
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def record(self, *, doc_id, piece_id, text_sha256, status, reviewer_role,
               note="") -> Entry:
        when = self._clock().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        probe = Entry(doc_id, piece_id, text_sha256, status, reviewer_role, when, 1, note)
        validate(probe)
        existing = ReviewLedger(self._store).entries_for_prefix(
            piece_prefix(doc_id, piece_id, text_sha256))
        last = max(existing, key=lambda e: e.seq) if existing else None
        if last is None and status == UNREVIEWED:
            raise LedgerError("nothing to withdraw: no entry for this piece")
        if last is not None and last.status == status:
            raise LedgerError(f"already {status}")
        entry = Entry(doc_id, piece_id, text_sha256, status, reviewer_role, when,
                      (last.seq if last else 0) + 1, note)
        self._store.put_new(entry_key(entry), entry.to_json())
        return entry

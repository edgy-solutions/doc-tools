"""The review ledger, READ side only (contract: docs/contracts/playbook-structure.md).

One immutable JSON object per review decision. Nothing here can write: the
classes in this module have no put, delete or copy method, and the ingest
imports this module only. The write side is ``doc_tools.review_ledger.writer``,
used by the reviewer tool alone, and a test forbids any other import of it.

Keys carry hashes and a number, never a document or piece identifier.
"""
import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Protocol

# What the writer writes. An entry is never rewritten, so the reader also
# takes the schema before it, which had no reviewer id and no type.
SCHEMA = "review-ledger-entry/2"
SCHEMA_1 = "review-ledger-entry/1"
READABLE_SCHEMAS = (SCHEMA_1, SCHEMA)
UNREVIEWED = "unreviewed"
APPROVED = "approved"
REJECTED = "rejected"
STATUSES = (UNREVIEWED, APPROVED, REJECTED)
DEFAULT_PREFIX = "review-ledger/v1"

_SHA = re.compile(r"^[0-9a-f]{64}$")
_WHEN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_FIELDS = {"schema": str, "doc_id": str, "piece_id": str, "text_sha256": str,
           "status": str, "reviewer_role": str, "reviewed_at": str,
           "seq": int, "note": str}
# Added by schema /2. ``reviewer_id`` is required there; a type is written only
# when the piece is a proposed warning.
_FIELDS_2 = {"reviewer_id": str, "suggested_type": str, "chosen_type": str}
_OPTIONAL = ("note", "suggested_type", "chosen_type")
MAX_NOTE = 500
MAX_REVIEWER_ID = 200
# What a reviewer may choose, and what an extraction may have suggested.
CHOSEN_TYPES = ("warning", "caution", "note")
SUGGESTED_TYPES = CHOSEN_TYPES + ("untyped",)


class LedgerError(Exception):
    """A ledger problem. Messages name a key or a field, never a document,
    piece or note."""


@dataclass(frozen=True)
class Entry:
    doc_id: str
    piece_id: str
    text_sha256: str
    status: str
    reviewer_role: str
    reviewed_at: str
    seq: int
    note: str = ""
    reviewer_id: str = ""      # who decided; "" only in a schema /1 entry
    suggested_type: str = ""   # the type the extraction gave a proposed warning
    chosen_type: str = ""      # the type the reviewer approved it as
    schema: str = SCHEMA

    def to_json(self) -> bytes:
        body = {"schema": self.schema, "doc_id": self.doc_id, "piece_id": self.piece_id,
                "text_sha256": self.text_sha256, "status": self.status,
                "reviewer_role": self.reviewer_role, "reviewed_at": self.reviewed_at,
                "seq": self.seq, "note": self.note}
        if self.schema != SCHEMA_1:
            body["reviewer_id"] = self.reviewer_id
            if self.suggested_type:
                body["suggested_type"] = self.suggested_type
            if self.chosen_type:
                body["chosen_type"] = self.chosen_type
        return (json.dumps(body, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":")) + "\n").encode("utf-8")


def _h(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]


def document_prefix(doc_id: str) -> str:
    return _h(doc_id) + "/"


def piece_prefix(doc_id: str, piece_id: str, text_sha256: str) -> str:
    return document_prefix(doc_id) + _h(piece_id) + "/" + text_sha256 + "/"


def entry_key(entry: Entry) -> str:
    return piece_prefix(entry.doc_id, entry.piece_id, entry.text_sha256) + f"{entry.seq:06d}.json"


def validate(entry: Entry, key: Optional[str] = None) -> None:
    """Raise LedgerError if the entry breaks a rule. Says which rule, never the value."""
    where = key or "new entry"

    def bad(why: str):
        raise LedgerError(f"{where}: {why}")

    if not isinstance(entry.doc_id, str) or not entry.doc_id.strip():
        bad("doc_id is empty")
    if not isinstance(entry.piece_id, str) or not entry.piece_id.strip():
        bad("piece_id is empty")
    if not entry.piece_id.startswith(entry.doc_id):
        bad("piece_id does not belong to doc_id")
    if not isinstance(entry.text_sha256, str) or not _SHA.match(entry.text_sha256):
        bad("text_sha256 is not 64 lowercase hex")
    if entry.status not in STATUSES:
        bad("status is not one of the three")
    if not isinstance(entry.reviewer_role, str) or not entry.reviewer_role.strip():
        bad("reviewer_role is blank")
    if not isinstance(entry.reviewed_at, str) or not _WHEN.match(entry.reviewed_at):
        bad("reviewed_at is not a UTC time")
    if isinstance(entry.seq, bool) or not isinstance(entry.seq, int) or entry.seq < 1:
        bad("seq is not an integer of 1 or more")
    if not isinstance(entry.note, str) or len(entry.note) > MAX_NOTE or "\n" in entry.note \
            or "\r" in entry.note:
        bad(f"note is longer than {MAX_NOTE} or has a newline")
    if entry.schema not in READABLE_SCHEMAS:
        bad("schema differs")
    for name in _FIELDS_2:
        if not isinstance(getattr(entry, name), str):
            bad(f"field {name} has the wrong type")
    if entry.schema == SCHEMA_1:
        if entry.reviewer_id or entry.suggested_type or entry.chosen_type:
            bad("a schema 1 entry has no reviewer id and no type")
        return
    rid = entry.reviewer_id
    if not rid.strip() or rid != rid.strip() or len(rid) > MAX_REVIEWER_ID \
            or "\n" in rid or "\r" in rid:
        bad("reviewer_id is blank, padded, too long or has a newline")
    if entry.suggested_type and entry.suggested_type not in SUGGESTED_TYPES:
        bad("suggested_type is not a known type")
    if entry.chosen_type and entry.chosen_type not in CHOSEN_TYPES:
        bad("chosen_type is not warning, caution or note")
    # A type is chosen exactly when a proposed warning is approved. A piece
    # with no suggested type is not a proposed warning and takes no type.
    if entry.chosen_type and not entry.suggested_type:
        bad("chosen_type given for a piece with no suggested_type")
    if entry.chosen_type and entry.status != APPROVED:
        bad("chosen_type given with a status that is not approved")
    if entry.suggested_type and entry.status == APPROVED and not entry.chosen_type:
        bad("approving a proposed warning needs a chosen_type")


def parse_entry(data: bytes, key: str) -> Entry:
    def bad(why: str):
        raise LedgerError(f"{key}: {why}")

    try:
        raw = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        bad("not JSON")
    if not isinstance(raw, dict):
        bad("not a JSON object")
    schema = raw.get("schema")
    if schema not in READABLE_SCHEMAS:
        bad("schema differs")
    fields = dict(_FIELDS) if schema == SCHEMA_1 else {**_FIELDS, **_FIELDS_2}
    extra = set(raw) - set(fields)
    if extra:
        bad("unknown key in entry")
    for name, typ in fields.items():
        if name in _OPTIONAL and name not in raw:
            continue
        if name not in raw:
            bad(f"field {name} is missing")
        v = raw[name]
        if not isinstance(v, typ) or (typ is int and isinstance(v, bool)):
            bad(f"field {name} has the wrong type")
    entry = Entry(doc_id=raw["doc_id"], piece_id=raw["piece_id"],
                  text_sha256=raw["text_sha256"], status=raw["status"],
                  reviewer_role=raw["reviewer_role"], reviewed_at=raw["reviewed_at"],
                  seq=raw["seq"], note=raw.get("note", ""),
                  reviewer_id=raw.get("reviewer_id", ""),
                  suggested_type=raw.get("suggested_type", ""),
                  chosen_type=raw.get("chosen_type", ""), schema=schema)
    for name in ("suggested_type", "chosen_type"):
        if name in raw and not raw[name]:
            bad(f"field {name} is empty; leave it out")
    validate(entry, key)
    if key != entry_key(entry):
        bad("entry is not at the key its content names")
    return entry


# ---- read-only stores ------------------------------------------------------

class ReadStore(Protocol):
    def list(self, prefix: str) -> list[str]: ...

    def get(self, key: str) -> bytes: ...


def _safe(key: str) -> str:
    if ".." in key.split("/") or key.startswith("/") or "\\" in key:
        raise LedgerError("a key may not climb out of the store")
    return key


class DirectoryReadStore:
    def __init__(self, root):
        self.root = Path(root)

    def list(self, prefix: str) -> list[str]:
        d = self.root / _safe(prefix)
        if not d.is_dir():
            return []
        return sorted(p.relative_to(self.root).as_posix() for p in d.rglob("*.json")
                      if p.is_file())

    def get(self, key: str) -> bytes:
        return (self.root / _safe(key)).read_bytes()


class S3ReadStore:
    def __init__(self, client, bucket: str, prefix: str = DEFAULT_PREFIX):
        self._client = client
        self.bucket = bucket
        self.prefix = prefix.strip("/")

    def _full(self, key: str) -> str:
        return f"{self.prefix}/{_safe(key)}" if self.prefix else _safe(key)

    def list(self, prefix: str) -> list[str]:
        strip = f"{self.prefix}/" if self.prefix else ""
        out = []
        pages = self._client.get_paginator("list_objects_v2").paginate(
            Bucket=self.bucket, Prefix=self._full(prefix))
        for page in pages:
            for obj in page.get("Contents", []) or []:
                k = obj["Key"]
                if k.endswith(".json"):
                    out.append(k[len(strip):] if strip and k.startswith(strip) else k)
        return sorted(out)

    def get(self, key: str) -> bytes:
        return self._client.get_object(Bucket=self.bucket, Key=self._full(key))["Body"].read()


def _split(location: str):
    loc = (location or "").strip()
    if not loc:
        raise LedgerError("no ledger location given")
    return loc


def open_read_store(location: str) -> ReadStore:
    loc = _split(location)
    if loc.startswith("s3://"):
        import boto3
        bucket, _, prefix = loc[len("s3://"):].partition("/")
        if not bucket:
            raise LedgerError("s3 location has no bucket")
        client = boto3.client("s3", endpoint_url=os.getenv("S3_ENDPOINT_URL") or None)
        return S3ReadStore(client, bucket, prefix or DEFAULT_PREFIX)
    if loc.startswith("file://"):
        loc = loc[len("file://"):]
    return DirectoryReadStore(loc)


# ---- reading a document's review -------------------------------------------

@dataclass(frozen=True)
class Status:
    status: str
    reviewer_role: str = ""
    reviewed_at: str = ""
    chosen_type: str = ""


class DocumentReview:
    def __init__(self, entries):
        self._entries = tuple(entries)
        latest: dict = {}
        for e in self._entries:
            k = (e.piece_id, e.text_sha256)
            if k not in latest or e.seq > latest[k].seq:
                latest[k] = e
        self._latest = latest

    @property
    def entries(self) -> tuple:
        return self._entries

    def __len__(self) -> int:
        return len(self._entries)

    def latest(self) -> dict:
        """(piece_id, text_sha256) -> the entry with the highest seq."""
        return dict(self._latest)

    def status(self, piece_id: str, text_sha256: str) -> Status:
        e = self._latest.get((piece_id, text_sha256))
        if e is None:
            return Status(UNREVIEWED)
        return Status(e.status, e.reviewer_role, e.reviewed_at, e.chosen_type)


class ReviewLedger:
    def __init__(self, store: ReadStore):
        self._store = store

    def entries_for_prefix(self, prefix: str) -> list:
        return [parse_entry(self._store.get(k), k) for k in self._store.list(prefix)]

    def for_document(self, doc_id: str) -> DocumentReview:
        """Every entry for one document. Raises on ANY malformed entry, on an
        entry for another document, and on a gap in a piece's sequence.

        It raises rather than skips because a skipped entry could be the one
        that rejected a piece, and skipping it would show the piece again.
        """
        entries = self.entries_for_prefix(document_prefix(doc_id))
        seqs: dict = {}
        for e in entries:
            # A backstop: parse_entry's key check already refuses an entry whose
            # key does not match its own doc_id, so this cannot fire today.
            if e.doc_id != doc_id:
                raise LedgerError(f"{document_prefix(doc_id)}: an entry names another document")
            seqs.setdefault((e.piece_id, e.text_sha256), []).append(e.seq)
        for pair, s in seqs.items():
            if sorted(s) != list(range(1, len(s) + 1)):
                raise LedgerError(
                    f"{piece_prefix(doc_id, pair[0], pair[1])}: sequence has a gap or a repeat")
        return DocumentReview(entries)


def apply_review(rows: list, review: Optional[DocumentReview]):
    """Return new rows with review status on those that need review, and counts.

    A structural piece (review_required false) is returned unchanged: an entry
    against it changes nothing, and is counted.
    """
    out, c = [], {"review_required": 0, "approved": 0, "rejected": 0, "unreviewed": 0}
    by_pair: dict = {}
    for row in rows:
        new = dict(row)
        by_pair.setdefault((row.get("piece_id"), row.get("text_sha256")), []).append(
            bool(row.get("review_required")))
        if row.get("review_required"):
            st = (review.status(row["piece_id"], row["text_sha256"]) if review
                  else Status(UNREVIEWED))
            new["review_status"] = st.status
            new["reviewer_role"] = st.reviewer_role
            new["reviewed_at"] = st.reviewed_at
            # The type the reviewer chose, beside the piece's own. Nothing
            # replaces the piece's type with it yet. The reviewer's id stays
            # in the ledger and is never put on a row.
            new["review_chosen_type"] = st.chosen_type
            c["review_required"] += 1
            c[st.status] += 1
        out.append(new)
    ignored = unmatched = 0
    if review:
        for pair, e in review.latest().items():
            flags = by_pair.get(pair)
            if flags is None:
                unmatched += 1
            elif e.status != UNREVIEWED and not any(flags):
                ignored += 1
    c.update({"entries_read": len(review) if review else 0,
              "entries_ignored_structural": ignored, "entries_unmatched": unmatched})
    return out, c

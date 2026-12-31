"""Stores one document's pieces: create-only, and a replace with no caller (contract
``docs/contracts/playbook-structure.md`` sections 2, 3 and 7; architect rulings
of 2026-12-28 on the piece writer).

What is written
---------------
* Neo4j: one node per piece, labelled ``:Piece`` plus the document's domain
  label, keyed on ``piece_id``. It carries the stamped row (source, path,
  revision, access scope, lines, text and its hash), a ``review_status`` and the
  owner stamp ``written_by``. It carries NO ``uri``: the XML sync wipe and the
  answer store's ``:Source`` shape both match on ``uri``, so neither can catch a
  piece. A ``PART_OF`` edge runs from each piece to its parent, inside the one
  document only.
* Weaviate, in its own collection (ruling 1): one row per procedure (its steps
  and the warnings attached to the procedure or to one of its steps, in line
  order) and one row per term. Each row carries the access scope, the review
  status and an ``ingest_id``. Every row must have a vector: a row that cannot be
  embedded refuses the whole document before anything is written.

Create-only
-----------
``write_new_document``: a document that already has a piece in either store is
REFUSED (``PiecesExistError``) and nothing is written. This is the only writer
the playbook asset calls.

The create path's one delete
----------------------------
The Weaviate rows are inserted before the Neo4j transaction. If that
transaction fails, the rows THIS CALL inserted are deleted by the uuids it
minted, and nothing else: no filter, no other document, no older row.
Without it a failed transaction would leave vector rows for a document with
no pieces, and every later run would refuse that document.

Replace (no caller)
-------------------
``replace_document`` replaces a document's pieces in one Neo4j transaction
(``_replace_in_transaction``). NOTHING CALLS IT: re-ingest is frozen, and a
test fails if any other module under ``doc_tools`` names it. The old pieces are
selected by ``doc_id`` equality, refused unless every one carries only
``:Piece`` and this domain's label, carries this module's owner stamp and has
no edge to a node outside the document, then deleted by the element ids just
selected; the count deleted, the count left, the new pieces by kind, their
edges and the other documents' piece count are all checked before the commit.
Its Weaviate side inserts the new rows first, under the new ``ingest_id``, and
deletes the document's rows of every other ingest only after the commit, so a
failure leaves duplicates for a time, never a gap.

Not built here: tool mentions and their canonical nodes (``:Tool`` is already a
uri-keyed label written by the S1000D path, so the canonical label needs its
own ruling), a file narrowing its scope, and the status-only update.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Callable, Optional

#: The vector collection for pieces. New, so every property below exists from
#: the create; ``DocumentChunk`` is not touched.
COLLECTION = "DocumentPiece"
#: The owner stamp on every node this module writes.
WRITTEN_BY = "piece-writer"
#: The review status of a piece that needs no review (a structure piece).
NOT_REQUIRED = "not_required"
REVIEWED = ("approved", "rejected", "unreviewed")
KINDS = ("section", "procedure", "step", "warning", "term")
#: A vector row containing a piece of the earlier status carries that status.
_ROLLUP_ORDER = ("rejected", "unreviewed", "approved", NOT_REQUIRED)

_LABEL_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_STAMP_FIELDS = ("source", "path", "revision", "access_scope", "text_sha256")
_SCALARS = (str, int, float, bool)

PROPERTIES = (
    ("text", "TEXT"), ("doc_id", "TEXT"), ("piece_id", "TEXT"),
    ("piece_ids", "TEXT_ARRAY"), ("kind", "TEXT"), ("domain", "TEXT"),
    ("access_scope", "TEXT"), ("review_status", "TEXT"), ("ingest_id", "TEXT"),
    ("text_sha256", "TEXT"), ("source", "TEXT"), ("path", "TEXT"),
    ("revision", "TEXT"), ("section_id", "TEXT"), ("heading_path", "TEXT_ARRAY"),
)


class PieceWriteError(RuntimeError):
    """A document's pieces were refused or could not be written whole.

    ``checks`` names what failed; the message carries names and counts only,
    never a piece's text.
    """

    def __init__(self, doc_id: str, checks: list[str], detail: str = ""):
        self.doc_id, self.checks, self.detail = doc_id, list(checks), detail
        super().__init__(f"{doc_id}: pieces refused ({', '.join(self.checks)})"
                         + (f": {detail}" if detail else ""))


class PiecesExistError(PieceWriteError):
    """The document already has pieces, and this writer only creates."""

    def __init__(self, doc_id: str, store: str):
        self.store = store
        super().__init__(doc_id, ["pieces_exist"], f"already has pieces in {store}")


def _domain_label(value: str) -> str:
    """The domain label, refused unless it is an upper-case identifier (ADR-0212)."""
    if not isinstance(value, str) or not _LABEL_RE.match(value):
        raise ValueError("a domain label must be an upper-case identifier")
    return value


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _property_value(value):
    """A Neo4j-storable value: a scalar, a list of scalars, or JSON text."""
    if value is None or isinstance(value, _SCALARS):
        return value
    if isinstance(value, (list, tuple)) and all(isinstance(v, _SCALARS) for v in value):
        kinds = {type(v) for v in value}
        if len(kinds) <= 1:
            return list(value)
    return json.dumps(value, sort_keys=True, default=str)


def node_rows(rows: list[dict], doc_id: str) -> list[dict]:
    """Check one document's stamped rows and return the nodes to write.

    Raises ``PieceWriteError`` naming every check that failed. The checks are
    the write side of conservation: the extractor's own checks ran before the
    rows were stamped.
    """
    failed: list[str] = []

    def fail(name):
        if name not in failed:
            failed.append(name)

    if not rows:
        raise PieceWriteError(doc_id, ["empty"])
    ids = [r.get("piece_id") for r in rows]
    if len(set(ids)) != len(ids):
        fail("piece_id_unique")
    known = set(ids)
    scopes = set()
    out = []
    for r in rows:
        if r.get("doc_id") != doc_id:
            fail("doc_id")
        pid = r.get("piece_id")
        if not isinstance(pid, str) or not pid.startswith(doc_id) or pid == doc_id:
            fail("piece_id_prefix")
        if r.get("kind") not in KINDS:
            fail("kind")
        parent = r.get("parent_id")
        if r.get("kind") == "section":
            if parent != doc_id and parent not in known:
                fail("parent")
        elif parent not in known:
            fail("parent")
        if any(not str(r.get(f) or "").strip() for f in _STAMP_FIELDS):
            fail("stamp")
        if not isinstance(r.get("text"), str) or _sha(r.get("text", "")) != r.get("text_sha256"):
            fail("text_hash")
        scopes.add(r.get("access_scope"))
        if r.get("review_required"):
            status = r.get("review_status")
            if status not in REVIEWED:
                fail("review")
        else:
            status = NOT_REQUIRED
        node = {k: _property_value(v) for k, v in r.items()}
        node.update({"review_status": status, "written_by": WRITTEN_BY})
        node.pop("uri", None)
        out.append(node)
    if len(scopes) > 1:
        fail("scope")
    if failed:
        raise PieceWriteError(doc_id, failed)
    return out


def _rollup(statuses) -> str:
    for status in _ROLLUP_ORDER:
        if status in statuses:
            return status
    return NOT_REQUIRED


def vector_rows(nodes: list[dict], *, domain: str, ingest_id: str) -> list[dict]:
    """One row per procedure and one per term (contract section 2).

    A procedure's row joins, in line order, its steps (every step whose parent
    chain reaches it) and the warnings attached to it or to one of those steps.
    Raises ``PieceWriteError`` if a step or an attached warning would land in no
    row, or in more than one.
    """
    by_id = {n["piece_id"]: n for n in nodes}
    doc_id = nodes[0]["doc_id"]

    def procedure_of(node) -> Optional[str]:
        seen = set()
        while node is not None and node["piece_id"] not in seen:
            seen.add(node["piece_id"])
            if node["kind"] == "procedure":
                return node["piece_id"]
            if node["kind"] not in ("step", "warning"):
                return None
            node = by_id.get(node["parent_id"])
        return None

    members: dict[str, list[dict]] = {n["piece_id"]: [] for n in nodes
                                      if n["kind"] == "procedure"}
    placed = expected = 0
    for n in nodes:
        if n["kind"] not in ("step", "warning"):
            continue
        owner = procedure_of(n)
        if n["kind"] == "step" or by_id.get(n["parent_id"], {}).get("kind") in ("step", "procedure"):
            expected += 1
        if owner is not None:
            members[owner].append(n)
            placed += 1
    if placed != expected:
        raise PieceWriteError(doc_id, ["vector_rows"],
                              f"{expected} steps and attached warnings, {placed} placed")

    rows = []
    for n in nodes:
        if n["kind"] == "procedure":
            parts = sorted(members[n["piece_id"]], key=lambda p: (p.get("first_line") or 0))
            parts = parts or [n]
            text = "\n".join(p["text"] for p in parts)
            statuses = {n["review_status"], *(p["review_status"] for p in parts)}
            ids = [n["piece_id"], *(p["piece_id"] for p in parts if p is not n)]
        elif n["kind"] == "term":
            text, statuses, ids = n["text"], {n["review_status"]}, [n["piece_id"]]
        else:
            continue
        rows.append({
            "text": text, "doc_id": doc_id, "piece_id": n["piece_id"],
            "piece_ids": ids, "kind": n["kind"], "domain": domain,
            "access_scope": n["access_scope"], "review_status": _rollup(statuses),
            "ingest_id": ingest_id, "text_sha256": _sha(text),
            "source": n["source"], "path": n["path"], "revision": n["revision"],
            "section_id": n.get("section_id") or "",
            "heading_path": [str(h) for h in (n.get("heading_path") or [])],
        })
    return rows


def row_uuid(row: dict) -> str:
    """A vector row's uuid: its piece, its text and the ingest that wrote it."""
    from weaviate.util import generate_uuid5
    return str(generate_uuid5(f"{row['piece_id']}|{row['text_sha256']}|{row['ingest_id']}"))


def ensure_piece_collection(client, name: str = COLLECTION) -> None:
    """Create the piece collection with every property, or check one that exists.

    There is no add-property arm: this collection is created by this module
    only, so an existing one missing a property was not made here, and it is
    refused rather than repaired.
    """
    import weaviate.classes as wvc

    if not client.collections.exists(name):
        client.collections.create(name=name, properties=[
            wvc.config.Property(name=prop, data_type=getattr(wvc.config.DataType, kind))
            for prop, kind in PROPERTIES])
        return
    have = {p.name for p in client.collections.get(name).config.get().properties}
    missing = [prop for prop, _ in PROPERTIES if prop not in have]
    if missing:
        raise PieceWriteError("-", ["collection"],
                              f"{name} exists without {len(missing)} piece properties")


def _doc_filter(doc_id: str, ingest_id: Optional[str] = None, other_ingests: bool = False):
    from weaviate.classes.query import Filter
    where = Filter.by_property("doc_id").equal(doc_id)
    if ingest_id is not None:
        by_ingest = Filter.by_property("ingest_id")
        where = where & (by_ingest.not_equal(ingest_id) if other_ingests
                         else by_ingest.equal(ingest_id))
    return where


def _rows_in_collection(collection, doc_id: str, ingest_id: Optional[str] = None,
                        other_ingests: bool = False) -> int:
    result = collection.aggregate.over_all(
        filters=_doc_filter(doc_id, ingest_id, other_ingests), total_count=True)
    return int(result.total_count or 0)


def _count(tx, query: str, **params) -> int:
    record = tx.run(query, **params).single()
    return int(record["n"]) if record else 0


_OTHER_DOCUMENTS = "MATCH (p:Piece) WHERE p.doc_id <> $doc_id RETURN count(p) AS n"
# The replace's statements, each named so a test can pin it word for word: a
# widened WHERE in the delete or in the crossing probe would pass a test that
# reads a substring or a node pattern.
_COUNT_DOCUMENT = "MATCH (p:Piece {doc_id: $doc_id}) RETURN count(p) AS n"
_SELECT_OLD = (
    "MATCH (p:Piece {doc_id: $doc_id}) "
    "RETURN elementId(p) AS id, labels(p) AS labels, p.written_by AS written_by")
_CROSSING_EDGES = (
    "MATCH (p:Piece {doc_id: $doc_id})-[r]-(o) "
    "WHERE NOT o:Piece OR o.doc_id <> $doc_id RETURN count(r) AS n")
_DELETE_SELECTED = (
    "MATCH (p:Piece {doc_id: $doc_id}) WHERE elementId(p) IN $ids "
    "DETACH DELETE p RETURN count(*) AS n")
_PART_OF_EDGES = (
    "MATCH (c:Piece {doc_id: $doc_id}) WHERE c.parent_id <> $doc_id "
    "MATCH (p:Piece {doc_id: $doc_id, piece_id: c.parent_id}) "
    "CREATE (c)-[:PART_OF]->(p) RETURN count(*) AS n")


def _create_pieces(tx, plan: dict) -> tuple[dict, int]:
    """Create the planned nodes and their ``PART_OF`` edges; return what was made."""
    label = _domain_label(plan["domain_label"])
    made = tx.run(
        f"UNWIND $rows AS r CREATE (p:Piece:{label}) SET p = r "
        "RETURN p.kind AS kind, count(p) AS n", rows=plan["nodes"])
    written = {rec["kind"]: int(rec["n"]) for rec in made}
    edges = _count(tx, _PART_OF_EDGES, doc_id=plan["doc_id"])
    return written, edges


def _check_made(plan: dict, written: dict, edges: int, others_before: int,
                others_after: int) -> list[str]:
    failed = []
    if written != plan["planned_by_kind"]:
        failed.append("written_by_kind")
    if edges != plan["planned_edges"]:
        failed.append("part_of_edges")
    if others_after != others_before:
        failed.append("other_documents")
    return failed


def _create_in_transaction(tx, plan: dict) -> dict:
    """Write one document's pieces inside one Neo4j transaction.

    Raising rolls the whole transaction back, so the document gets every piece
    or none. The counts are checked here, before the commit.
    """
    doc_id = plan["doc_id"]
    if _count(tx, "MATCH (p:Piece {doc_id: $doc_id}) RETURN count(p) AS n", doc_id=doc_id):
        raise PiecesExistError(doc_id, "neo4j")
    others_before = _count(tx, _OTHER_DOCUMENTS, doc_id=doc_id)
    written, edges = _create_pieces(tx, plan)
    others_after = _count(tx, _OTHER_DOCUMENTS, doc_id=doc_id)
    failed = _check_made(plan, written, edges, others_before, others_after)
    if failed:
        raise PieceWriteError(doc_id, failed, "the transaction is rolled back")
    return {"by_kind": written, "edges": edges}


def _replace_in_transaction(tx, plan: dict) -> dict:
    """Replace one document's pieces inside one Neo4j transaction.

    The old pieces are selected by ``doc_id`` equality and the owner stamp,
    and refused unless every one is a piece of this document and nothing else:
    only ``:Piece`` and this domain's label, written by this module, and with
    no edge to or from a node outside the document. Only then are they deleted,
    by the element ids just selected, and the new pieces created. A failed
    refusal or count check raises, and the transaction is rolled back.
    """
    doc_id = plan["doc_id"]
    label = _domain_label(plan["domain_label"])
    old = list(tx.run(_SELECT_OLD, doc_id=doc_id))
    failed = []
    if any(set(rec["labels"]) - {"Piece", label} for rec in old):
        failed.append("foreign_label")
    if any(rec["written_by"] != WRITTEN_BY for rec in old):
        failed.append("unowned")
    crossing = _count(tx, _CROSSING_EDGES, doc_id=doc_id)
    if crossing:
        failed.append("crossing_edge")
    if failed:
        raise PieceWriteError(doc_id, failed, "nothing is deleted")
    others_before = _count(tx, _OTHER_DOCUMENTS, doc_id=doc_id)
    ids = [rec["id"] for rec in old]
    deleted = _count(tx, _DELETE_SELECTED, doc_id=doc_id, ids=ids)
    remaining = _count(tx, _COUNT_DOCUMENT, doc_id=doc_id)
    written, edges = _create_pieces(tx, plan)
    others_after = _count(tx, _OTHER_DOCUMENTS, doc_id=doc_id)
    failed = _check_made(plan, written, edges, others_before, others_after)
    if deleted != len(ids):
        failed.append("deleted")
    if remaining:
        failed.append("old_pieces_remain")
    if failed:
        raise PieceWriteError(doc_id, failed, "the transaction is rolled back")
    return {"by_kind": written, "edges": edges, "deleted": deleted}


def _prepare(rows: list[dict], *, doc_id: str, domain: str, domain_label: str,
             ingest_id: str, embed) -> tuple[dict, list, list]:
    """Check the rows and embed every vector row. Writes nothing."""
    if embed is None:
        from doc_tools.utils.embed import embed_document as embed
    _domain_label(domain_label)
    if not str(ingest_id or "").strip():
        raise PieceWriteError(doc_id, ["ingest_id"])
    nodes = node_rows(rows, doc_id)
    vrows = vector_rows(nodes, domain=domain, ingest_id=ingest_id)
    vectors = []
    for row in vrows:
        try:
            vector = embed(row["text"]) if row["text"] else None
        except Exception as e:
            raise PieceWriteError(doc_id, ["vector"], type(e).__name__) from e
        if not vector:
            raise PieceWriteError(doc_id, ["vector"], "a row has no vector")
        vectors.append(vector)
    planned_by_kind: dict[str, int] = {}
    for n in nodes:
        planned_by_kind[n["kind"]] = planned_by_kind.get(n["kind"], 0) + 1
    plan = {"doc_id": doc_id, "domain_label": domain_label, "nodes": nodes,
            "planned_by_kind": planned_by_kind,
            "planned_edges": sum(1 for n in nodes if n["parent_id"] != doc_id)}
    return plan, vrows, vectors


def _insert_rows(coll, doc_id: str, vrows: list, vectors: list, inserted: list,
                 ingest_id: str) -> None:
    for row, vector in zip(vrows, vectors):
        uuid = row_uuid(row)
        coll.data.insert(uuid=uuid, properties=row, vector=vector)
        inserted.append(uuid)
    stored = _rows_in_collection(coll, doc_id, ingest_id)
    if stored != len(vrows):
        raise PieceWriteError(doc_id, ["vector_count"],
                              f"{len(vrows)} inserted, {stored} stored")


def _undo_and_raise(e: BaseException, coll, doc_id: str, inserted: list) -> None:
    undone = _undo(coll, inserted)
    if undone != len(inserted) and isinstance(e, Exception):
        raise PieceWriteError(
            doc_id, [*getattr(e, "checks", [type(e).__name__]), "undo"],
            f"{len(inserted)} vector rows inserted, {undone} deleted") from e
    raise e


def _review_counts(nodes: list[dict]) -> dict:
    review: dict[str, int] = {}
    for n in nodes:
        review[n["review_status"]] = review.get(n["review_status"], 0) + 1
    return review


def write_new_document(neo4j_client, weaviate_client, rows: list[dict], *,
                       doc_id: str, domain: str, domain_label: str, ingest_id: str,
                       collection: str = COLLECTION,
                       embed: Optional[Callable[[str], list]] = None) -> dict:
    """Write a document that has no pieces yet. Returns the counts written.

    Order: check the rows, build and embed every vector row (no write yet),
    refuse if either store already holds the document, insert the vector rows
    and count them, then write the nodes in one transaction. Raises
    ``PiecesExistError`` or ``PieceWriteError``; on a raise after the vector
    insert, the rows this call inserted are deleted by their uuids.
    """
    plan, vrows, vectors = _prepare(rows, doc_id=doc_id, domain=domain,
                                    domain_label=domain_label, ingest_id=ingest_id,
                                    embed=embed)
    ensure_piece_collection(weaviate_client, collection)
    coll = weaviate_client.collections.get(collection)
    if _rows_in_collection(coll, doc_id):
        raise PiecesExistError(doc_id, "weaviate")
    if _count_existing(neo4j_client, doc_id):
        raise PiecesExistError(doc_id, "neo4j")

    inserted: list[str] = []
    try:
        _insert_rows(coll, doc_id, vrows, vectors, inserted, ingest_id)
        written = neo4j_client.execute_write(lambda tx: _create_in_transaction(tx, plan))
    except BaseException as e:
        _undo_and_raise(e, coll, doc_id, inserted)

    return {"pieces": len(plan["nodes"]), "by_kind": written["by_kind"],
            "edges": written["edges"], "vector_rows": len(vrows),
            "review": _review_counts(plan["nodes"])}


def replace_document(neo4j_client, weaviate_client, rows: list[dict], *,
                     doc_id: str, domain: str, domain_label: str, ingest_id: str,
                     collection: str = COLLECTION,
                     embed: Optional[Callable[[str], list]] = None) -> dict:
    """Replace a document's pieces with ``rows`` (contract section 7).

    NOT CALLED ANYWHERE. Re-ingest is frozen; this function exists to be
    reviewed and tested, and a test fails if any module under ``doc_tools``
    other than this one names it.

    Order: check and embed (no write); insert the new vector rows under the
    new ``ingest_id`` and count them; replace the nodes in one transaction
    (``_replace_in_transaction``); then delete this document's vector rows of
    every OTHER ingest and count what is left. A failure before the commit
    deletes the rows this call inserted, by their uuids. A failure in the last
    step leaves old and new rows side by side, never a gap, and is raised with
    the counts.
    """
    plan, vrows, vectors = _prepare(rows, doc_id=doc_id, domain=domain,
                                    domain_label=domain_label, ingest_id=ingest_id,
                                    embed=embed)
    ensure_piece_collection(weaviate_client, collection)
    coll = weaviate_client.collections.get(collection)
    if _rows_in_collection(coll, doc_id, ingest_id):
        raise PieceWriteError(doc_id, ["ingest_id_reused"])

    inserted: list[str] = []
    try:
        _insert_rows(coll, doc_id, vrows, vectors, inserted, ingest_id)
        written = neo4j_client.execute_write(lambda tx: _replace_in_transaction(tx, plan))
    except BaseException as e:
        _undo_and_raise(e, coll, doc_id, inserted)

    stale_before = _rows_in_collection(coll, doc_id, ingest_id, other_ingests=True)
    try:
        coll.data.delete_many(where=_doc_filter(doc_id, ingest_id, other_ingests=True))
    except Exception as e:
        raise PieceWriteError(doc_id, ["vector_cleanup"],
                              f"{stale_before} older rows not deleted: {type(e).__name__}") from e
    stale_after = _rows_in_collection(coll, doc_id, ingest_id, other_ingests=True)
    current = _rows_in_collection(coll, doc_id, ingest_id)
    if stale_after or current != len(vrows):
        raise PieceWriteError(doc_id, ["vector_cleanup"],
                              f"{stale_after} older rows remain, {current} of {len(vrows)} new")
    return {"pieces": len(plan["nodes"]), "by_kind": written["by_kind"],
            "edges": written["edges"], "deleted": written["deleted"],
            "vector_rows": len(vrows), "vector_rows_deleted": stale_before,
            "review": _review_counts(plan["nodes"])}


def _count_existing(neo4j_client, doc_id: str) -> int:
    rows = neo4j_client.execute_query(
        "MATCH (p:Piece {doc_id: $doc_id}) RETURN count(p) AS n", {"doc_id": doc_id})
    rows = list(rows or [])
    return int(rows[0].get("n", 0)) if rows else 0


def _undo(coll, inserted: list[str]) -> int:
    """Delete exactly the rows this call inserted, by uuid. Returns how many."""
    done = 0
    for uuid in inserted:
        try:
            coll.data.delete_by_id(uuid)
            done += 1
        except Exception:
            pass
    return done

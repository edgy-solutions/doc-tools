"""Stores one document's pieces: create-only, plus a replace and a status-only
update that nothing calls yet (contract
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

Indexes
-------
Each write first creates the Neo4j indexes on ``:Piece`` ``doc_id``,
``piece_id`` and ``parent_id`` if absent (``ensure_piece_indexes``). A failure refuses the
document before anything is written. Nothing here drops an index.

One page, one name
------------------
A document whose rows carry ``page_iri`` is refused (``page_iri_taken``) while
another document's pieces in the store carry the same value, and a lookup that
fails refuses it too (``page_iri_lookup``). The check runs before the vector
insert and again inside the transaction.

The authority is the name record (saf, 2027-01-02): one ``:PageName`` node per
name, unique on ``page_iri`` by a constraint created before the write, holding
the name and its owning ``doc_id`` and nothing else. The write that stores a
document's pieces claims its name in the same transaction (``MERGE``); a name
another document holds refuses the whole transaction, so of two writes racing
for one name one commits and the other is rolled back, and its vector rows are
deleted as for any failed transaction. A replace that drops or changes the name
releases the old one in its own transaction. A page that moves to another
document is refused until ``move_document`` retires the old document's pieces,
and that one transaction hands the name over: a name is never free while its
old pieces stand, and never held by a document with no pieces. The record is
not a ``:Piece`` and carries no ``uri``, so nothing that reads, walks, searches
or lists pieces meets it.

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

Status-only update (no caller)
------------------------------
``update_review_status`` carries later review decisions, keyed on
``piece_id`` and ``text_sha256`` as the review ledger keys them, to both
stores. It MATCHes and SETs ``review_status`` and nothing else: it never
creates and never deletes. A decision about text a piece no longer has matches
nothing and refuses the whole update. Each affected vector row is PATCHed, by
uuid, to the roll-up of its pieces' statuses. Nothing calls it yet.

Not built here: tool mentions and their canonical nodes (``:Tool`` is already a
uri-keyed label written by the S1000D path, so the canonical label needs its
own ruling), a file narrowing its scope, and any caller of the replace or of
the status-only update.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Callable, Optional

from doc_tools.utils.md_structure import page_iri_ok

#: The vector collection for pieces. New, so every property below exists from
#: the create; ``DocumentChunk`` is not touched.
COLLECTION = "DocumentPiece"
#: The owner stamp on every node this module writes.
WRITTEN_BY = "piece-writer"
#: The review status of a piece that needs no review (a structure piece).
NOT_REQUIRED = "not_required"
REVIEWED = ("approved", "rejected", "unreviewed")
KINDS = ("section", "procedure", "step", "warning", "term")
#: On every procedure and section node: how many warnings it holds (see
#: ``_stamp_warning_counts``), for a reader to compare with the warnings it finds.
WARNING_COUNT = "warning_count"
#: A vector row containing a piece of the earlier status carries that status.
_ROLLUP_ORDER = ("rejected", "unreviewed", "approved", NOT_REQUIRED)

_LABEL_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_STAMP_FIELDS = ("source", "path", "revision", "access_scope", "text_sha256")
_SCALARS = (str, int, float, bool)
#: A row with no ``page_iri`` key: not a documentation page.
_NO_PAGE = object()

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
    page_iris = set()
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
        if WARNING_COUNT in r:
            fail("warning_count_supplied")
        if not isinstance(r.get("text"), str) or _sha(r.get("text", "")) != r.get("text_sha256"):
            fail("text_hash")
        scopes.add(r.get("access_scope"))
        # A documentation page's pieces all name their page, or none does: the
        # reader gates on it, and a mix would let one piece be read as another.
        page_iris.add(r["page_iri"] if "page_iri" in r else _NO_PAGE)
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
    if page_iris != {_NO_PAGE} and (len(page_iris) > 1
                                    or not page_iri_ok(next(iter(page_iris)))):
        fail("page_iri")
    if not failed:
        _stamp_warning_counts(out, fail)
    if failed:
        raise PieceWriteError(doc_id, failed)
    return out


def _procedure_of(node, by_id: dict) -> Optional[str]:
    """The procedure a step or warning belongs to, through its parent chain."""
    seen = set()
    while node is not None and node["piece_id"] not in seen:
        seen.add(node["piece_id"])
        if node["kind"] == "procedure":
            return node["piece_id"]
        if node["kind"] not in ("step", "warning"):
            return None
        node = by_id.get(node["parent_id"])
    return None


def _stamp_warning_counts(nodes: list[dict], fail) -> None:
    """Set ``warning_count`` on every procedure and section node.

    A procedure counts the warnings attached to it or to one of its steps; a
    section counts the warnings attached to the section itself. So every
    warning is counted on exactly one node, and a reader can refuse a procedure
    or section whose stored count differs from the warnings it finds. The
    writer computes the count and never takes one from a row. A warning that
    cannot be placed on exactly one counted node refuses the document
    (``warning_count``): its count could not be stated truthfully.
    """
    by_id = {n["piece_id"]: n for n in nodes}
    counts = {n["piece_id"]: 0 for n in nodes if n["kind"] in ("procedure", "section")}
    warnings = 0
    for n in nodes:
        if n["kind"] != "warning":
            continue
        warnings += 1
        target = by_id.get(n["parent_id"])
        if target is not None and target["kind"] == "section":
            owner = target["piece_id"]
        elif target is not None and target["kind"] in ("procedure", "step"):
            owner = _procedure_of(target, by_id)
        else:
            owner = None
        if owner is None:
            fail("warning_count")
            continue
        counts[owner] += 1
    if sum(counts.values()) != warnings:
        fail("warning_count")
    for n in nodes:
        if n["piece_id"] in counts:
            n[WARNING_COUNT] = counts[n["piece_id"]]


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
        return _procedure_of(node, by_id)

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


#: The indexes a reader selects pieces by: a document's pieces by ``doc_id``,
#: one piece by ``piece_id``, a piece's children by ``parent_id`` (build-linux,
#: #1045), and the pieces of one page by ``page_iri`` (build-linux, #1049), which
#: the early piece check reads too. Each is created ``IF NOT EXISTS`` and never
#: dropped here.
PIECE_INDEXES = (
    "CREATE INDEX piece_doc_id IF NOT EXISTS FOR (p:Piece) ON (p.doc_id)",
    "CREATE INDEX piece_piece_id IF NOT EXISTS FOR (p:Piece) ON (p.piece_id)",
    "CREATE INDEX piece_parent_id IF NOT EXISTS FOR (p:Piece) ON (p.parent_id)",
    "CREATE INDEX piece_page_iri IF NOT EXISTS FOR (p:Piece) ON (p.page_iri)",
)

#: The name record (saf, 2027-01-02): one per page name, holding the name and
#: the owning ``doc_id`` only. Store bookkeeping, never a ``:Piece``.
NAME_LABEL = "PageName"
#: Serialises a claim: two transactions that MERGE one name meet at this
#: constraint, and the second sees the first's record once it commits.
PAGE_NAME_CONSTRAINT = ("CREATE CONSTRAINT page_name_unique IF NOT EXISTS "
                        "FOR (n:PageName) REQUIRE n.page_iri IS UNIQUE")


def ensure_piece_indexes(neo4j_client, doc_id: str, page_named: bool = False) -> None:
    """Create the piece indexes if absent. Runs before anything is written.

    A statement that fails refuses the document (``index``), as a collection
    without its properties does: nothing is written with the store in an
    unknown shape. Each runs on its own, outside the write transaction, as a
    schema statement cannot share a transaction with a write. A document that
    names a page also creates the name constraint (``page_name_constraint``),
    so no name is ever claimed without it.
    """
    for statement in PIECE_INDEXES:
        try:
            neo4j_client.execute_query(statement)
        except Exception as e:
            raise PieceWriteError(doc_id, ["index"], type(e).__name__) from e
    if page_named:
        try:
            neo4j_client.execute_query(PAGE_NAME_CONSTRAINT)
        except Exception as e:
            raise PieceWriteError(doc_id, ["page_name_constraint"], type(e).__name__) from e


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
#: Another document's pieces that already name this page (saf, 2027-01-01): one
#: ``page_iri`` names one page, so a name held elsewhere refuses the write.
_PAGE_TAKEN = ("MATCH (p:Piece {page_iri: $page_iri}) WHERE p.doc_id <> $doc_id "
               "RETURN count(p) AS n")
#: The same, for a move: neither the moving document nor the one it retires.
_PAGE_TAKEN_ELSEWHERE = ("MATCH (p:Piece {page_iri: $page_iri}) WHERE NOT p.doc_id IN $doc_ids "
                         "RETURN count(p) AS n")
#: The name record's owner, or no row when the name is free.
_NAME_OWNER = "MATCH (n:PageName {page_iri: $page_iri}) RETURN n.doc_id AS owner"
#: The claim: makes the record if the name is free, and answers its owner.
_CLAIM_NAME = ("MERGE (n:PageName {page_iri: $page_iri}) "
               "ON CREATE SET n.doc_id = $doc_id RETURN n.doc_id AS owner")
#: Every name this document holds except ``$page_iri`` (all of them when null).
_RELEASE_NAMES = ("MATCH (n:PageName {doc_id: $doc_id}) "
                  "WHERE $page_iri IS NULL OR n.page_iri <> $page_iri "
                  "DELETE n RETURN count(*) AS n")
#: A move: the retired document's record, handed to the moving one.
_HAND_OVER = ("MATCH (n:PageName {page_iri: $page_iri, doc_id: $from_doc_id}) "
              "SET n.doc_id = $doc_id RETURN count(n) AS n")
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


def _page_taken_in(tx, plan: dict) -> bool:
    """Whether another document's pieces already carry this plan's page IRI.

    False with no page IRI, and then nothing is asked. A lookup that answers
    no row refuses the document (fail closed).
    """
    if plan["page_iri"] is None:
        return False
    record = tx.run(_PAGE_TAKEN, doc_id=plan["doc_id"], page_iri=plan["page_iri"]).single()
    if record is None:
        raise PieceWriteError(plan["doc_id"], ["page_iri_lookup"], "no answer")
    return int(record["n"]) > 0


def _claim_name(tx, plan: dict) -> str:
    """Claim this plan's page name in the open transaction; return its owner.

    The owner is this document unless another holds the name. No answer
    refuses the document (fail closed).
    """
    record = tx.run(_CLAIM_NAME, doc_id=plan["doc_id"], page_iri=plan["page_iri"]).single()
    if record is None or record.get("owner") is None:
        raise PieceWriteError(plan["doc_id"], ["page_iri_lookup"], "no answer")
    return record["owner"]


def _refuse_a_taken_page(neo4j_client, plan: dict, moving_from: Optional[str] = None) -> None:
    """Refuse, before anything is written, a page another document holds.

    Held means another document's pieces carry the name, or its name record
    names another document (for a move, the retired document is not
    "another"). Fail closed: a lookup that raises or answers nothing refuses
    the document (``page_iri_lookup``), as a name that is held does
    (``page_iri_taken``). This is the early refusal only: the transaction
    claims the name, and the claim is the authority.
    """
    if plan["page_iri"] is None:
        return
    doc_id, page_iri = plan["doc_id"], plan["page_iri"]
    holders = {doc_id} if moving_from is None else {doc_id, moving_from}
    try:
        if moving_from is None:
            rows = list(neo4j_client.execute_query(
                _PAGE_TAKEN, {"doc_id": doc_id, "page_iri": page_iri}) or [])
        else:
            rows = list(neo4j_client.execute_query(
                _PAGE_TAKEN_ELSEWHERE, {"doc_ids": sorted(holders), "page_iri": page_iri}) or [])
        taken = int(rows[0]["n"])
        owners = [r["owner"] for r in
                  (neo4j_client.execute_query(_NAME_OWNER, {"page_iri": page_iri}) or [])]
    except Exception as e:
        raise PieceWriteError(doc_id, ["page_iri_lookup"], type(e).__name__) from e
    if taken or any(o not in holders for o in owners):
        raise PieceWriteError(doc_id, ["page_iri_taken"], "nothing is written")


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
    if _page_taken_in(tx, plan):
        raise PieceWriteError(doc_id, ["page_iri_taken"], "the transaction is rolled back")
    if plan["page_iri"] is not None and _claim_name(tx, plan) != doc_id:
        raise PieceWriteError(doc_id, ["page_iri_taken"], "the transaction is rolled back")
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
    if _page_taken_in(tx, plan):
        failed.append("page_iri_taken")
    elif plan["page_iri"] is not None and _claim_name(tx, plan) != doc_id:
        failed.append("page_iri_taken")
    if failed:
        raise PieceWriteError(doc_id, failed, "nothing is deleted")
    others_before = _count(tx, _OTHER_DOCUMENTS, doc_id=doc_id)
    ids = [rec["id"] for rec in old]
    deleted = _count(tx, _DELETE_SELECTED, doc_id=doc_id, ids=ids)
    remaining = _count(tx, _COUNT_DOCUMENT, doc_id=doc_id)
    # A name the new pieces no longer carry is released with the old pieces.
    _count(tx, _RELEASE_NAMES, doc_id=doc_id, page_iri=plan["page_iri"])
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


def _move_in_transaction(tx, plan: dict, from_doc_id: str) -> dict:
    """Retire ``from_doc_id``'s pieces and write this plan's, in one transaction.

    The moving document must have no pieces, the retired one's pieces must
    pass the replace's ownership refusals, and the page's name record must be
    held by the retired document. Then its pieces are deleted, the record is
    handed to the moving document, every other name the retired document held
    is released, and the new pieces are created. Any failure rolls it all back.
    """
    doc_id, page_iri = plan["doc_id"], plan["page_iri"]
    if _count(tx, _COUNT_DOCUMENT, doc_id=doc_id):
        raise PiecesExistError(doc_id, "neo4j")
    label = _domain_label(plan["domain_label"])
    old = list(tx.run(_SELECT_OLD, doc_id=from_doc_id))
    failed = []
    if not old:
        failed.append("no_old_pieces")
    if any(set(rec["labels"]) - {"Piece", label} for rec in old):
        failed.append("foreign_label")
    if any(rec["written_by"] != WRITTEN_BY for rec in old):
        failed.append("unowned")
    if _count(tx, _CROSSING_EDGES, doc_id=from_doc_id):
        failed.append("crossing_edge")
    owner = tx.run(_NAME_OWNER, page_iri=page_iri).single()
    if owner is None or owner.get("owner") != from_doc_id:
        failed.append("page_iri_not_held")
    if _count(tx, _PAGE_TAKEN_ELSEWHERE, page_iri=page_iri,
              doc_ids=sorted({doc_id, from_doc_id})):
        failed.append("page_iri_taken")
    if failed:
        raise PieceWriteError(doc_id, failed, "nothing is deleted")
    others_before = _count(tx, _OTHER_DOCUMENTS, doc_id=doc_id)
    ids = [rec["id"] for rec in old]
    deleted = _count(tx, _DELETE_SELECTED, doc_id=from_doc_id, ids=ids)
    remaining = _count(tx, _COUNT_DOCUMENT, doc_id=from_doc_id)
    handed = _count(tx, _HAND_OVER, page_iri=page_iri, from_doc_id=from_doc_id, doc_id=doc_id)
    released = _count(tx, _RELEASE_NAMES, doc_id=from_doc_id, page_iri=None)
    written, edges = _create_pieces(tx, plan)
    others_after = _count(tx, _OTHER_DOCUMENTS, doc_id=doc_id)
    failed = _check_made(plan, written, edges, others_before - len(ids), others_after)
    if deleted != len(ids):
        failed.append("deleted")
    if remaining:
        failed.append("old_pieces_remain")
    if handed != 1:
        failed.append("hand_over")
    if failed:
        raise PieceWriteError(doc_id, failed, "the transaction is rolled back")
    return {"by_kind": written, "edges": edges, "deleted": deleted,
            "names_released": released}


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
            "page_iri": nodes[0].get("page_iri") if nodes else None,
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
    ensure_piece_indexes(neo4j_client, doc_id, page_named=plan["page_iri"] is not None)
    coll = weaviate_client.collections.get(collection)
    if _rows_in_collection(coll, doc_id):
        raise PiecesExistError(doc_id, "weaviate")
    if _count_existing(neo4j_client, doc_id):
        raise PiecesExistError(doc_id, "neo4j")
    _refuse_a_taken_page(neo4j_client, plan)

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
    ensure_piece_indexes(neo4j_client, doc_id, page_named=plan["page_iri"] is not None)
    coll = weaviate_client.collections.get(collection)
    if _rows_in_collection(coll, doc_id, ingest_id):
        raise PieceWriteError(doc_id, ["ingest_id_reused"])
    _refuse_a_taken_page(neo4j_client, plan)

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


def move_document(neo4j_client, weaviate_client, rows: list[dict], *,
                  doc_id: str, from_doc_id: str, domain: str, domain_label: str,
                  ingest_id: str, collection: str = COLLECTION,
                  embed: Optional[Callable[[str], list]] = None) -> dict:
    """Move a page from ``from_doc_id`` to ``doc_id``: retire the old document's
    pieces and write the new one's, handing the page's name over (saf,
    2027-01-02).

    NOT CALLED ANYWHERE. It deletes another document's pieces, and re-ingest is
    frozen; this function exists to be reviewed and tested, and a test fails if
    any module under ``doc_tools`` other than this one names it.

    Order: check and embed (no write); refuse if the new document has pieces
    in either store, or if a document other than these two holds the name;
    insert the new vector rows and count them; then one transaction
    (``_move_in_transaction``). A failure before the commit deletes the rows
    this call inserted, by their uuids. After the commit the retired
    document's vector rows are deleted and counted; a failure there is raised
    with the counts, and the old rows stay until it is run again.
    """
    plan, vrows, vectors = _prepare(rows, doc_id=doc_id, domain=domain,
                                    domain_label=domain_label, ingest_id=ingest_id,
                                    embed=embed)
    if plan["page_iri"] is None:
        raise PieceWriteError(doc_id, ["page_iri"], "a move names the page it moves")
    if from_doc_id == doc_id:
        raise PieceWriteError(doc_id, ["move_to_self"])
    ensure_piece_collection(weaviate_client, collection)
    ensure_piece_indexes(neo4j_client, doc_id, page_named=True)
    coll = weaviate_client.collections.get(collection)
    if _rows_in_collection(coll, doc_id):
        raise PiecesExistError(doc_id, "weaviate")
    if _count_existing(neo4j_client, doc_id):
        raise PiecesExistError(doc_id, "neo4j")
    _refuse_a_taken_page(neo4j_client, plan, moving_from=from_doc_id)

    inserted: list[str] = []
    try:
        _insert_rows(coll, doc_id, vrows, vectors, inserted, ingest_id)
        written = neo4j_client.execute_write(
            lambda tx: _move_in_transaction(tx, plan, from_doc_id))
    except BaseException as e:
        _undo_and_raise(e, coll, doc_id, inserted)

    retired_before = _rows_in_collection(coll, from_doc_id)
    try:
        coll.data.delete_many(where=_doc_filter(from_doc_id))
    except Exception as e:
        raise PieceWriteError(doc_id, ["vector_cleanup"],
                              f"{retired_before} retired rows not deleted: {type(e).__name__}") from e
    retired_after = _rows_in_collection(coll, from_doc_id)
    current = _rows_in_collection(coll, doc_id, ingest_id)
    if retired_after or current != len(vrows):
        raise PieceWriteError(doc_id, ["vector_cleanup"],
                              f"{retired_after} retired rows remain, {current} of {len(vrows)} new")
    return {"pieces": len(plan["nodes"]), "by_kind": written["by_kind"],
            "edges": written["edges"], "deleted": written["deleted"],
            "names_released": written["names_released"], "vector_rows": len(vrows),
            "vector_rows_deleted": retired_before, "review": _review_counts(plan["nodes"])}


_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def decision_rows(decisions: list[dict], doc_id: str) -> list[dict]:
    """Check review decisions for one document and return ``{piece_id,
    text_sha256, review_status}`` rows. Writes nothing.

    A decision has the review ledger's key and verdict: ``doc_id``,
    ``piece_id``, ``text_sha256`` and ``status`` (approved, rejected or
    unreviewed). Any other field is ignored: this is a status-only update.
    """
    if not decisions:
        raise PieceWriteError(doc_id, ["empty"])
    failed: list[str] = []

    def fail(name):
        if name not in failed:
            failed.append(name)

    ids = [d.get("piece_id") for d in decisions]
    if len(set(ids)) != len(ids):
        fail("piece_id_unique")
    out = []
    for d in decisions:
        if d.get("doc_id") != doc_id:
            fail("doc_id")
        pid = d.get("piece_id")
        if not isinstance(pid, str) or not pid.startswith(doc_id) or pid == doc_id:
            fail("piece_id_prefix")
        if not isinstance(d.get("text_sha256"), str) or not _HEX64.match(d["text_sha256"]):
            fail("text_hash")
        if d.get("status") not in REVIEWED:
            fail("review")
        out.append({"piece_id": pid, "text_sha256": d.get("text_sha256"),
                    "review_status": d.get("status")})
    if failed:
        raise PieceWriteError(doc_id, failed)
    return out


def _status_in_transaction(tx, plan: dict) -> dict:
    """Set ``review_status`` on the decided pieces inside one transaction.

    Each decision matches its piece by ``doc_id``, ``piece_id`` AND
    ``text_sha256``: a decision about text the piece no longer has matches
    nothing and refuses the whole update. Refused too: a piece without the
    owner stamp, and a piece that needs no review. The statements MATCH and SET
    one property; they never create and never delete. Returns every piece's
    status after the update, for the vector rows' roll-up.
    """
    doc_id, decided = plan["doc_id"], plan["decisions"]
    found = list(tx.run(
        "UNWIND $decisions AS d "
        "MATCH (p:Piece {doc_id: $doc_id, piece_id: d.piece_id, text_sha256: d.text_sha256}) "
        "RETURN p.piece_id AS piece_id, p.review_status AS review_status, "
        "p.written_by AS written_by", doc_id=doc_id, decisions=decided))
    failed = []
    if len(found) != len(decided):
        failed.append("unmatched")
    if any(rec["written_by"] != WRITTEN_BY for rec in found):
        failed.append("unowned")
    if any(rec["review_status"] not in REVIEWED for rec in found):
        failed.append("not_reviewable")
    if failed:
        raise PieceWriteError(doc_id, failed, "nothing is updated")
    count = "MATCH (p:Piece {doc_id: $doc_id}) RETURN count(p) AS n"
    before = _count(tx, count, doc_id=doc_id)
    others_before = _count(tx, _OTHER_DOCUMENTS, doc_id=doc_id)
    updated = _count(
        tx,
        "UNWIND $decisions AS d "
        "MATCH (p:Piece {doc_id: $doc_id, piece_id: d.piece_id, text_sha256: d.text_sha256}) "
        "SET p.review_status = d.review_status RETURN count(p) AS n",
        doc_id=doc_id, decisions=decided)
    after = _count(tx, count, doc_id=doc_id)
    others_after = _count(tx, _OTHER_DOCUMENTS, doc_id=doc_id)
    statuses = {rec["piece_id"]: rec["review_status"] for rec in tx.run(
        "MATCH (p:Piece {doc_id: $doc_id}) "
        "RETURN p.piece_id AS piece_id, p.review_status AS review_status", doc_id=doc_id)}
    if updated != len(decided):
        failed.append("updated")
    if after != before:
        failed.append("piece_count")
    if others_after != others_before:
        failed.append("other_documents")
    if any(statuses.get(d["piece_id"]) != d["review_status"] for d in decided):
        failed.append("read_back")
    if set(plan["row_piece_ids"]) - set(statuses):
        failed.append("vector_rows")
    if failed:
        raise PieceWriteError(doc_id, failed, "the transaction is rolled back")
    return {"updated": updated, "statuses": statuses}


_ROW_FIELDS = ["piece_id", "piece_ids", "text_sha256", "review_status", "ingest_id"]


def _fetch_rows(coll, doc_id: str) -> list:
    n = _rows_in_collection(coll, doc_id)
    if not n:
        return []
    result = coll.query.fetch_objects(filters=_doc_filter(doc_id), limit=n,
                                      return_properties=_ROW_FIELDS, include_vector=True)
    objects = list(result.objects)
    if len(objects) != n:
        raise PieceWriteError(doc_id, ["vector_rows"], f"{n} counted, {len(objects)} read")
    return objects


def _has_vector(obj) -> bool:
    vector = getattr(obj, "vector", None)
    if isinstance(vector, dict):
        return any(bool(v) for v in vector.values())
    return bool(vector)


def update_review_status(neo4j_client, weaviate_client, decisions: list[dict], *,
                         doc_id: str, collection: str = COLLECTION) -> dict:
    """Carry later review decisions to the stored pieces (architect ruling 3,
    2026-12-28): a status-only update keyed on ``piece_id`` and
    ``text_sha256``. It never deletes and never creates, in either store.

    NOT CALLED ANYWHERE yet: no ingest or ledger path calls it.

    Order: check the decisions; read the document's vector rows (refused if
    they come from more than one ingest, which means a replace has not finished
    its cleanup); set the statuses in one Neo4j transaction and read every
    piece's status back; then set each affected vector row's ``review_status``
    to the roll-up of its pieces, by uuid, with a PATCH of that one property,
    and read the rows back. A failure in that last step leaves Neo4j updated
    and is raised with the counts; running the same decisions again repairs
    it, because every step is idempotent.
    """
    decided = decision_rows(decisions, doc_id)
    coll = weaviate_client.collections.get(collection)
    rows = _fetch_rows(coll, doc_id) if weaviate_client.collections.exists(collection) else []
    if len({o.properties.get("ingest_id") for o in rows}) > 1:
        raise PieceWriteError(doc_id, ["mixed_ingests"], "a replace has not finished")
    decided_ids = {d["piece_id"] for d in decided}
    affected = [o for o in rows if decided_ids & set(o.properties.get("piece_ids") or [])]
    plan = {"doc_id": doc_id, "decisions": decided,
            "row_piece_ids": sorted({p for o in affected
                                     for p in (o.properties.get("piece_ids") or [])})}
    done = neo4j_client.execute_write(lambda tx: _status_in_transaction(tx, plan))

    statuses = done["statuses"]
    want = {str(o.uuid): _rollup({statuses[p] for p in o.properties["piece_ids"]})
            for o in affected}
    changed = 0
    try:
        for o in affected:
            if o.properties.get("review_status") != want[str(o.uuid)]:
                coll.data.update(uuid=o.uuid, properties={"review_status": want[str(o.uuid)]})
                changed += 1
    except Exception as e:
        raise PieceWriteError(doc_id, ["vector_status"],
                              f"{changed} of {len(affected)} rows set: {type(e).__name__}") from e
    after = {str(o.uuid): o for o in _fetch_rows(coll, doc_id)} if affected else {}
    failed = []
    if len(after) != len(rows) and affected:
        failed.append("vector_rows")
    if any(after.get(u) is None or after[u].properties.get("review_status") != s
           for u, s in want.items()):
        failed.append("vector_status")
    if any(not _has_vector(after[u]) for u in want if u in after):
        failed.append("vector_lost")
    if failed:
        raise PieceWriteError(doc_id, failed, f"{changed} of {len(affected)} rows set")
    return {"updated": done["updated"], "vector_rows": len(affected),
            "vector_rows_changed": changed}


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

"""Reviewer tool for the review ledger (contract: docs/contracts/playbook-structure.md s13).

Run from the repo root:  .venv/bin/python tools/review_ledger.py set|show ...
Output never carries a document id, piece id, reviewer id, note or text.
"""
import argparse
import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from doc_tools.review_ledger import LedgerError, ReviewLedger, entry_key  # noqa: E402
from doc_tools.review_ledger.writer import LedgerWriter, open_store  # noqa: E402


def _parser():
    p = argparse.ArgumentParser(prog="review_ledger")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("set")
    s.add_argument("--ledger", required=True)
    s.add_argument("--doc-id", required=True)
    s.add_argument("--piece-id", required=True)
    s.add_argument("--text-sha256", required=True)
    s.add_argument("--status", required=True, choices=["approved", "rejected", "unreviewed"])
    s.add_argument("--role", required=True)
    s.add_argument("--reviewer-id", required=True)
    s.add_argument("--suggested-type", default="",
                   help="the piece's type as extracted, for a proposed warning")
    s.add_argument("--chosen-type", default="",
                   help="the type it is approved as: warning, caution or note")
    s.add_argument("--note", default="")
    w = sub.add_parser("show")
    w.add_argument("--ledger", required=True)
    w.add_argument("--doc-id", required=True)
    return p


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        store = open_store(args.ledger)
        if args.cmd == "set":
            e = LedgerWriter(store).record(
                doc_id=args.doc_id, piece_id=args.piece_id, text_sha256=args.text_sha256,
                status=args.status, reviewer_role=args.role, reviewer_id=args.reviewer_id,
                suggested_type=args.suggested_type, chosen_type=args.chosen_type,
                note=args.note)
            print(f"recorded seq={e.seq} status={e.status} type={e.chosen_type or '-'} "
                  f"key={entry_key(e)}")
            return 0
        review = ReviewLedger(store).for_document(args.doc_id)
        lines = []
        for (piece, sha), e in review.latest().items():
            lines.append(f"{hashlib.sha256(piece.encode('utf-8')).hexdigest()[:12]} "
                         f"{sha[:12]} {e.status} {e.chosen_type or '-'} {e.reviewer_role} "
                         f"{e.reviewed_at} seq={e.seq}")
        for line in sorted(lines):
            print(line)
        print(f"entries={len(review)}")
        return 0
    except LedgerError as err:
        print(f"refused: {err}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

"""Stage 2 containment: is a model-returned step word for word in its source?

Pure, stdlib-only. Nothing in the pipeline calls this yet. Steps carry no
page, so the comparison is against the chunk text the model was given.

Build choices: case and punctuation are NOT folded; only whitespace is.
A step that is not found is kept (decision 3), marked model-found and
unreviewed, with the result recorded on the piece.
"""
import hashlib
import re
from typing import Iterable, Sequence

from doc_tools.utils.md_structure import Piece

FOUND = "found"
FOUND_AFTER_FOLDING = "found_after_folding"
NOT_FOUND = "not_found"
OUTCOMES = (FOUND, FOUND_AFTER_FOLDING, NOT_FOUND)
FOUND_BY_MODEL = "model"

_WS = re.compile(r"\s+")


def _fold(text: str) -> str:
    return _WS.sub(" ", text).strip()


def containment(step_text: str, source_text: str) -> str:
    """Return one of FOUND, FOUND_AFTER_FOLDING, NOT_FOUND.

    An empty or whitespace-only step is NOT_FOUND: "" is a substring of every
    string, so it must never count as found.
    """
    if not step_text or not step_text.strip():
        return NOT_FOUND
    if step_text in source_text:
        return FOUND
    if _fold(step_text) in _fold(source_text):
        return FOUND_AFTER_FOLDING
    return NOT_FOUND


def count_containment(results: Iterable[str]) -> dict:
    """Count outcomes; all three keys always present. Unknown value: ValueError."""
    counts = {k: 0 for k in OUTCOMES}
    for r in results:
        if r not in counts:
            raise ValueError(f"unknown containment result: {r!r}")
        counts[r] += 1
    return counts


def _get(step, name):
    return step[name] if isinstance(step, dict) else getattr(step, name)


def plan_model_found_pieces(steps: Sequence, source_text: str,
                            doc_id: str) -> list:
    """One kind="step" Piece per step, in input order; none dropped.

    The id names the procedure as well as the step: a model numbers steps
    "1", "2", ... again in every procedure, so a step id alone repeats. The
    same pair can also come back twice (overlapping chunks), so the n-th
    repeat of a pair, n >= 2, ends in "~n". Every id is unique in the list.
    """
    pieces = []
    seen: dict[tuple[str, str], int] = {}
    for step in steps:
        procedure_id = str(_get(step, "procedure_id"))
        step_id = str(_get(step, "step_id"))
        n = seen[(procedure_id, step_id)] = seen.get((procedure_id, step_id), 0) + 1
        piece_id = f"{doc_id}#model-{procedure_id}/{step_id}"
        if n > 1:
            piece_id += f"~{n}"
        text = _fold(_get(step, "instruction_text") or "")
        pieces.append(Piece(
            kind="step",
            piece_id=piece_id,
            parent_id=doc_id,
            section_id="",
            heading_path=(),
            first_line=0,
            last_line=0,
            text=text,
            text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            found_by=FOUND_BY_MODEL,
            attrs={"origin": "model", "review": "unreviewed",
                   "containment": containment(
                       _get(step, "instruction_text") or "", source_text),
                   "procedure_id": procedure_id, "step_id": step_id},
        ))
    return pieces

"""Where a declared pass name can live, read from the filesystem and nothing else.

A leaf module: it imports nothing from this package, so both the kind-file
loader (which runs while ``content_kind`` is still importing) and the
dispatcher can use the same lookup. There is one list of pass packages and one
rule for matching a namespace to a module; both are here.
"""
from __future__ import annotations

from pathlib import Path

_PKG_ROOT = Path(__file__).resolve().parents[1]

#: Where a Python pass may live, as ``(import package, directory)``. Both are
#: searched because the namespace segment of a pass name does not say which.
PASS_PACKAGES: tuple[tuple[str, Path], ...] = (
    ("doc_tools.passes", _PKG_ROOT / "passes"),
    ("doc_tools.parsers", _PKG_ROOT / "parsers"),
)


def candidate_files(namespace: str) -> list[tuple[str, Path]]:
    """``(module name, file)`` for every module a pass in ``namespace`` could live in.

    A module matches if its filename IS the namespace or begins with it plus an
    underscore -- which is what admits ``s1000d_rdf`` for namespace ``s1000d``.
    Derived from the filesystem, never from a hand-written map, so a renamed
    module shows up as an unresolvable pass instead of a stale lookup table.
    """
    out: list[tuple[str, Path]] = []
    for package, directory in PASS_PACKAGES:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.py")):
            stem = path.stem
            if stem == "__init__":
                continue
            if stem == namespace or stem.startswith(f"{namespace}_"):
                out.append((f"{package}.{stem}", path))
    return out


def candidate_modules(namespace: str) -> list[str]:
    """Modules a pass named ``<namespace>.<symbol>`` could live in."""
    return [name for name, _ in candidate_files(namespace)]


#: The names a pass receives from the document itself. They are the fields of
#: the dispatcher's ``PassContext`` (a test holds the two equal), written here
#: so the kind-file loader can refuse a kind file that tries to set one.
VOCABULARY: tuple[str, ...] = ("pages", "text", "raw_bytes", "doc_id")

#: Names beyond those four that exist only for a kind whose kind file lists
#: them under ``supplies`` (the asset that parses the document provides them).
#: The fifth name of the vocabulary is ``elements``: the parsed elements of a
#: deck. For any other kind it is an ordinary parameter name, not a document
#: input.
SUPPLIED: tuple[str, ...] = ("elements",)

#: Words a declared parameter's name may not contain (ADR-0104 as amended:
#: what a kind file may never reach). Page-coordinate coherence: no kind names
#: a coordinate space, a scale, a resolution or a tolerance. The evidence-crop
#: seal: no kind switches a crop or its evidence off, or sets a threshold.
#: A name is split on underscores and each word is looked up here.
RESERVED_PARAMETER_WORDS: frozenset[str] = frozenset({
    "coordinate", "coordinates", "coords", "space", "pixel", "pixels",
    "point", "points", "fraction", "fractions",
    "scale", "zoom", "dpi", "resolution", "aspect",
    "tolerance", "threshold", "margin",
    "crop", "crops", "bbox", "box", "evidence", "seal",
})


def reserved_word(parameter: str) -> str | None:
    """The reserved word in a parameter's name, or None if it holds none."""
    for word in parameter.lower().split("_"):
        if word in RESERVED_PARAMETER_WORDS:
            return word
    return None

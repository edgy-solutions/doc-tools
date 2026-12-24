"""``manufacturing.*`` -- deterministic text passes for manufacturing work instructions.

Ported from the spike's ``mfg_extractors`` with the matching behaviour
unchanged: same patterns, same normalisation, same ordering and
de-duplication, same anomalies. These fill the pattern and lookup fields that
a regex does better than a reasoning model.

Every pass takes ``text`` OR ``elements`` (the dispatcher's vocabulary) and
returns a ``RuleResult``. ``elements`` is a sequence of dicts, parsed elements
in the unstructured style: ``type``, ``text``, ``element_id``,
``metadata.page_number`` and ``metadata.image_path``. The result is a
``RuleResult``: its values AND its anomalies. An anomaly is a token that
matched a known prefix but is malformed; it is reported for review, never
dropped silently.

TUNABLES. A kind file may set only what ``python_pass_parameters`` can read:
literal keyword defaults. The family and pattern lists (``STANDARD_FAMILIES``,
``PART_NUMBER_PATTERNS``, ``HAZARD_PATTERNS``, ``DURATION_PATTERN``,
``DURATION_TO_MINUTES``, ``STANDARD_NEAR_MISS``, ``OPERATION_TITLE_TYPES``,
``OPERATION_PATTERNS``, ``FIGURE_MARKER_TYPES``, ``FIGURE_STEP_TYPES``) are
mappings or lists of patterns and stay module constants. The plain word lists
(``lexicon``, ``gazetteer``, ``marker_types``, ``step_types``) are parameters
whose ``None`` default means the module constant.

No environment variable and no config file: the defaults below are the only
source. They carry public, industry-wide families only.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Optional, Sequence

Anomaly = dict


@dataclass(frozen=True)
class RuleResult:
    """What a rule pass found, and what it matched but could not trust."""
    values: tuple = ()
    anomalies: tuple = ()


# --------------------------------------------------------------------------- #
# Defaults (module constants)
# --------------------------------------------------------------------------- #
# (canonical prefix, regex with the number in group 1). Variants with spaces,
# hyphens or none collapse to '<CANONICAL>-<number>'.
STANDARD_FAMILIES: tuple = (
    ("MIL-PRF", r"MIL[\s\-]?PRF[\s\-]?([0-9]{3,6}[A-Z0-9\-/]*)"),
    ("MIL-STD", r"MIL[\s\-]?STD[\s\-]?([0-9]{3,6}[A-Z0-9\-/]*)"),
    ("MIL-DTL", r"MIL[\s\-]?DTL[\s\-]?([0-9]{3,6}[A-Z0-9\-/]*)"),
    ("J-STD", r"J[\s\-]?STD[\s\-]?([0-9]{2,4}[A-Z0-9\-/]*)"),
    ("IPC", r"IPC[\s\-]?([A-Z]?[0-9]{2,4}[A-Z0-9\-/]*)"),
    ("ISO", r"ISO[\s\-]?([0-9]{3,5}[A-Z0-9\-/:]*)"),
    ("ASTM", r"ASTM[\s\-]?([A-Z]?[0-9]{2,4}[A-Z0-9\-/]*)"),
    ("AMS", r"AMS[\s\-]?([0-9]{3,5}[A-Z0-9\-/]*)"),
    # NAS / MS / AN are NOT here on purpose: they are part numbers.
    ("STD", r"\bSTD[\s\-]?([0-9]{3,5}[A-Z0-9\-/]*)"),
    ("SPEC", r"\bSPEC[\s\-]?([0-9]{3,5}[A-Z0-9\-/]*)"),
    ("MP", r"\bMP[\s\-]?([0-9]{3,6}[A-Z0-9\-/]*)"),
)

# A known prefix with a missing or malformed number is a near-miss anomaly.
STANDARD_NEAR_MISS: str = (
    r"\b(MIL|J[\s\-]?STD|IPC|ISO|ASTM|AMS|NAS|STD|SPEC|MP)[\s\-]+(?![0-9])")

# The WHOLE token is kept ('PN-1001', not '1001') to preserve the namespace.
PART_NUMBER_PATTERNS: tuple = (
    r"\bPN[\s\-]?[0-9][0-9A-Z\-]{2,}\b",
    r"\bPART-[0-9]{3,}\b",
    r"\bASS?Y\.?\s*[0-9][0-9A-Z\-]{2,}\b",
    r"\bADH-[0-9]{2,}[0-9A-Z\-]*\b",
    # Aerospace hardware callouts are part numbers, not standards.
    r"\bNAS[0-9][0-9A-Z\-/]*\b",
    r"\bMS[0-9]{4,}[0-9A-Z\-/]*\b",
    r"\bAN[0-9]{3,}[0-9A-Z\-/]*\b",
)

DURATION_PATTERN: str = (
    r"\b([0-9]+(?:\.[0-9]+)?)\s*(min(?:ute)?s?|hours?|hrs?|days?)\b")
DURATION_TO_MINUTES: dict = {
    "min": 1, "minute": 1, "minutes": 1, "hr": 60, "hrs": 60,
    "hour": 60, "hours": 60, "day": 1440, "days": 1440}

# The bare form is accepted only WITH a division letter (1.1D): a bare '1.3'
# is indistinguishable from a dimension or a version.
HAZARD_PATTERNS: tuple = (
    r"\bClass\s?([0-9]\.[0-9][A-Z]?)\b",
    r"\b(1\.[1-6][A-HJKLNS])\b",
)
HAZARD_LEXICON: tuple = ("ESD", "static", "explosive", "hazmat", "biohazard", "FOD")

TERM_GAZETTEER: tuple = (
    "loctite", "rtv", "epoxy", "zip tie", "safety wire", "hex nut",
    "silicone", "isopropyl alcohol", "alcohol", "ipa",
    "anti-static foam", "threadlocker", "sealant")

# Operation (procedure) numbers are read from these element types; each pattern
# has the four-digit number in group 1. The spaced-separator rule is the whole
# discriminant between '0020 - Final Inspect' and a part number '7685-1234'.
OPERATION_TITLE_TYPES: tuple = (
    "Title", "Header", "Footer", "NarrativeText", "UncategorizedText", "ListItem")
OPERATION_PATTERNS: tuple = (
    r"\bOPERATION\s*[#:.\-]?\s*(\d{4})\b",
    r"\bOP\.?\s*[#:.\-]?\s*(\d{4})\b",
    r"^\s*(\d{4})\s+[-–—:]\s+\S",   # '0020 - Final Inspect' (spaced!)
    r"^\s*(\d{4})\s*$",             # a line that is only the number
)

# Figure binding: marker elements are bound to a nearby step element.
FIGURE_MARKER_TYPES: tuple = ("Image", "Figure")
FIGURE_STEP_TYPES: tuple = ("NarrativeText", "ListItem")
_FIGURE_PREFER: tuple = ("preceding", "following", "nearest")


# Unicode dashes / spaces that real documents use and ASCII-only patterns miss.
_DASHES = dict.fromkeys(map(ord, "‐‑‒–—―−"), "-")
_SPACES = dict.fromkeys(map(ord, "   "), " ")


def _normalize_text(s) -> str:
    """Fold Unicode dashes/spaces to ASCII before matching."""
    return str(s or "").translate(_DASHES).translate(_SPACES)


def _norm_number(num: str) -> str:
    return re.sub(r"[\s\-]+", "-", num.strip().upper()).strip("-")


# --------------------------------------------------------------------------- #
# Passes
# --------------------------------------------------------------------------- #
def standards(text: str) -> RuleResult:
    """Normalised standard / MP identifiers, plus near-miss anomalies.

    'MIL PRF 81733' -> 'MIL-PRF-81733'; 'J STD 001' / 'JSTD001' -> 'J-STD-001'.
    Families overlap by design ('MIL-STD-1234' also matches the generic STD
    family), so the WIDEST span at a position wins and anything strictly
    contained in another hit is discarded.
    """
    up = _normalize_text(text)
    hits = []
    for canonical, pattern in STANDARD_FAMILIES:
        for m in re.finditer(pattern, up, re.I):
            hits.append((m.start(), m.end(),
                         f"{canonical}-{_norm_number(m.group(1))}"))
    found: list = []
    seen = set()
    for i, (s, e, canon) in enumerate(hits):
        contained = any(s2 <= s and e2 >= e and (e2 - s2) > (e - s)
                        for j, (s2, e2, _) in enumerate(hits) if j != i)
        if contained or canon in seen:
            continue
        seen.add(canon)
        found.append(canon)
    anomalies = [
        {"kind": "standard_near_miss",
         "detail": f"prefix '{m.group(1).upper()}' not followed by a number"}
        for m in re.finditer(STANDARD_NEAR_MISS, up, re.I)]
    return RuleResult(tuple(found), tuple(anomalies))


def part_numbers(text: str) -> RuleResult:
    """Internal part numbers, upper-cased, whitespace as one hyphen, in
    pattern order then text order, first occurrence only."""
    out: list = []
    seen = set()
    text = _normalize_text(text)
    for pat in PART_NUMBER_PATTERNS:
        for m in re.finditer(pat, text, re.I):
            val = re.sub(r"\s+", "-", m.group(0).strip().upper())
            val = re.sub(r"-{2,}", "-", val)
            if val and val not in seen:
                seen.add(val)
                out.append(val)
    return RuleResult(tuple(out), ())


def duration_minutes(text: str) -> RuleResult:
    """The FIRST duration in the text, in whole minutes (truncated), as a
    one-value result; no value when none is found."""
    m = re.search(DURATION_PATTERN, text or "", re.I)
    if not m:
        return RuleResult()
    qty = float(m.group(1))
    unit = m.group(2).lower().rstrip("s")
    mult = DURATION_TO_MINUTES.get(unit) or DURATION_TO_MINUTES.get(unit + "s")
    if not mult:
        return RuleResult()
    return RuleResult((int(qty * mult),))


@dataclass(frozen=True)
class HazardResult:
    """The hazard pass's three views of one text.

    ``first``: the first class by pattern order, else the first lexicon term
    (upper-cased), else None (spike ``extract_hazard``).
    ``classes``: every 'Class N.NX' printed, de-duplicated (``extract_hazard_all``).
    ``corroboration``: 'exact' | 'base_only' | 'absent' for the ``claimed``
    value, or None when nothing was claimed (``corroborate_hazard``).
    """
    first: Optional[str] = None
    classes: tuple = ()
    corroboration: Optional[str] = None
    anomalies: tuple = ()


def _corroborate(value: str, text: str) -> str:
    t = _normalize_text(text)
    v = re.sub(r"(?i)^class\s*", "", _normalize_text(value)).strip().upper()
    m = re.match(r"(\d\.\d)\s*([A-Z]?)", v)
    if not m:
        return "absent"
    base, letter = m.group(1), m.group(2)
    if letter and re.search(rf"{re.escape(base)}\s*{letter}\b", t, re.I):
        return "exact"
    if re.search(rf"{re.escape(base)}(?![.\d])", t):
        return "exact" if not letter else "base_only"
    return "absent"


def hazards(text: str, claimed: Optional[str] = None,
            lexicon: Optional[Sequence[str]] = None) -> HazardResult:
    """One pass, three behaviours: the first hazard, every hazard class, and
    (when ``claimed`` is given) whether that claimed class is actually printed
    in the text. ``lexicon`` None means ``HAZARD_LEXICON``."""
    terms = HAZARD_LEXICON if lexicon is None else lexicon
    first = None
    for pat in HAZARD_PATTERNS:
        m = re.search(pat, text or "", re.I)
        if m:
            first = f"Class {m.group(1).upper()}"
            break
    if first is None:
        for term in terms:
            if re.search(rf"\b{re.escape(term)}\b", text or "", re.I):
                first = term.upper()
                break
    classes: list = []
    for pat in HAZARD_PATTERNS:
        for m in re.finditer(pat, text or "", re.I):
            val = f"Class {m.group(1).upper()}"
            if val not in classes:
                classes.append(val)
    corroboration = None if claimed is None else _corroborate(claimed, text)
    return HazardResult(first, tuple(classes), corroboration, ())


def terms(text: str, gazetteer: Optional[Sequence[str]] = None) -> RuleResult:
    """Gazetteer entries (material / consumable slang) present in the text,
    as listed in the gazetteer, in gazetteer order. None means ``TERM_GAZETTEER``."""
    words = TERM_GAZETTEER if gazetteer is None else gazetteer
    return RuleResult(tuple(
        g for g in words if re.search(rf"\b{re.escape(g)}\b", text or "", re.I)), ())


def _page(el: dict):
    return (el.get("metadata") or {}).get("page_number")


def _operation_hits(elements: Sequence[dict]):
    """(element index, element, pattern index, id) in element, pattern, match order."""
    ttypes = set(OPERATION_TITLE_TYPES)
    for idx, el in enumerate(elements):
        if el.get("type") not in ttypes:
            continue
        text = _normalize_text(el.get("text", ""))
        for pi, pat in enumerate(OPERATION_PATTERNS):
            for m in re.finditer(pat, text, re.I | re.M):
                yield idx, el, pi, m.group(1)


def operations(elements: Sequence[dict]) -> RuleResult:
    """Operation ids with provenance (element type, pattern index), de-duplicated
    by id (first hit wins) and sorted by id."""
    hits: dict = {}
    for _idx, el, pi, v in _operation_hits(elements):
        if v not in hits:
            hits[v] = {"id": v, "element_type": el.get("type"), "pattern_index": pi}
    return RuleResult(tuple(sorted(hits.values(), key=lambda h: h["id"])), ())


def operation_occurrences(elements: Sequence[dict]) -> RuleResult:
    """EVERY occurrence of an operation id with its page and element position.
    Ids repeat in page headers and footers; that repetition says which page
    belongs to which operation."""
    return RuleResult(tuple(
        {"id": v, "page": _page(el), "element_index": idx,
         "element_type": el.get("type"), "pattern_index": pi}
        for idx, el, pi, v in _operation_hits(elements)), ())


def _basename(p: Optional[str]) -> Optional[str]:
    return os.path.basename(str(p).replace("\\", "/")) if p else None


def figure_bindings(elements: Sequence[dict], same_page_only: bool = True,
                    prefer: str = "preceding", marker_types=None,
                    step_types=None) -> RuleResult:
    """Bind each figure element to a step element by page and reading order.

    ``prefer`` is "preceding", "following" or "nearest"; anything else raises
    ValueError. A figure with no step is an anomaly, never dropped and never
    mis-attached. ``None`` for ``marker_types`` / ``step_types`` means the
    module constants; a type in both raises ValueError, since a figure would
    otherwise be its own nearest step.
    """
    if prefer not in _FIGURE_PREFER:
        raise ValueError(f"prefer must be one of {_FIGURE_PREFER}, got {prefer!r}")
    markers = set(FIGURE_MARKER_TYPES if marker_types is None else marker_types)
    steps = set(FIGURE_STEP_TYPES if step_types is None else step_types)
    if markers & steps:
        # A type in both would make a figure its own candidate at distance 0.
        raise ValueError(f"marker_types and step_types overlap: {sorted(markers & steps)}")
    bindings: list = []
    anomalies: list = []
    for i, el in enumerate(elements):
        if el.get("type") not in markers:
            continue
        fname = _basename((el.get("metadata") or {}).get("image_path"))
        pg = _page(el)
        cand = [(abs(j - i), j, e) for j, e in enumerate(elements)
                if e.get("type") in steps and (not same_page_only or _page(e) == pg)]
        if not cand:
            anomalies.append({"kind": "figure_unbound",
                              "detail": f"figure on page {pg} has no step to bind to",
                              "figure": fname})
            continue
        preceding = sorted([c for c in cand if c[1] < i], key=lambda c: c[0])
        following = sorted([c for c in cand if c[1] > i], key=lambda c: c[0])
        if prefer == "preceding":
            chosen = (preceding or following)[0]
        elif prefer == "following":
            chosen = (following or preceding)[0]
        else:
            chosen = sorted(cand, key=lambda c: c[0])[0]
        if not fname:
            anomalies.append({"kind": "figure_no_target",
                              "detail": f"[FIGURE] on page {pg} has no resolvable filename"})
            continue
        bindings.append({
            "figure": fname, "page_number": pg,
            "step_element_id": chosen[2].get("element_id"),
            "direction": "preceding" if chosen in preceding else "following",
        })
    return RuleResult(tuple(bindings), tuple(anomalies))

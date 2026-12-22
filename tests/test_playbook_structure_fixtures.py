"""Self-check for the hand-written playbook structure fixtures.

The fixtures under ``tests/fixtures/playbook_structure/`` say what a reader
should get out of a playbook beyond sections and chunks: procedures, steps,
marked warnings, terms and the conservation counts, and how pieces from two
sources that disagree are stored and read. The rules come from
``docs/contracts/playbook-structure.md``; where that contract is silent the
expected file says so with ``UNRULED: proposed by tr``.

This test does not run the extractor; nothing that does exists yet. It re-reads
each fixture by the rules the expected file states and checks that the expected
file agrees with its own input: line numbers, text, attachment, counts, edges and
read order. It is a second reading of the same proposed rules, written to catch
a mistake in a hand-written expectation, not to stand in for the build.
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent / "fixtures" / "playbook_structure"
CONFLICTS = ROOT / "conflicts"

FIXTURES = [
    "01_restore_cache",
    "02_rotate_signing_key",
    "03_replace_storage_node",
    "04_rebalance_message_bus",
    "05_restart_report_scheduler",
]
CASES = {
    "c1_authority": "authority",
    "c2_review_status": "review",
    "c3_specificity": "specificity",
    "c4_recency": "recency",
    "c5_unresolved": "unresolved",
    "c6_warning_kept": "warning_kept",
    "c7_same_file_new_commit": "same_file_new_commit",
    "c8_unaligned": "unaligned",
    "c9_aligned_agreeing": "agreeing",
    "c10_one_source_two_values": "same_source",
    "c11_structural_vs_unreviewed": "review",
    "c12_structural_ties_approved": "review_tie",
}
# The level that orders each case's first two pieces; None where nothing orders them.
DECIDED = {
    "c1_authority": "authority",
    "c2_review_status": "review",
    "c3_specificity": "specificity",
    "c4_recency": "recency",
    "c5_unresolved": None,
    "c10_one_source_two_values": None,
    "c11_structural_vs_unreviewed": "review",
    "c12_structural_ties_approved": "recency",
}
BASES = (
    {f"structure contract §{n}" for n in (2, 3, 4, 5, 6, 8)}
    | {f"structure contract §9 F{n}" for n in range(1, 13)}
    | {"UNRULED: proposed by tr"}
)

FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
ATX = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)[ \t]*$")
ITEM = re.compile(r"^(?P<ind> *)(?P<num>\d{1,9})(?P<delim>[.)])(?P<sp> +)(?P<rest>\S.*)$")
ALERT = re.compile(r"^(?P<ind> *)> ?\[!(?P<word>[A-Za-z]+)\][ \t]*$")
BOLD = re.compile(r"^(?P<ind> *)\*\*(?P<word>[A-Za-z]+):\*\*[ \t]+(?P<rest>\S.*)$")
LOOSE_MARKER = re.compile(r"\[![A-Za-z]+\]|\*\*[A-Za-z]+:\*\*|\*\*(?:Warning|Caution|Note)\*\*:")
GLOSS = re.compile(r"^(?:[-*+] +)?\*\*(?P<term>[^*]+)\*\*: +(?P<def>\S.*)$")
DEFINITION = re.compile(r"^: +(?P<def>\S.*)$")
LISTED_ALERT = {"WARNING": "warning", "CAUTION": "caution", "NOTE": "note"}
# Danger is the one hazard word added; it carries no type of its own (contract §9 F2).
LISTED_BOLD = {"Warning": "warning", "Caution": "caution", "Note": "note", "Danger": "untyped"}
GLOSSARY_HEADINGS = {"terms", "glossary"}
WARNING_TYPES = ("warning", "caution", "note", "untyped")


# --- reading a markdown file ------------------------------------------------


class Doc:
    """A fixture read line by line. Line numbers are 1-based throughout."""

    def __init__(self, path: Path):
        text = path.read_bytes().decode("utf-8")
        assert "\r" not in text, f"{path.name}: these fixtures are LF only"
        self.lines = text.split("\n")
        if self.lines and self.lines[-1] == "":
            self.lines.pop()
        self.n = len(self.lines)
        self.in_fence = self._fences()
        self.headings = self._headings()

    def line(self, i: int) -> str:
        return self.lines[i - 1]

    def blank(self, i: int) -> bool:
        return not self.line(i).strip()

    def _fences(self) -> set[int]:
        inside: set[int] = set()
        opener: str | None = None
        for i, raw in enumerate(self.lines, 1):
            m = FENCE.match(raw)
            if opener is None:
                if m:
                    opener = m.group(1)
                    inside.add(i)
                continue
            inside.add(i)
            if m and m.group(1)[0] == opener[0] and len(m.group(1)) >= len(opener) and raw.strip() == m.group(1):
                opener = None
        return inside

    def _headings(self) -> list[dict]:
        out: list[dict] = []
        stack: list[dict] = []
        for i, raw in enumerate(self.lines, 1):
            if i in self.in_fence:
                continue
            m = ATX.match(raw)
            if not m:
                continue
            level = len(m.group(1))
            while stack and stack[-1]["level"] >= level:
                stack.pop()
            h = {"line": i, "level": level, "text": m.group(2), "path": [s["text"] for s in stack] + [m.group(2)]}
            stack.append(h)
            out.append(h)
        return out

    def heading_at(self, i: int) -> dict | None:
        return next((h for h in self.headings if h["line"] == i), None)

    def body(self, heading_line: int) -> range:
        """The heading's own body: the lines up to the next heading of any level."""
        later = [h["line"] for h in self.headings if h["line"] > heading_line]
        return range(heading_line + 1, (later[0] if later else self.n + 1))

    def section_of(self, i: int) -> int:
        above = [h["line"] for h in self.headings if h["line"] < i]
        return above[-1] if above else 0

    def item_lines(self, rng, *, fenced: bool = False) -> list[int]:
        return [i for i in rng if ITEM.match(self.line(i)) and ((i in self.in_fence) == fenced)]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --- the rules the expected files state, read back from the fixture ----------


def derive_steps(doc: Doc, heading_line: int) -> list[dict]:
    """Steps of one procedure: every ordered item in the section's own body.

    Top-level items are numbered by position across every list in the body;
    an item indented under another is a sub-step numbered within its parent.
    A step's text is the item's text after the number, plus the continuation
    lines directly under it, each with its indent removed. It stops at a blank
    line, a nested item or a block quote.
    """
    steps: list[dict] = []
    stack: list[tuple[int, list[int]]] = []  # (content indent, path)
    children: dict[tuple, int] = {}
    for i in doc.body(heading_line):
        if i in doc.in_fence or doc.blank(i):
            continue
        raw = doc.line(i)
        indent = len(raw) - len(raw.lstrip(" "))
        m = ITEM.match(raw)
        while stack and indent < stack[-1][0]:
            stack.pop()
        if not m:
            continue
        parent = tuple(stack[-1][1]) if stack else ()
        children[parent] = children.get(parent, 0) + 1
        path = list(parent) + [children[parent]]
        content = len(m.group("ind")) + len(m.group("num")) + len(m.group("delim")) + len(m.group("sp"))
        stack.append((content, path))
        parts, last = [m.group("rest")], i
        j = i + 1
        while j <= doc.n and not doc.blank(j) and j not in doc.in_fence:
            nxt = doc.line(j)
            nxt_indent = len(nxt) - len(nxt.lstrip(" "))
            if ITEM.match(nxt) or nxt.lstrip().startswith(">") or ATX.match(nxt) or nxt_indent < content:
                break
            parts.append(nxt.strip())
            last = j
            j += 1
        steps.append({"path": path, "lines": [i, last], "text": "\n".join(parts), "_content": content})
    return steps


def item_extent(doc: Doc, step: dict) -> range:
    """Every line that sits inside a list item: up to the next line indented less than its content."""
    start = step["lines"][0]
    end = start
    stop = doc.body(doc.section_of(start)).stop
    for j in range(start + 1, stop):
        if doc.blank(j):
            continue
        raw = doc.line(j)
        if len(raw) - len(raw.lstrip(" ")) < step["_content"]:
            break
        end = j
    return range(start, end + 1)


def derive_warnings(doc: Doc, procedures: dict[int, list[dict]]) -> list[dict]:
    found: list[dict] = []
    for i in range(1, doc.n + 1):
        if i in doc.in_fence:
            continue
        raw = doc.line(i)
        a, b = ALERT.match(raw), BOLD.match(raw)
        if a:
            prefix = a.group("ind") + ">"
            parts, last, j = [], i, i + 1
            while j <= doc.n and doc.line(j).startswith(prefix):
                body = doc.line(j)[len(prefix):]
                parts.append(body[1:] if body.startswith(" ") else body)
                last = j
                j += 1
            wtype = LISTED_ALERT.get(a.group("word").upper(), "untyped")
            marker = f"> [!{a.group('word')}]"
        elif b and b.group("word").capitalize() in LISTED_BOLD and (i == 1 or doc.blank(i - 1) or ATX.match(doc.line(i - 1))):
            parts, last, j = [b.group("rest")], i, i + 1
            while j <= doc.n and not doc.blank(j) and not ATX.match(doc.line(j)):
                parts.append(doc.line(j).strip())
                last = j
                j += 1
            wtype = LISTED_BOLD[b.group("word").capitalize()]
            marker = f"**{b.group('word')}:**"
        else:
            continue
        section = doc.section_of(i)
        if section in procedures:
            holders = [s for s in procedures[section] if i in item_extent(doc, s)]
            if holders:
                inner = max(holders, key=lambda s: len(s["path"]))
                attached = {"kind": "step", "heading_line": section, "path": inner["path"]}
            else:
                attached = {"kind": "procedure", "heading_line": section}
        else:
            attached = {"kind": "section", "heading_line": section}
        found.append({"type": wtype, "marker": marker, "lines": [i, last], "text": "\n".join(parts), "attached_to": attached})
    return found


def _definition_tail(doc: Doc, first: int, parts: list[str]) -> int:
    last, j = first, first + 1
    while j <= doc.n and not doc.blank(j) and doc.line(j).startswith("  ") and not ITEM.match(doc.line(j)):
        parts.append(doc.line(j).strip())
        last = j
        j += 1
    return last


def derive_terms(doc: Doc) -> list[dict]:
    terms: list[dict] = []
    glossaries = {h["line"] for h in doc.headings if h["text"].strip().lower() in GLOSSARY_HEADINGS}
    for i in range(1, doc.n + 1):
        if i in doc.in_fence:
            continue
        g = GLOSS.match(doc.line(i))
        if g and doc.section_of(i) in glossaries:
            parts = [g.group("def")]
            last = _definition_tail(doc, i, parts)
            terms.append({"term": g.group("term"), "definition": "\n".join(parts), "lines": [i, last], "form": "bold-colon", "heading_line": doc.section_of(i)})
        d = DEFINITION.match(doc.line(i))
        if d and i > 1 and not doc.blank(i - 1) and (i == 2 or doc.blank(i - 2)):
            parts = [d.group("def")]
            last = _definition_tail(doc, i, parts)
            terms.append({"term": doc.line(i - 1).strip(), "definition": "\n".join(parts), "lines": [i - 1, last], "form": "definition-list", "heading_line": doc.section_of(i)})
    return sorted(terms, key=lambda t: t["lines"][0])


def _public(steps: list[dict]) -> list[dict]:
    return [{k: v for k, v in s.items() if not k.startswith("_")} for s in steps]


# --- single-file fixtures -----------------------------------------------------


def _load(name: str) -> tuple[Doc, dict]:
    return Doc(ROOT / f"{name}.md"), json.loads((ROOT / f"{name}.expected.json").read_text(encoding="utf-8"))


def _derived_procedures(doc: Doc) -> dict[int, list[dict]]:
    return {h["line"]: derive_steps(doc, h["line"]) for h in doc.headings if doc.item_lines(doc.body(h["line"]))}


def test_the_fixture_set_is_exactly_the_listed_one():
    stems = sorted(p.name[: -len(".md")] for p in ROOT.glob("*.md") if p.name != "README.md")
    assert stems == FIXTURES
    assert sorted(p.name[: -len(".expected.json")] for p in ROOT.glob("*.expected.json")) == FIXTURES
    assert sorted(p.name for p in CONFLICTS.iterdir() if p.is_dir()) == sorted(CASES)
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for name in FIXTURES + sorted(CASES):
        assert f"`{name}`" in readme, f"{name} is not described in the README"


@pytest.mark.parametrize("name", FIXTURES)
def test_identity_and_bases(name):
    _, exp = _load(name)
    assert exp["schema"] == "playbook-structure-fixture/1"
    assert exp["fixture"] == name
    assert exp["md_sha256"] == _sha(ROOT / f"{name}.md")
    assert exp["scope"], "a source with no declared scope is refused, so every fixture declares one"
    assert exp["rulings"], "every fixture states the rules behind it"
    for r in exp["rulings"]:
        assert set(r) == {"case", "expected", "basis"}
        assert r["basis"] in BASES, r["basis"]


@pytest.mark.parametrize("name", FIXTURES)
def test_procedures_are_exactly_the_sections_with_an_ordered_list(name):
    doc, exp = _load(name)
    derived = _derived_procedures(doc)
    expected = {p["heading_line"] for p in exp["procedures"]}
    assert expected == set(derived)
    others = {h["line"] for h in doc.headings} - expected
    assert {p["heading_line"] for p in exp["not_procedures"]} == others
    for p in exp["procedures"]:
        h = doc.heading_at(p["heading_line"])
        assert h is not None and h["text"] == p["heading"] and h["path"] == p["heading_path"]


@pytest.mark.parametrize("name", FIXTURES)
def test_steps_match_their_lines_word_for_word(name):
    doc, exp = _load(name)
    derived = _derived_procedures(doc)
    for p in exp["procedures"]:
        assert p["steps"] == _public(derived[p["heading_line"]]), f"procedure at line {p['heading_line']}"


@pytest.mark.parametrize("name", FIXTURES)
def test_every_numbered_line_is_a_step_or_a_stated_exception(name):
    doc, exp = _load(name)
    firsts = [s["lines"][0] for p in exp["procedures"] for s in p["steps"]]
    excepted = [n["line"] for n in exp["not_steps"]]
    assert len(firsts) == len(set(firsts))
    assert not set(firsts) & set(excepted)
    every = doc.item_lines(range(1, doc.n + 1)) + doc.item_lines(range(1, doc.n + 1), fenced=True)
    assert sorted(firsts + excepted) == sorted(every)
    for n in exp["not_steps"]:
        assert n["why"].strip()


@pytest.mark.parametrize("name", FIXTURES)
def test_warnings_match_their_markers_text_and_attachment(name):
    doc, exp = _load(name)
    assert exp["warnings"] == derive_warnings(doc, _derived_procedures(doc))


@pytest.mark.parametrize("name", FIXTURES)
def test_every_marker_shaped_line_is_a_warning_or_a_stated_exception(name):
    doc, exp = _load(name)
    starts = [w["lines"][0] for w in exp["warnings"]]
    excepted = [n["line"] for n in exp["not_warnings"] if n["shape"] == "marker-shaped"]
    unmarked = [n["line"] for n in exp["not_warnings"] if n["shape"] == "unmarked"]
    assert len(excepted) + len(unmarked) == len(exp["not_warnings"])
    assert not set(starts) & set(excepted + unmarked)
    shaped = [i for i in range(1, doc.n + 1) if LOOSE_MARKER.search(doc.line(i))]
    assert sorted(starts + excepted) == shaped
    spans = [range(w["lines"][0], w["lines"][1] + 1) for w in exp["warnings"]]
    for i in unmarked:
        assert not doc.blank(i) and i not in doc.in_fence and not LOOSE_MARKER.search(doc.line(i))
        assert not any(i in s for s in spans), f"line {i} is inside a recorded warning, so it is not unmarked"
    for n in exp["not_warnings"]:
        assert n["why"].strip()


@pytest.mark.parametrize("name", FIXTURES)
def test_terms_match_their_lines(name):
    doc, exp = _load(name)
    assert exp["terms"] == derive_terms(doc)
    found = {t["lines"][0] for t in exp["terms"]}
    shaped = {i for i in range(1, doc.n + 1) if i not in doc.in_fence and GLOSS.match(doc.line(i))}
    excepted = {n["line"] for n in exp["not_terms"]}
    assert not found & excepted
    assert shaped - found == excepted


@pytest.mark.parametrize("name", FIXTURES)
def test_conservation_counts(name):
    doc, exp = _load(name)
    c = exp["conservation"]
    by_type = {t: sum(1 for w in exp["warnings"] if w["type"] == t) for t in WARNING_TYPES}
    assert c["markers"] == by_type
    assert c["warning_pieces"] == len(exp["warnings"]) == sum(c["markers"].values())
    in_procedures = sum(len(doc.item_lines(doc.body(p["heading_line"]))) for p in exp["procedures"])
    steps = sum(len(p["steps"]) for p in exp["procedures"])
    assert c["procedure_list_items"] == in_procedures
    assert c["steps"] == steps == in_procedures, "every ordered-list item under a procedure is exactly one step"
    assert c["terms"] == len(exp["terms"])


# --- conflict cases -------------------------------------------------------------

LEVELS = ("authority", "review", "specificity", "recency")
# A structural piece is never reviewed and ranks with approved (contract §9 F9).
REVIEW_RANK = {None: 2, "approved": 2, "unreviewed": 1}


def _case(name: str) -> dict:
    return json.loads((CONFLICTS / name / "case.json").read_text(encoding="utf-8"))


def _status(case: dict, piece: dict) -> str | None:
    """A model-found piece's status from the ledger; a structural piece has none and ignores the ledger."""
    if piece["found_by"] == "structure":
        return None
    entries = [e["status"] for e in case["ledger"] if e["piece"] == piece["id"]]
    return entries[-1] if entries else "unreviewed"


def _level(level: str, a: dict, b: dict, src: dict, case: dict) -> int:
    """>0 when a outranks b at this level, <0 when b does, 0 on a tie."""
    sa, sb = src[a["source"]], src[b["source"]]
    if level == "authority":
        return sb["rank"] - sa["rank"]
    if level == "review":
        return REVIEW_RANK[_status(case, a)] - REVIEW_RANK[_status(case, b)]
    if level == "specificity":
        return int(a["names_system"]) - int(b["names_system"])
    return (sa["commit_date"] > sb["commit_date"]) - (sa["commit_date"] < sb["commit_date"])


def derive_case(case: dict) -> dict:
    src = {s["id"]: s for s in case["sources"]}
    pieces = case["pieces"]

    def superseded(p: dict) -> bool:
        s = src[p["source"]]
        return any(
            o["repo"] == s["repo"] and o["path"] == s["path"] and o["commit_date"] > s["commit_date"]
            for o in case["sources"]
        )

    stored = [p for p in pieces if not superseded(p)]
    edges = sorted(
        sorted([a["id"], b["id"]])
        for x, a in enumerate(stored)
        for b in stored[x + 1:]
        if a["aligns_to"] and a["aligns_to"] == b["aligns_to"] and a["value"] != b["value"]
    )
    hidden = [p for p in stored if _status(case, p) == "rejected"]
    shown = [p for p in stored if p not in hidden]
    linked = {i for e in edges for i in e}
    group = [p for p in shown if p["kind"] != "warning" and p["id"] in linked]
    read = {"order": None, "decided_by": None, "reported": False, "disagreeing": [], "warnings_with_first": []}
    if len(group) >= 2:

        def cmp(a, b):
            for level in LEVELS:
                v = _level(level, a, b, src, case)
                if v:
                    return -v
            return 0

        ordered = sorted(group, key=functools.cmp_to_key(cmp))
        decided = next((lv for lv in LEVELS if _level(lv, ordered[0], ordered[1], src, case)), None)
        if decided is None:
            read.update(reported=True, disagreeing=sorted(p["id"] for p in group))
        else:
            losers = {p["id"] for p in ordered[1:]}
            read.update(
                order=[p["id"] for p in ordered],
                decided_by=decided,
                disagreeing=sorted(losers),
                warnings_with_first=sorted(
                    p["id"] for p in shown if p["kind"] == "warning" and p.get("attached_to") in losers
                ),
            )
    else:
        alone = [p for p in shown if p["kind"] != "warning"]
        if len(alone) == 1:
            read["order"] = [alone[0]["id"]]
    read["shown"] = sorted(p["id"] for p in shown)
    read["hidden"] = sorted(p["id"] for p in hidden)
    return {"edges": edges, "stored": sorted(p["id"] for p in stored), "read": read}


@pytest.mark.parametrize("name", sorted(CASES))
def test_case_sources_and_pieces_cite_their_own_text(name):
    case = _case(name)
    assert case["schema"] == "playbook-conflict-fixture/1"
    assert case["case"] == name and case["type"] == CASES[name]
    folder = CONFLICTS / name
    assert sorted(s["file"] for s in case["sources"]) == sorted(p.name for p in folder.glob("*.md"))
    src = {}
    for s in case["sources"]:
        assert s["md_sha256"] == _sha(folder / s["file"]), s["file"]
        assert s["scope"] and isinstance(s["rank"], int) and s["kind"] in {"manual", "playbook"}
        src[s["id"]] = Doc(folder / s["file"])
    assert len(src) == len(case["sources"])
    ids = [p["id"] for p in case["pieces"]]
    assert len(ids) == len(set(ids))
    for p in case["pieces"]:
        doc = src[p["source"]]
        a, b = p["lines"]
        assert 1 <= a <= b <= doc.n, p["id"]
        cited = "\n".join(doc.lines[a - 1:b])
        assert p["text"] in cited, f"{p['id']}: its text is not in the lines it cites"
        if p["kind"] == "procedure":
            assert doc.heading_at(a) is not None and b == doc.body(a).stop - 1, f"{p['id']}: a procedure cites its whole section"
        elif p["kind"] == "term" and p["found_by"] == "structure":
            m = GLOSS.match(doc.line(a))
            assert m and m.group("def") == p["text"], p["id"]
        elif p["kind"] == "term":
            name_words = p["aligns_to"].split(":", 1)[1].replace("-", " ")
            assert name_words in cited.lower(), f"{p['id']}: a model-found term must be contained in its span"
        elif p["kind"] == "warning":
            assert p["attached_to"] in ids and p["attached_to"] != p["id"]
            if p["found_by"] == "structure":
                m = ALERT.match(doc.line(a))
                assert m and LISTED_ALERT.get(m.group("word")) == p["type"], p["id"]
            else:
                assert p["type"] == "proposed" and p["suggested_type"] in {"warning", "caution", "note"}
        else:
            raise AssertionError(f"{p['id']}: unknown kind {p['kind']}")
    for e in case["ledger"]:
        assert e["piece"] in ids and e["status"] in {"approved", "rejected"} and e["role"] and e["date"]
    for r in case["rulings"]:
        assert set(r) == {"case", "expected", "basis"} and r["basis"] in BASES


@pytest.mark.parametrize("name", sorted(CASES))
def test_case_edges_storage_and_read_follow_the_precedence_order(name):
    case = _case(name)
    assert case["expected"] == derive_case(case)


@pytest.mark.parametrize("name", sorted(DECIDED))
def test_each_ordered_case_is_decided_by_its_own_level_alone(name):
    """The deciding level is the one the case is for, and every level after it ties or favours the loser.

    So a reader that skipped the deciding level would get the order wrong: the
    case cannot pass by luck on a later level. c12 is the exception by design:
    it is about the review step tying, so recency decides and no level follows.
    """
    case = _case(name)
    read = case["expected"]["read"]
    if DECIDED[name] is None:
        assert read["decided_by"] is None and read["reported"] and read["order"] is None
        return
    assert read["decided_by"] == DECIDED[name]
    src = {s["id"]: s for s in case["sources"]}
    pieces = {p["id"]: p for p in case["pieces"]}
    winner, loser = pieces[read["order"][0]], pieces[read["order"][1]]
    before = LEVELS[: LEVELS.index(DECIDED[name])]
    assert all(_level(lv, winner, loser, src, case) == 0 for lv in before)
    after = LEVELS[LEVELS.index(DECIDED[name]) + 1:]
    votes = [_level(lv, winner, loser, src, case) for lv in after]
    assert all(v <= 0 for v in votes)
    if after:
        assert any(v < 0 for v in votes), "no later level favours the loser, so this case cannot tell the levels apart"
    if name == "c12_structural_ties_approved":
        assert {winner["found_by"], loser["found_by"]} == {"structure", "model"}

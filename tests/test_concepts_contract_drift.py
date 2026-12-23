"""ADR-0165: the contract decides the concepts rules; the pass transcribes them.

Every number below is READ from `docs/contracts/training-workbench.md` §4.7 and
compared against `doc_tools.passes.concepts`, so a tuning change to either side
alone fails here.  A number is never restated in this file: a test that restates
what the code does cannot see the divergence the ADR names.

What is pinned, all from §4.7:
- the auto-link confidences (`exact`, `mutual_related_terms`, `self`);
- the four-row signal table: its row order (strongest first), each row's
  intercept and slope with a cosine and its value without vectors, checked
  through the pass's own confidence function;
- the defaults of `propose_min` and `proposals_per_course`;
- the `align_key` examples the contract gives.

The parser refuses rather than skips: a §4.7 it cannot read fails every test
(read lazily, so the failure is this file's tests, never a collection error), so a reworded contract cannot turn this check off quietly.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import pytest

from doc_tools.passes import concepts

CONTRACT = Path(__file__).resolve().parents[1] / "docs" / "contracts" / "training-workbench.md"

NUM = r"(\d+(?:\.\d+)?)"


@lru_cache(maxsize=1)
def _section() -> str:
    text = CONTRACT.read_text(encoding="utf-8")
    m = re.search(r"^### 4\.7 [^\n]*\n(.*?)^## ", text, re.S | re.M)
    assert m, "contract §4.7 not found: heading '### 4.7' up to the next '## '"
    return m.group(1)


ROW = re.compile(
    r"^\s*\|\s*`(?P<signal>[a-z_]+)`[^|]*\|"
    r"\s*" + NUM + r"\s*\+\s*" + NUM + r"\s*·\s*max\(cos,\s*0\)\s*\|"
    r"\s*" + NUM + r"\s*\|\s*$",
    re.M,
)


HEADER = re.compile(r"^\s*\|\s*signal\b")
SEPARATOR = re.compile(r"^\s*\|[\s:|-]+\|\s*$")


def _table() -> list[tuple[str, float, float, float]]:
    """Every table line in §4.7 is the header, the separator, or a row ROW reads.

    No row is skipped: a row added in any other form, or a second table, fails here
    rather than going unread with the count unchanged (rev-a, #277). The row count is
    not fixed; `test_signal_rows_are_the_contracts_in_its_order` compares the full
    tuple with `_SIGNALS`."""
    lines = [ln for ln in _section().splitlines() if ln.lstrip().startswith("|")]
    assert len(lines) >= 3, f"§4.7 signal table: {len(lines)} table lines, need header, separator, rows"
    assert HEADER.match(lines[0]), "§4.7 signal table: first table line is not the header"
    assert SEPARATOR.match(lines[1]), "§4.7 signal table: second table line is not the separator"
    rows = []
    for n, ln in enumerate(lines[2:], start=1):
        m = ROW.match(ln)
        assert m, f"§4.7 signal table: body row {n} does not parse"
        rows.append((m["signal"], float(m.group(2)), float(m.group(3)), float(m.group(4))))
    return rows


def _one(pattern: str, what: str) -> float:
    found = re.findall(pattern, _section())
    assert len(found) == 1, f"§4.7 {what}: expected one match, found {len(found)}"
    return float(found[0])


def test_auto_link_confidences_are_the_contracts():
    assert concepts.CONF_EXACT == _one(r"`exact` \(same key, confidence " + NUM + r"\)", "exact")
    assert concepts.CONF_MUTUAL == _one(
        r"`mutual_related_terms` \([^)]*?, " + NUM + r"\)", "mutual_related_terms"
    )
    assert concepts.CONF_SELF == _one(r"\(`self`, " + NUM + r"\)", "self")


def test_the_auto_confidence_map_carries_those_three():
    assert concepts._AUTO_CONF == {
        "exact": concepts.CONF_EXACT,
        "mutual_related_terms": concepts.CONF_MUTUAL,
        "self": concepts.CONF_SELF,
    }


def test_signal_rows_are_the_contracts_in_its_order():
    assert tuple(sig for sig, *_ in _table()) == concepts._SIGNALS
    assert set(concepts._SIGNAL_CONF) == set(concepts._SIGNALS)


@pytest.mark.parametrize("cos", [None, -0.4, 0.0, 0.25, 0.6, 1.0])
def test_each_rows_confidence_follows_the_contract(cos):
    for sig, base, slope, fixed in _table():
        want = fixed if cos is None else base + slope * max(cos, 0.0)
        got_sig, got = concepts._proposal_confidence([sig], cos)
        assert got_sig == sig
        assert got == pytest.approx(want), f"{sig} at cos={cos}"


def test_the_strongest_present_signal_decides():
    rows = [sig for sig, *_ in _table()]
    for i, sig in enumerate(rows):
        weaker = rows[i:]
        got_sig, _ = concepts._proposal_confidence(list(reversed(weaker)), None)
        assert got_sig == sig


def test_defaults_are_the_contracts(monkeypatch):
    monkeypatch.delenv("TRAINING_ALIGN_PROPOSE_MIN", raising=False)
    monkeypatch.delenv("TRAINING_ALIGN_PROPOSALS_PER_COURSE", raising=False)
    floor = _one(r"`TRAINING_ALIGN_PROPOSE_MIN`, default " + NUM + r"\)", "propose_min default")
    cap = _one(
        r"pairs \(default " + NUM + r", `TRAINING_ALIGN_PROPOSALS_PER_COURSE`", "per-course default"
    )
    for settings in (concepts.AlignSettings(), concepts.AlignSettings.from_env()):
        assert settings.propose_min == floor
        assert settings.proposals_per_course == cap


def test_align_key_examples_are_the_contracts():
    m = re.search(r"^- \*\*Key\.\*\*(.*)$", _section(), re.M)
    assert m, "§4.7 Key bullet not found"
    bullet = m.group(1)
    same = re.search(r": (`[^`]+`(?:, `[^`]+`)*,? and `[^`]+`) share a key", bullet)
    assert same, "§4.7 Key bullet: the 'share a key' example not found"
    names = re.findall(r"`([^`]+)`", same.group(1))
    assert len(names) >= 2
    keys = {concepts.align_key(n) for n in names}
    assert len(keys) == 1, f"{names} should share one key"
    pairs = re.findall(r"`([^`]+)` is `([^`]+)`", bullet)
    assert pairs, "§4.7 Key bullet: no 'X is Y' example"
    for name, key in pairs:
        assert concepts.align_key(name) == key

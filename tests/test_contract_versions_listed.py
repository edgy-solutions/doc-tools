"""docs/contracts/README.md lists every declared contract_version, and only those.

Two declaring forms exist in the contract files and only they are accepted; a new
form must be added here on purpose.
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONTRACTS = ROOT / "docs" / "contracts"
FIXTURES = ROOT / "tests" / "fixtures" / "training"

FORMS = (
    re.compile(r"^\*\*contract_version: (\d+)\*\*\s*$", re.M),
    re.compile(r"^\*\*Contract version (\d+)\.", re.M),
)


def _declared() -> dict[str, int]:
    out = {}
    for f in sorted(CONTRACTS.glob("*.md")):
        if f.name == "README.md":
            continue
        found = {int(m) for form in FORMS for m in form.findall(f.read_text(encoding="utf-8"))}
        assert len(found) <= 1, f"{f.name} declares several versions: {sorted(found)}"
        if found:
            out[f.stem] = found.pop()
    return out


def _listed() -> dict[str, int]:
    text = (CONTRACTS / "README.md").read_text(encoding="utf-8")
    block = re.search(r"<!-- contract-versions:begin -->(.*?)<!-- contract-versions:end -->", text, re.S)
    assert block, "README.md has no contract-versions block"
    out = {}
    for line in block.group(1).splitlines():
        m = re.match(r"^\|\s*([^|\s]+)\s*\|\s*`([^`]+)`\s*\|\s*(\d+)\s*\|\s*$", line)
        if m:
            assert m.group(2) == m.group(1) + ".md", f"row {m.group(1)}: file column disagrees"
            assert m.group(1) not in out, f"{m.group(1)} listed twice"
            out[m.group(1)] = int(m.group(3))
    return out


def test_the_index_matches_the_declared_versions_both_ways():
    declared, listed = _declared(), _listed()
    assert declared, "no contract declares a version: the forms have drifted"
    assert listed == declared


def test_the_training_goldens_carry_the_listed_training_version():
    want = _listed()["training-workbench"]
    goldens = [FIXTURES / "golden.json", *sorted(FIXTURES.glob("*/golden.json"))]
    assert len(goldens) > 1
    for g in goldens:
        assert json.loads(g.read_text(encoding="utf-8"))["contract_version"] == want, g.name


def _unversioned() -> list[str]:
    text = (CONTRACTS / "README.md").read_text(encoding="utf-8")
    para = re.search(r"^Contracts with no declared `contract_version`(.*?)(?:\n\s*\n|\Z)", text, re.S | re.M)
    assert para, "README.md has no paragraph of contracts without a version"
    return re.findall(r"`([a-z0-9]+(?:-[a-z0-9]+)*)`", para.group(1))


def test_every_contract_file_is_in_exactly_one_place():
    stems = {f.stem for f in CONTRACTS.glob("*.md") if f.name != "README.md"}
    listed, unversioned = set(_listed()), _unversioned()
    assert len(unversioned) == len(set(unversioned)), "a contract is named twice in the no-version list"
    assert not (listed & set(unversioned)), f"in both places: {sorted(listed & set(unversioned))}"
    assert listed | set(unversioned) == stems, (
        f"missing: {sorted(stems - listed - set(unversioned))}, "
        f"no such file: {sorted((listed | set(unversioned)) - stems)}")

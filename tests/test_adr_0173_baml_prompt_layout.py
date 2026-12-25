"""Seal for ADR-0173: the BAML prompt layout is fixed.

The house layout is role, ``### DOCUMENT TEXT ###``, ``### INSTRUCTIONS ###``
with ``{{ system_instructions }}``, then ``### OUTPUT FORMAT ###``. An image
block goes last, and a function returning a bare ``string`` omits OUTPUT FORMAT.
"""

import re
from pathlib import Path

import pytest

BAML_SRC = Path(__file__).resolve().parents[1] / "baml_src"

# ADR-0173 Consequences: the typed-return functions that put
# ``{{ system_instructions }}`` first with no INSTRUCTIONS heading. This set may
# only shrink: a fixed function is removed, and no name is ever added.
KNOWN_EXCEPTIONS = frozenset(
    {
        "ExtractOutline",
        "ExtractComplianceRules",
        "ExtractMaintenanceProcedures",
        "ExtractWorkInstructions",
        "ExtractHeader",
        "ExtractParts",
        "LabelGridColumns",
        "ExtractSustainment",
        "ExtractSectionConcepts",
    }
)

FUNCTION = re.compile(
    r"^function\s+(\w+)\s*\(.*?\)\s*->\s*([^{]+?)\s*\{", re.MULTILINE | re.DOTALL
)
PROMPT = re.compile(r'prompt\s+#"(.*?)"#', re.DOTALL)

HEADINGS = ("### DOCUMENT TEXT ###", "### INSTRUCTIONS ###", "### OUTPUT FORMAT ###")
SYSTEM_INSTRUCTIONS = re.compile(r"\{\{\s*system_instructions\s*\}\}")
# Images are interpolated by name: ``{{ page_image }}``, ``{{ region_image }}``,
# and ``{{ img }}`` inside a ``{% for %}`` over ``table_images``.
IMAGE = re.compile(r"\{\{\s*\w*(?:image|img)\w*\s*\}\}")
JINJA_TAG = re.compile(r"\{%.*?%\}", re.DOTALL)


def baml_functions():
    """Map each function name in ``baml_src`` to ``(return type, prompt)``."""
    found = {}
    for path in sorted(BAML_SRC.glob("*.baml")):
        source = path.read_text(encoding="utf-8")
        matches = list(FUNCTION.finditer(source))
        ends = [m.start() for m in matches[1:]] + [len(source)]
        for match, end in zip(matches, ends):
            prompt = PROMPT.search(source, match.end(), end)
            assert prompt, f"{path.name}: {match[1]} has no prompt block"
            found[match[1]] = (match[2], prompt[1])
    return found


def layout_problems(prompt, returns_string):
    """List the ways ``prompt`` departs from the ADR-0173 layout.

    Only the sections present are ordered, so a function fed a grid or images
    may lack DOCUMENT TEXT.
    """
    problems = []
    present = [(prompt.find(h), h) for h in HEADINGS if h in prompt]
    if present != sorted(present):
        order = " then ".join(h for _, h in sorted(present))
        problems.append(f"sections out of order: {order}")

    count = len(SYSTEM_INSTRUCTIONS.findall(prompt))
    if count != 1:
        problems.append(f"system_instructions appears {count} times, not once")

    instructions = prompt.find("### INSTRUCTIONS ###")
    for match in SYSTEM_INSTRUCTIONS.finditer(prompt):
        if instructions < 0:
            problems.append("system_instructions has no ### INSTRUCTIONS ### heading")
        elif match.start() < instructions:
            problems.append("system_instructions precedes ### INSTRUCTIONS ###")

    if not returns_string and "### OUTPUT FORMAT ###" not in prompt:
        problems.append("### OUTPUT FORMAT ### is missing")

    image = IMAGE.search(prompt)
    if image:
        after = JINJA_TAG.sub("", IMAGE.sub("", prompt[image.start() :]))
        if after.strip():
            problems.append("text follows the image block")
    return problems


def problems_of(name):
    return_type, prompt = baml_functions()[name]
    return layout_problems(prompt, return_type == "string")


def test_functions_not_excepted_follow_the_layout():
    broken = {
        name: problems
        for name in baml_functions()
        if name not in KNOWN_EXCEPTIONS and (problems := problems_of(name))
    }
    assert not broken, f"ADR-0173 layout departures: {broken}"


# The one departure ADR-0173 records for each exception. An exception that gains
# any other problem fails, and so does one that is fixed (remove it from the set).
EXCEPTION_PROBLEM = ["system_instructions has no ### INSTRUCTIONS ### heading"]


def test_every_known_exception_still_has_a_problem():
    functions = baml_functions()
    fixed = sorted(
        name for name in KNOWN_EXCEPTIONS if name in functions and not problems_of(name)
    )
    assert not fixed, f"now compliant, remove from KNOWN_EXCEPTIONS: {fixed}"


def test_every_known_exception_has_only_its_recorded_problem():
    functions = baml_functions()
    drifted = {
        name: problems
        for name in sorted(KNOWN_EXCEPTIONS)
        if name in functions and (problems := problems_of(name)) and problems != EXCEPTION_PROBLEM
    }
    assert not drifted, f"an exception departs further than ADR-0173 records: {drifted}"


def test_every_known_exception_is_a_real_function():
    unknown = sorted(KNOWN_EXCEPTIONS - set(baml_functions()))
    assert not unknown, f"not a function in baml_src: {unknown}"


# The nine as ADR-0173 measured them. KNOWN_EXCEPTIONS must stay a subset, so a
# fixed name cannot be swapped for a new one; edit KNOWN_EXCEPTIONS, never this.
ADR_0173_MEASURED = frozenset(
    {
        "ExtractOutline",
        "ExtractComplianceRules",
        "ExtractMaintenanceProcedures",
        "ExtractWorkInstructions",
        "ExtractHeader",
        "ExtractParts",
        "LabelGridColumns",
        "ExtractSustainment",
        "ExtractSectionConcepts",
    }
)


def test_the_exceptions_only_shrink():
    added = sorted(KNOWN_EXCEPTIONS - ADR_0173_MEASURED)
    assert not added, f"KNOWN_EXCEPTIONS may only shrink; not in ADR-0173's nine: {added}"


def test_the_parser_finds_every_function():
    declared = sum(
        len(re.findall(r"^\s*function\s", path.read_text(encoding="utf-8"), re.MULTILINE))
        for path in BAML_SRC.glob("*.baml")
    )
    found = len(baml_functions())
    assert found == declared and found >= 11, f"found {found}, declared {declared}"


DOC = "### DOCUMENT TEXT ###\n{{ text }}\n"
INSTRUCTIONS = "### INSTRUCTIONS ###\n{{ system_instructions }}\n"
FORMAT = "### OUTPUT FORMAT ###\n{{ ctx.output_format }}\n"
PICTURE = "{{ page_image }}\n"


@pytest.mark.parametrize(
    ("prompt", "returns_string", "expected"),
    [
        (DOC + INSTRUCTIONS + FORMAT, False, []),
        (
            "{{ system_instructions }}\n" + DOC + FORMAT,
            False,
            ["system_instructions has no ### INSTRUCTIONS ### heading"],
        ),
        (
            DOC + FORMAT + INSTRUCTIONS,
            False,
            [
                "sections out of order: ### DOCUMENT TEXT ### then "
                "### OUTPUT FORMAT ### then ### INSTRUCTIONS ###"
            ],
        ),
        (INSTRUCTIONS + PICTURE, True, []),
        (PICTURE + DOC + INSTRUCTIONS + FORMAT, False, ["text follows the image block"]),
        (
            DOC + "### INSTRUCTIONS ###\n" + FORMAT,
            False,
            ["system_instructions appears 0 times, not once"],
        ),
        (
            DOC + INSTRUCTIONS + "{{ system_instructions }}\n" + FORMAT,
            False,
            ["system_instructions appears 2 times, not once"],
        ),
    ],
    ids=[
        "compliant",
        "instructions-first",
        "format-before-instructions",
        "string-without-format",
        "image-before-text",
        "no-system-instructions",
        "system-instructions-twice",
    ],
)
def test_layout_problems(prompt, returns_string, expected):
    assert layout_problems(prompt, returns_string) == expected

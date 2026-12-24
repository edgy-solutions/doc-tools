# XML manual fixtures

Invented XML modules for the manuals plan's conservation checks: nested steps,
and warnings, cautions and notes both inside and outside steps, in the two XML
shapes the manuals arrive in. Every word in them is made up.

| File | Shape | What it holds |
|---|---|---|
| `01_s1000d_steps_four_deep.xml` | S1000D procedure | Steps nested four deep; every warning, caution and note sits inside a step, at depths 1 to 4; a step that holds only sub-steps; a step with words after its sub-steps; a caution of two paragraphs |
| `02_s1000d_warnings_outside_steps.xml` | S1000D procedure | No warning inside a step: in the safety block, before the first step, between steps, after the last step, beside the close steps, and one declared in `warningsAndCautions` and named by a step's `warningRefs`; two warnings with the same words |
| `03_40051_work_package.xml` | MIL-STD-40051 work package, as today's 40051 builder reads it | Two tasks, each with a `proc`; `step1` to `step4` nested; a warning directly under the work package, warnings, cautions and notes inside steps and beside them; a note of two paragraphs; inline emphasis inside a step |

Each `.expected.json` was written by hand from reading its file:

| Key | Holds |
|---|---|
| `xml_sha256` | the bytes it was read from; a changed file must be read again |
| `elements` | the element names read as steps and as warnings; the test pins these names itself and holds this field to them, so a reading that left an element out cannot recount itself with the same short list |
| `title` | the module's text |
| `counts` | step elements, by depth; warning, caution and note elements, by type and by what holds them (`step`, `procedure`, `section` for the module); the pieces a reader returns, by kind |
| `procedures`, `steps`, `warnings` | every piece in file order: the lines of its element's opening and closing tags, its number, what holds it, and its text |
| `rulings` | each case the file exercises, `RULED` with the section of `docs/contracts/manuals-structure.md` it follows, or `UNRULED` |

The text rules are stage 1's (`manuals-structure.md` section 2): a run of
whitespace is one space, blocks are joined with a newline, and a piece's text
leaves out the steps and warnings inside it. For the 40051 file the same rules
are applied with its element names; no 40051 rule exists yet, so those rows are
`UNRULED`.

`tests/test_xml_manual_fixtures.py` recounts each file with a reader of its own
and holds every count, line, number, holder and text to it, including that the
words of each procedure, and of each warning outside every procedure, are
exactly the words of the pieces inside it. A block of a piece's text must sit
in that piece and in no piece nested inside it, so a step cannot claim the
words of a sub-step or of a warning it holds. Its last test holds the stage-1
extractor to the S1000D fixtures' pieces.

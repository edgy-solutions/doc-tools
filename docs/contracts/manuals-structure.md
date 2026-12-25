# Manuals structure, stage 1: rule-found pieces from one XML module

Status: **stage 1 only.** A pure function and a measurement on fixtures.
Nothing in the ingest calls it, it writes to no store, and what the live
manuals answer is unchanged. The stages after this one are in the manuals
plan and wait on the architect's ruling of its four decisions.

Code: `doc_tools/utils/xml_structure.py` (the extractor and its conservation
checks), `doc_tools/utils/xml_structure_measure.py` (the comparison with
today's graph builder), `tools/xml_structure_report.py` (the counts, printed).
Goldens: `tests/fixtures/xml_structure/*.structure.json`. All fixture text is
synthetic.

## 1. What it returns

The same `Piece` the playbook extractor returns (`playbook-structure.md`
section 3): kind, id, parent, first and last line, text, text hash,
`found_by` = structure, and attributes. Ids start with the document id.

## 2. The rules

| Piece | Rule |
|---|---|
| Section | One, for the module. Its text is the module's title. |
| Procedure | Every element that is the parent of a step which is not inside another step. Its text is what it holds outside its steps and warnings. |
| Step | Every `proceduralStep` and `closeStep`. A step inside a step is a sub-step, numbered `[parent, n]`. A step's number is its position among the steps beside it. Its text leaves out its sub-steps and its warnings. |
| Warning | Every `warning`, `caution` and `note`, wherever it sits. Its type is the element's name, never a guess. It is attached to the step it sits in, else to the procedure, else to the module. One element is one piece, however many paragraphs it holds. |
| Text | The element's words in file order. A run of whitespace is one space. Blocks are joined with a newline; an inline element adds nothing to the words around it. Comments and processing instructions are not text. An entity the file declares is never expanded: its reference adds no words. A declared entity whose replacement holds an element refuses the file, because the reader that cites lines would count that element and the reader that finds pieces would not. |

## 3. Decisions taken in the build

M1 and M2 were ruled by the architect on 2026-12-19, M2 for stage 1. M3 to M5
were the builder's (lane 7f) and were ruled by the architect on 2026-12-22: M3
and M4 yes, M5 accepted as a gap and pinned by a test. M6 was ruled by the
architect on 2026-12-23: kept as it is, the gap pinned by a test.

| # | Decision | Why |
|---|---|---|
| M1, ruled | `closeStep` is a step, and the element holding it is a second procedure whose numbers restart at 1. | It is numbered work a technician does. Today's builder reads none of it. |
| M2, ruled for stage 1 | Fault-isolation steps (`isolationStep`, `isolationProcedureEnd`, `isolationProcStep`) are counted and not read as steps. A warning inside one is still read. | They form a tree of questions and answers, not a numbered sequence; reading them as a sequence would state an order the file does not. |
| M3, ruled | Any other element whose name ends in "step", or is "step" followed by digits (`step1`, `step2`, ...), refuses the file (`unknown_step`). | A step form nobody has ruled on must not be silently dropped or silently read. A MIL-STD-40051 file names its steps by number; read under S1000D's names it would pass conservation with no steps. |
| M4, ruled | A titled paragraph level in a descriptive module is not a section. The module is the only section. | Stage 1 measures steps and warnings; sections inside a description are a later question. |
| M5, ruled: gap accepted | A block is an element whose parent holds no words of its own. Two inline-only children of such a parent therefore read as two blocks. | Known gap; no fixture has the form. It changes a newline, never a word. Today's behaviour is pinned by `test_m5_two_inline_only_children_of_a_wordless_parent_read_as_two_blocks` in `tests/test_xml_structure.py`, so a fix is a deliberate change. |
| M6, ruled: gap accepted | A warning declared once in a `warningsAndCautions` block and referenced from a step by `warningRefs` is one piece, attached to where it is declared (the section, when the block sits outside any step). The reference is not read, so the step does not hold it. | Resolving references is later work; stage 1 reads where an element sits. |

## 4. Conservation

`check_xml_conservation` recounts from the file, and `extract_xml_structure`
refuses a file that fails any check. No message quotes document text.

| Check | Fails when |
|---|---|
| `unknown_step` | the file holds a step-like element on neither list |
| `step_count` | step pieces differ from step elements |
| `warning_count` | warning pieces differ from warning elements, in total or for any one type |
| `source` | a piece's path does not find exactly one element of the element it names, or its lines do not hold that element's opening and closing tags |
| `text_hash` | a piece's hash is not its text's, or its text is not the element's own words |
| `text_coverage` | the words of an outermost piece element are not exactly the words of its pieces |
| `parent` | an id is used twice, a parent is missing or of a kind that cannot hold the piece, or a step or warning is not held by the nearest step or procedure it sits in |

## 5. The measurement

`measure` runs the extractor and today's builder (`s1000d_rdf.py`) on the same
bytes, in memory, and sorts each step and warning piece, block by block:

| Outcome | Meaning |
|---|---|
| own | the builder has a node of the right class whose text is this block |
| mistyped | the builder has a node whose text is this block, of another class (a caution kept as a warning) |
| folded | the block's words are inside a longer node's text (a sub-step inside its parent step) |
| lost | the block's words are in nothing the builder writes |
| empty | the piece has no text of its own (a step holding only sub-steps); it has no words to find, so it is counted apart from lost |

It returns counts only. The counts on the fixtures are pinned in
`tests/test_xml_structure.py`.

## 6. Stage 2: containment (built, not wired)

`doc_tools/utils/step_containment.py` checks a model-returned step against
source text and writes nothing. Three outcomes: `found` (the step is a
substring of the source as-is), `found_after_folding` (a substring once every
whitespace run is one space and the ends are stripped, both sides) and
`not_found`. An empty or blank step is always `not_found`.

- Steps carry no page, so the comparison is against the chunk text the model
  was given, not a page. Accepted 2026-12-22 (architect): containment is
  checked against the chunk, not the page.
- Case and punctuation are not folded; only whitespace is.
- Decision 3: a `not_found` step is kept as a `step` piece marked
  `origin: model`, `review: unreviewed`, with the result in
  `attrs["containment"]`. Nothing is refused or dropped.
- A model-found piece's id is `<doc_id>#model-<procedure_id>/<step_id>`, and
  the n-th repeat of the same pair (n >= 2) ends in `~n`. A model numbers
  steps again in each procedure, and overlapping chunks can return a step
  twice, so a step id alone is not unique. Both ids are kept in `attrs`.
- Nothing in the pipeline calls it yet. Counts on real output need recorded
  model output or a model host; neither is present. Ruled 2026-12-22
  (architect): the counts wait for recorded output.

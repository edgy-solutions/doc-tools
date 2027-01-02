# Contract: playbook structure — procedures, steps, warnings, tools and terms

**Status: PARTLY BUILT. Sections 12, 13 and 14 say what is built and name a
file per claim. Everything else in this file is design only.** The decisions in it were
ruled by the architect on 2026-12-17 (section 9). The state of the code that
section 1 describes was read from `main` at `a094242` on 2026-12-17.

This file covers what a playbook is broken into beyond sections and chunks.
The kind row, the source, the chunker and the citation properties are in
[`playbook-kind.md`](playbook-kind.md) and are not restated here. Every example
below is invented.

## Summary

- A playbook is stored today as a document, its sections and its text chunks. It has no procedures, steps, warnings, tools or terms.
- "The same structure as the manuals" is not one structure today. The PDF manuals and the XML manuals are stored in two different shapes, and neither has term nodes, a review status or an access scope.
- So this contract defines one target shape, built for playbooks first. Bringing the manuals onto it is separate, later work.
- The ingest stores what each source says and never combines sources into new text.

## 1. What is stored today

| | Playbook | Manual from PDF | Manual from XML |
| --- | --- | --- | --- |
| Sections | yes | yes | data modules |
| Procedures and steps | no | yes, read by a model | partly |
| Warnings | no | a hazard-class string and a safety-critical yes/no on the step; the warning's text is not kept as its own piece | a node per warning with its text; no caution or note |
| Tools | no | a node per tool name, shared by every manual in the domain | two shapes: in Neo4j a node per part number, shared by every manual and carrying no domain; in the RDF graph a node per part number per document, shared with nothing |
| Terms and definitions | no | no | no |
| Source on each piece | repository, path and heading on the chunk; the commit only on the document | the document id | the document's own graph |
| Review status | no | no | no |
| Access scope | no | no | no |

Three things follow.

- **Review status and access scope are new for everything, not only for playbooks.** No field for access scope exists anywhere in the code. A review state exists only on the notice path, and it is written by the ingest itself, so it is not a review store.
- **Shared nodes cannot carry a source.** This holds for the PDF path and for the XML path in Neo4j. It does not hold for the XML path's RDF graph, where a tool node already belongs to one document. A tool node keyed on its name or part number alone belongs to every document that mentions it. It cannot say which document it came from, who reviewed it or who may see it. It is also the kind of node the wipe ruling says must never be deleted on a label alone.
- **The playbook kind is still held.** It has never run against a real repository. This design can be built and tested on fixtures while the hold and the freeze stand.

## 2. The target shape

Every piece belongs to exactly one document. Its id starts with the document's id.

| Piece | What it is | How it is found |
| --- | --- | --- |
| Playbook | one markdown file at one commit | the file |
| Section | a heading and the prose under it | heading split (exists) |
| Procedure | a section whose body is an ordered list of actions | structure: an ordered list under a heading |
| Step | one item of that list, text kept word for word | structure: the list item |
| Warning | a marked warning, caution or note, text kept word for word | structure: the marker (section 5) |
| Tool mention | a tool, command or system a step needs | a model, checked against the step's text |
| Term | a term and its definition | structure where the file has a glossary or a definition list; otherwise a model |
| Chunk | the text unit that is embedded | exists |

The edges reuse the manuals' names where one exists, so a query written for a manual reads a playbook: a section has procedures, a procedure contains steps, a step requires tools. A warning attaches to the step, procedure or section it sits in.

**Tools and terms are stored as mentions, not as shared nodes.** A mention belongs to its document and carries source, review status and scope. It may point at a shared canonical tool or term with an "aligns to" edge. The canonical node holds a name and nothing else. The training path already separates concepts from canonical concepts this way.

**In the vector store** the section chunks stay as they are, cut as [`playbook-kind.md`](playbook-kind.md) §3 says. Two kinds of row are added: one per procedure, holding its steps together with every warning attached to them, and one per term. A step is never embedded apart from its warning, so a search cannot return the action without the caution.

## 3. What every piece carries

**Source.** Repository, path, commit, heading path, first and last line, and a hash of that span of text. Also how it was found: by structure, or by a model (with the prompt version). The commit on each piece closes a gap the playbook contract already records: a chunk today cannot be traced to a commit.

**Review status.** `unreviewed`, `approved` or `rejected`, with the reviewer's role and the date.

- The status is about the extraction, not about the playbook's wording. A file merged in its own repository was reviewed as text there. That says nothing about whether we read it correctly.
- **Which pieces need review.** Pieces found by a model, and warnings a model proposes. A piece found by structure and kept word for word does not: the conservation checks in section 6 cover it.
- **The review ledger.** Status is kept in a doc-tools review ledger, separate from the graph and the vector store. An entry is keyed on the piece's id and the hash of its text.
  - The ingest only reads the ledger. It never writes an entry.
  - Only a reviewer tool writes it. The screen a reviewer uses is decided later; the ledger does not wait for it.
  - If a new commit changes a piece's text, its hash changes, no entry matches, and the piece is `unreviewed` again. If the text is unchanged, the status survives a re-ingest.
- **Until a piece has a ledger entry it is shown as `unreviewed`.** It is not hidden. That holds for every model-found piece while no reviewer tool exists.
- **A warning is shown even when it is unreviewed.** Hiding a real warning costs more than showing a doubtful one.

**Access scope.** A declared label, never inferred.

- It is declared for the repository, in the source's configuration. A file may narrow it in its front matter. Nothing may widen it.
- Every piece inherits the scope of its file. A row in the vector store carries it too, so a search can filter on it.
- A source with no declared scope is refused. It is not ingested as open.
- Canonical tool and term nodes carry no text, so they leak nothing. That is the second reason for mentions.
- doc-tools only writes the label. Enforcing it on a read belongs to the reader, in invincible-agent.

**Page IRI** (documentation pages only; ruled by saf on 2027-01-01). A piece of a documentation page names its page in `page_iri`, a property of its own.

- The reader asks `can_read` on `document <page_iri>`, which is where the page's reader grants already are. No reader list is copied onto a piece.
- `access_scope` is still required and is still a label that admits nobody. `page_iri` never replaces it.
- Every piece of the page carries the same `page_iri`, or none of them does. It is a string of at most 256 characters, with no whitespace.
- It is read from `iri: docs:<name>` in the page's front matter. A page without one is refused: its pieces are never stored without their page.

## 4. When sources disagree

**The ingest never synthesizes across sources.** It never picks a winner, never merges two texts, and never writes a piece that no single source states. Both pieces are stored, each with its source. Precedence is applied when the pieces are read.

A new commit of the same file is not a disagreement. It replaces the old one.

Two pieces are compared only when they align to the same canonical tool, term or procedure. When their values agree, no edge is written and nothing is ordered. When their values differ, a "conflicts with" edge is written between them, including two pieces from one file. The reader then orders them:

1. **Authority of the source.** Each source declares a rank in its configuration. A manual outranks a playbook on technical values: limits, tools, sequences.
2. **Review status.** Approved outranks unreviewed. Rejected is never shown.
3. **Specificity.** A piece that names the exact system outranks a general one. A document declares the systems it applies to; see section 9, F10.
4. **Recency.** The later commit date.
5. **Otherwise unresolved.** Both are shown, marked as disagreeing, and the conflict is reported for a person to rule. ADR-0111 already says a disputed value is a packet, not an edit.

**Warnings are the exception: precedence never removes one.** If the lower-ranked source has a warning the winner lacks, the warning is still shown with the winning step. Only a warning a model proposed can be rejected, and a rejected one is dropped: a marked warning is structural and is not reviewed.

One limit: only disagreements between aligned pieces are found. Two playbooks that describe the same task in different words, with no shared canonical node, are not detected.

## 5. Typed warnings

Three types, the same three a technical manual uses:

| Type | Meaning |
| --- | --- |
| `warning` | a person can be hurt, or the harm cannot be undone |
| `caution` | equipment, data or service can be damaged |
| `note` | information that helps; no harm if missed |

- **The type comes from the author's marker, not from a model.** Recognized markers are a short declared list, such as a `> [!WARNING]` block or a paragraph starting `**Caution:**`.
- **A marker that names none of the three is stored as `untyped` and counted.** It is not guessed into one of the three. An alert block with another word and a `**Danger:**` paragraph are the two such markers.
- **A model may propose an unmarked warning**, for a sentence like "this deletes the volume". It is stored as `proposed`, with the type the model suggests, and is `unreviewed`. It is shown, marked as proposed. It becomes a typed warning only on approval.
- **The text is stored word for word.** A warning is never summarized.
- **No hazard category in the first build.** A warning may later carry one (for example data loss, outage, security, physical), from a closed list that is not yet set.

The manuals do not meet this today. The PDF path keeps a hazard class and a yes/no; the XML path keeps warnings only.

## 6. How extraction quality is checked

Three layers, cheapest first. The first two need no model and gate every run.

**Structure, tested against goldens.** Sections, procedures, steps and marked warnings are found by rules. A fixture set with expected output pins them, as it does for the outline today.

**Conservation, checked on every document.** The run fails the document if any of these does not hold:

- Every marked warning in the file produced exactly one warning piece. A dropped warning is the worst miss, so this is a count that must match, not a rate.
- Every ordered-list item under a procedure produced exactly one step.
- Every step's and warning's text equals the source lines it cites, by hash.
- Every piece has a source and a scope.

**Model output, checked two ways.**

- *Containment.* A tool or term a model returns must appear in the span it cites. If it does not, the piece is refused and counted. A citation that resolves is not enough: it can point at real text and still wrap an invented value.
- *Scoring.* A labelled set of synthetic playbooks gives precision and recall for each piece type, reported as counts and rates. A change to a prompt or a model reruns it.

Two more rules, both from defects this repo has already had:

- **A failed model call is recorded as failed.** It must not read as "this section mentions no tools".
- **The tests are checked by planting faults**, as gov does now, so a check that cannot fail is found.

Review verdicts in the ledger become new labelled cases.

## 7. Re-ingest

A document's pieces are replaced in one write, keyed on the document's id. This is safe only because every piece belongs to one document. Canonical nodes are never deleted by an ingest. Review status lives in the ledger, which an ingest does not write, so it survives where the text hash is unchanged. This follows ADR-0140 and ADR-0161 and stays inside the wipe ruling.

## 8. A synthetic example

An invented file, `ops/restore-cache.md` in an invented repository `example-playbooks`, declared scope `ops-internal`:

```markdown
# Restore the build cache

Use this when the cache volume fails its nightly check.

## Terms

**Warm copy**: the replica that is refreshed every hour.

## Procedure

> [!WARNING]
> Step 2 erases the volume. Confirm the warm copy is less than one hour old first.

1. Pause the build queue with `queuectl pause`.
2. Format the cache volume.
3. Copy the warm copy back with `cachesync restore`.

**Caution:** Do not resume the queue until the copy reports complete.
```

What it becomes:

| Piece | Text or value | Found by | Lines | Review |
| --- | --- | --- | --- | --- |
| Playbook | Restore the build cache | file | 1–18 | n/a |
| Section | (opening prose) | structure | 1–3 | no review needed |
| Term | Warm copy: the replica that is refreshed every hour | structure | 7 | no review needed |
| Procedure | Procedure | structure | 9–18 | no review needed |
| Warning, type `warning`, on the procedure | Step 2 erases the volume… | marker | 11–12 | no review needed |
| Step 1 | Pause the build queue… | structure | 14 | no review needed |
| Step 2 | Format the cache volume. | structure | 15 | no review needed |
| Step 3 | Copy the warm copy back… | structure | 16 | no review needed |
| Warning, type `caution`, on the procedure | Do not resume the queue… | marker | 18 | no review needed |
| Tool mention, on step 1 | `queuectl` | model, contained in step 1 | 14 | unreviewed |
| Tool mention, on step 3 | `cachesync` | model, contained in step 3 | 16 | unreviewed |

Every row also carries the repository, the path, the commit and the scope `ops-internal`. Conservation holds: two markers and two warnings, three list items and three steps.

A disagreement, also invented: a second playbook's step says to restore with `cachesync restore --force`, and an invented manual says the force option is not permitted. Both tool mentions align to the canonical `cachesync`. A conflict edge is written. On a read the manual's piece is ordered first by authority, the playbook's is shown as disagreeing, and both playbooks' warnings are kept.

## 9. Rulings

Ruled by the architect on 2026-12-17.

| # | Question | Ruling |
| --- | --- | --- |
| 1 | One target shape for playbooks now and the manuals later, or both together | Playbooks first. The manuals move onto the shape later. |
| 2 | Tools and terms as document-owned mentions, or as shared nodes | Mentions, which may align to a canonical node. |
| 3 | Which pieces need review | Model-found pieces and proposed warnings. Structural pieces are covered by the conservation checks. |
| 4 | A source with no declared access scope | Refused. |
| 5 | The precedence order in section 4 | As written. Precedence never removes a warning. |
| 6 | Warning types | `warning`, `caution`, `note`. No hazard category in the first build. |
| 7 | Where review status lives | A separate doc-tools review ledger keyed on piece id and text hash. The ingest only reads it; only a reviewer tool writes it. The screen is decided later. |

Ruled with them:

- Until then, model-found pieces show as `unreviewed`.
- Warnings are shown even when unreviewed.
- The ingest never synthesizes across sources.

### The fixture questions, ruled 2026-12-19

Lane tr wrote the structure fixtures by hand and marked each point the
contract did not decide. tr's packet of 2026-12-18 grouped them as nine
questions. The architect delegated them to lane 7f on 2026-12-19: 7f rules,
and only a point on which 7f and tr disagree goes back to the architect.

| # | Question | Ruling |
| --- | --- | --- |
| F1 | The marker list | `> [!WARNING]`, `> [!CAUTION]`, `> [!NOTE]`, and a paragraph that starts `**Warning:**`, `**Caution:**` or `**Note:**`. An alert block with any other word is a warning stored `untyped`. A marker inside a fenced block is not a marker. |
| F2 | A bold label that is not on the list | `**Danger:**` at the start of a paragraph is a warning stored `untyped`, in any letter case. It is the only word added. Every other bold label, such as `**Owner:**` or `**Important:**`, is plain prose: such labels are common, and a warning is always shown. Re-ruled by the architect on 2026-12-19; the first ruling made `**Danger:**` prose. |
| F3 | A warning inside a list item | A piece of its own, attached to that step. Its text is not part of the step's text. |
| F4 | What makes a glossary | A section headed `Terms` or `Glossary`: each `**Term**: definition` paragraph or bullet in it is a term, and `**Note**:` there is a term named Note. Under any heading, a definition list: a term line, then a line that starts `: `, with indented lines continuing it. A `**Term**:` line anywhere else is not a structural term. |
| F5 | Sub-steps, and how a step is numbered | Each sub-step is a step, numbered `[parent, n]`. A step's number is its position, not the number written. The parent's text stops before its first sub-step. A continuation line is part of its step, joined with a newline, its indent removed. Prose before or after the list is not a step. A numbered line in a fenced block is not a step and does not make a procedure. |
| F6 | Two ordered lists in one section | One procedure, its steps numbered across both lists. A sub-section with a list of its own is a procedure of its own. |
| F7 | The direction of rank | Rank 1 is the highest authority. |
| F8 | A conflict edge to a rejected piece | Written. The ingest writes an edge wherever aligned values differ, whatever the review status, because a status can change. Warnings are never aligned, so no edge is written between warnings. |
| F9 | A structural piece against a model-found one at the review step | A structural piece is never reviewed and ranks with `approved` there. Against an approved model-found piece the two tie and the next level decides. Against an unreviewed one the structural piece comes first. A rejected piece is never shown. |

| F10 | How specificity is judged | It is declared, never read from a piece's text. A document declares the systems it applies to in its front matter, under `applies_to`. A piece from a document that declares a system is specific; a piece from one that declares none is general. Two specific pieces tie at this level. A step can mention a system without being limited to it, so a name in the text decides nothing. |
| F11 | Two aligned pieces whose values agree | No edge is written. Nothing is ordered, both are shown, and neither is marked as disagreeing. |
| F12 | One file that gives a term two values | Both are stored, with an edge between them. No level can decide inside one file, so both are shown, marked as disagreeing, and the conflict is reported to the file's author. |
| F13 | A marker's letter case | A marker's word matches in any letter case: `> [!warning]`, `> [!Caution]`, `**NOTE:**` and `**danger:**` are markers, typed as F1 and F2 type them. The stored marker keeps the letters as written; the stored type is always lower case. Ruled by the architect on 2026-12-21, on tr's question. |

F1 to F6 and F13 are what the extractor does (section 12). F7 to F12 bind the build
that stores and reads pieces, which does not exist yet. tr proposed F1 to F8;
F9 is 7f's, because tr's fixtures left it undecided. F10 to F12 were added on
2026-12-19 from tr's conflict cases c3, c9 and c10: the architect ruled F11
and F12 and delegated F10 to 7f. F13 was ruled by the architect on 2026-12-21;
the extractor already read a marker that way, as its own choice.

Still open, and not part of these rulings:

- How alignment and the value compared are derived. tr's cases give them as
  labels. That is for the build that stores and reads pieces.
- Nothing reads `applies_to` today, so until that build every piece is
  general.
- Whether any other form listed in section 12 under "Left out of the marker
  list" becomes a marker. F1, F2 and F13 stand until that is ruled.

## 10. Owed elsewhere, and not covered

- **Enforcing access scope on reads** is invincible-agent's. So is using the precedence order when answering.
- **The review ledger and a command-line reviewer tool are built** (section 13). The reviewer's screen is still decided later.
- **The ontology class for a playbook** is still missing on Lane 1's side, as the playbook contract already records.
- **Vector store properties.** Each new property must be added in two places in the code, or it does nothing on a cluster that already has the collection. The playbook contract records this trap.
- **Not covered here:** how canonical tools and terms are created and merged, images in playbooks, and formats other than markdown.

## 11. Changing this contract

The piece types, the three things every piece carries, the precedence order and
the warning types are what a reader and a reviewer rely on. Changing one is a
contract change: say so in the PR and tell the consumer. A ruling in section 9
changes only by a new ruling.

## 12. What is built: the rules

Built: finding sections, procedures, steps, marked warnings and glossary terms
by rule, and the conservation checks. Nothing else in this file is built.

| Claim | Where |
| --- | --- |
| The rules and the conservation checks | `doc_tools/utils/md_structure.py` |
| The flag, the declared scope, and the per-file refusal | `doc_tools/assets/playbook_ingestion.py` |
| The goldens: tr's five hand-written structure fixtures (#261) | `tests/fixtures/playbook_structure/` |
| This lane's fixtures, and one generated golden per file | `tests/fixtures/playbook_structure_rules/`, over `tests/fixtures/playbook_quality/` |
| The tests, including the planted faults | `tests/test_md_structure.py` |

**The flag is `PLAYBOOK_STRUCTURE_ENABLED` and it defaults to off.** With it
off, the ingest does exactly what it did before the flag existed.

**With it on, nothing is stored for a piece** unless the piece writer is on
too (section 14). The flag does three things only:

- It requires a declared scope, `PLAYBOOK_ACCESS_SCOPE`. With none, the run is
  refused before the repository is read.
- It extracts and conservation-checks every file. A file that fails a check
  fails, as a file the chunker refuses fails, and nothing is written for it.
- It reports how many pieces of each kind were found.

### The rules

tr's five expected files were written by hand before the extractor read them,
and the extractor gives each of them exactly. Where the contract was silent, tr
proposed a rule and marked it unruled. The extractor follows all 15 points tr
marked in those five files, and all 15 are now ruled as tr proposed them:
section 9, F1 to F6.

- **Section.** Every heading the chunker places, with the lines it owns up to
  the next heading. Text before the first heading, and a file with no heading,
  are sections too. A section's id is the chunker's section id.
- **Procedure.** A section that owns at least one ordered-list item. There is
  one procedure per section, however many lists the section holds. A
  sub-section with a list of its own is a procedure of its own.
- **Step.** One ordered-list item. A top-level item is numbered by its position
  among the section's top-level items, across every list in the section and
  whatever number is written. The number the author printed is kept beside it.
- **Sub-step.** An ordered item indented under a step is a step of its own,
  numbered within its parent: `[3, 1]` is the first sub-step of step 3. Its
  parent is the step, and its id ends `step-003-001`.
- **A step's lines and text.** Its lines run from its number to the line before
  its first sub-step or marked warning, or to the end of the item. Its text is
  those lines with the number and the item's indent removed. A fenced block, a
  bullet list or a second paragraph inside the item, before any sub-step or
  warning, is part of the step. Anything in the item after its first sub-step
  or warning is in no step; it stays in the section's chunk.
- **Warning.** A declared marker, and the lines that continue it. The list is:
  - `> [!WARNING]`, `> [!CAUTION]`, `> [!NOTE]`: an alert block. It runs while
    the lines start with `>`.
  - `> [!ANY OTHER WORD]`: an alert block stored `untyped`.
  - `**Warning:**`, `**Caution:**` or `**Note:**` at the start of a paragraph.
    It runs to the next blank line.
  - `**Danger:**` at the start of a paragraph, stored `untyped`.

  Nothing else is a marker. `**Owner:**` and `**Important:**` are plain prose.
- **A warning's lines and text.** Its lines include the marker line. Its text
  leaves out the marker and the `>` prefixes. A warning inside a step is a
  piece of its own and is not part of the step's text.
- **Warning type.** `warning`, `caution` or `note`, from the marker's word and
  never a guess.
- **Where a warning attaches.** To the step it is indented under, a sub-step
  included; otherwise to its section's procedure; otherwise to its section.
- **Term.** `**Term**: definition`, as a paragraph or a bullet, in a section
  headed `Terms` or `Glossary`. Also a definition list under any heading: a
  term line that starts a paragraph, then a line that starts `: `. Lines
  indented by two spaces or more continue the definition. In a glossary,
  `**Note**:` with the colon outside the bold is a term named Note.
- **Fences and comments.** A numbered line, a marker or a term inside a fenced
  code block or an HTML comment is none of those.
- **Lines.** Counted from 1, inclusive.

### The conservation checks

| Check | What must hold |
| --- | --- |
| `warning_count` | marker lines in the file equal warning pieces, in total and for each type |
| `step_count` | ordered-list items in each section equal that section's steps, sub-steps included; a section has a procedure exactly when it has items |
| `term_count` | term entries equal term pieces |
| `text_hash` | each piece's hash is of its text, and its text is in the lines it cites, in order; a section's text is exactly its lines |
| `parent` | a step belongs to a procedure or a step; a warning to a step, procedure or section that exists; no id is used twice |

Source and scope are checked when a piece is stamped: an empty repository,
path, commit or scope is refused.

A failure message names checks, counts and line numbers. It never quotes the
document, and the ingest log carries the check names only.

### Open points

**Ruled 2026-12-19: the 15 points tr marked unruled.** See section 9, F1 to
F6.

**Ruled 2026-12-21: a marker's word is read in any letter case.** See section
9, F13. It was this build's choice until then.

**Not ruled, and beyond tr's fixtures.** Each is this build's choice, held by
a test, and none of tr's five files exercises it:

- An alert may carry text on the marker line: `> [!NOTE] text`.
- `**Warning:**` may stand alone on its line, with the text below it.
- A fenced block, a bullet list or a second paragraph inside a step is part of
  that step's text. tr's self-check stops a step's text at the first blank
  line.

**Left out of the marker list on purpose, pending a ruling.** Each of these is
a way a real warning could be written, and each is read as plain prose today.
The text is still in the section's chunk; it is not a warning piece:

- `WARNING:` in bare capitals, and `Warning:` with no bold.
- `**Warning**:` with the colon outside the bold.
- `__Warning:__` with underscores.
- `> **Warning:**`, a bold label inside a plain block quote.
- `- **Warning:**` or `2. **Warning:**`, a marker that opens a list item.
- `**Warning:**` on a line that does not start a paragraph.
- `**Important:**` and every other bold label except `**Danger:**`.

**Graph names proposed by the invincible-agent reader, not ruled.** A
read-only reader of stored pieces has been drafted in invincible-agent and is
wired to nothing. No writer stores a piece, so none of these names is written
by any code here. The writer's contract change will rule them. Until then the
list is a starting point, not a commitment:

- the edge `ATTACHES_TO`, from a warning to the step, procedure or section it
  attaches to;
- the edge `CONFLICTS_WITH`;
- the label `Piece` on every piece, beside its kind label;
- the label `CanonicalTool` for the shared tool node, beside the existing
  `CanonicalConcept`;
- the node property `id` for the piece's id. Today the row calls it
  `piece_id`, so a writer that stores only `piece_id` is invisible to the
  reader;
- `CONTAINS_STEP` from a step to its sub-step as well as from a procedure to
  a step. A sub-step's `parent_id` is its step today; the edge between them is
  not named anywhere.

The reader takes the edges `REQUIRES_PROCEDURE`, `CONTAINS_STEP`,
`REQUIRES_TOOL`, `ALIGNS_TO` and `HAS_CHUNK` from what the plugins write today
(section 2). The tool those plugins attach is a shared `:Tool` node, which
this contract does not allow for a playbook: a playbook's tool is a mention.

### Known gaps in the rules

- **Steps laid out as a table are not found.** tr's chunk fixture 01 has one.
- **A marker in an indented code block is read as a warning.** A fenced block
  is the way to quote one. Showing a doubtful warning costs less than hiding a
  real one.
- **Text in a step after its first sub-step or warning is in no step.**
- **A file cannot yet narrow its scope in its front matter.** Every piece
  takes the repository's scope.
- **Piece ids for steps, warnings and terms are positional.** Inserting a step
  renumbers the ones after it. That is safe only while section 7 holds: a
  document's pieces are replaced in one write.
- **The conflict cases in tr's fixtures are not built.** They need stored
  pieces, a review ledger and a reader, and none exists yet.
- **This lane's own goldens were generated from the extractor and then read
  line by line.** The contract's example (section 8) and tr's expected files
  are the checks written by hand.

## 13. What is built: the review ledger

Built: a ledger of review decisions, a command-line reviewer tool, and a
read-only hook in the ingest. Nothing else about review is built.

**Where the code lives.** In its own distribution, `packages/review-ledger`
(import package `doctools_review_ledger`), a uv workspace member with no
dependency on doc-tools. `doc_tools.review_ledger` and
`doc_tools.review_ledger.writer` are thin re-exports of it.

**Where it lives.** In an object store or in a directory. Each decision is one
object. An object is never overwritten and never deleted. For one piece and one
text hash, the entry with the highest sequence number wins.

**The entry.** One JSON object, schema `review-ledger-entry/2`.

| Field | Meaning |
| --- | --- |
| `doc_id` | The document the piece belongs to. |
| `piece_id` | The piece. It must start with `doc_id`. |
| `text_sha256` | The hash of the piece's text when it was reviewed. |
| `status` | `unreviewed`, `approved` or `rejected`. `unreviewed` withdraws an earlier decision. |
| `reviewer_role` | The reviewer's role. Never blank. |
| `reviewed_at` | UTC time, to the second. Set by the tool, not typed. |
| `seq` | 1 for the first entry on this piece and hash, then 2, 3 and on. |
| `note` | Optional. At most 500 characters, one line. |
| `reviewer_id` | The reviewer's user id. Never blank, one line, at most 200 characters. |
| `suggested_type` | Only for a proposed warning: the type the extraction gave it (`warning`, `caution`, `note` or `untyped`). The caller takes it from the piece, never from the person. Left out for any other piece. |
| `chosen_type` | Only on an approval of a proposed warning: the type the reviewer approved it as (`warning`, `caution` or `note`). Left out otherwise. |

**The type rules** (ruled by the architect on 2026-12-19, to match the review
screen). They are checked when an entry is written and again when it is read.

- Approving a proposed warning needs a chosen type. The chosen type may differ
  from the suggested one; both are recorded.
- A rejection or a withdrawal takes no chosen type.
- A piece with no suggested type is not a proposed warning and takes no type.
- A later verdict may approve the same piece as another type. It is a new
  entry; the earlier one stays, and the one with the highest sequence number
  wins. Only a repeat of both the status and the type is refused.

**Schema 1.** An entry is never rewritten, so an entry of
`review-ledger-entry/1`, which has no `reviewer_id` and no type, is still read.
It reads as a decision with no known reviewer. One carrying a schema 2 field
fails its document. The tool writes schema 2 only.

**The key.** `<hash of doc_id>/<hash of piece_id>/<text_sha256>/<seq>.json`. The
first two parts are the first 32 hex characters of a SHA-256. A key carries
hashes and a number only, so no document or piece identifier appears in a key.
Under a prefix the ledger can be read for one document.

**How the ingest uses it.**

- It reads the ledger only when `PLAYBOOK_STRUCTURE_ENABLED` is on and
  `PLAYBOOK_REVIEW_LEDGER` is set. With the flag off, the ledger is never
  opened. With no ledger, every piece that needs review is `unreviewed`.
- The ingest code has no write path. The store class it uses has no write
  method, and a test forbids any module but the reviewer tool from importing
  the writer.
- A piece that needs review gets `review_status`, `reviewer_role`,
  `reviewed_at` and `review_chosen_type` on its row. The chosen type sits
  beside the piece's own type; nothing replaces the piece's type with it yet.
  The reviewer's id stays in the ledger and is never put on a row.
- A changed text has a new hash, so no entry matches and the piece is
  `unreviewed`. If the text is changed back, the old status comes back.
- A structural piece is not reviewed. An entry against one changes nothing. It
  is counted as `entries_ignored_structural`. An entry that matches no row is
  counted as `entries_unmatched`.
- A malformed entry, an entry for another document, or a gap in a piece's
  sequence fails that document. It is not skipped. A skipped entry could be the
  one that rejected a piece, and skipping it would show the piece again. The
  log carries the error type only.

**The reviewer tool.** `.venv/bin/python tools/review_ledger.py`, from the repo
root.

- `set --ledger L --doc-id D --piece-id P --text-sha256 H --status S --role R --reviewer-id U [--suggested-type T --chosen-type C] [--note N]`
  records one decision. It refuses to repeat the latest status and type, and
  refuses to withdraw a piece with no entry.
- `show --ledger L --doc-id D` lists each piece and hash with its latest
  status and chosen type, as hashes. It prints no document id, piece id,
  reviewer id or note.

### Not built, and open

1. No piece needs review yet, because no model extraction exists. Today the
   ledger changes no row.
2. The status is applied at ingest. A decision recorded later does not reach a
   stored row until that document is ingested again or the reader consults the
   ledger. Not decided.
3. The entry records the reviewer's role and user id as the caller gives
   them. The ledger does not check either against a directory; that is the
   caller's job. Where the role comes from is not ruled.
4. Nothing stops a person with write access to the bucket from writing or
   deleting objects by hand. A read-only credential for the ingest is a
   deployment change and is not made here.
5. Storage in the object store is this build's choice. It is not ruled.
6. No chart or values change is made. `PLAYBOOK_REVIEW_LEDGER` is set nowhere.
7. An approval is not refused when the source has changed since extraction.
   The ledger sees a hash, not the source; a changed text has another hash and
   is unreviewed, which covers the stored case. A check against the live
   source belongs to the caller. Not ruled.
8. A suggested type is not checked against earlier entries for the same piece
   and hash, nor against the piece. It is a record of what the caller saw.

## 14. What is built: the piece writer, create-only, with a replace and a status-only update that nothing calls

Ruled by the architect on 2026-12-28: vector rows go in a new collection with
scope and review properties; the old playbook nodes and rows are not touched;
the writer rides a roll switched off; a later review decision reaches the store
by a status-only update keyed on `piece_id` and `text_sha256` that never
deletes and never creates. All three steps are built: creating a document's
pieces (behind the flag), and replacing them and the status-only update (both
with no caller).

| Claim | Where |
| --- | --- |
| The writer and its checks | `doc_tools/utils/piece_writer.py` |
| One Neo4j write transaction | `Neo4jClient.execute_write`, `doc_tools/utils/neo4j_client.py` |
| The flag, and the call per written file | `doc_tools/assets/playbook_ingestion.py` |
| The tests | `tests/test_piece_writer.py`, `tests/test_piece_indexes.py` |

**The flag is `PLAYBOOK_PIECE_WRITER_ENABLED` and it defaults to off.** It
needs `PLAYBOOK_STRUCTURE_ENABLED` on; with structure off the run is refused
before the repository is read.

**What it writes, per document:**

- **Neo4j.** One node per piece, labelled `:Piece` and the domain label, with
  the stamped row, a `review_status` and `written_by: piece-writer`. No piece
  carries a `uri`. A `PART_OF` edge runs from each piece to its parent inside
  the document. A section at the top has no edge.
- **Neo4j indexes.** Before anything is written, each write (create or replace)
  creates `piece_doc_id` on `:Piece` `doc_id`, `piece_piece_id` on `:Piece`
  `piece_id` and `piece_parent_id` on `:Piece` `parent_id`, each `IF NOT EXISTS` (build-linux #1045; architect, 2027-01-01).
  A statement that fails refuses the document (`index`). Nothing drops an
  index. Not built: an index on `page_iri`.
- **Weaviate, collection `DocumentPiece`.** One row per procedure: its steps
  and the warnings attached to it or to one of its steps, in line order. One
  row per term. A warning attached to a section is in no row. Each row carries
  the access scope, the review status, the ids of its pieces and an
  `ingest_id`. A row that cannot be embedded refuses the document.
- **Review status.** A piece that needs no review is `not_required`. A piece
  that needs review carries its ledger status, and is refused without one. A
  procedure row carries the least reviewed status of its pieces: rejected,
  then unreviewed, then approved.
- **The warning count.** Every procedure node carries `warning_count`, the
  warnings attached to it or to one of its steps. Every section node carries
  it too, counting the warnings attached to the section itself. So every
  warning is counted on exactly one node, and a reader can compare each stored
  count with the warnings it finds. The writer computes the count. A row that already carries one is
  refused (`warning_count_supplied`). A warning that no count can hold, such as
  one whose parent is a term or another warning, refuses the document
  (`warning_count`). The replace writes the count afresh. The status-only
  update never touches it.

  The S1000D parser (`parsers/s1000d_rdf.py`), whose graph is synced whole
  into Neo4j, writes the same fact on the data module as `mil:hasWarningCount`
  (`hasWarningCount` on the node): the number of warning nodes it wrote, and 0
  for a module with none. It refuses the module (`WarningCountError`) when a
  warning element has no text, or when the graph already holds warning nodes
  or a count for that module that this parse did not write. invincible-agent's
  reader refuses a module whose stored count differs from the warnings it
  finds. A missing count never blocks the answer (ruled 2026-12-31): the
  warnings found are shown, with a line saying it could not be confirmed that
  every warning is shown. Modules ingested before this change carry no count
  until they are ingested again. That re-ingest is Chris's to order.

**Create-only.** A document that has a piece in Neo4j or a row in the
collection is refused, counted as `pieces_skipped_existing`, and nothing is
written for it. It is checked before any write and again inside the
transaction.

**The checks, before any write:** one document id, piece ids that start with
it and are unique, a known kind, a parent inside the document, a non-empty
source, path, revision, scope and hash, a hash that matches the text, one scope
per document, and a ledger status on every piece that needs review. Every step,
and every warning attached to a step or a procedure, lands in exactly one
procedure row.

**The checks inside the transaction:** the pieces written by kind equal those
planned, the `PART_OF` edges equal those planned, and the count of other
documents' pieces is unchanged. A failed check rolls the transaction back.

**The create path's one delete.** Vector rows are written before the
transaction. If the transaction fails, the rows this call inserted are deleted
by the uuids it minted, and nothing else. A failed undo is reported with both
counts.

**The replace, with no caller.** `replace_document` is built and tested, and
nothing calls it: re-ingest is frozen, and a test fails if any other module
under `doc_tools` names it. When it is called:

1. The rows are checked and embedded, as above. Nothing is written yet. An
   `ingest_id` the collection already holds for the document is refused.
2. The new vector rows are inserted under the new `ingest_id`, then counted.
3. One Neo4j transaction selects the document's pieces by `doc_id` and refuses
   before any delete if one carries a label other than `:Piece` and the domain
   label (`foreign_label`), lacks the owner stamp (`unowned`), or has an edge to
   or from anything outside the document's pieces (`crossing_edge`). It then
   deletes the pieces it selected, by element id, and creates the new ones.
   Before the commit it checks: the count deleted equals the count selected,
   no old piece is left, the new pieces by kind and their edges equal those
   planned, and the other documents' piece count is unchanged.
4. If the transaction fails, the new rows are deleted by their uuids.
5. After the commit, the document's rows of every other `ingest_id` are deleted
   by filter and counted: none may be left, and the new rows must all be there.
   A failure here leaves old and new rows side by side, never a gap, and is
   raised with the counts.

A replace of a document with no pieces writes it whole.

**The status-only update, with no caller.** `update_review_status` takes
review decisions in the ledger's shape (`doc_id`, `piece_id`, `text_sha256`,
`status`; any other field is ignored) and nothing calls it yet.

1. The decisions are checked: one document, piece ids that start with it and
   are unique, a 64-hex text hash, and a status of approved, rejected or
   unreviewed.
2. The document's vector rows are read. Rows from more than one `ingest_id`
   mean a replace has not finished its cleanup, and the update is refused
   (`mixed_ingests`).
3. One Neo4j transaction matches each decided piece by `doc_id`, `piece_id`
   AND `text_sha256`, and refuses before any change if one is not found
   (`unmatched`: a decision about text the piece no longer has), lacks the
   owner stamp (`unowned`), or needs no review (`not_reviewable`). It then sets
   `review_status` and nothing else, and checks: the count set equals the
   decisions, the document's and the other documents' piece counts are
   unchanged, every decided piece reads back with its new status, and every
   piece the affected rows name exists.
4. Each vector row that holds a decided piece is set, by uuid, to the roll-up
   of its pieces' statuses, with a PATCH of `review_status` alone; a row whose
   roll-up does not move is not touched. The rows are read back: each must
   carry its new status and still have its vector.

A failure in step 4 leaves Neo4j updated and is raised with the counts. Running
the same decisions again repairs it: every step is idempotent. Neither store
gets an insert, a create or a delete from this path, and a test seals that.
A proposed warning's chosen type is not carried: this update is status-only.

**Not built:** tool mentions and canonical nodes (`:Tool` is already a
uri-keyed label on the S1000D path, so the canonical label needs a ruling), a
file narrowing its scope, any caller of the replace or of the status-only
update, and any caller for XML manuals (their scope is declared per manifest, ruled
2026-12-28, and not built).

## 15. What is built: page IRIs, switched off

`PLAYBOOK_PAGE_IRI_ENABLED` is off by default and needs structure on. When it is on, `PLAYBOOK_PAGE_IRI_NAMESPACE` must give the full IRI that `docs:` stands for, exactly as the page grants are keyed. It is never defaulted in code, and the run refuses before the clone without it.

- **Each file** must then declare `iri: docs:<name>` in YAML front matter. Otherwise it fails with one check name: `no_front_matter`, `front_matter_unreadable` or `iri`. The log carries only the path and that name.
- **The stamp** puts the namespace followed by `<name>` on every row as `page_iri`. With the switch off, no row has the key, and a run is what it was.
- **The piece writer** refuses a document whose rows disagree, mix rows with and without it, or hold a value that is empty, contains whitespace or is over 256 characters (`page_iri`). The value lands on every Neo4j `:Piece` node.
- **One name names one page** (saf, 2027-01-01). Names are compared as exact strings after `docs:` is expanded.
  - Two or more files of one run that declare the same name all fail with `shared`, and the rest of the run writes. File order is no claim to a name, so the first file is refused too.
  - The piece writer refuses a document whose name another document's pieces already hold in the store (`page_iri_taken`). It asks before the vector insert and again inside the transaction, and a lookup that fails or answers nothing refuses the document (`page_iri_lookup`). Only the pieces are refused here: the file's older tiers are written before the writer runs, as for any refusal by the writer.
  - A page that moves to another file is refused as a new document while its old document holds the name.
- **The name record is the authority** (saf, 2027-01-02). There is one `:PageName` node per name, unique on `page_iri` by the constraint `page_name_unique`, and it carries only `page_iri` and the owning `doc_id`.
  - The writer creates the constraint if it is absent, before the first write of a named document. A failure refuses the document (`page_name_constraint`). The Neo4j user needs the right to create it when the switch goes on.
  - The writer claims the name with a `MERGE` in the same transaction as the pieces. If the record names another document, the whole transaction is rolled back (`page_iri_taken`) and the vector rows just inserted are deleted, so the losing document is never findable by search. Two writers that both passed the early check meet at the constraint, and one of them loses.
  - The early check before the vector insert now also reads the record, so most losers are refused before any vector row exists. Between a loser's insert and its undo, its rows exist for a moment; an undo that fails is reported with its counts.
  - A replace keeps the record when the name stays, claims the new one when it changes, and releases the document's other records in the same transaction that deletes its old pieces.
  - `move_document` hands a page to a new document. In one transaction it deletes the old document's pieces, moves the record's owner to the new document, releases the old document's other records, and creates the new pieces. It refuses when the old document does not hold the name (`page_iri_not_held`), when a third document's pieces or record hold it (`page_iri_taken`), and when the new document already has pieces. After the commit it deletes the old document's vector rows (`vector_cleanup` if that fails). Nothing calls it.
  - The record is not a `:Piece` and has no `uri`, so no walk, search or listing returns it. Only the piece writer names it.
  - A log line for a name refusal (`shared`, `page_iri_taken`, `page_iri_lookup`) gives the path only as `path sha256:` and the first 8 hex of its hash, never the path or the name.
  - These are tested against a double. A run against a real Neo4j is owed before the switch goes on.

**Not built:**
- A caller for `move_document`. Re-ingest is frozen.
- An index on `Piece.page_iri`. The early piece check reads every `:Piece` until there is one; the record is found through the constraint's index.
- `page_iri` on the `DocumentPiece` vector rows. saf rules that `field` tokenization on `doc_id`, `access_scope`, `ingest_id` and `page_iri` comes first, before that collection exists on any cluster.
- Leaving a repository's `README.md` and `_TEMPLATE.md` out of the playbook asset's scan. With the switch on, a file with no front matter fails, and then so does the run. The documentation pages asset (section 16) leaves out the files its deployment declares.
- Warnings marked only with an emoji.

## 16. What is built: the platform's documentation pages as pieces, switched off

`ingest_docs_pages` stores each of the platform's documentation pages as pieces. It is registered as `docs_pages_ingest_job`, and no sensor or schedule launches it.

- **The switch** is `DOCS_PAGES_INGEST_ENABLED=true`, read from the environment when the asset runs. It is not a config field, so a run's config cannot turn it on. With it off, the asset refuses before the clone.
- **Declared by the deployment, never guessed and never by a run** (saf, 2027-01-02). The repository (`DOCS_PAGES_GIT_REPO_URL`), the branch (`DOCS_PAGES_GIT_BRANCH`), TLS verification (`DOCS_PAGES_GIT_SSL_VERIFY`), the pages folder (`DOCS_PAGES_PATH_IN_REPO`), the not-pages (`DOCS_PAGES_NOT_PAGES`), the access scope label (`DOCS_PAGES_ACCESS_SCOPE`) and the namespace `docs:` stands for (`DOCS_PAGES_IRI_NAMESPACE`) decide what is stored under a page's name and whose grants it carries. So they are read from the environment when the asset runs, like the switch, and none of them is a config field. A run config that names one is refused at launch, not ignored. If the repository, folder, scope or namespace is missing, the run refuses before the clone. An unset branch is `main`. TLS verification is on unless the value is exactly `false`, so a misspelling never turns it off. Only the token's user name stays config: it changes who signs in, not what is stored. The token is read from `DOCS_PAGES_GIT_TOKEN` at clone time, never from the playbook's variable.
- **The scan** takes the `.md` files directly in the pages folder, without recursing, and leaves out the file names declared in `DOCS_PAGES_NOT_PAGES`. These are the files the platform's own page generator reads. A not-page is a file name, never a path. The list comes from the deployment: leaving out one of two files that declare one name would let the other be stored under it. Any other markdown file there is a page, and it fails if it has no front matter. An empty scan refuses the run.
- **A page is a regular file** directly in the pages folder (saf, 2027-01-02). A link is never read, wherever it points: its `iri:` front matter would choose the grant the text is stored under, and that front matter lives in the file the link points at. Each markdown entry that is not a page is skipped, logged by path and reason, and counted by reason: `skipped_link` (a link to a file directly in the folder), `skipped_outside_folder` (a link to anything else, or one that never resolves, such as a loop), `skipped_not_a_regular_file` (a folder, or anything else that is not a file). A skip does not fail the run. The pages path itself must reach its folder through no link, or the run is refused.
- **Each page** is planned as a playbook file with structure and page IRIs on (sections 14 and 15). It is stored by the piece writer, create-only, with its name record. A page whose pieces already exist is skipped and counted; a failed page is counted, and the run fails after the rest are written.
- **Only pieces are written.** The playbook asset's older tiers (Playbook, Section and Chunk nodes, and DocumentChunk vector rows) are not, because those rows name no page, and a reader of them would never ask `can_read`.
- **Logs** give a path and a check name. A name refusal gives the path only by its hash.

**Before the switch goes on:**
- `field` tokenization on the `DocumentPiece` properties `doc_id`, `access_scope`, `ingest_id` and `page_iri` (saf, 2027-01-01), built before the collection exists on any cluster.
- A run of the piece writer and the name record against a real Neo4j, and the right for the writer's user to create the indexes and the name constraint.
- The ruling on the pages' 22 unmarked caution lines (saf, 2027-01-01). Until then, steps and warnings answers over these pages stay off on the reader's side.
- **The insert follows the claim's commit** (saf, 2027-01-02). The name claim commits first, and vector rows are written only for a claim that committed. A failure after the claim is undone as today, with the claim released. A test must show that a lost claim leaves no vector row at any point. Today a row can exist for a while before it is undone. The same holds before `PLAYBOOK_PAGE_IRI_ENABLED` goes on.
- **An edited page is counted, not skipped as stored** (saf, 2027-01-02). While re-ingest is frozen, an edited page keeps its old pieces. Before the switch, a page whose text differs from its stored pieces must be counted and logged by page name and reason, so that an unrefreshed page is visible. Today it is counted as `pages_skipped_existing`.
- **The playbook asset gets the same changes** (saf, 2027-01-02), in a PR of its own. Its repository, branch, TLS verification, playbook path, access scope and page IRI namespace are read from the environment, and so are its three switches (`structure_enabled`, `piece_writer_enabled`, `page_iri_enabled`). A run config that names any of them is refused at launch. Its scan gets the same link rule. The PR must land before any of the three switches is on.
- Any run against a cluster is Chris's to order.

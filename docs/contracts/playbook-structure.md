# Contract: playbook structure — procedures, steps, warnings, tools and terms

**Status: PARTLY BUILT. Section 12 says what is built and names a file per
claim. Everything else in this file is design only.** The decisions in it were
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

## 4. When sources disagree

**The ingest never synthesizes across sources.** It never picks a winner, never merges two texts, and never writes a piece that no single source states. Both pieces are stored, each with its source. Precedence is applied when the pieces are read.

A new commit of the same file is not a disagreement. It replaces the old one.

Two pieces are compared only when they align to the same canonical tool, term or procedure. When their values differ, a "conflicts with" edge is written between them. The reader then orders them:

1. **Authority of the source.** Each source declares a rank in its configuration. A manual outranks a playbook on technical values: limits, tools, sequences.
2. **Review status.** Approved outranks unreviewed. Rejected is never shown.
3. **Specificity.** A piece that names the exact system outranks a general one.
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
- **A marker not on the list is stored as `untyped` and counted.** It is not guessed into one of the three.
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

## 10. Owed elsewhere, and not covered

- **Enforcing access scope on reads** is invincible-agent's. So is using the precedence order when answering.
- **The review ledger and the reviewer tool are not built.** The ledger's storage and schema are not designed here. The reviewer's screen is decided later.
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
| The fixtures and one golden per fixture | `tests/fixtures/playbook_structure/`, over `tests/fixtures/playbook_quality/` |
| The tests, including the planted faults | `tests/test_md_structure.py` |

**The flag is `PLAYBOOK_STRUCTURE_ENABLED` and it defaults to off.** With it
off, the ingest does exactly what it did before the flag existed.

**With it on, nothing is stored for a piece.** No store has a writer for
pieces yet. The flag does three things only:

- It requires a declared scope, `PLAYBOOK_ACCESS_SCOPE`. With none, the run is
  refused before the repository is read.
- It extracts and conservation-checks every file. A file that fails a check
  fails, as a file the chunker refuses fails, and nothing is written for it.
- It reports how many pieces of each kind were found.

### The rules

- **Section.** Every heading the chunker places, with the lines it owns up to
  the next heading. Text before the first heading, and a file with no heading,
  are sections too. A section's id is the chunker's section id.
- **Procedure.** A section that owns at least one ordered-list item. There is
  one procedure per section, however many lists the section holds.
- **Step.** One ordered-list item at the list's own indent, with the lines that
  continue it. A nested list, a fenced block or a paragraph indented under an
  item is part of that step's text. The step's number is its position; the
  number the author printed is kept beside it.
- **Warning.** A line that starts with a declared marker, up to the next blank
  line or the next marker. The marker forms are:
  - `> [!LABEL]`, an alert block. Any label is a marker.
  - `**Label:**` or `**Label**:` at the start of a line, in any case, and the
    same with underscores.
  - `LABEL:` in capitals at the start of a line.
  - Any of those label forms after a leading `>`.
- **Warning type.** `warning`, `caution` or `note` when the label is that word.
  The labels `danger`, `important`, `attention`, `notice`, `hazard` and `tip`,
  and any other alert label, are `untyped`. No other bold or capital label is
  a marker.
- **Where a warning attaches.** To the step it is indented under; otherwise to
  its section's procedure; otherwise to its section.
- **Term.** Only in a section headed `Terms`, `Glossary`, `Definitions`,
  `Terminology` or `Terms and definitions`. An entry is `**Term**: definition`
  (also with a dash, or as a bullet), or a term line followed by a line that
  starts `: `.
- **Text.** Every piece's text is the lines it cites, with HTML comments cut
  out as the chunker cuts them. Lines are counted from 1.

### The conservation checks

| Check | What must hold |
| --- | --- |
| `warning_count` | marker lines in the file equal warning pieces |
| `step_count` | ordered-list items in each section equal that section's steps; a section has a procedure exactly when it has items |
| `term_count` | glossary entries equal term pieces |
| `text_hash` | each piece's text is the lines it cites |
| `parent` | a step belongs to a procedure; a warning to a step, procedure or section that exists; no id is used twice |

Source and scope are checked when a piece is stamped: an empty repository,
path, commit or scope is refused.

A failure message names checks, counts and line numbers. It never quotes the
document, and the ingest log carries the check names only.

### Known gaps in the rules

- **Steps laid out as a table are not found.** tr's fixture 01 has one.
- **A marker in an indented code block is read as a warning.** A fenced block
  is the way to quote one. Showing a doubtful warning costs less than hiding a
  real one.
- **A warning written as a list item**, such as `2. **Warning:** ...`, is a
  step and not a warning.
- **A plain `Note:` that is neither bold nor in capitals is not a marker.**
- **A file cannot yet narrow its scope in its front matter.** Every piece
  takes the repository's scope.
- **Piece ids for steps, warnings and terms are positional.** Inserting a step
  renumbers the ones after it. That is safe only while section 7 holds: a
  document's pieces are replaced in one write.
- **The goldens were generated from the extractor and then read line by
  line.** The contract's example (section 8) and tr's expected files are the
  two checks written by hand.


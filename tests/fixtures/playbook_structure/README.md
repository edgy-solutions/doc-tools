# Playbook structure fixtures

Synthetic playbooks, each with the structure a reader should get out of it
beyond sections and chunks: procedures, steps, marked warnings, terms, the
conservation counts, and what happens when two sources disagree. All content is
invented. None of it is a real runbook, and none of it describes a real system.

The rules come from `docs/contracts/playbook-structure.md` (doc-tools #259,
merged at `b4f002a0`) and from the fixture rulings F1 to F12 of 2026-12-19,
which its §9 records. Every expected file was written
by hand, so a check of the extractor compares it against an expectation it did
not produce.

Sections and chunks are not restated here; `tests/fixtures/playbook_quality/`
pins them. Nothing here runs a model, an ingest or a store.

## Single-file fixtures

| fixture | probes |
| --- | --- |
| `01_restore_cache` | the contract's §8 example, copied byte for byte: one term, a procedure of three steps, a warning block before the list and a caution line after it |
| `02_rotate_signing_key` | steps written all as `1.`; a step with a continuation line; ordered sub-steps; the `1)` style; prose around a list; a bulleted checklist; a numbered line in a code fence |
| `03_replace_storage_node` | all six listed markers; a warning on a section, on a procedure and inside a step; `> [!TIP]`, `**Danger:**` and `**DANGER:**` (untyped); a bold label not on the list (`**Owner:**`); a marker mid-paragraph; an alert in a code fence; a dangerous sentence with no marker |
| `04_rebalance_message_bus` | a bulleted glossary; a term named `Note`; a definition list with a two-line definition; a term-shaped line outside any glossary |
| `05_restart_report_scheduler` | two ordered lists in one section; a sub-section with a list of its own |

### `<stem>.expected.json` (schema `playbook-structure-fixture/1`)

| key | meaning |
| --- | --- |
| `md_sha256` | sha256 of the fixture's bytes. Edit the fixture and this moves |
| `repo`, `path`, `scope` | the source the file is read as. Every fixture declares a scope, because a source with none is refused |
| `procedures` | each section that is a procedure: its heading line, heading and heading path, and its `steps` |
| `steps` | `path` is the step's position (`[3, 1]` is the first sub-step of step 3); `lines` is the inclusive 1-based span of the step's own text; `text` is that text after the list number, continuation lines joined with `\n` and their indent removed |
| `warnings` | `type` (`warning`, `caution`, `note` or `untyped`), the `marker` as written, `lines` (marker line included), `text` (marker excluded, quote prefixes removed) and `attached_to`: a `step` (with its path), a `procedure` or a `section` |
| `terms` | `term`, `definition`, `lines`, `form` (`bold-colon` or `definition-list`) and the heading line of its section |
| `not_procedures`, `not_steps`, `not_warnings`, `not_terms` | every heading, numbered line, marker-shaped line or term-shaped line that must **not** become a piece, with the reason. A `not_warnings` entry is `marker-shaped`, or `unmarked`: a sentence a model may propose as a warning but structure must not find |
| `conservation` | the section 6 counts: markers by type, warning pieces, ordered-list items under procedures, steps, terms |
| `rulings` | the rule behind each expectation, with its `basis` |

## Conflict cases

One folder per case under `conflicts/`, each a `case.json` and the invented
markdown sources it names. A source declared `manual` stands in for a manual's
piece so that every case reads the same way; the build reads real manuals on
their own path.

| case | type | what decides |
| --- | --- | --- |
| `c1_authority` | `authority` | rank. The playbook is newer, so recency would pick the other way |
| `c2_review_status` | `review` | approved over unreviewed; the rejected piece is stored but never shown. The unreviewed one is newer and names a system |
| `c3_specificity` | `specificity` | the piece that names the system. The general one is newer |
| `c4_recency` | `recency` | the later commit; equal on the first three |
| `c5_unresolved` | `unresolved` | nothing: both shown, both marked as disagreeing, reported for a person |
| `c6_warning_kept` | `warning_kept` | authority decides, and the loser's marked caution is shown with the winner. A rejected proposed warning is dropped; a ledger entry rejecting the marked caution has no effect |
| `c7_same_file_new_commit` | `same_file_new_commit` | not a conflict: the new commit replaces the old |
| `c8_unaligned` | `unaligned` | not detected: the known limit when no shared node is aligned |
| `c9_aligned_agreeing` | `agreeing` | nothing to decide: two sources align and give the same value, so no edge is written and both are shown |
| `c10_one_source_two_values` | `same_source` | nothing: one file gives the same aligned term two values; both shown, both marked, reported to the author |
| `c11_structural_vs_unreviewed` | `review` | the structural piece ranks with approved, so it beats an unreviewed model-found piece that is newer and names a system |
| `c12_structural_ties_approved` | `review_tie` | the structural piece ties an approved model-found piece at the review step, so recency decides |

### `case.json` (schema `playbook-conflict-fixture/1`)

| key | meaning |
| --- | --- |
| `sources` | file, sha256, `kind`, repo, path, `rank` (1 is highest), scope, commit and commit date |
| `pieces` | the pieces compared: `kind` (`term`, `procedure`, `warning`), `found_by` (`structure` or `model`), the cited `lines`, `text` that must appear in them, `aligns_to` (the canonical node, or null), the `value` compared, and `names_system`, which stands for the document declaring the systems it applies to (front matter `applies_to`, F10). Alignment and value are labels here: how the build derives them is not ruled |
| `ledger` | review entries. A model-found piece with no entry is `unreviewed`; a structural piece ignores the ledger |
| `expected` | `edges` (conflict pairs), `stored` (every piece kept) and `read`: `order`, `shown`, `hidden`, `disagreeing`, `decided_by`, `reported`, and `warnings_with_first` (warnings shown with the winner that it did not carry) |

## Bases

`basis` is a contract section (`structure contract §N`), one of its fixture
rulings (`structure contract §9 F<n>`), or `UNRULED: proposed by tr`. The
rulings settled every point first written as a proposal: the marker list (F1),
`**Danger:**` as the one hazard word, stored untyped, with every other bold
label prose (F2), a warning inside a step (F3), glossaries and definition lists
(F4), step numbering (F5), two lists in one section (F6), the direction of rank
(F7), edges to a rejected piece and between warnings (F8), structural pieces at
the review step (F9) and specificity as a declaration (F10). The agreeing pair
(c9) and the one-source pair (c10) follow §4. No basis is unruled now; a new
proposal would carry `UNRULED: proposed by tr` until it is ruled.

## The self-check

`tests/test_playbook_structure_fixtures.py` re-reads each fixture by the rules
above and checks that the expected file agrees with it: hashes, spans, text,
attachment, the completeness of every `not_*` list, the conservation counts,
and, for each conflict case, the edges, what is stored and the read order. It
also checks that each precedence case is decided by its own level, and that
every later level ties or favours the loser, so a reader that skipped the level
would get the order wrong. It does **not** run the extractor.

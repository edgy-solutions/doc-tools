# ADR-0104 — a new domain is a BAML schema and a plugin, never raw litellm

**Status:** accepted; partially built. **Amended 2026-12-20:** a new kind is a kind file and its
passes; a plugin is residue. The five steps below describe the plugins that still exist, not how
a kind is added now. See *Amendment 2026-12-20*.
**Date:** no ruling date is recorded; standing guidance in `AGENTS.md` · recorded 2026-11-18
**Deciders:** this repo's standing agent guidance (`AGENTS.md` §Extension Patterns); no individual
decider is recorded
**Pin:** `2b9e6cbc61178f7086cceade8614dca4d736150a`
**Source:** `AGENTS.md:71-81` (§Extension Patterns, "Adding a New Domain");
`doc_tools/plugins/base.py:24` (`AugmentationPlugin`); the dispatcher at
`doc_tools/assets/semantic_assets.py:931-969`
**Related:** [ADR-0102](ADR-0102-assets-and-declarative-components.md),
[ADR-0110](ADR-0110-the-platform-owns-a-kind-doc-tools-owns-its-passes.md),
[ADR-0177](ADR-0177-config-names-the-case.md),
[ADR-0173](ADR-0173-the-baml-prompt-layout-is-fixed.md),
[ADR-0170](ADR-0170-prompts-are-files-and-the-file-path-is-production.md),
[ADR-0174](ADR-0174-an-overlay-field-is-data-not-code.md); the component record
[`docs/arch/components/extraction-pipeline.md`](../arch/components/extraction-pipeline.md)

## Context

The cheapest way to add an extraction for a new domain is to call a model from inside the asset
that needs it: a few lines of litellm or langchain, a prompt string in the same file, and a dict
parsed out of the response. It works the first time.

What it costs is paid later, and in several places at once. The response has no schema, so a
field that stops arriving is discovered by a `KeyError` downstream rather than at the boundary.
The prompt is in Python, so it cannot be reviewed as prompt text, drift-checked, or served from
anywhere else ([ADR-0170](ADR-0170-prompts-are-files-and-the-file-path-is-production.md)). The
persistence is written inline, so the graph shape for the new domain is defined in the asset
rather than next to the other domains'. And each new domain repeats all of it slightly
differently, so there is no single place to fix a class of defect.

## Decision

**A new domain is five steps, in order, and none of them is a model call in an asset.**

1. Define the parsing schema in `baml_src/{domain}.baml`.
2. Follow the fixed BAML prompt layout — role/task, `### DOCUMENT TEXT ###`,
   `### INSTRUCTIONS ###`, `### OUTPUT FORMAT ###` — to mitigate recency bias
   ([ADR-0173](ADR-0173-the-baml-prompt-layout-is-fixed.md)).
3. Run `baml-cli generate`, which writes the compiled models into `doc_tools/baml_client`.
4. Create `doc_tools/plugins/{domain}.py` extending `AugmentationPlugin`.
5. Register it in the dispatcher switch inside `doc_tools/assets/semantic_assets.py`.

**And the prohibition that goes with them: no raw litellm or langchain logic in the assets.**

Built, at the pin:

- Seven `baml_src/*.baml` schemas and a committed `doc_tools/baml_client/` — generated code is in
  the tree, so the image needs no generate step.
- `AugmentationPlugin` (`plugins/base.py:24`) is an `ABC` whose contract is the four points a
  domain has to implement: `augment`, `to_graph_queries`, `process_fulltext`, and the prompt
  accessors. Every domain plugin subclasses it — `CompliancePlugin`, `DocumentPlugin`,
  `MaintenancePlugin`, `ManufacturingPlugin`, `SustainmentPlugin`, `TrainingPlugin`,
  `PlaybookPlugin`.
- The dispatcher is one switch (`semantic_assets.py:931-969`), and its `else` branch is
  `TrainingPlugin` — not a neutral default. `document` and `playbook` are therefore dispatched
  **explicitly**, and the comment at `:965` says why.
- **Measured absence:** no module under `doc_tools/` imports `litellm` or `langchain`. The only
  occurrence of either name in the package is a gateway hostname inside an error message
  (`doc_tools/utils/embed.py:51`).

## Consequences

- A field that the model stops returning is a schema failure at the boundary, not a `KeyError`
  three assets later. The boundary is a real boundary, not free: what the schema declares
  required is what the schema will refuse.
- The prompt is text in a file, which is what makes the file path production and the drift check
  possible ([ADR-0170](ADR-0170-prompts-are-files-and-the-file-path-is-production.md),
  [ADR-0172](ADR-0172-the-drift-check-reads-the-runtimes-own-var.md)).
- Step 3 is a **generated-code commit**: `baml_client` is in the tree, so a schema edit that is
  not followed by `baml-cli generate` ships a client that does not match its schema, and nothing
  in the image regenerates it.
- The `else`-is-`TrainingPlugin` dispatcher means **forgetting step 5 is not a crash**. A new
  domain whose registration is missing runs the training plugin and produces a plausible,
  wrong-shaped result. That is the cost of a switch with a non-neutral default, and it is why the
  two latest kinds are wired explicitly.
- `langchain` is still a **declared dependency** (`pyproject.toml:21`) that nothing imports. It is
  dead weight in the image rather than a violation, but it means the prohibition cannot be
  enforced by the absence of the package.

## Amendment 2026-12-20: a new kind is a kind file and its passes

Ruled by the architect on 2026-12-20, with the design page "from plugins to declared passes".
The five steps above never mention kinds or passes, and since they were written the kind table
and the pass dispatcher have become the way a document is routed. This amendment says what a new
kind is now, what a kind file may never reach, and what is left of the plugins.

**A new kind is four things, and none of them is a plugin.**

1. A kind file, `doc_tools/kinds/<kind_source_value>.yaml`. The files are the source of
   `KIND_MAPPING`; the published registration under `registry/` is generated from them
   (`scripts/generate_kind_registrations.py`). The kind file lives in this repo.
2. Rule passes under `doc_tools/passes/` (or `doc_tools/parsers/`), named by the kind file.
3. If a model must read something off the page: a BAML function in the fixed layout
   (steps 1 to 3 above, unchanged), named by the kind file as `<file>.baml::<Function>`.
4. No new plugin class and no new branch in the switch.

**"No raw litellm or langchain logic in the assets" is unchanged.**

**A bad kind file stops the code location loading.** `doc_tools/utils/kind_files.py` reads every
file when `doc_tools.utils.content_kind` is imported, which is when the package is imported, and
raises `KindFileError` naming the file and the key. It refuses: an unknown key, a missing or
mistyped key, a key written twice, a file whose name is not its `kind_source_value`, two files
with one `kind`, a pass name that is not shaped as a pass name, and a pass name that resolves to
nothing in the tree unless it is listed in `UNBUILT_PASSES`. CI validates every kind file
because the test suite imports the package, and `tests/test_kind_files.py` holds each refusal.
The loader does not restate the SDK's shape rules (a kind with no passes, event against
document); those stay with the SDK model the registration is rendered through.

**What a kind file may never reach.** A kind file chooses passes and, from the next step, sets
their declared parameters. Three things stay mechanism, in code, with their own tests:

1. **Page-coordinate coherence.** One function converts between image pixels, PDF points and
   page fractions and refuses an aspect mismatch. No parameter may name a coordinate space, a
   scale, a resolution used for geometry, or a tolerance.
2. **The evidence-crop seal.** Every extracted row cites a crop, and the seal measures words cut
   at the crop's edges. No kind may declare a row-producing pass without its evidence, switch a
   crop off, or set the seal's threshold. The gate runs the seal, not the kind.
3. **A model extracts, a rule classifies.** A model pass returns values read off the page, each
   with its evidence. Anything that sorts or gates (a kind, a warning's type, a verdict, a change
   class) is a rule over those values, in code, with tests. A model's judgment is stored as
   proposed and reviewed through the ledger, never as the classification.

**What is built, and what is not.** Built with this amendment: the fourteen kind files, the
loader, and the table read from them, with no change in behaviour (the table equals a snapshot of
the Python table it replaces, and the generated registry is byte-identical).

Built next (step 1): declared parameters. A pass in a kind file is its name, or a mapping of
`id`, `uses` and `with`. `with` sets keyword parameters of the pass, each a literal. The loader
refuses a parameter the pass does not have, a name the document supplies (`pages`, `text`,
`raw_bytes`, `doc_id`), a value of another type than the pass's default, and any parameter whose
name holds a reserved word (`RESERVED_PARAMETER_WORDS` in `doc_tools/utils/pass_names.py`: a
coordinate space, a scale, a resolution, a tolerance, the crop and its evidence). That list is
how mechanisms 1 and 2 are enforced at load, and the dispatcher refuses the same names again
when it binds. The `document` kind sets the identity pass's `region`; `playbook` names its pass
by `id`. Both plugins find their results by `id`. A model pass takes no parameters (`with`) yet.

Built next (step 2, first part): dependencies. A pass in a kind file may carry `needs`, a mapping
of one of its parameters to the `id` of an EARLIER pass; the pass receives that pass's value. The
written order stays the run order, so a need that points forward, or at the pass itself, is refused
and a cycle cannot be written. The loader also refuses a need for a parameter the pass does not
have, for a name the document supplies, or for a parameter `with` already sets. If the needed pass
did not end `ok`, the dependent pass is not called and is recorded `skipped` with the cause: a
fifth status beside `ok`, `refused`, `unbuilt` and `baml` (`baml`: a model pass the dispatcher was
not asked to run). The run goes on. A model pass may carry `needs` once the dispatcher runs it
(the next paragraph but one). No shipped kind uses `needs` yet: course's outline pass takes only the parsed
elements, which the fifth name below supplies, and its other passes take inputs (a file path,
store clients, model calls) that no name or earlier pass supplies yet. Step 2, second part: the
S1000D kind's pass moved from the class `S1000dGraphBuilder`, which the dispatcher refuses, to the
function `s1000d.data_module_graph` in the same module, so the dispatcher can run the kind. The
platform overlay row mirrors `passes` and moved with it (sealed by
`tests/test_overlay_kind_drift.py`). The XML ingest asset still builds the class itself and does
not go through the dispatcher, so no ingest changed.

Built next (step 2, course part): a fifth name. The vocabulary gains `elements`, the parsed
elements of a deck (ruled 2026-12-22). Unlike the four names every document has, it exists only
for a kind whose kind file lists it under a new optional key, `supplies`; the asset that already
parses the deck provides it, and the loader refuses an unknown name, a duplicate, a non-list and
one of the four base names. For a kind that does not supply it, a pass asking for `elements` is a
contract error like any unknown parameter; for one that does, a context with no elements raises.
Course supplies it, and its outline pass, `structural.outline(elements)`, is dispatched through
the row by `TrainingPlugin`; a deck with no section slides of its own makes the pass `refused`
and the plugin falls to the model path, so no ingest changes. `supplies` is not part of the
published registration. `run_passes_for_kind` takes `only`, a list of step ids, because course's
render and normalise passes take inputs no name supplies yet and wait for step 6; `only` is
removed then.

Built next (step 3 groundwork): the dispatcher runs a model pass. It is opt-in:
`run_pass` and `run_passes_for_kind` take `model`, a callable `model(function_name)` that the
CALLER supplies and that returns a `ModelCallSetup`: the arguments the mechanism supplies (the
prompt as `system_instructions`) and the options passed as `baml_options` (the type builder). The
dispatcher never loads a prompt or builds a type builder: prompt and schema layout stay mechanism
(ADR-0173), not declaration. The function is called on the generated sync client, looked up at
call time. Each parameter other than `baml_options` is bound from exactly one source: the setup's
arguments, a `needs` input, or the document vocabulary (`text`, `pages`, `raw_bytes`, `doc_id`,
and `elements` where the kind supplies it). A parameter two sources offer, a required parameter
none offers, and a supplied name the function does not have raise `PassContractError`. Any
exception from the call is `refused`, as for a rule pass, with `error` a failure code and a fixed
sentence (`reason_phrase`), never the exception's text, which can carry a model's reply; the
exception itself is on `PassResult.cause`, for an in-process caller that must re-raise and never
exported; an exception from `model` itself (a
missing prompt) is a configuration failure and propagates. A model pass's `needs` is checked at
load against the generated function's parameters, read as text; `baml_options` and the names the
document supplies are refused. `with` stays refused on a model pass. With `model` left out, a
model pass is `baml` and uncalled, its `needs` are not evaluated, and nothing changes. The first plugin to use it is
manufacturing (next paragraph); steps 3 to 5 move the others.

Built (step 5, first slice): the manufacturing plugin's model call is dispatched. It made one call,
`ExtractWorkInstructions`, at two sites (once per Markdown chunk, and in the raw-text fallback).
Both now go through one helper that calls `run_passes_for_kind("work-instruction", ...)` with
`model=` and reads the one result: `ok` is the value, `refused` is raised with the call's own error
text (so each site's existing handler drops the chunk, or at the fits-in-context site reaches the
outer handler and returns `[]`), and any other status is a `RuntimeError` because the kind file and
the plugin disagree. What stays the plugin's, and why: chunking (it sizes chunks from
`LLM_NUM_CTX`, and no pass has a size); the prompt (`_get_dynamic_prompt`, ADR-0173); the type
builder, which is enum values from the extraction config plus the overlay fields (ADR-0174), built
once per call and outside the try, as before; and the merge of the responses. The proof is a
replay, not a live model: `tests/fixtures/manufacturing_passes/` holds nine synthetic cases with
hand-written recordings, and each `<case>.expected.json` was generated from the OLD plugin (commit
`8f454268`, recorded in each file). The same test file passes unchanged against the dispatched
plugin, so output, calls, call keys and their order, misses and printed lines are the same. The
files were not regenerated for the move. Step 5 still owes the rule passes from the
deterministic extractors, with real tests, as their own change.

Not built yet: a declared condition (`when`); the loader refuses the key. Mechanism 3 has no load-time check yet, because no kind file can yet
say which fields a model pass produces. `extends` is deferred.

Built (step 4): the maintenance-procedure kind file. `doc_tools/kinds/maintenance-procedure.yaml`
declares `maintenance.baml::ExtractMaintenanceProcedures`, the model function the maintenance
plugin already calls, in the maintenance domain, with outputs `mro:Procedure` and
`mro:ProcedureStep` (both declared `a owl:Class` on the platform, checked at two commits of
`invincible-agent`). The platform lane ruled the kind name, the domain, the label ("Maintenance
procedure") and the review shape (`document`) on 2026-12-22; the last two are the platform's and
are recorded in the file's comment, not as keys. The row is held out of the kinds API
(`HELD_OUT`), has no `ingress_prefix` and claims no suffix.

It is not inert at the resolver. Before the row, a drop whose path leaf or manifest named
`maintenance-procedure` halted as an unknown kind (or, for a maintenance-domain manifest, fell
back to the declared domain). Now `resolve_content_kind` returns the row, `semantic_assets` takes
its domain, and the maintenance plugin runs and makes its model call. The hold and the missing
prefix keep the door from advertising the kind and keep any sensor from delivering it; they are
not checks at the resolver. `tests/test_maintenance_procedure_kind.py` pins this. The `s1000d-data-module`
row resolves as before. Still owed: the plugin's call through the dispatcher, the platform's
overlay row (`OURS_ONLY` in `tests/test_overlay_kind_drift.py`), and the owner's word before
this merges.

**Residue.** The plugins below still exist and still run through the switch. A plugin may be
edited; a new one may not be added. Each is broken into passes in its own change, proved against
the old code, and the table shrinks with each step. Line counts are at this amendment.

| Step | Plugin | Lines | Notes |
|---|---|---|---|
| 1 | `playbook.py`, `document.py` | 132, 269 | Extraction already runs through the dispatcher; what is left in each is its graph writes, which stay code until extraction is on passes everywhere. |
| 2 | (none: the S1000D and course passes) | | First dependency between passes. `needs` and `skipped` are built, and the dispatcher can run a model pass when the caller supplies the runner; no kind uses either yet. Course's outline pass is dispatched with the fifth name `elements`; its render and normalise passes wait for step 6. |
| 3 | `compliance.py` | 176 | No kind names it today. Its fallback that invents a value is removed here, on Chris's word. |
| 4 | `maintenance.py` | 366 | The kind file `maintenance-procedure` is built (2026-12-22), held out, and awaits the owner's word before merge; the plugin still makes its own model call. After the call goes through the dispatcher, the switch becomes a lookup by kind that raises on a miss. |
| 5 | `manufacturing.py`, `manufacturing_overlay.py` | 443, 468 | The model call is dispatched (first slice, proved by replay against the old code). Owed: the rule passes from the deterministic extractors. |
| 6 | `training.py` | 620 | |
| 7 | `sustainment.py` | 2,862 | One seam per change. Slice 1: `sustainment.categories` carved from the failed-header arm (`doc_tools/passes/sustainment.py`); the plugin calls it; no behaviour change. Slice 2: `sustainment.text_layer`, the text-layer assessment; no behaviour change. Slice 3: `sustainment.parts_normalize`, the dequote, dedup, LTB-reconcile and replacement clean-up of the parts list; no behaviour change. Slice 4: `sustainment.review_items`, the review items and the informational count cross-check; no behaviour change. Slice 5: `sustainment.identity`, the level-2 notice identity; no behaviour change. Slice 6: `sustainment.header_survivors`, which identity fields the text layer still holds after a failed header pass; the plugin calls it; no behaviour change. |

Until step 4, the consequence recorded above still holds: the switch's `else` is the training
plugin, so a domain missing from it does not crash.

## Alternatives considered

- **Call the model directly from the asset** (raw litellm/langchain). Rejected by the first line
  of §Extension Patterns. No measurement is recorded; the grounds are the four costs above.
- **A plugin registry keyed by domain, instead of a switch.** Not recorded as considered. The
  obvious shape — a mapping from `domain_type` to plugin class, with a missing key raising —
  would remove the silent-default cost above. It is **not** recorded as weighed, and the switch
  is what is built.
- **Widen the SDK registration model so one file serves as both source and registration**
  (2026-12-20). Rejected by the architect: the kind file lives in this repo and the registration
  is generated from it. The platform owns four of the registration's fields
  ([ADR-0110](ADR-0110-the-platform-owns-a-kind-doc-tools-owns-its-passes.md)), and a shared file
  would put passes and those fields under one owner.
- **Withhold only the bad kind and load the rest** (2026-12-20). Rejected by the architect: a bad
  kind file stops the code location loading. A kind that is quietly absent halts every document
  of that kind later, at a distance from the file that caused it.
- **Pydantic models and a hand-written client instead of BAML.** Not recorded as considered.
  BAML is a pinned dependency (`baml-py==0.222.0`) and the layout rule in step 2 is written
  against its prompt rendering.

# doc-tools Agent Guidelines

When working in `doc-tools`, AI agents should adhere to the following workflow and safety guardrails:

## Citing a decision — a number from another repo names that repo

**Clarified by the architect, 2026-11-16:** an ADR number cited from *another*
repo names that repo — `invincible-agent ADR-0041`, `dag-tools ADR-0001`. Never
the old short spelling `iagent ADR-00NN`. **Inside a repo a bare number means that
repo's own ADR and needs no change**, so a bare `ADR-0001` here is
[`doc-tools ADR-0001`](docs/adr/0001-memory-bounded-hi-res-pdf-ingestion.md), the
one record doc-tools owns, and internal citations are not rewritten.

The qualifier earns its keep because the three repos number independently from
0001: `ADR-0001` is a different decision in each, and almost every number this
tree cites is invincible-agent's.

[`docs/adr/README.md`](docs/adr/README.md) carries the convention, an index of every
number this repo cites with its owning repo and subject, and the two numbers that do
not resolve: `ADR-0059` (no such file exists in any repo — the authority is the dated
2026-10-23 packet that claimed the number) and `invincible-agent ADR-0066` (in draft).

## Domain handoffs — read before touching PCN/PDN extraction

The SUSTAINMENT domain (PCN/PDN parts extraction) carries three documents on
`main`. Read them rather than re-deriving; two of them exist specifically to stop
a fresh session repeating a retracted measurement.

- [`docs/handoff-pdn-continuation-table-pairing.md`](docs/handoff-pdn-continuation-table-pairing.md)
  — the continuation-table / alias-column fix: what it closed, what it did not,
  and which of its own premises turned out to be false.
- [`docs/handoff-next-session.md`](docs/handoff-next-session.md) — entry point;
  PCN/PDN status plus the manufacturing chunking work.
- [`docs/pcn-corpus-validation-2026-09-21.md`](docs/pcn-corpus-validation-2026-09-21.md)
  — the baseline-vs-fixed A/B over the 9 real notices in sandbox MinIO. The
  authority for any claim about how `table_text_layer` behaves on real data.

**Two standing cautions from that work:**

1. **The "136 of 402 (34%)" figure is RETRACTED.** It survives only in the
   `a67e7f4` commit message, which cannot be edited. It was an artifact of
   `scripts/pdn_parts_diagnostic.py` applying header inheritance without a
   caption check. Do not cite it. `tests/test_table_text_layer.py` carries the
   same retraction where it used to motivate the tests.
2. **`pdn_parts_diagnostic.py` grades the STORED `extraction.json`**, which was
   produced by whatever code ran at ingest. Pointing `--tl-path` at a modified
   module changes only how the instrument classifies — it can never show
   post-fix extraction behaviour. To measure an extractor change, drive
   `parts_from_grid` / `parts_from_pages` directly over the PDFs, baseline and
   candidate, as the validation report's "How it was run" describes.

## Batch fixtures - the operator path, and it is not the pipeline

`doc_tools/batch/` turns SAVED extraction responses into fixture rows and scores
them against a hand-typed truth set. Nothing under `doc_tools/` imports it: it
is a CLI an operator runs on their own box, with no network and no credentials,
and it is in no deployed image.

- [`docs/batch-fixture-runbook.md`](docs/batch-fixture-runbook.md) - the
  operator runbook. Invocation, the private file layout, the truth-set format,
  what the scorecard shows, and which single output file may be shown to anyone.
- [`docs/contracts/batch-column-map.md`](docs/contracts/batch-column-map.md) -
  the column-map contract, at `contract_version: 2`.

**Two rules here that are not negotiable.** Do not add a fetch mode to either
command: a tool that can fetch is a tool that can be pointed at prod and piped
into a transcript. And do not make the scorer normalise before comparing - not
case, not whitespace, not date form - because a scorer that normalises again
hides the defect it exists to find.

## The review ledger is its own package, and stays standard-library only

The review ledger lives in `packages/review-ledger` (distribution `doctools-review-ledger`, import
package `doctools_review_ledger`), a uv workspace member. `doc_tools.review_ledger` and its
`.writer` are re-export shims. The rule: it imports the standard library only (`boto3` lazily, for
`s3://`) and never `doc_tools` or Dagster, so a reviewer tool in another repo can pin it by commit
sha without the ingest stack. A test in `tests/test_review_ledger.py` fails if it does, and the
ingest still may not import the writer, by either path.

## Workflow Guide
0. **Pre-flight Environment**: Substrate priming (graph constraints, vector schemas, foundational ontologies) lives in the `invincible-agent` chart's `primeSubstrate` Helm Job, which runs `invincible-agent/setup/prime_databases.py`. The historical `setup/setup_env.py` was retired 2026-06-17. The custom TBox extension TTLs (`mro_extension`, `maintenance_extension`, `mil_extension`, `idp_extension`, `mesh_system`) ALSO moved out of doc-tools — they now live at `invincible-agent/setup/ontologies/*.ttl` to eliminate the cross-repo URL coupling that priming used to depend on. Run `helm install/upgrade` on the invincible-agent chart with `--set primeSubstrate.enabled=true` before deploying doc-tools, or Dagster sink adapters will fail against unindexed databases. When you need to edit a class definition (e.g., add a new `mil:*` content kind), edit the TTL in invincible-agent and re-deploy the invincible-agent chart — do NOT add a TTL or priming script back into doc-tools.
1. **Understanding the Pipeline**: Configured sensors polling MinIO bucket/directory targets dynamically inject a `domain_type` workflow tag string. The pipeline processes documents (PDFs via `unstructured`, PPTXs via `python-pptx`), dynamically dispatches the extracted structure to the correct Plugin mapping, and orchestrates them into Neo4j, Weaviate, and Apache Jena using SPARQL.
2. **Adding Assets**: Any new step in the ingestion pipeline should be represented as a modular Dagster `@asset`.
3. **Configuration**: Use **Declarative Components** (`S3ToFileComponent`, `S3SensorComponent`) in `doc_tools/definitions.py` to instantiate jobs and sensors. These components encapsulate `IngestionConfig` (labels, collections) and replace the legacy `config.yaml`. Do not pollute the backend logic with specific client schemas.
4. **Environment Generation**: When adding new libraries, leverage `uv add <package>` and update `pyproject.toml`. Do not use pip.
5. **Shipping it**: [`docs/release-path.md`](docs/release-path.md) is the path as practised, measured from the tree — where CI does and does not fire, how to get a digest and prove it exists, the roll in **two** applies with `corpusGate.expectImage` read back off the settled pods, where the gate report is published, and why a version tag is retagged rather than rebuilt.

## Safety Guardrails
- **Dynamic Queries**: Be extremely careful with Cypher query string formatting for dynamic labels to avoid injection vulnerability or syntax errors. Only use bounded f-strings against `config.graph_node_label` etc, and parameterize everything else natively.
- **Containerization**: This project uses standard **Dockerfiles** managed in `.github/workflows/build-container.yml`. System-level packages belong in the `apt-get install` block within the Dockerfile generator step.
- **`kubectl rollout status` says "successfully rolled out" while the OLD pod is still `Running`.** Measured 2026-10-17 on helm rev 48: for ~84s after that message, both the new and the previous pod were `Running` (the old one pending termination), so a read of "the pods" `.status.containerStatuses[*].imageID` returned **two distinct digests**. This matters because `corpusGate.expectImage` must be *read back* off the pods rather than copied from the `image.digest` you just typed in — that independent reading is the whole point of the two-roll sequence. A read taken on the strength of the rollout message can capture **the digest being replaced**, arming the gate against the wrong image; worse, it makes a recorded "ONE distinct value" false, so the record claims a check that was never performed. Wait for the pod count to settle before reading:
  ```bash
  until [ "$(kubectl get pods -n sandbox -l app.kubernetes.io/name=doc-tools \
    --no-headers | wc -l)" = "1" ]; do sleep 10; done
  ```
  Then assert the distinct digest count is 1 rather than assuming it. The pod-count form is only valid for a single-replica Deployment; with more replicas, count **distinct digests** and require exactly one.

## Extension Patterns
- **Adding a New Kind** (ADR-0104 as amended 2026-12-20): a new kind is a kind file and its passes, not a plugin.
  1. Write `doc_tools/kinds/<kind_source_value>.yaml`. The kind files are the source of `KIND_MAPPING`; a bad file stops the package importing, with an error naming the file and the key.
  2. Put rule passes under `doc_tools/passes/` and name them in the file's `passes`. A model pass is named `<file>.baml::<Function>` and follows steps 1 to 3 below. A pass may be written as a mapping of `id`, `uses` and `with`; `with` sets the pass's keyword parameters to literals. A rule pass may also carry `needs`, a mapping of one of its parameters to the `id` of an earlier pass in the same file, and receives that pass's value; if the needed pass did not end `ok`, the pass is not called and is recorded `skipped`. A model pass may carry `needs` too (the parameter must exist on the generated function), but not `with`; the dispatcher calls it only when the caller passes `model=`, a callable returning the prompt and options (`doc_tools/passes/model.py`), and otherwise records it `baml`. A kind whose asset hands its passes the parsed elements lists `supplies: [elements]`, and only then may a pass take a parameter named `elements`. A parameter name holding a reserved word (geometry, a tolerance, the evidence crop) is refused: see `doc_tools/utils/pass_names.py`.
  3. Run `scripts/generate_kind_registrations.py` and commit `registry/`.
  4. Do not add a plugin class or a branch in the Dispatcher switch. The existing plugins are residue, listed in ADR-0104 with the step that removes each.
- **Adding a New Domain** (the existing plugins; steps 1 to 3 also apply to any model pass): Do not write raw litellm or langchain logic in the assets. 
  1. Define the parsing schema in `baml_src/{domain}.baml`.
  2. **BAML Prompt Layout**: Always follow the optimal layout to mitigate recency bias:
     - Role/Task Definition
     - `### DOCUMENT TEXT ###` (The content)
     - `### INSTRUCTIONS ###` (Dynamic `system_instructions`)
     - `### OUTPUT FORMAT ###` (`{{ ctx.output_format }}`)
  3. Run `baml-cli generate`. This drops the compiled models directly natively into `doc_tools/baml_client`.
  4. Create `doc_tools/plugins/{domain}.py` extending `AugmentationPlugin`.
  5. Register the new plugin in the Dispatcher switch inside `doc_tools/assets/semantic_assets.py`.
  6. **Existing Domains**: `manufacturing.py` (MANUFACTURING), `maintenance.py` (MAINTENANCE), `training.py` (TRAINING - uses full document context), `compliance.py` (COMPLIANCE), `sustainment.py` (SUSTAINMENT - uses full document context for PCN/PDN aggregation).
- To configure external services, subclass `ConfigurableResource` inside `doc_tools/utils/dagster_resources.py`.

- **Prompt Management (CM-Canonical with opt-in Langfuse path)**:
  1. All prompts are decoupled from BAML code and stored as ground-truth Markdown in `prompts/{prompt_name}.md`.
  2. **Prompt source is env-controlled** via `_get_dynamic_prompt` in `doc_tools/plugins/base.py`:
     - `PROMPT_SOURCE=file` (DEFAULT) → load the canonical, git-committed prompt. This is the production path: what runs is exactly what was merged via PR, with NO runtime Langfuse dependency (the Langfuse client is lazily constructed and never touched in this mode).
     - `PROMPT_SOURCE=langfuse` → opt-in SME/dev path. Fetches live from Langfuse at `LANGFUSE_PROMPT_LABEL` (default `production`), degrading gracefully to the canonical file if Langfuse is unreachable.
  3. **Do NOT make production depend on the live Langfuse path.** Prompt changes ship engineers-via-PR: edit in the GUI (dev) → reconcile into `prompts/*.md` via PR → CI drift check → image build → deploy.
  4. `scripts/check_drift.py` fails the merge if a local Markdown file diverges from the `LANGFUSE_PROMPT_LABEL` version in Langfuse. It reads the SAME env var the runtime serves, so CI guards exactly what the live path can serve (keep these aligned — do not reintroduce a label mismatch).

- **Manufacturing Overlay Fields (proprietary extraction without committing them)**:
  `ManufacturingStep` is split into a public **base** (identity/text/action/tooling/figures) and a data-driven **overlay** (`doc_tools/plugins/manufacturing_overlay.py`). Each overlay `OverlayField` declares extraction (BAML `description`) AND persistence (`neo4j_attr`, `related` typed node/edge, `rdf_literal`, `rdf_relation`).
  1. **Default overlay** (committed) covers the non-proprietary hooks/analytics; **proprietary overlay** loads from the `MANUFACTURING_OVERLAY_SPEC` secret JSON and never enters the repo.
  2. The class is `@@dynamic`; proprietary fields are injected via `TypeBuilder` in both `ManufacturingPlugin` call sites and ride the `extra="allow"` mirror model through to `to_graph_queries`. No-op when the secret is unset.
  3. **Adding/changing a field is data, not code** — edit the overlay descriptor (or the secret spec), not `to_graph_queries` or the BAML class. `tests/test_manufacturing_graph_golden.py` pins persistence; `tests/test_manufacturing_extraction_ollama.py` (skipped unless `LLM_BASE_URL` set) proves end-to-end extraction.
  4. Proprietary *prompt text* is a separate concern — use the `PROMPT_SOURCE` path, not the committed prompt.

- **Table Processing**:
  1. Documents with tabular data should use `doc_tools.utils.formatters.convert_element_to_markdown` during the global pass.
  2. This converts `unstructured` HTML tables into Markdown grids to improve LLM extraction accuracy for dense data mapping (e.g., part-to-replacement).

- **Figure/Image Nodes**:
  1. All BAML schemas should include `figure_references string[]` to extract explicit figure IDs.
  2. Plugin `to_graph_queries()` must emit `MERGE (f:Figure:{domain_label})` with `[:REFERENCES_FIGURE]` edges. Domain labels go on nodes only, NEVER on relationships.
  3. XML parsers extract `mil:Figure` triples using `mil:hasFigure` predicate.

- **Multi-Standard Semantic Parsing**: 
  1. Use `doc_tools.parsers` for standard-specific logic (`S1000dGraphBuilder`, `DitaGraphBuilder`, `IadsGraphBuilder`, `MilStd40051GraphBuilder`).
  2. Maintain a unified `MIL` namespace: `http://edgy-solutions.com/ontology/mil#`.
  3. Implement extraction logic in `doc_tools/assets/xml_ingestion.py` using the directory routing pattern.
  4. **High-Performance Passing**: Always return the serialized RDF string (as a string, not a file path) to ensure compatibility with isolated Dagster K8s pods.

- **DataHub Schema Ingestion & Lineage**:
  1. DataHub schema ingestion assets (`ingest_dds_idl_schemas` and `ingest_rabbitmq_schemas`) are designed for ephemeral Kubernetes pods.
  2. They use Python's `tempfile` and `subprocess` to dynamically clone Git repositories (supporting authentication tokens) at runtime.
  3. The schemas are parsed from the temporary directory and emitted to DataHub, with the cloned repository wiped automatically after execution.

- **Legacy Schema & Design Metadata Extraction (Oracle, SQL Server, .NET EDMX, JSON)**:
  Pulls structured metadata from legacy databases and data-modelling tool exports, then routes it through the Semantic Binding Plane for ontology classification. Each source is a **Declarative Component** instantiated in `doc_tools/definitions.py`.
  1. **Uniform Output Contract**: Every extractor MUST emit `{"schema.table_name": {"description": ..., "domain": ...}}` so the outputs merge transparently. Always inject a `domain` tag (default `DATA_ENGINEERING`).
  2. **Live DB Sources**: `OracleExtractorComponent` (`extract_oracle_metadata`, reads `ALL_TAB_COMMENTS` via `oracledb`) and `SqlServerExtractorComponent` (`extract_sqlserver_metadata`, reads `MS_Description` extended properties via SQLAlchemy/`pyodbc`). Connection params come from env vars (`ORACLE_*`) or component fields — never hardcode credentials in assets.
  3. **File-Based Sources**: `DesignParserComponent` (`parse_design_metadata`) handles BOTH `.edmx` (.NET Entity Framework conceptual model — `EntityType`/`NavigationProperty`/`Documentation`) and `.json` (modelling-tool exports — `tables[]` with `name`/`description`/`relations`). It is fed by the `design_sensor` S3 component watching `DESIGN_BUCKET` (default `design-artifacts`) and runs the partitioned `parse_design_metadata_job`. Domain is inferred from the S3 key prefix.
  4. **Classify-Then-Bind**: All three asset outputs converge in `apply_semantic_tags` (`doc_tools/assets/semantic_linker.py`), which POSTs each table dossier to the Ontology Service `/classify_legacy_table`, auto-tags at confidence `>= 0.85` via `propose_datahub_term`, and otherwise routes to human review. Downstream this re-uses the standard Semantic Binding Plane (HITL → `sync_approved_tags_to_neo4j`).
  5. **Adding a New DB Dialect**: Create a new `*ExtractorComponent` in `doc_tools/components/`, subclass `Component, Resolvable, Model`, emit the uniform contract, and register it in `definitions.py` (instantiate + `build_defs` + add to the `Definitions` asset list). Do not bypass `apply_semantic_tags`.

- **Hybrid Graph Synchronization & Revisioning**:
  1. **Named Graphs**: Every document MUST be isolated in its own Jena Named Graph using its identifier (e.g., `urn:doc:{s3_key}`).
  2. **Jena PUT First**: Use `httpx.put` to push Turtle data to the Named Graph. This ensures the old revision is completely replaced in the reasoning engine.
  3. **Neo4j Wipe**: Before importing the new revision, execute `MATCH (n:Resource {uri: $uri}) DETACH DELETE n` on the root node URI to clear the old graph structure.
  4. **Targeted Fetch**: Use a SPARQL `CONSTRUCT` query restricted to the document's `GRAPH <uri>` to fetch and sync only the latest version through `n10s`.
  5. **Post-Sync Domain Labeling**: After n10s import, apply `:MAINTENANCE` label to all imported Resource nodes via `_apply_post_sync_domain_labels()`. This ensures XML tech manuals are visible to downstream agents that filter by Neo4j domain labels.
  6. **In-Memory Triples**: Pass raw Turtle data and root URIs between assets as dictionaries; do not use the local filesystem.

- **Domain Semantic Graph (mesh-visible RDF) — WRITE-CONVENTION, TWO PRODUCERS**: distinct from the
  per-document graphs above. The mesh resolver (engine-o) scopes EVERY SPARQL read to the per-domain
  named graph `<http://internal/{DOMAIN}>` (uppercase semantic domain: `MAINTENANCE`, `SUSTAINMENT`,
  `DATA_ENGINEERING`, `MESH`, …). Any RDF written to Jena's **default graph** (an `INSERT DATA` with
  no `GRAPH` clause) is **invisible to the mesh** — the graph-name/semantic-domain seam
  (`feedback_path_vs_semantic_domain`). There are now **two producers into this graph, and both MUST
  target `<http://internal/{DOMAIN}>`**:
  1. **Vocabulary** (seed data) — `ingest_ontology_to_jena` (`assets/ontology_assets.py`) POST-merges
     the class-definition TTLs. (Note: bullet "Jena PUT First" above is the OLD per-document
     revisioning rule; the domain vocabulary path uses **POST/append** — `71a66f9` — because one
     domain has many source TTLs and PUT-replace collapses them to the last file.)
  2. **Runtime instances** — a plugin's `to_graph_queries()` SPARQL (e.g. `SustainmentPlugin`'s
     PCN/PDN entities) MUST wrap its triples in a `GRAPH <…> { … }` clause targeting the domain's
     **INSTANCE** graph `<http://internal/{self.domain_label}_INSTANCES>` (NOT the vocabulary graph).

  **THE INVARIANT — producers with different reproducibility must not share a graph.** The vocabulary
  graph `<http://internal/{DOMAIN}>` is MANIFEST-reproducible, and `invincible-agent`'s prime does
  **DROP-first** on every re-ingest (`clear_ontology_graphs`, which now drops manifest-listed graphs
  only). Runtime INSTANCE data is NOT reproducible — if it shared the vocabulary graph, the next prime
  would wipe it (this actually collided: the prime meant to land `pcn_extension` for the dogfood would
  have destroyed the extracted parts first). So instances go to a SEPARATE `…_INSTANCES` graph that
  prime never touches; the resolveInstance provider queries that graph. The rule is enforced on both
  ends — the plugin writes to `…_INSTANCES`, and the clearer only drops manifest graphs — not by
  convention alone.

  **READ-SIDE MIRROR (so the split doesn't re-hide instances).** The vocabulary/instance split means a
  domain's triples now live in TWO graphs. Any consumer that scopes reads to a domain must scope to
  the UNION `{ <http://internal/{DOMAIN}> <http://internal/{DOMAIN}_INSTANCES> }`, not the vocabulary
  graph alone — else instances are invisible again (the exact bug the GRAPH-clause fix cured, one
  graph over). This is enforced in ONE place — engine-o's `execute_sparql` (invincible-agent) injects
  a `VALUES ?g { …vocab… …instances… } GRAPH ?g` union — so the read rule lives in the consumer's
  single derivation, not each caller's memory. A new SPARQL reader inherits it for free; a reader that
  bypasses `execute_sparql` owns re-deriving the union.

- **Semantic Binding Plane (Late Binding & URN Standardization)**:
  1. **Phase 7 URN Standard**: Glossary Term URNs MUST use the Short Name (e.g., `urn:li:glossaryTerm:MaintenanceWorkOrder`).
  2. **URI Storage**: The full Ontology URI MUST be stored in the `customProperties` aspect of the `GlossaryTerm` entity under the key `ontology_uri`.
  3. **DataHub Polling (Late Binding)**: Do NOT parse local dbt or metadata files for semantic tags. Use `doc_tools.assets.global_semantic_ingestion` to poll DataHub GMS for any `Dataset` possessing the `ontology_uri` custom property.
  4. **HITL Workflow**: All semantic linkings must go through the `propose_datahub_term` flow for human-in-the-loop approval before being synced to the Neo4j Knowledge Graph via the `datahub_approval_sensor`.
  5. **Neo4j Sync**: The `sync_approved_tags_to_neo4j` asset must fetch the full `ontology_uri` from the DataHub entity's `customProperties` at runtime to ensure graph accuracy.

- **AITool Binding Plane (Predicate-Graph Routing — invincible-agent ADR-0004)**:
  Sibling to the Semantic Binding Plane above, for SDK-registered mesh tools
  rather than Datasets. A mesh tool registered via `iagent-mesh-sdk` lands in
  DataHub as an `mlModel` entity with `customProperties.mesh_is_registration = "true"`
  and a full SPO payload (verb IRI, input/output URIs, synonyms, endpoint URL,
  OpenAPI schema, cost class, owner persona, etc.).
  1. **Entity Carrier**: Mesh tool registrations are `mlModel` entities on
     `dataPlatform=mesh`. The marker `mesh_is_registration: "true"` MUST be set
     by the SDK so we can disambiguate from real ML model registrations.
  2. **No HITL for Code-Controlled Tools**: Unlike Datasets which need human
     classification, mesh tool registrations auto-approve. The
     `aitool_registration_sensor` watches DataHub and fires
     `sync_aitool_predicate_to_neo4j` runs directly.
  3. **Predicate Edge Shape**: The sync writes a typed Neo4j relationship via
     APOC's `apoc.merge.relationship`:

         (s:OntologyClass {uri: $input_uri})
             -[v:`<verb_local>` {iri, synonyms, endpoint_url, ...}]->
         (o:OntologyClass {uri: $output_uri})

     where `<verb_local>` is the local part of the namespaced verb IRI
     (`mro:applyDiagnostics` → relationship type `applyDiagnostics`; the
     full IRI is preserved as the `iri` property).
  4. **Type Restoration**: DataHub's `customProperties` are flat strings; the
     `_build_relationship_properties` helper restores arrays (synonyms) and
     booleans (`requires_human_approval`) before writing.
  5. **Backfill**: `ingest_global_aitool_registrations` polls DataHub for every
     tagged `mlModel` and reports the list — useful for catch-up after a Neo4j
     replay or sensor downtime.

> **Note on scope** — historically `doc_tools` processed documents (PDFs,
> ontologies, RDF). Over time it has accreted the "DataHub ↔ Neo4j semantic
> binding plane" for the iagent mesh as well. The AITool binding does not
> process any documents; it sits next to the Dataset binding in this repo
> because it shares the Dagster sensor + DataHub poll + Neo4j write
> infrastructure. If `doc_tools` is later renamed or split, the three new
> files (`assets/aitool_linker.py`, `assets/global_aitool_ingestion.py`,
> `components/aitool_sensor.py`) travel as a unit.

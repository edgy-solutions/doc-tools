# Replay goldens

Recorded model responses for the declared-pass steps. A step that moves a
plugin's model call runs its new code against these recordings with
`doc_tools.utils.model_replay` and must return what the old code returned.
`tests/test_model_replay_goldens.py` proves each case is what it says it is.

Every response, section, element, rule and step here is invented. Nothing
was recorded from a model or from a document. No test calls a model; the
generated client is used only for its offline parser.

## Layout

```
model_replay/<plugin>/<case>/
  input.json       what the plugin is given, and the prompt file the
                   recording is keyed on (path and sha256 of its stripped text)
  recording.json   the model calls that input makes, in order, in the
                   format model_replay.Recording reads
  expected.json    what the plugin returns, through model_replay.canonical
                   (what run_leg keeps and compare_legs compares)
  raises.json      instead of expected.json: for incomplete_recording, the
                   error compare_legs raises and its exact message; for the
                   two training cases that raise, the error the plugin raises
                   and its exact message
```

The test file holds each plugin's leg (`PLUGINS`), next to how the input
becomes the calls' arguments:

* **compliance**: one plugin instance, `augment` called on each section in
  order, the list returned. One call per section, one DocumentNode per
  section, in section order.
* **maintenance**: `process_fulltext(full_text, doc_id, metadata, elements)`
  with `LLM_NUM_CTX` set from the input. The elements are packed into chunks,
  one call per chunk, and the steps of every chunk come back in ONE node
  ("Full Procedure Outline", node_id = doc_id). The input carries the chunk
  texts, typed by hand; the self-check proves they are whole elements, in
  order, joined as the plugin joins them, and keys the calls on them without
  running the plugin's chunker. The replay then proves the plugin chunks the
  same way: a different chunk is a miss.
* **manufacturing**: `process_fulltext(full_text, doc_id, elements=elements)`
  with `LLM_NUM_CTX` set from the input, and `MANUFACTURING_OVERLAY_SPEC`
  pointed at a temporary copy of the input's `overlay` (or unset when it is
  `null`). Chunked as maintenance is, one call per chunk, ONE node ("Full
  Manufacturing Plan", node_id = doc_id). The steps of every chunk come back
  in chunk order; the assessment takes the highest `proprietary_score` and is
  `outsourceable` if any chunk says so. Only three cases: 7f's nine cases in
  `tests/fixtures/manufacturing_passes/` cover the rest (one chunk, a recorded
  error, a missing call, the raw-text branches, an empty document, the
  assessment merge and the builder's enum values).
* **training**: two entry points, named by the input's `entry`.
  `process_fulltext` builds the course outline with `LLM_NUM_CTX` set from the
  input; `augment_course` makes the concept calls with
  `TRAINING_CONCEPT_CONCURRENCY=1`. Cases are `outline_*` (prompt
  `core_instructions.md`, `ExtractOutline`) and `concepts_*` (prompt
  `training_section_instructions.md`, `ExtractSectionConcepts`).

### training

* `outline_deck_marked`: the deck marks its sections, no call, empty recording.
* `outline_elements_packed`, `_at_the_limit`, `_one_oversize`: the deck marks
  none, so the elements are packed (as for maintenance) and each chunk is one
  call. Only Title, NarrativeText and ListItem elements are used: they reach
  the chunk as their own text.
* `outline_one_pack_of_two_raises`, `outline_call_raises`: a failed chunk
  makes the build refuse; `raises.json` holds `OutlineBuildError` and its
  message.
* `outline_raw_*`: no elements. With no Title to anchor an entry the outline
  is empty whatever the model says. `_chunked` ends with a chunk wholly inside
  the one before. `_chunk_loop_breaks_on_overlap` (max_chars 900, under the
  1000-character overlap) sends ONE chunk and never sends the rest: current
  behaviour, recorded as is.
* `outline_raw_at_the_limit_call_raises`: the `_at_the_limit` text with its
  one call raising. On success the raw limit is unobservable (a one-chunk split
  at max_chars sends the same call), so this is the case that pins it: the
  fits path fails as `outline extraction failed: ...`, a chunk as
  `1 outline chunk(s) failed: chunk 1/1: ...`.
* `concepts_*`: `clean` (three calls), `missing_page_retried` (the same call
  twice, served in order), `call_raises` (both attempts fail, no raise),
  `reply_names_a_foreign_slide` (ignored). A failed call's text reads
  `ReplayedModelError`, as the code classifies the replay's error.

**Two departures from `canonical(return value)`, both for `augment_course`,
agreed with 7f and written in the leg:** the int page keys of `nodes` and
`failures` become strings, and `calls[*].seconds` is dropped. Nothing else.

* **sustainment** (header and parts router, one leg): `process_fulltext(
  full_text, doc_id, metadata, elements, manifest=..., s3_client=...,
  bucket=...)`. `input.json` declares the calls in order (`calls`):
  `ExtractHeader` on the whole text, made again if the first attempt was
  cancelled, and then `ExtractParts` where the router reaches vision. The case's
  `env` fixes `HEADER_REQUEST_TIMEOUT_MS`, `DOC_TOOLS_VERSION`, `LLM_NUM_CTX`,
  `LLM_REQUEST_TIMEOUT_MS`, `VISION_MAX_TOKENS` and `VISION_NEAR_CAP_RATIO`,
  and, with vision on, `VISION_LLM_BASE_URL` (a dummy nothing contacts) and
  `VISION_LLM_MODEL`; with vision off both are unset. The two token values are
  read once at import, so the leg also sets them on the plugin module and puts
  them back. A crop's bytes are in `objects` (base64, by S3 URL) and are served
  by a stand-in S3 client that refuses anything else. There is an S3 client only
  where vision is on, because the router asks for one before it routes a
  table-less text to vision. No manifest has a `source_key`, so the text-layer
  tier never runs. The leg takes the wall-clock values out of the output by
  name: `stats.header_pass.elapsed_ms` and `.attempts[].elapsed_ms` are
  deleted, and the same durations inside `review_reasons` become `<ms>`.

## The prompt is part of every key

The plugin sends the canonical prompt file's text as an argument, so the
prompt is in every call key. A change to the prompt file makes every call a
miss. The self-check reads the prompt's sha first and fails with that reason,
not with five misses. A prompt change is a change of expected output: it is
handled like any other (below).

The maintenance prompt is compiled before it is sent: `{{ procedure_id_format }}`
and `{{ step_id_format }}` are replaced from the input's `metadata`. The sha is
of the file before compiling; the key is of the compiled text. With no
`metadata` (`no_formats_given`) the plugin uses its own formats, `.*` for
both; the test holds these as literals, not read from the plugin. The
manufacturing prompt is compiled the same way, but from the plugin's own fixed
formats (`^\d{4}$` and `^\d+(?:\.\d+)*$`), not from any metadata.

## Cases

Four per plugin, plus one recording the harness must refuse. Maintenance,
which passes a type builder to its call, adds `builder_field`, four cases
for the branches its element path does not reach, two at the chunk limit and
one with no formats given. Manufacturing carries only `coerced`,
`same_call_twice` and `builder_field`. Sustainment has its own eleven
(below).

| case | what it pins |
| --- | --- |
| `clean` | strict JSON, nothing else; the output is the response as given. The compliance section starts with an indent and ends with a newline, so the key pins the text exactly as the plugin passes it |
| `coerced` | responses only the parser's coercion reads (see below) |
| `recorded_error` | a call failed. compliance returns its fallback rule; maintenance skips the chunk and the other chunks' steps come through alone |
| `same_call_twice` | two sections (or chunks) send the same text, with another call between; the two answers are served in recorded order |
| `incomplete_recording` | the recording lacks the second call; `compare_legs` refuses with `RecordingMismatch` |
| `builder_field` | maintenance: enum values that exist only because the plugin's type builder adds them. manufacturing: two fields (one per step, one per document) that exist only because the input's overlay spec adds them to the builder |
| `fallback_to_raw_text`, `raw_text_fits`, `raw_text_chunked_one_error`, `raw_text_call_fails` | maintenance only: the raw-text branches (below) |
| `element_chunk_at_the_limit`, `raw_text_at_the_limit` | maintenance only: the element packer's and the raw path's decision at `max_chars` exactly (below) |
| `no_formats_given` | maintenance only: no `metadata`, so the prompt is compiled with the plugin's default formats |

### compliance / coerced

Measured against the installed parser, offline. These are what the parser
does, not rules anyone wrote:

* Section 1, after a line of prose, in a fenced block, with single quotes,
  trailing commas and one unquoted key: the hazard class `1.4` and the metric
  `12` come out as the strings `"1.4"` and `"12"`; an absent optional field is
  `null`; an unknown field is dropped. The parser keeps all four items; the
  plugin, not the parser, drops the item with no `rule_description` and the
  item whose `rule_type` is `null` (since #295). Four items in, two rules out.
* Section 2: `rules` is a single object, not a list, and the response is cut
  off inside the last string. The object is read as a one-rule list, and the
  cut-off description is kept as it stands.
* Section 3: a fenced block of two items, the second without a
  `rule_description`, then a sentence after the block. The parser keeps both
  items, with or without the sentence; the plugin drops the one without a
  description, so **one rule comes out**. Before #295 the parser dropped both
  items when the sentence was there, and the section came out with no rules.
  The test checks the response with and without its sentence against the
  parser, so a parser change that alters this shows here first.

### maintenance / chunks

The chunk size is `(LLM_NUM_CTX - 4000) * 3` characters. Every case pins
`LLM_NUM_CTX`, because the chunk boundaries are in every key.

* `clean`, `builder_field`, `no_formats_given` and the raw cases that fit set
  `8192`: one chunk.
* The other element cases set `4360`, a 1080-character chunk, and every
  element is at least 540 characters long, so each element is its own chunk.
* `element_chunk_at_the_limit` also sets `4360`. The packer adds an element
  while `len(chunk) + len(element) < max_chars`, not counting the two-character
  join. Its elements are 540, 540 and 539 characters: the first two make 1080,
  not under the limit, so they are split; the last two make 1079, so they are
  joined, into a chunk of 1081 characters, one past `max_chars`.
* `raw_text_chunked_one_error` sets `4800`: 2400-character slices, each
  starting 1400 characters after the one before (the overlap is
  `max(1000, max_chars // 10)`).
* `raw_text_at_the_limit` sets `4800` and its text is 2400 characters exactly.
  The raw path makes one call while `len(full_text) <= max_chars`, so it is one
  call on the whole text.

Never at or below `4333`: there `max_chars` is at most 1000, the raw chunker
never advances, and a leg that fell back to raw text would hang rather than
fail. That is a known defect, owed a fix; it is not recorded here. The
self-check refuses such a case.

### maintenance / raw text

`input.json` names the path the calls take (`path`: `elements` or
`raw_text`).

* `fallback_to_raw_text`: one element has no text, so packing the elements
  raises (`len(None)`) before any call. The plugin catches that and makes the
  raw-text call instead. The test runs the global pass alone against an empty
  recording to show it raises and calls nothing.
* `raw_text_fits`: no elements; one call on the whole text.
* `raw_text_chunked_one_error`: no elements, three overlapping slices; the
  middle call failed, is skipped, and the other two chunks' steps come through.
* `raw_text_call_fails`: no elements, one call, and it failed. The error is
  not caught per call on this branch: it reaches the plugin's outer handler,
  which returns `[]` and raises nothing.

**The raw-text call passes no type builder.** The model's `"Visual"` and
`"Organizational"` in `fallback_to_raw_text`, and its `"Visual"` in
`raw_text_fits`, come out as `null`. The test checks this against the parser
directly.

### maintenance / coerced

Measured against the installed parser, offline, with the plugin's type
builder:

* Chunk 1, after a line of prose, in a fenced block: `is_safety_critical`
  `"true"` is read as `true`; `"15 minutes"` as `15`; `tooling` given as one
  string as a one-item list; the lower-case enum values `"visual"` and
  `"organizational"` as `"Visual"` and `"Organizational"`. A second step whose
  `is_safety_critical` is `"yes"` is **dropped whole**. Two steps in, one out.
* Chunk 2, with trailing commas: `12.5` minutes is read as `13`; figure
  references `[3, "12A"]` as `["3", "12A"]`; a missing `consumables` as `[]`.
  A second step with no `justification` is dropped. Two steps in, one out.
* Chunk 3, in a bare fence: the enum values `"X-Ray"` and `"Field"`, which the
  builder does not add, are read as `null`; the step is kept.

### maintenance / builder_field

`InspectionType` and `MaintenanceLevel` are dynamic enums with no values of
their own; the plugin adds them with a type builder. The response is strict
JSON using `"NDI"`, `"Depot"`, `"Dimensional"` and `"General Support"`. The
replay passes the builder to the parser (`PASSED_TO_PARSE`), so they come out
as given. The test parses the same response without the builder: every one
of them is then `null`, and the steps are otherwise kept. A replay that lost
the builder would turn these values to `null` without a word, which is what
this case is for.

### manufacturing / chunks

`LLM_NUM_CTX` is `4360` in `coerced` and `same_call_twice` (max_chars 1080,
so each element of 540 characters or more is its own chunk) and `8192` in
`builder_field` (one chunk). Never at or below 4333, as for maintenance. 7f's
own cases use 4100, which is below that floor; these do not.

### manufacturing / coerced

Measured against the installed parser, offline, with the plugin's type
builder:

* Chunk 1, after a line of prose, in a fenced block: `is_value_added`
  `"true"` is read as `true`; `"20 minutes"` as `20`; `tooling` given as one
  string as a one-item list; the lower-case enum values `"transformation"`
  and `"journeyman"` as `"Transformation"` and `"Journeyman"`; the hazard
  class `"Class 9"`, which the builder does not add, as `null` (the field is
  optional); a missing `consumables` as `[]`. The score `"0.65"`, a string, is
  read as `0.65`.
* Chunk 2, with trailing commas: `12.5` minutes is read as `13`; figure
  references `[3, "12A"]` as `["3", "12A"]`. A second step with no
  `justification` is dropped. `outsourceable` `"true"` is read as `true`.
* Chunk 3, in a bare fence: a step whose `process_category` is `"Painting"`,
  which the builder does not add, is **dropped whole** (the field is
  required); the next step is kept.
* The merge: three steps out of six; the score is the highest, `0.65`; the
  plan is outsourceable because chunk 2 says so.

### manufacturing / builder_field

The input's `overlay` is an invented overlay spec: one step field
(`bench_station`) and one document field (`line_notes`). The leg writes it to
a temporary file and points `MANUFACTURING_OVERLAY_SPEC` at it; the plugin's
type builder then adds both fields. The response is strict JSON and also uses
the builder's enum values (`"Hazmat 3"`, `"Critical Safety Hold"`,
`"QC Inspector"`). The test runs the same recording without the overlay: the
same steps come out, without either field.

A step carries only step-scope overlay fields. The document field is on the
document augmentation alone and on no step, not even as `null`. This is 7f's
ruling of 2026-12-23, made in #297; before it, `coerce_extracted` put every
overlay field on every step, so each step carried `line_notes: null`.

### sustainment / header

| case | what it pins |
| --- | --- |
| `header_clean` | one strict-JSON header, a healthy text layer |
| `header_coerced` | prose around the object and a trailing comma; read on the first attempt |
| `header_cancelled_then_answers` | the first attempt is a recorded cancel, the second answers and its header is used |
| `header_cancelled_twice` | two cancels: the header is refused, the notice is empty and in review |
| `header_fails` | a failure that is not a cancel: one call, no retry, the same refusal |
| `text_layer_degraded` | `header_clean` with every ligature pair gone from the elements (`full_text` is left whole, so the call is the same) |

The prompt is the file plus the plugin's last-time-buy candidate block; no
case's text has a candidate, so the block is empty. Every case that answers
is in review, the healthy one too: `pub_date` has no text-layer arm, so a
model-filled one forces it. The two refused cases use a text too short to
judge and naming nothing, so no text-layer arm fills the empty header. A
recorded error is raised as `ReplayedModelError`, so `error_type` and the
reason name that type, and a cancel is recognised by its message.

### sustainment / parts router

A call recorded from vision (`ExtractParts`) carries `output_tokens`, which the
plugin reads back to decide whether the answer was cut off; `ExtractHeader`
carries none. The self-check requires both: a vision call without a count
replays as "not truncated". The parts prompt file is pinned by sha in the call's
own `prompt` entry.

| case | what it pins |
| --- | --- |
| `router_textonly_vision` | no Table element, a text with an affected-parts section and a part number: parts asked for on the text alone, no image |
| `router_header_only` | no Table element, vision on, no part-shaped text: no parts call |
| `router_tables_no_vision` | a Table element and no vision endpoint: parts not extracted, said so, in review |
| `crop_parts` | one Table element with its crop: parts read from text, html and image |
| `crop_parts_truncated` | the answer used all 2048 tokens: its rows are dropped, the crop counts as failed and truncated, the notice says parts may be missing |
| `crop_parts_near_cap` | 140 of a 175-token bound over a 0.75 ratio, both set by the case: the parts are kept, the crop counts as near the cap, the reason says so, and there is no banner |

A truncated crop is not asked again. Not covered yet:

* the declined-grid arm (`LabelGridColumns`) and the re-sample of a short crop:
  both need tier-1 declines, which only a real PDF gives;
* the one retry of `ExtractParts` after a fast rejection;
* the page and region witnesses (`TranscribePage`, `ReadRegion`).

`crop_parts_near_cap` is the one case whose token constants differ from the
import defaults (2048 and 0.85). Under the defaults its crop is nowhere near the
cap, so it is the witness that the leg sets both on the module; a separate test
checks the leg puts them back.

Every sustainment case is in review, because the header pass fills `mfr` and
`pub_date` (or fails). So no test asserts `needs_review` for its own branch: each
asserts its branch's reason instead.

## Changing a golden

The declared-pass lane (7f) never edits these files. When a step changes an
expected output on purpose, 7f sends the new expectation and its basis by
packet, and the author (lane tr) re-authors the case. A golden that changes
without that packet is a regression, not an update.

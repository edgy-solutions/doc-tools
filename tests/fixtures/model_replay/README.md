# Replay goldens

Recorded model responses for the declared-pass steps. A step that moves a
plugin's model call runs its new code against these recordings with
`doc_tools.utils.model_replay` and must return what the old code returned.
`tests/test_model_replay_goldens.py` proves each case is what it says it is.

Every response, section and rule here is invented. Nothing was recorded from a
model or from a document. No test calls a model; the generated client is used
only for its offline parser.

## Layout

```
model_replay/<plugin>/<case>/
  input.json       the sections the plugin is given, and the prompt file the
                   recording is keyed on (path and sha256 of its stripped text)
  recording.json   the model calls those sections make, in order, in the
                   format model_replay.Recording reads
  expected.json    what the plugin returns, through model_replay.canonical
                   (what run_leg keeps and compare_legs compares): one
                   DocumentNode per section, in section order
  raises.json      instead of expected.json, for incomplete_recording only:
                   the error compare_legs raises and its exact message
```

A case's leg is: one plugin instance, `augment` called on each section in
order, the list of results returned. The test file holds that leg per plugin
(`PLUGINS`), next to how a section becomes a call's arguments.

## The prompt is part of every key

The plugin sends the canonical prompt file's text as an argument, so the
prompt is in every call key. A change to the prompt file makes every call a
miss. The self-check reads the prompt's sha first and fails with that reason,
not with five misses. A prompt change is a change of expected output: it is
handled like any other (below).

## Cases

Four per plugin, plus one recording the harness must refuse.

| case | what it pins |
| --- | --- |
| `clean` | strict JSON, nothing else; the output is the response as given. The compliance section starts with an indent and ends with a newline, so the key pins the text exactly as the plugin passes it |
| `coerced` | responses only the parser's coercion reads (see below) |
| `recorded_error` | the call failed; the plugin returns its fallback |
| `same_call_twice` | two sections send the same text, with another call between; the two answers are served in recorded order |
| `incomplete_recording` | the recording lacks the second call; `compare_legs` refuses with `RecordingMismatch` |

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

## Changing a golden

The declared-pass lane (7f) never edits these files. When a step changes an
expected output on purpose, 7f sends the new expectation and its basis by
packet, and the author (lane tr) re-authors the case. A golden that changes
without that packet is a regression, not an update.

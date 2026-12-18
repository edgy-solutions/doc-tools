# Playbook structure fixtures and goldens

Every file here is invented. None describes a real system.

- `08_restore_cache.md` is the example in `docs/contracts/playbook-structure.md`
  section 8, byte for byte. A test holds the two together.
- `09_marker_forms.md` holds every warning marker form, and text that must not
  be read as a marker.
- `10_step_shapes.md` holds the ways a step continues and ends.
- `11_glossary.md` holds the glossary entry forms.

`<stem>.structure.json` is the golden for one fixture: each rule-found piece
with its kind, id, parent, 1-based inclusive line span and attributes. There
is one for each of the four files here and for each of tr's seven in
`../playbook_quality/`, which this directory does not edit.

The goldens were generated from the extractor and then read line by line, so
they record what it does. Two checks were written by hand instead: the table
in the contract's section 8, and tr's `*.expected.json`.

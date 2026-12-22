# Playbook structure: this lane's fixtures and generated goldens

Every file here is invented. None describes a real system.

The goldens for the build are tr's hand-written fixtures in
`../playbook_structure/`. This directory does not edit them. It holds what
those five files do not exercise:

- `09_marker_forms.md` holds every warning marker form, and the forms that are
  not on the marker list.
- `10_step_shapes.md` holds the ways a step continues and ends: a fenced block
  and bullets inside a step, sub-steps three deep, a warning in a sub-step, a
  lazy line, a fence at the margin, and a numbered line indented as code.
- `11_glossary.md` holds the term forms, and the forms that are not terms.

`<stem>.structure.json` is the generated golden for one file: each rule-found
piece with its kind, id, parent, 1-based inclusive line span and attributes,
and the text of each step, warning and term. There is one for each of the
three files here and for each of tr's seven chunk fixtures in
`../playbook_quality/`.

These goldens were generated from the extractor and then read line by line, so
they record what it does. They are not the hand-written check; tr's files are.

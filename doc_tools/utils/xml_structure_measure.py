"""What today's XML builder keeps of the pieces a module holds.

A measurement, not a check: it runs the rules in ``xml_structure`` and the
graph builder the XML ingest uses today on the same bytes, in memory, and
counts. It reads no store, writes nothing and returns no document text.

For each step and each warning piece, one of five outcomes. A piece's text is
compared block by block (one block per paragraph), whitespace ignored:

* ``own``: every block is the text of a node of the piece's kind and type. A
  two-paragraph warning kept as two warning nodes counts here.
* ``mistyped``: as ``own``, but the node is of another type. Today's builder
  has one warning class, so a caution or a note it keeps is kept as a warning.
* ``folded``: every block is somewhere in a text the builder wrote, but not as
  a node of its own: inside its parent step's text, for example.
* ``lost``: at least one block is in no text the builder wrote.
* ``empty``: the piece has no text of its own, a step holding only sub-steps for
  example. It has no words to find, so it is counted apart from ``lost``.
"""

from __future__ import annotations

import re

from rdflib import Graph, Literal, RDF, URIRef

from doc_tools.parsers.s1000d_rdf import data_module_graph
from doc_tools.utils import xml_structure as xs

_WS = re.compile(r"\s+")
OUTCOMES = ("own", "mistyped", "folded", "lost", "empty")


def _squeeze(value: str) -> str:
    return _WS.sub("", value)


def _local(term) -> str:
    return str(term).rsplit("#", 1)[-1].rsplit("/", 1)[-1]


def measure(raw: bytes, doc_id: str = "measure") -> dict:
    """Counts only. Raises what ``extract_xml_structure`` raises."""
    pieces = xs.extract_xml_structure(raw, doc_id)
    graph = Graph()
    graph.parse(data=data_module_graph(raw, doc_id), format="turtle")

    kinds: dict = {}
    for node, _, cls in graph.triples((None, RDF.type, None)):
        kinds.setdefault(_local(cls), set()).add(node)
    texts: dict = {}          # node -> the squeezed text literals on it
    everything: list[str] = []
    for node, _, value in graph:
        if isinstance(value, Literal) and isinstance(node, URIRef):
            texts.setdefault(node, []).append(_squeeze(str(value)))
            everything.append(_squeeze(str(value)))
    step_nodes = kinds.get("ProceduralStep", set())
    warning_nodes = kinds.get("Warning", set())

    def outcome(piece, nodes) -> str:
        blocks = [_squeeze(b) for b in piece.text.split("\n") if b.strip()]
        if not blocks:
            return "empty"
        if all(any(b in texts.get(n, ()) for n in nodes) for b in blocks):
            return "own"
        return "folded" if all(any(b in t for t in everything) for b in blocks) else "lost"

    out = {
        "source": xs.source_counts(raw),
        "builder_nodes": {"step": len(step_nodes), "warning": len(warning_nodes),
                          "caution": len(kinds.get("Caution", set())),
                          "note": len(kinds.get("Note", set()))},
        "step": {name: 0 for name in OUTCOMES},
    }
    for name in xs.WARNING_ELEMENTS:
        out[name] = {key: 0 for key in OUTCOMES}
    for piece in pieces:
        if piece.kind == "step":
            out["step"][outcome(piece, step_nodes)] += 1
        elif piece.kind == "warning":
            kind = piece.attrs["type"]
            got = outcome(piece, warning_nodes)
            # Today's builder has one warning class and no caution or note.
            if got == "own" and kind != "warning":
                got = "mistyped"
            out[kind][got] += 1
    return out

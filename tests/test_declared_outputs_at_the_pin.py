"""Every output we say is declared IS declared, at the pinned platform commit.

``PHANTOM_OUTPUTS`` lists the output classes no platform ontology declares yet.
Every other output a kind row names is a claim that the platform declares it.
Until this file that claim was a hand-kept set in ``tests/test_kind_registry.py``:
moving the pin BACK to a commit that lacks a class, while keeping the class off
the phantom list, left the suite green (the review of #276 planted exactly that
and it survived).

This test ties the list to the pin. It reads the ontologies of the commit in
``tests/pins/invincible-agent.ref`` -- resolved the way the overlay drift seal
resolves it: CI's checkout of the pin, or the sibling clone's git OBJECTS at
that sha, never a working tree -- and requires every non-phantom output to be
``a owl:Class`` there.

One direction only. A class the platform declares that is still on the phantom
list is not a defect here: taking a class off the list is a reviewed change.
"""
import io
import os
import subprocess
import tarfile
from pathlib import Path

import pytest
import rdflib
from rdflib.namespace import OWL, RDF

from doc_tools.utils.content_kind import KIND_MAPPING, PHANTOM_OUTPUTS
from tests.test_overlay_kind_drift import (
    OVERLAY_ENV,
    OVERLAY_SUBPATH,
    SIBLING_REPO,
    _read_pin,
    _resolve_overlay,
)

ONTOLOGY_SUBPATH = "setup/ontologies"


def _ontologies_from_pinned_objects(sibling, sha, scratch):
    """``setup/ontologies`` from ``sha``'s git objects in ``sibling``, or None."""
    arc = subprocess.run(
        ["git", "-C", str(sibling), "archive", sha, ONTOLOGY_SUBPATH],
        capture_output=True)
    if arc.returncode != 0:
        return None
    with tarfile.open(fileobj=io.BytesIO(arc.stdout)) as tf:
        for m in tf.getmembers():
            if not m.isfile():
                continue
            dest = (scratch / m.name).resolve()
            assert scratch.resolve() in dest.parents, f"unsafe tar member {m.name}"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(tf.extractfile(m).read())
    out = scratch / ONTOLOGY_SUBPATH
    return out if out.is_dir() else None


def _resolve_ontologies(scratch_factory):
    """The ontology directory at the PIN. Fails or skips as the drift seal does."""
    # The seal's resolver first: it proves the env ref equals the pin, fails in
    # CI when nothing resolves, and skips (as unrun) outside CI.
    overlay = _resolve_overlay(scratch_factory)
    if os.environ.get(OVERLAY_ENV):
        # CI checks the whole platform out at the pin; the overlay directory
        # is OVERLAY_SUBPATH below that checkout's root.
        root = overlay
        for _ in Path(OVERLAY_SUBPATH).parts:
            root = root.parent
        found = root / ONTOLOGY_SUBPATH
    else:
        found = _ontologies_from_pinned_objects(
            SIBLING_REPO, _read_pin(), scratch_factory.mktemp("ontologies-pin"))
    if found is None or not found.is_dir() or not list(found.glob("*.ttl")):
        pytest.fail(
            f"the overlay at the pin resolved but {ONTOLOGY_SUBPATH} at the same "
            f"commit did not ({found}). The declared-output check cannot run, "
            f"and an unrun check must not look green.")
    return found


def _declared_classes(ontology_dir):
    """Every ``a owl:Class`` subject, as the CURIE its own file spells it with."""
    curies = set()
    for ttl in sorted(ontology_dir.glob("*.ttl")):
        g = rdflib.Graph()
        g.parse(ttl, format="turtle")
        prefixes = sorted(((p, str(ns)) for p, ns in g.namespaces() if p),
                          key=lambda item: -len(item[1]))
        for subject in g.subjects(RDF.type, OWL.Class):
            iri = str(subject)
            for prefix, ns in prefixes:
                if iri.startswith(ns):
                    curies.add(f"{prefix}:{iri[len(ns):]}")
    return curies


@pytest.fixture(scope="module")
def declared(tmp_path_factory):
    return _declared_classes(_resolve_ontologies(tmp_path_factory))


def test_every_output_off_the_phantom_list_is_a_class_at_the_pin(declared):
    claimed = {o for e in KIND_MAPPING.values() for o in e.outputs}
    claimed -= set(PHANTOM_OUTPUTS)
    assert claimed, "no kind row claims a declared output; the check is vacuous"
    missing = sorted(claimed - declared)
    assert not missing, (
        f"{missing} are named as outputs and are not in PHANTOM_OUTPUTS, but no "
        f"ontology under {ONTOLOGY_SUBPATH} at the pinned platform commit "
        f"declares them `a owl:Class`. Either the pin is too old for the list, "
        f"or the class belongs on the phantom list.")


def test_the_reader_finds_a_class_and_only_a_class(tmp_path):
    """The reader is not vacuous: a class is found, a property is not."""
    (tmp_path / "x.ttl").write_text(
        "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
        "@prefix ex: <https://example.test/ns#> .\n"
        "ex:Widget a owl:Class .\n"
        "ex:hasPart a owl:ObjectProperty .\n",
        encoding="utf-8", newline="\n")
    found = _declared_classes(tmp_path)
    assert "ex:Widget" in found
    assert "ex:hasPart" not in found

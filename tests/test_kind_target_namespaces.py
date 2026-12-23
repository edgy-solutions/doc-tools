"""A kind row's target class is the class its first output names.

A row carries the same class twice: ``outputs`` holds it as a short name
(``mesh:PlaybookArtifact``) and ``target_ontology_class`` holds it as a full
IRI. Nothing compared the two, and for eleven rows they disagreed: the full IRI
used ``http://edgy-solutions.com/ontology/mesh#`` and ``.../ontology/pcn#``,
namespaces no platform ontology declares, while the platform expands ``mesh:``
and ``pcn:`` to the namespaces below. It was latent because the one plugin that
writes an edge from ``target_ontology_class`` is manufacturing, whose namespace
agreed. Found by Lane 1 on 2026-12-21, before the playbook class was declared.

The table is the platform's: each value is the ``@prefix`` line of the
ontology that declares the namespace, under ``setup/ontologies/`` there. It is
a cross-repo constant and this test cannot see their side; it makes the two
spellings inside THIS repo agree with each other and with the table.
"""
import pytest

from doc_tools.utils.content_kind import KIND_MAPPING
from doc_tools.utils.runbook_ingest import PREFIXES

PLATFORM_NAMESPACES = {
    "mesh": "http://invincible-agent/mesh#",
    "pcn": "http://internal/sustainment/pcn#",
    "mfg": "http://edgy-solutions.com/ontology/mfg#",
    "mil": "http://edgy-solutions.com/ontology/mil#",
    "training": "http://edgy-solutions.com/ontology/training#",
    # The maintenance reference ontology, declared by the platform's
    # maintenance_extension.ttl / mro_extension.ttl (`@prefix mro:`). Its
    # namespace ends in "/", not "#".
    "mro": "https://spec.industrialontologies.org/ontology/maintenance/MaintenanceReferenceOntology/",
}


@pytest.mark.parametrize("key", sorted(KIND_MAPPING))
def test_the_target_class_is_the_first_output_written_in_full(key):
    entry = KIND_MAPPING[key]
    prefix, _, local = entry.outputs[0].partition(":")
    assert entry.target_ontology_class == PLATFORM_NAMESPACES[prefix] + local


def test_every_output_uses_a_prefix_the_table_knows():
    used = {o.partition(":")[0] for e in KIND_MAPPING.values() for o in e.outputs}
    assert used == set(PLATFORM_NAMESPACES)


def test_the_table_agrees_with_the_runbook_prefix_table_where_they_overlap():
    shared = set(PLATFORM_NAMESPACES) & set(PREFIXES)
    assert shared == {"mesh"}
    assert all(PLATFORM_NAMESPACES[p] == PREFIXES[p] for p in shared)


def test_no_row_names_the_two_namespaces_nothing_declares():
    for key, entry in KIND_MAPPING.items():
        assert "edgy-solutions.com/ontology/mesh#" not in entry.target_ontology_class, key
        assert "edgy-solutions.com/ontology/pcn#" not in entry.target_ontology_class, key

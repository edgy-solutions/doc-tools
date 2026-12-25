"""The ``maintenance-procedure`` kind file (ADR-0104 step 4, ruled 2026-12-22).

The row gives the maintenance plugin's model pass a declaration. It is HELD OUT
of the kinds API and has no ingress prefix and no suffix. What it does NOT do
is stay inert at the resolver: see the way-in tests (c), which pin the door the
registration opens.
"""
import re
from pathlib import Path

import pytest

from doc_tools.api.kinds import HELD_OUT, held_out_entries, ingestable_kinds
from doc_tools.passes.dispatch import PassContext, run_passes_for_kind
from doc_tools.utils.content_kind import (
    KIND_MAPPING,
    UnclassifiableContentKindError,
    ingress_user_prefixes,
    kind_exclusions,
    processable_kinds,
    resolve_content_kind,
)
from doc_tools.utils.kind_files import BAML_CLIENT

KIND = "maintenance-procedure"
ROW = KIND_MAPPING[KIND]
MRO = "https://spec.industrialontologies.org/ontology/maintenance/MaintenanceReferenceOntology/"
KIND_FILE = Path(__file__).resolve().parents[1] / "doc_tools" / "kinds" / f"{KIND}.yaml"


# (a) the row loads with the ruled values ------------------------------------
def test_the_row_carries_the_ruled_values():
    assert ROW.kind_source_value == KIND and ROW.kind == KIND
    assert ROW.domain_type == "maintenance"            # lowercase, as ruled
    assert ROW.passes == ("maintenance.baml::ExtractMaintenanceProcedures",)
    assert ROW.outputs == ("mro:Procedure", "mro:ProcedureStep")
    assert ROW.target_ontology_class == MRO + "Procedure"
    assert ROW.baml_function == "ExtractMaintenanceProcedures"
    assert ROW.ingress_prefix is None
    assert not ROW.file_suffixes


def test_no_way_in_is_declared():
    assert KIND not in ingress_user_prefixes()
    text = KIND_FILE.read_text(encoding="utf-8")
    keys = set(re.findall(r"^([a-z_]+):", text, flags=re.M))
    assert "file_suffixes" not in keys
    # The label and review shape are the platform's: header comment, not keys.
    assert not keys & {"label", "review_shape"}
    assert "Maintenance procedure" in text and "2026-12-22" in text


# (b) the kinds API does not advertise it, and says why ----------------------
def test_the_kinds_api_holds_it_and_publishes_the_reason():
    # Without the hold, the BAML arm WOULD advertise it (as for work-instruction):
    # its only pass is a model pass, which processable_kinds() counts as runnable.
    assert KIND in processable_kinds()
    assert not [e for e in kind_exclusions() if e["kind"] == KIND]
    assert KIND in HELD_OUT
    assert KIND not in ingestable_kinds()
    row = next(r for r in held_out_entries() if r["kind"] == KIND)
    assert row["ruled"] == "2026-12-22"
    assert row["claimed_by"] == ["python_pass_dispatch"]
    assert "no sensor, job or asset delivers" in row["reason"]
    assert "sensor that names the kind" in row["unblocks_when"]
    assert "owner's word" in row["unblocks_when"]


# (c) THE WAY-IN QUESTION: what the resolver does with the kind --------------
def test_a_path_leaf_naming_the_kind_now_resolves_where_it_used_to_halt():
    """THIS IS THE DOOR THE REGISTRATION OPENS. Before this row, a drop whose
    path leaf was `maintenance-procedure` raised UnclassifiableContentKindError
    (the resolver HALTS on a table miss). Now it returns this row, and
    semantic_assets then takes the row's domain ("maintenance") and selects
    MaintenancePlugin, which makes the model call itself. The hold and the
    absent ingress_prefix keep the DOOR from advertising it and keep any sensor
    from delivering it; neither is a check at the resolver."""
    entry = resolve_content_kind(
        {"domain_type": "maintenance"},
        "maintenance/maintenance-procedure/pump-overhaul.pdf")
    assert entry is ROW and entry.domain_type == "maintenance"


def test_a_manifest_declaring_the_kind_now_resolves_where_it_used_to_halt():
    """Same door, by the other precedence arm (metadata beats path). Note it
    resolves with NO domain_type in the manifest: the row supplies it, so a
    sidecar with a null domain and this kind is now admissible downstream too
    (document_parser admits any registered kind), and the kind WINS over a
    disagreeing manifest domain (semantic_assets logs the disagreement)."""
    for meta in ({"content_kind": KIND},
                 {"content_kind": KIND, "domain_type": "maintenance"},
                 {"content_kind": KIND, "domain_type": "manufacturing"}):
        assert resolve_content_kind(meta, "ingress-user/pdf/ab/pump.pdf") is ROW


def test_a_maintenance_domain_drop_with_another_unknown_leaf_still_halts():
    with pytest.raises(UnclassifiableContentKindError):
        resolve_content_kind({"domain_type": "maintenance"},
                             "maintenance/maintenance-procedures/pump.pdf")


# (d) the existing maintenance kind is untouched -----------------------------
def test_s1000d_resolution_is_unchanged_for_an_xml_drop_in_the_domain():
    s1000d = KIND_MAPPING["s1000d-data-module"]
    assert resolve_content_kind(
        {"domain_type": "maintenance"},
        "maintenance/s1000d-data-module/dm.xml") is s1000d
    assert resolve_content_kind(
        {"content_kind": "s1000d-data-module", "domain_type": "maintenance"},
        "ingress-user/xml/ab/dm.xml") is s1000d
    # Declared-passes step 2b (#286): the row names the pass function.
    assert s1000d.passes == ("s1000d.data_module_graph",)
    assert s1000d.domain_type == "maintenance"
    assert s1000d.outputs == ("mil:DataModule",)


def test_nothing_looks_a_kind_up_by_domain():
    """Two rows now share the maintenance domain. A lookup domain -> kind would
    have become ambiguous; none exists (every consumer resolves kind -> row, and
    plugin selection is domain -> plugin, never domain -> kind)."""
    root = Path(__file__).resolve().parents[1] / "doc_tools"
    pattern = re.compile(r"(KIND_MAPPING|_BY_KIND)\.values\(\)[^\n]*domain_type\s*==|"
                         r"domain_type\s*==[^\n]*(KIND_MAPPING|_BY_KIND)\.values\(\)")
    hits = [str(p) for p in root.rglob("*.py")
            if "baml_client" not in p.parts and pattern.search(p.read_text(encoding="utf-8"))]
    assert hits == []


# (e) the pass resolves against the generated client -------------------------
def test_the_pass_is_a_method_of_the_generated_client():
    assert "def ExtractMaintenanceProcedures" in BAML_CLIENT.read_text(encoding="utf-8")


def test_the_dispatcher_records_baml_and_calls_nothing():
    results = run_passes_for_kind(KIND, PassContext(text="synthetic", doc_id="x"))
    assert [(r.name, r.status) for r in results] == [
        ("maintenance.baml::ExtractMaintenanceProcedures", "baml")]
    assert results[0].value is None

"""GET /kinds/processable: the image serves what it can RUN; the gateway never recomputes it."""
import base64
import json
import re
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from doc_tools.api.app import app
from doc_tools.api.kinds import (
    ARM_INGRESS_USER_XML,
    ARM_PYTHON_PASS,
    ingestable_kinds,
    processable_kinds_payload,
)
from doc_tools.utils import content_kind as ck

CODES = {ck.KIND_UNBUILT_PASS, ck.KIND_PASS_IS_A_CLASS, ck.KIND_PASS_UNRESOLVED,
         ck.KIND_PASS_NOT_CALLABLE, ck.KIND_NO_PASSES}


@pytest.fixture
def client():
    return TestClient(app)


def _unsigned_jwt(claims):
    """A well-formed, decodable, UNSIGNED JWT. Not a credential: `alg: none`
    with a literal signature segment, so it can never authenticate anywhere."""
    def seg(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return f"{seg({'alg': 'none', 'typ': 'JWT'})}.{seg(claims)}.not-a-signature"


def test_processable_kinds_is_still_a_sorted_tuple_and_is_the_python_pass_arm():
    # Pins: the refactor onto the shared predicate did not change the return
    # type/order, and the function is published as ONE ARM -- not as the answer.
    k = ck.processable_kinds()
    assert isinstance(k, tuple) and list(k) == sorted(k)
    assert processable_kinds_payload()["arms"][ARM_PYTHON_PASS] == list(k)


def test_partition_invariant_no_kind_missing_from_every_set():
    # Pins: no registered kind is INVISIBLE in the payload. Three places a kind
    # can land -- advertised, excluded (no arm can run it), or held out by ruling
    # -- and a kind in none of them is an omission a consumer cannot interpret.
    # `excluded` and `held_out` may OVERLAP, and today do: `xml` is both
    # unrunnable and held, which is why this is a cover, not a partition.
    p = processable_kinds_payload()
    registered = [e.kind for e in ck.KIND_MAPPING.values()]
    excl = [e["kind"] for e in p["excluded"]]
    held = [e["kind"] for e in p["held_out"]]
    assert len(set(p["kinds"])) == len(p["kinds"]) and len(set(excl)) == len(excl)
    assert len(set(held)) == len(held)
    assert not set(p["kinds"]) & set(excl), "a kind is both processable and excluded"
    assert not set(p["kinds"]) & set(held), "a held kind is being advertised"
    assert set(p["kinds"]) | set(excl) | set(held) == set(registered)
    assert p["registered_count"] == len(registered)


def test_kinds_is_the_union_of_the_arms_MINUS_the_hold_list():
    # The advertised list is not the raw union, and this assertion is the whole
    # reason `held_out` exists: arm membership is evidence that a PASS resolves,
    # never evidence that a DROP has travelled that path. Written as
    # union-minus-held rather than == sorted(union) because the two are equal
    # today (nothing held is claimed by an arm) and the day that stops being true
    # is exactly the day this test has to notice.
    p = processable_kinds_payload()
    union = set(p["arms"][ARM_PYTHON_PASS]) | set(p["arms"][ARM_INGRESS_USER_XML])
    held = {e["kind"] for e in p["held_out"]}
    assert p["kinds"] == sorted(union - held)
    assert p["kinds"] == list(ingestable_kinds()), (
        "the route and the publisher must serve ONE definition")


def test_both_arms_now_name_s1000d_and_the_union_still_carries_it():
    # THE FINDING THIS ROUTE EXISTS TO NOT REPEAT. Until declared-passes step 2
    # `processable_kinds()` excluded s1000d-data-module, because its pass was a
    # class and dispatch refuses a class by contract -- true of THAT ARM. But the
    # user-drop table routes the kind to that same class, and on 2026-10-16 ten
    # ODMRAD data modules completed all five stages of xml_graph_sync_job through
    # it. A door served the python-pass arm alone would have been told the
    # opposite of what the cluster did. The row now names a function, so the
    # arms agree on this kind; the union is still what the route serves, because
    # the next kind the arms disagree on must stay visible the same way.
    p = processable_kinds_payload()
    assert "s1000d-data-module" in p["arms"][ARM_PYTHON_PASS]
    assert "s1000d-data-module" in p["arms"][ARM_INGRESS_USER_XML]
    assert "s1000d-data-module" in p["kinds"], (
        "ten ODMRAD data modules were ingested end to end through this kind; a "
        "payload calling it unprocessable asserts a false fact about the image")
    assert "s1000d-data-module" not in [e["kind"] for e in p["excluded"]], (
        "a kind one arm routes is not excluded")


def test_every_exclusion_has_a_known_reason_and_a_detail_naming_the_pass():
    # Pins: a door that omits a kind must be able to say why.
    for e in ck.kind_exclusions():
        assert e["reason_code"] in CODES, e
        assert e["detail"], e
        if e["pass"] is not None:
            assert e["pass"] in e["detail"], e


def test_the_unbuilt_exclusions_carry_their_reasons_and_name_both_arms():
    # xml is the live OpenDDIL case: rev188-door-probe.xml declared it and HALTED
    # with this reason named, which is the halt working, not a gap. cad's row
    # (PR #114) deliberately landed ahead of its pass.
    by = {e["kind"]: e for e in processable_kinds_payload()["excluded"]}
    assert by["xml"]["reason_code"] == ck.KIND_UNBUILT_PASS
    assert by["cad"]["reason_code"] == ck.KIND_UNBUILT_PASS
    for kind in ("xml", "cad"):
        assert "ingress-user XML parser" in by[kind]["detail"], (
            "an exclusion must say NEITHER arm can run it, or a reader assumes "
            "only the python-pass arm was checked")


def test_route_body_equals_the_payload(client):
    r = client.get("/kinds/processable")
    assert r.status_code == 200
    assert r.json() == processable_kinds_payload()


def test_image_key_is_always_present_and_tracks_the_env(monkeypatch):
    # Pins: absent DOC_TOOLS_IMAGE is a STATE (None), never an omitted key or a git sha.
    monkeypatch.setenv("DOC_TOOLS_IMAGE", "reg/doc-tools@sha256:abc")
    p = processable_kinds_payload()
    assert "image" in p and p["image"] == "reg/doc-tools@sha256:abc"
    monkeypatch.delenv("DOC_TOOLS_IMAGE")
    p = processable_kinds_payload()
    assert "image" in p and p["image"] is None


def test_payload_is_deterministic_and_fingerprint_shape():
    a, b = processable_kinds_payload(), processable_kinds_payload()
    assert a == b
    assert re.fullmatch(r"sha256:[0-9a-f]{16}", a["registry_fingerprint"])


def test_healthz_is_200(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_no_authorization_header_is_served_and_MARKED_anonymous(client):
    # Pins the SDK's OBSERVE posture: absent header serves. The mark is the
    # point -- a tolerated anonymous call that nothing records is never fixed.
    r = client.get("/kinds/processable")
    assert r.status_code == 200
    assert r.headers["X-Mesh-Auth"] == "anonymous"


def test_a_bad_bearer_is_401_and_never_echoed(client):
    # "notatoken" does not decode at all, so it is JUDGED FALSE and refused
    # even with no verification key configured.
    r = client.get("/kinds/processable", headers={"Authorization": "Bearer notatoken"})
    assert r.status_code == 401
    assert "notatoken" not in r.text


def test_an_unjudgeable_bearer_is_admitted_and_marked_not_refused(client, monkeypatch):
    # THE FALSE-REFUSAL THIS AVOIDS: with no MESH_JWT_PUBLIC_KEY on the pod,
    # verify_bearer returns unverified for a GENUINE mint too ("no-verification-key").
    # Refusing that would 401 Lane 1's door for holding a real token.
    monkeypatch.delenv("MESH_JWT_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("KEYCLOAK_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("REQUIRE_TRANSPORT_AUTH", raising=False)
    r = client.get(
        "/kinds/processable",
        headers={"Authorization": "Bearer " + _unsigned_jwt({"email": "a@b.c"})},
    )
    assert r.status_code == 200
    assert r.headers["X-Mesh-Auth"] == "unverified:no-verification-key"


def test_require_posture_refuses_anonymous_but_never_the_health_probe(client, monkeypatch):
    # Pins the REQUIRE flip: it must not 401 the kubelet probe, or it kills the
    # pod it was meant to protect.
    monkeypatch.setenv("REQUIRE_TRANSPORT_AUTH", "true")
    assert client.get("/kinds/processable").status_code == 401
    assert client.get("/healthz").status_code == 200


def test_no_fastapi_under_the_api_package():
    # Pins: fastapi is not installed and the SDK dropped it on purpose.
    import doc_tools.api as pkg
    for f in Path(pkg.__file__).parent.glob("*.py"):
        assert "fastapi" not in f.read_text(encoding="utf-8").lower(), f.name


def test_payload_has_no_secret_ish_key_or_value(monkeypatch):
    monkeypatch.setenv("DOC_TOOLS_TEST_SECRET", "s3cr3t-value-xyz")
    p = processable_kinds_payload()
    word = re.compile(r"(^|_)(token|secret|key|password|pass|cred\w*)($|_)", re.I)
    assert not [k for k in p if word.search(k)], "secret-ish payload key"
    assert "s3cr3t-value-xyz" not in repr(p)


def _what_reaches(defs, asset_name, job_name):
    """Every way automation could run ``asset_name``, as readable strings; an
    empty list means none. Three doors (rev-a T5/T6): the asset's own
    automation_condition, a sensor whose asset_selection holds it, and any job
    a sensor or schedule launches whose assets include it -- the named job or
    any other. Raises if it read nothing, so a blind check cannot pass."""
    import dagster as dg
    key = dg.AssetKey(asset_name)
    graph = defs.resolve_asset_graph()
    assert graph.has(key), f"{asset_name} is not an asset in these definitions"
    out = []
    if graph.get(key).automation_condition is not None:
        out.append(f"{asset_name} declares an automation_condition")
    launched = set()
    for s in defs.sensors or []:
        if getattr(s, "asset_selection", None) is not None:
            if key in s.asset_selection.resolve(graph):
                out.append(f"sensor {s.name} selects {asset_name}")
            continue
        # A sensor's targets are the jobs it may launch (reading job_name on a
        # jobless sensor raises, so only targets are read).
        launched |= {t.job_name for t in s.targets}
    launched |= {s.target.job_name for s in (defs.schedules or [])}
    assert launched or defs.sensors or defs.schedules, "no automation read: the check is blind"
    for name in sorted(launched):
        keys = set(defs.resolve_job_def(name).asset_layer.selected_asset_keys)
        if name == job_name or key in keys:
            out.append(f"job {name} is launched and runs {asset_name}"
                       if key in keys else f"job {name} is launched")
    return out


def test_the_playbook_hold_names_the_built_source_that_nothing_launches():
    # Corrected 2026-12-22 (architect): the reason said no asset or job
    # delivered a playbook, which stopped being true when the source was built
    # on 2026-12-15 (#252). The text must name the job, and the job must be the
    # one registered; nothing may run the asset while the hold stands.
    from doc_tools.api.kinds import HELD_OUT
    from doc_tools import definitions
    from doc_tools.assets.playbook_ingestion import playbook_ingest_job

    row = HELD_OUT["playbook"]
    assert "never run" in row["reason"]
    assert "playbook_ingest_job" in row["evidence"]
    defs = definitions.defs
    assert playbook_ingest_job.name in {j.name for j in defs.jobs}
    assert defs.sensors, "no sensor read: the check is blind"
    reach = _what_reaches(defs, "ingest_playbook_repo", playbook_ingest_job.name)
    assert reach == [], (
        f"something runs the playbook source now ({reach}): the hold's reason is stale")


def _synthetic_playbook(**asset_kw):
    import dagster as dg

    @dg.asset(name="ingest_playbook_repo", **asset_kw)
    def _a():
        return None

    @dg.asset(name="other_asset")
    def _b():
        return None

    other_job = dg.define_asset_job("other_job", selection=[_b])

    @dg.sensor(job=other_job)
    def unrelated_sensor():
        return None

    return dg, _a, _b, other_job, unrelated_sensor


def test_the_reach_check_sees_an_automation_condition():
    dg, a, b, other_job, unrelated = _synthetic_playbook(
        automation_condition=__import__("dagster").AutomationCondition.eager())
    defs = dg.Definitions(assets=[a, b], jobs=[other_job], sensors=[unrelated])
    assert _what_reaches(defs, "ingest_playbook_repo", "playbook_ingest_job") == [
        "ingest_playbook_repo declares an automation_condition"]


def test_the_reach_check_sees_a_sensor_selecting_the_asset_with_no_job():
    dg, a, b, other_job, unrelated = _synthetic_playbook()

    @dg.sensor(asset_selection=[a])
    def selecting_sensor():
        return None

    defs = dg.Definitions(assets=[a, b], jobs=[other_job],
                          sensors=[unrelated, selecting_sensor])
    assert _what_reaches(defs, "ingest_playbook_repo", "playbook_ingest_job") == [
        "sensor selecting_sensor selects ingest_playbook_repo"]


def test_the_reach_check_sees_another_launched_job_that_runs_the_asset():
    dg, a, b, other_job, unrelated = _synthetic_playbook()
    sneaky = dg.define_asset_job("sneaky_job", selection=[a])
    sched = dg.ScheduleDefinition(job=sneaky, cron_schedule="0 0 * * *")
    defs = dg.Definitions(assets=[a, b], jobs=[other_job, sneaky],
                          sensors=[unrelated], schedules=[sched])
    assert _what_reaches(defs, "ingest_playbook_repo", "playbook_ingest_job") == [
        "job sneaky_job is launched and runs ingest_playbook_repo"]
    clean = dg.Definitions(assets=[a, b], jobs=[other_job], sensors=[unrelated])
    assert _what_reaches(clean, "ingest_playbook_repo", "playbook_ingest_job") == []

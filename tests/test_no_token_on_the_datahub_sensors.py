"""The DataHub token is not a field of a sensor component (ruled 2026-12-15).

Follow-up to the DDS/RabbitMQ fix. Both sensor components took
``datahub_token`` as a field that ``definitions.py`` filled from the
environment at import, so the component object held the token and showed it
in its repr and dump. The token is now read on each tick.
"""
import pytest
from dagster import build_sensor_context

from doc_tools.components import aitool_sensor, datahub_sensor

TOKEN = "hub-s3cr3t-token"
URL = "http://gms.example/api/graphql"
CASES = [(datahub_sensor, "DataHubSensorComponent"), (aitool_sensor, "AIToolSensorComponent")]
IDS = ["datahub", "aitool"]


def _sensor(mod, cls_name):
    comp = getattr(mod, cls_name)(datahub_gms_url=URL)
    return comp, comp.build_defs(None).sensors[0]


@pytest.mark.parametrize("mod,cls_name", CASES, ids=IDS)
def test_the_component_has_no_token_field_and_refuses_one(monkeypatch, mod, cls_name):
    monkeypatch.setenv("DATAHUB_TOKEN", TOKEN)
    cls = getattr(mod, cls_name)
    assert "datahub_token" not in cls.model_fields
    comp, _ = _sensor(mod, cls_name)
    assert TOKEN not in repr(comp) and TOKEN not in repr(comp.model_dump())
    with pytest.raises(Exception):
        cls(datahub_gms_url=URL, datahub_token=TOKEN)


def test_definitions_builds_the_live_sensor_without_a_token(monkeypatch):
    monkeypatch.setenv("DATAHUB_TOKEN", TOKEN)
    import importlib

    import doc_tools.definitions as d
    try:
        d = importlib.reload(d)
        assert TOKEN not in repr(d.datahub_sensor)
        assert TOKEN not in repr(d.datahub_sensor.model_dump())
    finally:
        monkeypatch.delenv("DATAHUB_TOKEN")
        importlib.reload(d)


@pytest.mark.parametrize("mod,cls_name", CASES, ids=IDS)
def test_the_token_is_read_on_each_tick(monkeypatch, mod, cls_name):
    monkeypatch.delenv("DATAHUB_TOKEN", raising=False)
    _, sensor = _sensor(mod, cls_name)
    seen = []

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": {"search": {"searchResults": []}}}

    def post(url, **k):
        seen.append((url, k["headers"]["Authorization"]))
        return Resp()

    monkeypatch.setattr(mod.requests, "post", post)
    # Set AFTER the component and its sensor exist: only a tick-time read sees it.
    monkeypatch.setenv("DATAHUB_TOKEN", TOKEN)
    list(sensor(build_sensor_context()) or [])
    monkeypatch.setenv("DATAHUB_TOKEN", TOKEN + "-rotated")
    list(sensor(build_sensor_context()) or [])
    assert seen == [(URL, f"Bearer {TOKEN}"), (URL, f"Bearer {TOKEN}-rotated")]

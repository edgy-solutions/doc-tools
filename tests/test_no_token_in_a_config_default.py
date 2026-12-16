"""A token never sits in a config default (ruled 2026-12-15).

A Dagster ``Config`` default is part of the job's config schema, so a token
read from the environment at import is published with the schema. The DDS and
RabbitMQ schema assets read ``git_token`` and ``datahub_token`` that way; they
now read both when the asset runs.
"""
import base64
import importlib
import subprocess
from unittest.mock import MagicMock

import pytest

from doc_tools.assets import dds_ingestion, rabbitmq_ingestion
from doc_tools.utils import git_clone

CASES = [
    (dds_ingestion, "DDSIngestionConfig", "ingest_dds_idl_schemas", "DDS_GIT_TOKEN"),
    (rabbitmq_ingestion, "RabbitMQIngestionConfig", "ingest_rabbitmq_schemas",
     "RABBITMQ_GIT_TOKEN"),
]
IDS = ["dds", "rabbitmq"]
GIT_TOKEN = "g1t-s3cr3t-token"
HUB_TOKEN = "hub-s3cr3t-token"


@pytest.mark.parametrize("mod,cfg_name,asset_name,git_env", CASES, ids=IDS)
def test_the_config_schema_carries_no_token_with_the_variables_set(
        monkeypatch, mod, cfg_name, asset_name, git_env):
    monkeypatch.setenv(git_env, GIT_TOKEN)
    monkeypatch.setenv("DATAHUB_TOKEN", HUB_TOKEN)
    try:
        fresh = importlib.reload(mod)
        cfg = getattr(fresh, cfg_name)
        assert fresh.GIT_TOKEN_ENV == git_env
        assert "git_token" not in cfg.model_fields
        assert "datahub_token" not in cfg.model_fields
        for text in (repr([f.default for f in cfg.model_fields.values()]),
                     repr(cfg.model_json_schema()), repr(cfg().model_dump())):
            assert GIT_TOKEN not in text and HUB_TOKEN not in text
    finally:
        monkeypatch.delenv(git_env)
        monkeypatch.delenv("DATAHUB_TOKEN")
        importlib.reload(mod)


def _run_asset(monkeypatch, mod, cfg_name, asset_name, run):
    emitters, logged = [], []
    monkeypatch.setattr(mod, "DatahubRestEmitter",
                        lambda **k: emitters.append(k) or MagicMock())
    monkeypatch.setattr(git_clone.subprocess, "run", run)
    monkeypatch.setattr(mod.logger, "error", lambda m, *a, **k: logged.append(str(m)))
    cfg = getattr(mod, cfg_name)(git_repo_url="https://git.example/ops/schemas.git")
    fn = getattr(mod, asset_name)
    fn = getattr(fn, "op", fn).compute_fn.decorated_fn if hasattr(fn, "op") else fn
    return cfg, fn, emitters, logged


@pytest.mark.parametrize("mod,cfg_name,asset_name,git_env", CASES, ids=IDS)
def test_tokens_are_read_at_run_time_and_never_reach_argv_error_or_log(
        monkeypatch, mod, cfg_name, asset_name, git_env):
    header = base64.b64encode(f"x-access-token:{GIT_TOKEN}".encode()).decode()
    seen = []

    def run(cmd, **k):
        seen.append((cmd, k.get("env") or {}))
        # A git that echoes both the token and the header it was given.
        raise subprocess.CalledProcessError(
            128, ["git"], stderr=f"fatal: {GIT_TOKEN} Basic {header}")

    cfg, fn, emitters, logged = _run_asset(monkeypatch, mod, cfg_name, asset_name, run)
    # Set AFTER the config object exists: only a run-time read can see them.
    monkeypatch.setenv(git_env, GIT_TOKEN)
    monkeypatch.setenv("DATAHUB_TOKEN", HUB_TOKEN)
    with pytest.raises(RuntimeError) as ei:
        fn(cfg)
    assert emitters == [{"gms_server": cfg.datahub_gms_url, "token": HUB_TOKEN}]
    cmd, env = seen[0]
    assert env["GIT_CONFIG_COUNT"] == "1" and env["GIT_CONFIG_KEY_0"] == "http.extraHeader"
    assert env["GIT_CONFIG_VALUE_0"] == f"Authorization: Basic {header}"
    assert logged
    # No cause AND no context: the CalledProcessError holds the unredacted stderr.
    assert ei.value.__cause__ is None and ei.value.__context__ is None
    for text in [str(ei.value), *logged, *cmd]:
        assert GIT_TOKEN not in text and header not in text
    assert all(HUB_TOKEN not in text for text in [str(ei.value), *logged, *cmd])


@pytest.mark.parametrize("mod,cfg_name,asset_name,git_env", CASES, ids=IDS)
def test_no_tokens_means_no_header_and_an_anonymous_emitter(
        monkeypatch, mod, cfg_name, asset_name, git_env):
    monkeypatch.delenv(git_env, raising=False)
    monkeypatch.delenv("DATAHUB_TOKEN", raising=False)
    seen = []

    def run(cmd, **k):
        seen.append((cmd, k.get("env") or {}))
        raise subprocess.CalledProcessError(128, ["git"], stderr="fatal: nope")

    cfg, fn, emitters, _ = _run_asset(monkeypatch, mod, cfg_name, asset_name, run)
    with pytest.raises(RuntimeError):
        fn(cfg)
    assert emitters[0]["token"] is None
    cmd, env = seen[0]
    assert "GIT_CONFIG_VALUE_0" not in env
    assert not any("extraHeader" in a for a in cmd)


@pytest.mark.parametrize("mod,cfg_name,asset_name,git_env", CASES, ids=IDS)
def test_the_asset_passes_its_branch_username_and_ssl_setting_to_the_clone(
        monkeypatch, mod, cfg_name, asset_name, git_env):
    seen = []

    def run(cmd, **k):
        seen.append((cmd, k.get("env") or {}))
        raise subprocess.CalledProcessError(128, ["git"], stderr="fatal: nope")

    _, fn, _, _ = _run_asset(monkeypatch, mod, cfg_name, asset_name, run)
    cfg = getattr(mod, cfg_name)(
        git_repo_url="https://git.example/ops/schemas.git", git_branch="release-7",
        git_token_username="deploy-bot", git_ssl_verify=False)
    monkeypatch.setenv(git_env, GIT_TOKEN)
    with pytest.raises(RuntimeError):
        fn(cfg)
    cmd, env = seen[0]
    assert cmd[:3] == ["git", "-c", "http.sslVerify=false"]
    assert cmd[3:8] == ["clone", "-b", "release-7", "--single-branch",
                        "https://git.example/ops/schemas.git"]
    header = base64.b64encode(f"deploy-bot:{GIT_TOKEN}".encode()).decode()
    assert env["GIT_CONFIG_VALUE_0"] == f"Authorization: Basic {header}"


def test_ssl_verify_off_and_the_clone_arguments(monkeypatch):
    seen = []
    monkeypatch.setattr(git_clone.subprocess, "run",
                        lambda cmd, **k: seen.append(cmd) or MagicMock())
    monkeypatch.delenv("X_TOKEN", raising=False)
    git_clone.clone_with_env_token("https://git.example/r.git", "dev", "/d", token_env="X_TOKEN",
                                   username="u", ssl_verify=False, logger=MagicMock())
    assert seen[0] == ["git", "-c", "http.sslVerify=false", "clone", "-b", "dev",
                       "--single-branch", "https://git.example/r.git", "/d"]

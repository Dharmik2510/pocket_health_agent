"""Shared fixtures: offline model + offline reviewer, isolated runtime dir, real kit files."""

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def offline_env(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "offline")
    monkeypatch.setenv("REVIEWER_PROVIDER", "offline")
    monkeypatch.setenv("DATABRICKS_TOKEN", "")
    monkeypatch.setenv("KIT_DIR", str(ROOT / "kit"))
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("PAYER_CHAOS_FAILURE_RATE", "0")
    yield


@pytest.fixture
def settings():
    from prior_auth.config import load_settings

    return load_settings()


@pytest.fixture
def services(settings):
    from prior_auth.services import Services

    return Services.build(settings, payer_rate_limit_override=0)


@pytest.fixture
def feed(services):
    return services.kit.load_feed()


@pytest.fixture
def playbook_path():
    return ROOT / "demo" / "reviewer_playbook.json"


os.environ.setdefault("PYTHONHASHSEED", "0")

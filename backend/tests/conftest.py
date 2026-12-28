"""Pytest fixtures: isolated temp data dir + fresh services per test."""
from __future__ import annotations

import os
import secrets
import tempfile
from pathlib import Path

import pytest

from backend.core.config import Settings, reset_settings_for_tests
from backend.core.secrets import SecretVault, reset_vault_for_tests
from backend.services.container import Services, reset_services_for_tests


@pytest.fixture
def tmp_data_dir(tmp_path):
    d = tmp_path / "loopdata"
    d.mkdir()
    return d


@pytest.fixture
def settings(tmp_data_dir):
    s = Settings(data_dir=tmp_data_dir, allowed_dirs=[], api_token=secrets.token_urlsafe(32), external_scanners=False)
    s.ensure_dirs()
    reset_settings_for_tests(s)
    return s


@pytest.fixture
def vault(settings):
    v = SecretVault(settings)
    reset_vault_for_tests(v)
    return v


@pytest.fixture
def services(settings, vault):
    svc = Services(settings)
    reset_services_for_tests(svc)
    yield svc
    svc.jobs.shutdown()


@pytest.fixture
def fixtures_dir(tmp_path):
    d = tmp_path / "fixtures"
    d.mkdir()
    return d
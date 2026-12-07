"""Fixtures for Layer 2 — Home Assistant integration tests.

Requires `pytest-homeassistant`. The parent conftest leaves this subtree out
when Home Assistant isn't installed. Import the harness directly rather than
through ``importorskip``: a skip here would report all of Layer 2 as one
skipped test and still pass.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from custom_components.infinitude_beyond.const import DOMAIN
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SSL
from pytest_homeassistant.common import MockConfigEntry

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
HOST = "test"
PORT = 3000
BASE = f"http://{HOST}:{PORT}"
ENTRY_DATA = {CONF_HOST: HOST, CONF_PORT: PORT, CONF_SSL: False}
UNIQUE_ID = f"{HOST}:{PORT}"


def _load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture
def mock_infinitude(aioclient_mock):
    """Stub the four Infinitude REST endpoints with happy-path fixtures."""
    aioclient_mock.get(f"{BASE}/api/status/", json=_load("status.json"))
    aioclient_mock.get(f"{BASE}/api/config/", json=_load("config.json"))
    aioclient_mock.get(f"{BASE}/energy.json", json=_load("energy.json"))
    aioclient_mock.get(f"{BASE}/profile.json", json=_load("profile.json"))
    return aioclient_mock


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """A config entry for the integration."""
    return MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, unique_id=UNIQUE_ID)

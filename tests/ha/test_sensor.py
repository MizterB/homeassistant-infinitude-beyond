"""Layer 2 — sensor registration."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from custom_components.infinitude_beyond.sensor import ZONE_SENSORS
from homeassistant.const import UnitOfTemperature
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM


def test_occupancy_sensor_gated_on_value():
    desc = next(d for d in ZONE_SENSORS if d.key == "occupancy")
    entity = MagicMock()
    entity.zone.occupancy = None
    assert desc.exists_fn(entity) is False
    entity.zone.occupancy = "occupied"
    assert desc.exists_fn(entity) is True


def test_hold_state_sensor_tolerates_missing_hold():
    # The 'hold' field is absent from the config document during some mode
    # transitions; before the guard, the state write crashed with
    # AttributeError: 'NoneType' object has no attribute 'value'.
    from custom_components.infinitude_beyond.infinitude.const import HoldState

    desc = next(d for d in ZONE_SENSORS if d.key == "hold_state")
    entity = MagicMock()
    entity.zone.hold_state = None
    assert desc.value_fn(entity) is None
    entity.zone.hold_state = HoldState.ON
    assert desc.value_fn(entity) == "on"


async def test_modulation_sensors_only_register_when_reported(
    hass, mock_infinitude, config_entry
):
    # The fixture system reports an IDU (furnacemodulating, with airflow) but no
    # ODU. So IDU modulation and Airflow register; ODU modulation does not,
    # rather than sitting on the device page as a permanent "unknown".
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    names = {
        s.attributes.get("friendly_name", "")
        for s in hass.states.async_all("sensor")
    }
    assert any(n.endswith("IDU modulation") for n in names)
    assert any(n.endswith("Airflow") for n in names)
    assert not any(n.endswith("ODU modulation") for n in names)


async def test_status_sensors_gate_and_use_key_based_ids(
    hass, mock_infinitude, config_entry
):
    # The fixture reports an IDU (furnace status) but no ODU and no heat source.
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    names = {s.attributes.get("friendly_name", "") for s in hass.states.async_all("sensor")}
    assert any(n.endswith("Furnace status") for n in names)
    assert not any(n.endswith("Heat pump status") for n in names)
    assert not any(n.endswith("Heat pump mode") for n in names)
    assert not any(n.endswith("Heat source") for n in names)

    # Translated sensors key on the description key, not the localized name.
    reg = er.async_get(hass)
    furnace = next(
        e
        for e in er.async_entries_for_config_entry(reg, config_entry.entry_id)
        if e.translation_key == "furnace_status"
    )
    assert furnace.unique_id == f"{config_entry.entry_id}_system_furnace_status"


async def test_humidity_sensor_per_enabled_zone(hass, mock_infinitude, config_entry):
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    humidity = [
        s
        for s in hass.states.async_all("sensor")
        if s.attributes.get("device_class") == "humidity"
    ]
    # Fixture enables zones 1 and 2, both reporting rh 42.
    assert len(humidity) == 2
    assert all(s.state == "42" for s in humidity)
    assert all(s.attributes.get("unit_of_measurement") == "%" for s in humidity)


async def test_vacation_sensor_registers_and_reports_state(
    hass, mock_infinitude, config_entry
):
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    reg = er.async_get(hass)
    vac = next(
        (
            e
            for e in er.async_entries_for_config_entry(reg, config_entry.entry_id)
            if e.translation_key == "vacation"
        ),
        None,
    )
    assert vac is not None
    assert vac.unique_id == f"{config_entry.entry_id}_system_vacation"
    # Fixture has vacat off -> disabled.
    assert hass.states.get(vac.entity_id).state == "disabled"


def _remock(mock, **status_overrides):
    """Re-register the Infinitude endpoints with status fields overridden."""
    base = "http://test:3000"
    fixtures = Path(__file__).resolve().parents[1] / "fixtures"
    payloads = {
        name: json.loads((fixtures / f"{name}.json").read_text())
        for name in ("status", "config", "energy", "profile")
    }
    for key, value in status_overrides.items():
        payloads["status"][key] = [value]
    mock.clear_requests()
    mock.get(f"{base}/api/status/", json=payloads["status"])
    mock.get(f"{base}/api/config/", json=payloads["config"])
    mock.get(f"{base}/energy.json", json=payloads["energy"])
    mock.get(f"{base}/profile.json", json=payloads["profile"])


@pytest.mark.parametrize(
    ("cfgem", "oat", "units", "value", "unit"),
    [
        # Infinitude reports oat in Fahrenheit even when cfgem is C.
        ("C", "46", METRIC_SYSTEM, 7.8, UnitOfTemperature.CELSIUS),
        ("C", "46", US_CUSTOMARY_SYSTEM, 46.0, UnitOfTemperature.FAHRENHEIT),
        ("F", "34", US_CUSTOMARY_SYSTEM, 34.0, UnitOfTemperature.FAHRENHEIT),
        ("F", "34", METRIC_SYSTEM, 1.1, UnitOfTemperature.CELSIUS),
    ],
)
async def test_outside_temperature_is_fahrenheit(
    hass, mock_infinitude, config_entry, cfgem, oat, units, value, unit
):
    hass.config.units = units
    _remock(mock_infinitude, cfgem=cfgem, oat=oat)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    outside = next(
        s
        for s in hass.states.async_all("sensor")
        if s.attributes.get("friendly_name", "").endswith("Outside temperature")
    )
    assert outside.attributes["unit_of_measurement"] == unit
    assert float(outside.state) == pytest.approx(value, abs=0.05)
    entry = er.async_get(hass).async_get(outside.entity_id)
    assert entry.options["sensor"]["suggested_display_precision"] == 1

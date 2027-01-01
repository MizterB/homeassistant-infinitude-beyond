"""Layer 2 — integration actions, called through Home Assistant."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from custom_components.infinitude_beyond.const import DOMAIN
from custom_components.infinitude_beyond.infinitude.const import HeatSource
from homeassistant.exceptions import ServiceNotSupported


@pytest.fixture
async def infinitude(hass, mock_infinitude, config_entry):
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    inf = hass.data[DOMAIN][config_entry.entry_id].infinitude
    inf.system.set_vacation = AsyncMock()
    inf.system.set_heat_source = AsyncMock()
    for zone in inf.zones.values():
        zone.set_hold_mode = AsyncMock()
    return inf


def _climates(hass) -> tuple[list[str], str]:
    """Entity ids of the zone thermostats, and of the Vacation entity."""
    ids = [s.entity_id for s in hass.states.async_all("climate")]
    vacation = next(i for i in ids if i.endswith("_vacation"))
    return [i for i in ids if i != vacation], vacation


@pytest.mark.parametrize("target", ["zone", "vacation"])
async def test_system_actions_work_from_either_entity(hass, infinitude, target):
    zones, vacation = _climates(hass)
    entity_id = vacation if target == "vacation" else zones[0]

    async def call(service, **data):
        await hass.services.async_call(
            DOMAIN, service, {"entity_id": entity_id, **data}, blocking=True
        )

    await call("set_vacation", enabled=True, heat=60)
    kwargs = infinitude.system.set_vacation.await_args.kwargs
    assert (kwargs["enabled"], kwargs["heat"]) == (True, 60)

    await call("clear_vacation")
    infinitude.system.set_vacation.assert_awaited_with(enabled=False)

    await call("set_heat_source", heat_source="heat_pump")
    infinitude.system.set_heat_source.assert_awaited_once_with(HeatSource.HEATPUMP)


async def test_vacation_times_without_an_offset_follow_dst(hass, infinitude):
    # The system reports -05:00, but New York is at -04:00 in July.
    await hass.config.async_set_time_zone("America/New_York")
    zones, _vacation = _climates(hass)
    await hass.services.async_call(
        DOMAIN,
        "set_vacation",
        {
            "entity_id": zones[0],
            "start": "2024-02-01 12:00:00",
            "end": "2024-07-01 12:00:00",
        },
        blocking=True,
    )
    kwargs = infinitude.system.set_vacation.await_args.kwargs
    assert kwargs["start"] == datetime(2024, 2, 1, 17, tzinfo=UTC)
    assert kwargs["end"] == datetime(2024, 7, 1, 16, tzinfo=UTC)


async def test_hold_mode_is_not_supported_on_the_vacation_entity(hass, infinitude):
    _zones, vacation = _climates(hass)
    with pytest.raises(ServiceNotSupported):
        await hass.services.async_call(
            DOMAIN,
            "set_hold_mode",
            {"entity_id": vacation, "mode": "hold"},
            blocking=True,
        )


async def test_hold_mode_for_all_skips_the_vacation_entity(hass, infinitude):
    zones, _vacation = _climates(hass)
    await hass.services.async_call(
        DOMAIN, "set_hold_mode", {"entity_id": "all", "mode": "hold"}, blocking=True
    )
    held = [z for z in infinitude.zones.values() if z.set_hold_mode.await_count]
    assert len(held) == len(zones)

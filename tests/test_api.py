"""Layer 1 unit tests for the vendored Infinitude API client.

These run with no Home Assistant dependency — just the client, a real in-process
aiohttp test server, and synthetic v1.7 fixtures (see conftest.py).

Tests are grouped into:
  * happy-path property/behavior coverage (should always pass), and
  * regression repros for known open bugs, marked xfail(strict=True) so they
    document the defect and will flip to a hard failure the moment the bug is
    fixed (telling us to drop the xfail).
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace

import infinitude.api as api_module
import pytest
from infinitude.const import (
    Activity,
    FanMode,
    HeatSource,
    HoldMode,
    HoldState,
    HVACMode,
    TemperatureUnit,
)


@pytest.fixture(autouse=True)
def _allow_local_sockets():
    """Layer 1 uses a real local aiohttp server.

    When pytest-socket is present (it ships with pytest-homeassistant-custom-
    component and blocks sockets session-wide), re-enable them for these tests.
    No-op in the HA-free environment where pytest-socket isn't installed.
    """
    try:
        import pytest_socket
    except ImportError:
        yield
        return
    pytest_socket.enable_socket()
    yield


# --------------------------------------------------------------------------- #
# Happy-path coverage
# --------------------------------------------------------------------------- #


async def test_connect_discovers_all_zones(infinitude):
    assert sorted(infinitude.zones.keys()) == [str(i) for i in range(1, 9)]
    assert infinitude.zones["1"].name == "Living Room"
    assert infinitude.zones["2"].name == "Bedroom"


async def test_zone_enabled_flags(infinitude):
    assert infinitude.zones["1"].enabled is True
    assert infinitude.zones["3"].enabled is False


async def test_system_profile(infinitude):
    sys = infinitude.system
    assert sys.brand == "Carrier"
    assert sys.model == "SYSTXCCITC01-A"
    assert sys.serial == "0000W000000"
    assert sys.temperature_unit is TemperatureUnit.FARENHEIT


async def test_system_hvac_and_outside_temp(infinitude):
    assert infinitude.system.hvac_mode is HVACMode.HEAT
    assert infinitude.system.temperature_outside == 34


async def test_idu_modulation(infinitude):
    # idu type is 'furnacemodulating' with opstat 35 in the fixture
    assert infinitude.system.idu_modulation == 35
    assert infinitude.system.airflow_cfm == 800.0
    assert infinitude.system.has_idu is True


async def test_odu_modulation(infinitude):
    # The fixture has no odu block, so there's nothing to report.
    assert infinitude.system.odu_modulation is None

    odu = infinitude._status["odu"] = {"type": "proteus"}
    odu["opstat"] = "45"
    assert infinitude.system.odu_modulation == 45
    odu["opstat"] = "dehumidify"
    assert infinitude.system.odu_modulation == 1
    odu["opstat"] = "off"
    assert infinitude.system.odu_modulation == 0

    # A unit type we don't read modulation from reports nothing.
    infinitude._status["odu"] = {"type": "ac2stg", "opstat": "60"}
    assert infinitude.system.odu_modulation is None


async def test_equipment_status_slugs(infinitude):
    # Known staging values map to slugs; opmode passes through.
    infinitude._status["idu"] = {"opstat": "Stage 1"}
    infinitude._status["odu"] = {"opstat": "Stage 3", "opmode": "heating"}
    assert infinitude.system.furnace_status == "stage_1"
    assert infinitude.system.heatpump_status == "stage_3"
    assert infinitude.system.heatpump_mode == "heating"


async def test_equipment_status_passthrough_and_absent(infinitude):
    # A value we didn't account for is passed through verbatim.
    infinitude._status["odu"] = {"opstat": "Turbo"}
    assert infinitude.system.heatpump_status == "Turbo"
    # No odu block -> nothing to report (sensor won't register).
    infinitude._status.pop("odu", None)
    assert infinitude.system.heatpump_status is None
    assert infinitude.system.heatpump_mode is None


async def test_heat_source_mapping(infinitude):
    for cfg, slug in (("system", "system"), ("idu only", "gas"), ("odu only", "heat_pump")):
        infinitude._config["heatsource"] = cfg
        assert infinitude.system.heat_source == slug
    # Unrecognized or missing config -> None (controlled set, no passthrough).
    infinitude._config["heatsource"] = "mystery"
    assert infinitude.system.heat_source is None
    infinitude._config.pop("heatsource", None)
    assert infinitude.system.heat_source is None


async def test_properties_tolerate_missing_payloads(infinitude):
    # An empty /api/status (or config) must not crash the entities.
    infinitude._status = None
    infinitude._config = None
    assert infinitude.system.humidifier_state is None
    assert infinitude.system.temperature_outside is None
    assert infinitude.system.vacation_state == "disabled"
    assert infinitude.zones["1"].temperature_current is None


async def test_temperature_outside_is_float_fahrenheit_with_celsius_cfgem(infinitude):
    infinitude._status["cfgem"] = "C"
    infinitude._status["oat"] = "46"
    assert infinitude.system.temperature_unit is TemperatureUnit.CELSIUS
    value = infinitude.system.temperature_outside
    assert isinstance(value, float)
    assert value == 46.0



async def test_set_heat_source_posts_config(infinitude):
    await infinitude.system.set_heat_source(HeatSource.HEATPUMP)
    assert _last_config_post(infinitude)["heatsource"] == ["odu only"]


async def test_activity_current_recognizes_vacation(infinitude):
    zstatus = next(z for z in infinitude._status["zones"]["zone"] if z["id"] == "1")
    zstatus["currentActivity"] = "vacation"
    assert infinitude.zones["1"].activity_current is Activity.VACATION


async def test_vacation_state_disabled_when_off(infinitude):
    assert infinitude.system.vacation_state == "disabled"


async def test_vacation_state_from_window(infinitude):
    # Fixture clock is 2024-01-15 08:00 (-05:00).
    cfg = infinitude._config
    cfg["vacat"] = "on"
    cfg["vacstart"], cfg["vacend"] = (
        "2024-01-01T00:00:00-05:00",
        "2024-02-01T00:00:00-05:00",
    )
    assert infinitude.system.vacation_state == "active"
    cfg["vacstart"], cfg["vacend"] = (
        "2024-06-01T00:00:00-05:00",
        "2024-07-01T00:00:00-05:00",
    )
    assert infinitude.system.vacation_state == "scheduled"
    cfg["vacstart"], cfg["vacend"] = (
        "2023-06-01T00:00:00-05:00",
        "2023-07-01T00:00:00-05:00",
    )
    assert infinitude.system.vacation_state == "ended"


async def test_vacation_state_active_via_zone_beats_stale_window(infinitude):
    # A zone reporting the vacation activity means active even if the stored
    # window looks past.
    cfg = infinitude._config
    cfg["vacat"] = "on"
    cfg["vacstart"], cfg["vacend"] = (
        "2023-01-01T00:00:00-05:00",
        "2023-02-01T00:00:00-05:00",
    )
    zstatus = next(z for z in infinitude._status["zones"]["zone"] if z["id"] == "1")
    zstatus["currentActivity"] = "vacation"
    assert infinitude.system.vacation_state == "active"


@pytest.mark.parametrize(
    "value",
    [
        "2024-06-01T21:00:00Z",
        "2024-06-01T21:00:00+00:00",
        "2024-06-01T21:00:00+0000",
        "2024-06-01T17:00:00-04:00",
    ],
)
async def test_vacation_start_converts_offset_to_local(infinitude, value):
    # Fixture localTime is -05:00, so each of these is 16:00 local.
    infinitude._config["vacstart"] = value
    start = infinitude.system.vacation_start
    assert (start.hour, start.minute) == (16, 0)
    assert start.utcoffset() == timedelta(hours=-5)


async def test_vacation_start_without_offset_is_local(infinitude):
    infinitude._config["vacstart"] = "2024-06-01T21:00"
    start = infinitude.system.vacation_start
    assert (start.hour, start.minute) == (21, 0)
    assert start.utcoffset() == timedelta(hours=-5)


def _last_config_post(infinitude):
    """Config the integration posted via the full-document save."""
    posts = [p for p in infinitude.posts if p["path"] == "/systems/infinitude"]
    return posts[-1]["json"]["system"][0]["config"][0]


def _capture_changes(infinitude, monkeypatch):
    """Capture the changes dict passed to modify_config."""
    captured: dict = {}

    async def fake(changes):
        captured.update(changes)

    monkeypatch.setattr(infinitude, "modify_config", fake)
    return captured


async def test_modify_config_posts_full_systems_document(infinitude):
    # The field change is applied onto the whole systems doc and posted back.
    await infinitude.modify_config({"mode": "cool"})
    assert _last_config_post(infinitude)["mode"] == ["cool"]


async def test_set_hvac_mode_writes_config(infinitude):
    await infinitude.system.set_hvac_mode(HVACMode.COOL)
    assert _last_config_post(infinitude)["mode"] == ["cool"]


async def test_set_vacation_enable_defaults_stale_window(infinitude, monkeypatch):
    # Stale placeholder window -> enabling installs a fresh one.
    infinitude._config["vacstart"] = "2012-01-1T21:00:00-00:00"
    infinitude._config["vacend"] = "2013-01-1T21:00:00-00:00"
    changes = _capture_changes(infinitude, monkeypatch)
    await infinitude.system.set_vacation(enabled=True)
    assert changes["vacat"] == "on"
    # Fixture clock is 08:00 (-05:00): next quarter hour, for seven days, in UTC.
    assert changes["vacstart"] == "2024-01-15T13:15:00Z"
    assert changes["vacend"] == "2024-01-22T13:15:00Z"


@pytest.mark.parametrize("stored", [None, "2012-01-1T21:00:00-00:00"])
async def test_set_vacation_enable_fills_in_missing_start(
    infinitude, monkeypatch, stored
):
    infinitude._config["vacstart"] = infinitude._config["vacend"] = stored
    changes = _capture_changes(infinitude, monkeypatch)
    await infinitude.system.set_vacation(enabled=True, end=datetime(2024, 2, 1, 12))
    assert changes["vacstart"] == "2024-01-15T13:15:00Z"
    assert changes["vacend"] == "2024-02-01T17:00:00Z"


@pytest.mark.parametrize("stored", [None, "2012-01-1T21:00:00-00:00"])
async def test_set_vacation_enable_fills_in_missing_end(
    infinitude, monkeypatch, stored
):
    infinitude._config["vacstart"] = infinitude._config["vacend"] = stored
    changes = _capture_changes(infinitude, monkeypatch)
    await infinitude.system.set_vacation(enabled=True, start=datetime(2024, 2, 1, 12))
    assert changes["vacstart"] == "2024-02-01T17:00:00Z"
    assert changes["vacend"] == "2024-02-08T17:00:00Z"


async def test_set_vacation_new_end_keeps_current_start(infinitude, monkeypatch):
    infinitude._config["vacstart"] = "2024-01-10T00:00:00Z"
    infinitude._config["vacend"] = "2024-01-20T00:00:00Z"
    changes = _capture_changes(infinitude, monkeypatch)
    await infinitude.system.set_vacation(enabled=True, end=datetime(2024, 2, 1, 12))
    assert changes == {"vacat": "on", "vacend": "2024-02-01T17:00:00Z"}


@pytest.mark.parametrize(
    "start",
    [
        datetime(2024, 2, 1, 12),
        datetime(2024, 2, 1, 12, tzinfo=timezone(timedelta(hours=-5))),
        datetime(2024, 2, 1, 17, tzinfo=UTC),
    ],
)
async def test_set_vacation_start_reads_back_as_the_same_time(
    infinitude, monkeypatch, start
):
    changes = _capture_changes(infinitude, monkeypatch)
    await infinitude.system.set_vacation(start=start)
    assert changes == {"vacstart": "2024-02-01T17:00:00Z"}
    infinitude._config.update(changes)
    assert infinitude.system.vacation_start == datetime(2024, 2, 1, 17, tzinfo=UTC)


async def test_set_vacation_keeps_valid_future_window(infinitude, monkeypatch):
    # A valid future window (fixture clock is 2024-01-15) is left untouched.
    infinitude._config["vacstart"] = "2024-06-01T00:00:00-05:00"
    infinitude._config["vacend"] = "2024-07-01T00:00:00-05:00"
    changes = _capture_changes(infinitude, monkeypatch)
    await infinitude.system.set_vacation(enabled=True)
    assert changes == {"vacat": "on"}


async def test_set_vacation_writes_setpoints_and_fan(infinitude, monkeypatch):
    changes = _capture_changes(infinitude, monkeypatch)
    await infinitude.system.set_vacation(heat=60, cool=80, fan=FanMode.LOW)
    assert changes == {"vacmint": "60.0", "vacmaxt": "80.0", "vacfan": "low"}


async def test_vacation_setpoints_parse_float_strings(infinitude):
    infinitude._config["vacmint"] = "60.0"
    infinitude._config["vacmaxt"] = "90.0"
    assert infinitude.system.vacation_heat == 60.0
    assert infinitude.system.vacation_cool == 90.0


async def test_set_vacation_disable(infinitude, monkeypatch):
    changes = _capture_changes(infinitude, monkeypatch)
    await infinitude.system.set_vacation(enabled=False)
    assert changes == {"vacat": "off"}


async def test_zone_temperatures(infinitude):
    zone = infinitude.zones["1"]
    assert zone.temperature_current == 70.0
    assert zone.temperature_cool == 75.0
    assert zone.temperature_heat == 68.0
    assert zone.fan_mode is FanMode.AUTO  # 'off' maps to AUTO


async def test_local_time_timezone(infinitude):
    # Fixture localTime carries a -05:00 offset.
    lt = infinitude.system.local_time
    assert lt.utcoffset().total_seconds() == -5 * 3600


def _fake_clock(monkeypatch, start: float) -> list[float]:
    """Drive the client's monotonic clock without touching the event loop's."""
    clock = [start]
    monkeypatch.setattr(api_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    return clock


async def test_connected_until_status_stops_advancing(infinitude, monkeypatch):
    clock = _fake_clock(monkeypatch, infinitude._status_advanced_at)
    assert infinitude.system.connected

    # Infinitude keeps serving the same saved status.
    clock[0] += api_module.STATUS_STALE_AFTER - 1
    await infinitude._update_status(dict(infinitude._status))
    assert infinitude.system.connected
    clock[0] += 1
    assert not infinitude.system.connected

    # The thermostat reports again.
    await infinitude._update_status(
        {**infinitude._status, "localTime": "2024-01-15T08:20:00-05:00"}
    )
    assert infinitude.system.connected


async def test_stale_status_warns_once_and_logs_recovery(
    infinitude, monkeypatch, caplog
):
    clock = _fake_clock(monkeypatch, infinitude._status_advanced_at)
    clock[0] += api_module.STATUS_STALE_AFTER
    with caplog.at_level(logging.INFO, logger=api_module.__name__):
        await infinitude.update()
        await infinitude.update()
        stale = [r for r in caplog.records if "has not reported" in r.message]
        assert len(stale) == 1 and stale[0].levelno == logging.WARNING

        # The server still serves the fixture localTime, so this looks like
        # an advance on the next update.
        infinitude._status["localTime"] = "2024-01-15T07:59:45-05:00"
        await infinitude.update()
        assert "reporting to Infinitude again" in caplog.text
    assert infinitude.system.connected


async def test_status_without_local_time_is_never_stale(infinitude, monkeypatch):
    clock = _fake_clock(monkeypatch, infinitude._status_advanced_at)
    infinitude._status.pop("localTime")
    clock[0] += api_module.STATUS_STALE_AFTER * 10
    assert infinitude.system.connected


async def test_scheduled_and_next_activity_computed(infinitude):
    # 2024-01-15T08:00 (Monday) with periods wake@06, away@08, home@17, sleep@22.
    # At exactly 08:00 the 'away' period starts -> next == away.
    zone = infinitude.zones["1"]
    assert zone.activity_next is not None
    assert zone.activity_next_start is not None
    assert zone.activity_scheduled is not None


async def test_hold_off_by_default(infinitude):
    zone = infinitude.zones["1"]
    assert zone.hold_state is HoldState.OFF
    assert zone.hold_mode is HoldMode.OFF


async def test_activity_next_missing_is_quiet(infinitude, caplog):
    # A config with no upcoming activity would previously warn "'None' is an
    # unknown Next Activity" on every coordinator refresh. Return None quietly
    # to match activity_current / activity_scheduled.
    zone = infinitude.zones["1"]
    zone._activity_next = None
    with caplog.at_level(logging.WARNING, logger="infinitude.api"):
        assert zone.activity_next is None
    assert not any(
        "unknown Next Activity" in rec.message for rec in caplog.records
    )


def _manual_activity(infinitude) -> dict:
    posts = [p for p in infinitude.posts if p["path"] == "/api/1/activity/manual"]
    assert posts, "expected a POST to the manual activity endpoint"
    return posts[-1]["data"]


async def test_set_temperature_posts_manual_activity(infinitude):
    # Fixture: system in heat, zone 1 htsp 68 / clsp 75.
    await infinitude.zones["1"].set_temperature(temperature=72)

    data = _manual_activity(infinitude)
    assert data["htsp"] == "72.0"
    assert data["clsp"] == "75.0"  # heat mode: the cool setpoint is left alone
    assert "fan" in data
    # set_temperature should also place a hold.
    assert any(p["path"] == "/api/1/hold" for p in infinitude.posts)


async def test_set_temperature_cool_mode_sets_only_clsp(infinitude):
    infinitude._config["mode"] = "cool"
    await infinitude.zones["1"].set_temperature(temperature=78)

    data = _manual_activity(infinitude)
    assert data["clsp"] == "78.0"
    assert data["htsp"] == "68.0"


async def test_set_temperature_pushes_other_setpoint_by_deadband(infinitude):
    # A single setpoint that would cross the other one pushes it out of the way.
    infinitude._config["cfgdead"] = "2"
    await infinitude.zones["1"].set_temperature(temperature=76)  # heat, clsp 75
    data = _manual_activity(infinitude)
    assert (data["htsp"], data["clsp"]) == ("76.0", "78.0")

    infinitude._config["mode"] = "cool"
    infinitude._config["cfgdead"] = "2"
    await infinitude.zones["1"].set_temperature(temperature=66)  # cool, htsp 68
    data = _manual_activity(infinitude)
    assert (data["htsp"], data["clsp"]) == ("64.0", "66.0")


async def test_set_temperature_without_deadband_never_inverts(infinitude):
    # No cfgdead in the fixture: pushed just far enough not to cross.
    await infinitude.zones["1"].set_temperature(temperature=77)
    data = _manual_activity(infinitude)
    assert (data["htsp"], data["clsp"]) == ("77.0", "77.0")


@pytest.mark.parametrize(
    ("mode", "missing", "expected"),
    [("heat", "clsp", ("70.0", "72.0")), ("cool", "htsp", ("68.0", "70.0"))],
)
async def test_set_temperature_with_other_setpoint_missing(
    infinitude, mode, missing, expected
):
    infinitude._config["mode"] = mode
    infinitude._config["cfgdead"] = "2"
    zone = next(z for z in infinitude._status["zones"]["zone"] if z["id"] == "1")
    del zone[missing]
    await infinitude.zones["1"].set_temperature(temperature=70)
    data = _manual_activity(infinitude)
    assert (data["htsp"], data["clsp"]) == expected


async def test_set_temperature_explicit_heat_and_cool_unchanged(infinitude):
    await infinitude.zones["1"].set_temperature(
        temperature_heat=66, temperature_cool=79
    )
    data = _manual_activity(infinitude)
    assert (data["htsp"], data["clsp"]) == ("66.0", "79.0")


async def test_set_temperature_rejects_inverted_pair_with_readable_message(infinitude):
    with pytest.raises(ValueError, match=r"\(80\).*\(70\)"):
        await infinitude.zones["1"].set_temperature(
            temperature_heat=80, temperature_cool=70
        )


async def test_set_fan_mode_posts_manual_activity(infinitude):
    await infinitude.zones["1"].set_fan_mode(FanMode.HIGH)

    activity_posts = [
        p for p in infinitude.posts if p["path"] == "/api/1/activity/manual"
    ]
    assert activity_posts[0]["data"]["fan"] == "high"


async def test_setpoint_waits_for_config_save_in_progress(infinitude):
    # Home Assistant can run both service calls at once. modify_config saves the
    # whole document it read, so a setpoint written in between would be lost.
    await asyncio.gather(
        infinitude.system.set_hvac_mode(HVACMode.COOL),
        infinitude.zones["1"].set_temperature(temperature=76),
    )
    assert [p["path"] for p in infinitude.posts] == [
        "/systems/infinitude",
        "/api/1/activity/manual",
        "/api/1/hold",
    ]


async def test_config_save_waits_for_setpoint_in_progress(infinitude):
    await asyncio.gather(
        infinitude.zones["1"].set_temperature(temperature=76),
        infinitude.system.set_hvac_mode(HVACMode.COOL),
    )
    assert [p["path"] for p in infinitude.posts] == [
        "/api/1/activity/manual",
        "/api/1/hold",
        "/systems/infinitude",
    ]


async def test_failed_config_save_does_not_block_later_writes(infinitude, monkeypatch):
    async def boom(*_):
        raise ConnectionError

    monkeypatch.setattr(infinitude, "_post_json", boom)
    with pytest.raises(ConnectionError):
        await infinitude.system.set_hvac_mode(HVACMode.COOL)
    async with asyncio.timeout(5):
        await infinitude.zones["1"].set_temperature(temperature=72)
    assert infinitude.posts[-1]["path"] == "/api/1/hold"


@pytest.mark.parametrize("write", ["setpoint", "config"])
async def test_hung_write_times_out_and_frees_later_writes(
    infinitude, monkeypatch, write
):
    real_post = infinitude._session.post
    hang = asyncio.Event()

    @asynccontextmanager
    async def hung_post(*_, **__):
        await hang.wait()
        yield

    monkeypatch.setattr(api_module, "WRITE_TIMEOUT", 0.05)
    monkeypatch.setattr(infinitude._session, "post", hung_post)
    async with asyncio.timeout(5):
        with pytest.raises(TimeoutError):
            if write == "setpoint":
                await infinitude.zones["1"].set_temperature(temperature=72)
            else:
                await infinitude.system.set_hvac_mode(HVACMode.COOL)

        monkeypatch.setattr(infinitude._session, "post", real_post)
        monkeypatch.setattr(api_module, "WRITE_TIMEOUT", 5)
        await infinitude.zones["1"].set_temperature(temperature=72)
    assert infinitude.posts[-1]["path"] == "/api/1/hold"


# --------------------------------------------------------------------------- #
# POST response handling (#38/#39)
# --------------------------------------------------------------------------- #


async def test_post_non_json_body_does_not_crash(infinitude):
    # Older Infinitude returns a non-JSON 200 body to a POST (the test server
    # sends "Success"); _post must swallow the parse failure, not raise.
    await infinitude.system.set_hvac_mode(HVACMode.HEAT)


async def test_post_empty_body_returns_none_and_warns(infinitude, caplog):
    # An empty body is the exact #38/#39 condition (orjson "char 0"). _post
    # returns None and logs a one-time hint to upgrade Infinitude.
    with caplog.at_level(logging.WARNING):
        result = await infinitude._post("/api/empty-test", {})
    assert result is None
    assert "upgrade" in caplog.text.lower()


async def test_get_raises_connection_error_on_failure(infinitude):
    # A failed GET must raise (not return None), so connect() can report a
    # connection problem instead of blowing up later in the fetchers (#20).
    with pytest.raises(ConnectionError):
        await infinitude._get("/api/fail")


# --------------------------------------------------------------------------- #
# Regression repros for open bugs (xfail until fixed)
# --------------------------------------------------------------------------- #


@pytest.mark.xfail(
    strict=True,
    reason="#18: _compare_data calls .keys() on a value that changed type "
    "(dict -> float). Drop xfail once _compare_data guards non-dict inputs.",
)
async def test_compare_data_handles_type_change(infinitude):
    # Mirrors the reported traceback: a previously-dict payload arrives as a float.
    diff = infinitude._compare_data({"energy": {"usage": 1}}, 5.0)
    assert diff is None or isinstance(diff, dict)


async def test_hold_until_prefers_config_otmr(infinitude):
    # Right after a timed hold, config carries otmr while status lags. hold_until
    # must read config first so the hold is reported as timed (UNTIL), not
    # indefinite. (Regression test for the "Hold indefinitely" mislabel.)
    zcfg = next(z for z in infinitude._config["zones"]["zone"] if z["id"] == "1")
    zcfg["hold"] = "on"
    zcfg["holdActivity"] = "manual"
    zcfg["otmr"] = "14:00"
    zstatus = next(z for z in infinitude._status["zones"]["zone"] if z["id"] == "1")
    zstatus["hold"] = "on"
    zstatus["otmr"] = {}  # not yet synced

    zone = infinitude.zones["1"]
    assert zone.hold_state is HoldState.ON
    assert zone.hold_mode is HoldMode.UNTIL


async def test_hold_until_normalizes_extended_hour(infinitude):
    zcfg = next(z for z in infinitude._config["zones"]["zone"] if z["id"] == "1")
    zcfg["hold"] = "on"
    zcfg["holdActivity"] = "manual"
    zcfg["otmr"] = "25:00"

    zone = infinitude.zones["1"]
    hold_until = zone.hold_until
    assert hold_until is not None
    assert hold_until.date() == infinitude.system.local_time.date() + timedelta(days=1)
    assert (hold_until.hour, hold_until.minute) == (1, 0)


async def test_hold_until_extended_hour_after_midnight(infinitude):
    # Read at 00:30, 25:00 is 01:00 the same day.
    infinitude._status["localTime"] = "2024-01-16T00:30:00-05:00"
    zcfg = next(z for z in infinitude._config["zones"]["zone"] if z["id"] == "1")
    zcfg["hold"] = "on"
    zcfg["holdActivity"] = "manual"
    zcfg["otmr"] = "25:00"

    hold_until = infinitude.zones["1"].hold_until
    assert hold_until is not None
    assert hold_until.isoformat() == "2024-01-16T01:00:00-05:00"


async def test_hold_indefinite_when_otmr_forever(infinitude):
    # Infinitude stores otmr="forever" for an indefinite hold. hold_until must
    # treat that as no time component (and not crash on split(":")).
    zcfg = next(z for z in infinitude._config["zones"]["zone"] if z["id"] == "1")
    zcfg["hold"] = "on"
    zcfg["holdActivity"] = "manual"
    zcfg["otmr"] = "forever"

    zone = infinitude.zones["1"]
    assert zone.hold_until is None
    assert zone.hold_mode is HoldMode.INDEFINITE


class _LoopGuard(BaseException):
    """Raised to break out of an unbounded day-walk.

    Subclasses BaseException (not Exception) so _update_activities's broad
    ``except Exception`` cannot swallow it -- it propagates out to the test.
    """


async def test_update_activities_terminates_without_schedule(infinitude, monkeypatch):
    # Swap zone 1 to a fully-disabled schedule (simplified, as connect() stores it).
    from tests.conftest import load_fixture

    no_sched = infinitude._simplify_json(load_fixture("config_no_schedule.json")["data"])
    infinitude._config = no_sched
    zone = infinitude.zones["1"]

    # The loop advances one day per iteration via timedelta(days=1). Count only
    # those day advances (local_timezone also builds timedeltas) and trip a guard
    # past a week -- a bounded (<=7-day) walk never gets there; the old unbounded
    # loop would spin into the millions.
    day_steps = {"n": 0}

    def counting_timedelta(*args, **kwargs):
        if kwargs.get("days"):
            day_steps["n"] += 1
            if day_steps["n"] > 8:
                raise _LoopGuard
        return timedelta(*args, **kwargs)

    monkeypatch.setattr(api_module, "timedelta", counting_timedelta)

    walked_unbounded = False
    try:
        zone._update_activities()
    except _LoopGuard:
        walked_unbounded = True

    assert not walked_unbounded, "_update_activities walked past a week (unbounded)"
    assert zone.activity_next is None  # no enabled schedule -> no next activity


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (HoldMode.UNTIL, {"hold": HoldState.ON.value, "until": "forever"}),
        (HoldMode.INDEFINITE, {"hold": HoldState.ON.value, "until": "forever"}),
        (HoldMode.OFF, {"hold": HoldState.OFF.value, "until": ""}),
    ],
)
async def test_set_hold_mode_without_next_activity(infinitude, mode, expected):
    from tests.conftest import load_fixture

    infinitude._config = infinitude._simplify_json(
        load_fixture("config_no_schedule.json")["data"]
    )
    zone = infinitude.zones["1"]
    zone._update_activities()
    assert zone.activity_next_start is None

    await zone.set_hold_mode(mode=mode)

    hold = [p for p in infinitude.posts if p["path"] == "/api/1/hold"][-1]["data"]
    assert {key: hold[key] for key in expected} == expected


async def test_update_activities_handles_after_midnight_wrap(infinitude):
    # A period whose time wraps past midnight (sleep@00:00 listed after wake@06:00)
    # belongs to the next day, not the same day. The fixture clock is Monday 08:00,
    # so the active activity is wake -- not the midnight sleep entry (#47).
    days = [
        "Sunday",
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
    ]
    zcfg = next(z for z in infinitude._config["zones"]["zone"] if z["id"] == "1")
    zcfg["program"]["day"] = [
        {
            "id": d,
            "period": [
                {"id": "1", "time": "06:00", "activity": "wake", "enabled": "on"},
                {"id": "2", "time": "00:00", "activity": "sleep", "enabled": "on"},
            ],
        }
        for d in days
    ]

    zone = infinitude.zones["1"]
    zone._update_activities()

    assert zone.activity_scheduled is Activity.WAKE
    assert zone.activity_next is Activity.SLEEP

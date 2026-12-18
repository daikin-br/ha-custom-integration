"""Tests for the Daikin Climate custom component."""

from datetime import timedelta
import importlib.util
import json
import logging
from unittest.mock import AsyncMock, MagicMock, patch

from pyiotdevice import (
    CommunicationErrorException,
    InvalidDataException,
    map_fan_speed,
    map_hvac_mode,
    prepare_device_payload,
)
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.daikin_br import climate as climate_module
from custom_components.daikin_br.climate import (
    SWING_COANDA,
    DaikinClimate,
    async_setup_entry,
    map_swing_mode,
)
from custom_components.daikin_br.const import DOMAIN, POLL_INTERVAL
from custom_components.daikin_br.coordinator import DaikinDataUpdateCoordinator
from homeassistant.components.climate import (
    PRESET_BOOST,
    PRESET_ECO,
    PRESET_NONE,
    SWING_OFF,
    SWING_VERTICAL,
    ClimateEntity,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityPlatformState
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM


# pylint: disable=redefined-outer-name, too-few-public-methods
# pylint: disable=too-many-instance-attributes, too-many-lines
# pylint: disable=protected-access
@pytest.fixture
def dummy_coordinator(hass: HomeAssistant):
    """Create a dummy coordinator for testing purposes."""
    coordinator = MagicMock()
    coordinator.data = {"port1": {"fw_ver": "1.0.0"}}
    coordinator.hass = hass
    coordinator.last_update_success = True
    coordinator.async_request_refresh = AsyncMock()
    return coordinator


@pytest.fixture
def mock_config_entry(dummy_coordinator):
    """Fixture to create a valid Home Assistant config entry with runtime_data."""
    entry_data = {
        "device_apn": "TEST_APN",
        "host": "192.168.1.100",
        "api_key": "VALID_KEY",
        "device_name": "TEST DEVICE",
    }

    entry = MagicMock(spec=ConfigEntry)
    entry.domain = DOMAIN
    entry.data = entry_data
    entry.unique_id = "test_entry_id"
    entry.entry_id = "mock_entry_id"
    entry.source = "user"
    entry.runtime_data = dummy_coordinator  # Set runtime_data for access in tests

    return entry


@pytest.fixture
async def coordinator_climate(hass: HomeAssistant, mock_config_entry, request):
    """Use the real coordinator with the Climate update listener registered."""
    coordinator = DaikinDataUpdateCoordinator(
        hass,
        None,
        device_apn="TEST_APN",
        update_method=AsyncMock(),
        update_interval=timedelta(seconds=POLL_INTERVAL),
    )
    coordinator.data = {"port1": {"fw_ver": "1.0.0", "power": 0}}
    if getattr(request, "param", False):
        coordinator.data["port1"]["coanda"] = 0
    mock_config_entry.runtime_data = coordinator
    entity = DaikinClimate(mock_config_entry)
    entity.hass = hass
    entity.entity_id = "climate.test_device"
    entity.async_write_ha_state = MagicMock()
    remove_listener = coordinator.async_add_listener(entity._handle_coordinator_update)
    try:
        yield entity
    finally:
        remove_listener()
        await coordinator.async_shutdown()


@pytest.mark.asyncio
async def test_async_setup_entry_success(
    hass: HomeAssistant, mock_config_entry
) -> None:
    """Test that async_setup_entry sets up the climate entity."""
    # Create a dummy async_add_entities as a MagicMock instead of AsyncMock
    async_add_entities = MagicMock()

    # Ensure that the runtime_data on the config entry (provided by mock_config_entry)
    # has an async_request_refresh method.
    mock_config_entry.runtime_data.async_request_refresh = AsyncMock()

    await async_setup_entry(hass, mock_config_entry, async_add_entities)

    # Verify that async_add_entities was called correctly
    async_add_entities.assert_called_once()
    args, _kwargs = async_add_entities.call_args
    assert isinstance(args[0], list)
    assert len(args[0]) == 1
    climate_entity = args[0][0]
    assert isinstance(climate_entity, DaikinClimate)

    # Verify that the coordinator's async_request_refresh was awaited
    mock_config_entry.runtime_data.async_request_refresh.assert_awaited_once()


@pytest.mark.asyncio
async def test_async_set_hvac_mode(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, mock_config_entry
) -> None:
    """Test setting various HVAC modes in DaikinClimate."""
    # Create the DaikinClimate entity using the config entry.
    climate_entity = DaikinClimate(mock_config_entry)
    climate_entity.hass = hass  # Ensure hass is set on the entity

    # Patch set_thing_state to be an AsyncMock.
    climate_entity.set_thing_state = AsyncMock()

    # Define expected HVAC mode mappings and corresponding JSON payloads.
    test_cases = {
        HVACMode.OFF: json.dumps({"port1": {"power": 0}}),
        HVACMode.FAN_ONLY: json.dumps({"port1": {"mode": 6, "power": 1}}),
        HVACMode.COOL: json.dumps({"port1": {"mode": 3, "power": 1}}),
        HVACMode.DRY: json.dumps({"port1": {"mode": 2, "power": 1, "fan": 17}}),
        HVACMode.HEAT: json.dumps({"port1": {"mode": 4, "power": 1}}),
        HVACMode.AUTO: json.dumps({"port1": {"mode": 1, "power": 1}}),
    }

    # Test each valid HVAC mode.
    for hvac_mode, expected_json in test_cases.items():
        await climate_entity.async_set_hvac_mode(hvac_mode)
        climate_entity.set_thing_state.assert_awaited_once_with(expected_json)
        climate_entity.set_thing_state.reset_mock()

    # Test an unsupported HVAC mode.
    await climate_entity.async_set_hvac_mode("INVALID_MODE")
    assert "Unsupported HVAC mode: INVALID_MODE" in caplog.text
    assert climate_entity.set_thing_state.call_count == 0


@pytest.mark.asyncio
async def test_async_set_fan_mode(
    monkeypatch: pytest.MonkeyPatch,
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry,
) -> None:
    """Test setting various fan modes in DaikinClimate."""
    # Initialize DaikinClimate instance using the mock config entry.
    climate_entity = DaikinClimate(mock_config_entry)
    climate_entity.hass = hass
    climate_entity.entity_id = "climate.test_device"

    # Patch set_thing_state to be an AsyncMock.
    climate_entity.set_thing_state = AsyncMock()

    # Set log capture level.
    caplog.set_level("DEBUG")

    # --- Test valid fan modes when HVAC mode is COOL ---
    monkeypatch.setattr(climate_entity, "_hvac_mode", HVACMode.COOL)
    assert climate_entity.hvac_mode == HVACMode.COOL, (
        f"Expected HVAC mode COOL, got {climate_entity.hvac_mode}"
    )

    test_cases = {
        "auto": {"port1": {"fan": 17}},
        "high": {"port1": {"fan": 7}},
        "medium_high": {"port1": {"fan": 6}},
        "medium": {"port1": {"fan": 5}},
        "low_medium": {"port1": {"fan": 4}},
        "low": {"port1": {"fan": 3}},
        "quiet": {"port1": {"fan": 18}},
    }

    for fan_mode, expected_data in test_cases.items():
        expected_json = json.dumps(expected_data)
        await climate_entity.async_set_fan_mode(fan_mode)
        climate_entity.set_thing_state.assert_called_once_with(expected_json)
        climate_entity.set_thing_state.reset_mock()

    # --- Test fan mode change when HVAC mode is DRY (should not send command) ---
    monkeypatch.setattr(climate_entity, "_hvac_mode", HVACMode.DRY)
    assert climate_entity.hvac_mode == HVACMode.DRY, (
        f"Expected HVAC mode DRY, got {climate_entity.hvac_mode}"
    )
    caplog.clear()
    await climate_entity.async_set_fan_mode("medium")
    # Assert that no command is sent when in DRY mode.
    assert climate_entity.set_thing_state.call_count == 0

    # --- Test unsupported fan mode when HVAC mode is COOL ---
    monkeypatch.setattr(climate_entity, "_hvac_mode", HVACMode.COOL)
    caplog.clear()
    await climate_entity.async_set_fan_mode("INVALID_MODE")
    # Assert that no command is sent.
    assert climate_entity.set_thing_state.call_count == 0
    # Assert that an error log was recorded.
    assert any("Unsupported fan mode" in record.message for record in caplog.records)

    # --- Test fan mode change when Preset is PowerChill (should not send command) ---
    monkeypatch.setattr(climate_entity, "_attr_preset_mode", PRESET_BOOST)
    assert climate_entity.preset_mode == PRESET_BOOST, (
        f"Expected Preset PowerChill, got {climate_entity.preset_mode}"
    )
    caplog.clear()

    # Attempt to change fan mode while in PowerChill preset mode
    await climate_entity.async_set_fan_mode("medium")

    # Assert that no command is sent when in PowerChill preset mode
    assert climate_entity.set_thing_state.call_count == 0

    # Assert that an appropriate log message was generated
    assert any(
        "Fan mode change operation is not permitted when PowerChill is enabled"
        in message
        for message in caplog.messages
    ), "Expected log not found"


@pytest.mark.asyncio
async def test_async_set_temperature(
    monkeypatch: pytest.MonkeyPatch,
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry,
) -> None:
    """Test setting various temperature values in DaikinClimate."""
    # Create the climate entity using the mock config entry.
    climate_entity = DaikinClimate(mock_config_entry)
    climate_entity.hass = hass
    climate_entity.entity_id = "climate.test_device"

    # Patch set_thing_state (which sends the command) and async_write_ha_state.
    climate_entity.set_thing_state = AsyncMock()
    climate_entity.async_write_ha_state = MagicMock()

    caplog.set_level("DEBUG")

    # --- Test valid temperature in HEAT mode (within the range of 10-30°C) ---
    monkeypatch.setattr(climate_entity, "_hvac_mode", HVACMode.HEAT)
    valid_temp = 18
    expected_json = json.dumps({"port1": {"temperature": valid_temp}})
    await climate_entity.async_set_temperature(**{ATTR_TEMPERATURE: valid_temp})
    climate_entity.set_thing_state.assert_called_once_with(expected_json)
    climate_entity.set_thing_state.reset_mock()

    # # --- Test temperature below range in HEAT mode (should not send command) ---
    caplog.clear()
    await climate_entity.async_set_temperature(**{ATTR_TEMPERATURE: 9})
    # No command should be sent if temperature is out of range (below 10).
    climate_entity.set_thing_state.assert_not_called()

    # # --- Test temperature above range in HEAT mode (should not send command) ---
    caplog.clear()
    await climate_entity.async_set_temperature(**{ATTR_TEMPERATURE: 31})
    # No command should be sent if temperature is out of range (above 30).
    climate_entity.set_thing_state.assert_not_called()

    # --- Verify if the correct error was logged when the temperature is out of range ---
    assert any("Temperature" in record.message for record in caplog.records), (
        "Expected error log not found for out-of-range temperature"
    )

    # --- Test valid temperature in AUTO mode (within the range of 18-30°C) ---
    monkeypatch.setattr(climate_entity, "_hvac_mode", HVACMode.AUTO)
    valid_temp = 18
    expected_json = json.dumps({"port1": {"temperature": valid_temp}})
    await climate_entity.async_set_temperature(**{ATTR_TEMPERATURE: valid_temp})
    climate_entity.set_thing_state.assert_called_once_with(expected_json)
    climate_entity.set_thing_state.reset_mock()

    # --- Test temperature below range in AUTO mode (should not send command) ---
    caplog.clear()
    await climate_entity.async_set_temperature(**{ATTR_TEMPERATURE: 17})
    # No command should be sent if temperature is out of range (below 18).
    climate_entity.set_thing_state.assert_not_called()

    # --- Test temperature above range in AUTO mode (should not send command) ---
    caplog.clear()
    await climate_entity.async_set_temperature(**{ATTR_TEMPERATURE: 31})
    # No command should be sent if temperature is out of range (above 30).
    climate_entity.set_thing_state.assert_not_called()

    # --- Verify if the correct error was logged when the temperature is out of range ---
    assert any("Temperature" in record.message for record in caplog.records), (
        "Expected error log not found for out-of-range temperature"
    )

    # --- Test valid temperature in COOL mode ---
    monkeypatch.setattr(climate_entity, "_hvac_mode", HVACMode.COOL)
    valid_temp = 22
    expected_json = json.dumps({"port1": {"temperature": valid_temp}})
    await climate_entity.async_set_temperature(**{ATTR_TEMPERATURE: valid_temp})
    climate_entity.set_thing_state.assert_called_once_with(expected_json)
    climate_entity.set_thing_state.reset_mock()

    # --- Test temperature below range in COOL mode ---
    caplog.clear()
    await climate_entity.async_set_temperature(**{ATTR_TEMPERATURE: 10})
    # No command should be sent if temperature is out of range.
    climate_entity.set_thing_state.assert_not_called()

    # --- Test temperature above range in COOL mode ---
    caplog.clear()
    await climate_entity.async_set_temperature(**{ATTR_TEMPERATURE: 35})
    climate_entity.set_thing_state.assert_not_called()

    # --- Test temperature setting in FAN_ONLY mode (should not send command) ---
    monkeypatch.setattr(climate_entity, "_hvac_mode", HVACMode.FAN_ONLY)
    caplog.clear()
    await climate_entity.async_set_temperature(**{ATTR_TEMPERATURE: 24})
    climate_entity.set_thing_state.assert_not_called()

    # --- Test temperature setting in DRY mode (should not send command) ---
    monkeypatch.setattr(climate_entity, "_hvac_mode", HVACMode.DRY)
    caplog.clear()
    await climate_entity.async_set_temperature(**{ATTR_TEMPERATURE: 25})
    climate_entity.set_thing_state.assert_not_called()

    # --- Test missing temperature attribute ---
    caplog.clear()
    await climate_entity.async_set_temperature()
    climate_entity.set_thing_state.assert_not_called()

    # --- Test temperature setting when Preset is PowerChill (should not send command) ---
    monkeypatch.setattr(climate_entity, "_attr_preset_mode", PRESET_BOOST)
    caplog.clear()
    await climate_entity.async_set_temperature(**{ATTR_TEMPERATURE: 25})
    climate_entity.set_thing_state.assert_not_called()

    # --- Test missing temperature attribute ---
    caplog.clear()
    await climate_entity.async_set_temperature()
    climate_entity.set_thing_state.assert_not_called()


@pytest.mark.asyncio
async def test_async_set_preset_mode(
    monkeypatch: pytest.MonkeyPatch,
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry,
) -> None:
    """Test setting preset modes in DaikinClimate."""
    # Create DaikinClimate instance using the mock config entry.
    climate_entity = DaikinClimate(mock_config_entry)
    climate_entity.hass = hass
    climate_entity.entity_id = "climate.test_device"

    # Patch schedule_update_ha_state (synchronous) and set_thing_state (async).
    climate_entity.schedule_update_ha_state = MagicMock()
    climate_entity.set_thing_state = AsyncMock()

    caplog.set_level("DEBUG")

    # --- Test when device is ON ---
    # Simulate device is ON by setting the internal _power_state.
    monkeypatch.setattr(climate_entity, "_power_state", 1)

    # Commands assert the requested preset; only device responses change state.
    # Test preset ECO.
    expected_json_eco = json.dumps({"port1": {"econo": 1}})
    await climate_entity.async_set_preset_mode(PRESET_ECO)
    # Use the public property to verify the preset mode.
    assert climate_entity.preset_mode == PRESET_NONE
    climate_entity.schedule_update_ha_state.assert_not_called()
    climate_entity.set_thing_state.assert_awaited_once_with(expected_json_eco)
    climate_entity.schedule_update_ha_state.reset_mock()
    climate_entity.set_thing_state.reset_mock()

    # Test preset BOOST.
    expected_json_boost = json.dumps({"port1": {"powerchill": 1}})
    await climate_entity.async_set_preset_mode(PRESET_BOOST)
    assert climate_entity.preset_mode == PRESET_NONE
    climate_entity.schedule_update_ha_state.assert_not_called()
    climate_entity.set_thing_state.assert_awaited_once_with(expected_json_boost)
    climate_entity.schedule_update_ha_state.reset_mock()
    climate_entity.set_thing_state.reset_mock()

    # Test preset NONE.
    expected_json_none = json.dumps({"port1": {"powerchill": 0, "econo": 0}})
    await climate_entity.async_set_preset_mode(PRESET_NONE)
    assert climate_entity.preset_mode == PRESET_NONE
    climate_entity.schedule_update_ha_state.assert_not_called()
    climate_entity.set_thing_state.assert_awaited_once_with(expected_json_none)
    climate_entity.schedule_update_ha_state.reset_mock()
    climate_entity.set_thing_state.reset_mock()

    # Re-selecting None clears both fields even if the cached state is stale.
    await climate_entity.async_set_preset_mode(PRESET_NONE)
    climate_entity.set_thing_state.assert_awaited_once_with(
        json.dumps({"port1": {"powerchill": 0, "econo": 0}})
    )
    climate_entity.schedule_update_ha_state.reset_mock()
    climate_entity.set_thing_state.reset_mock()

    # --- Test when device is OFF ---
    monkeypatch.setattr(climate_entity, "_power_state", 0)
    caplog.clear()
    await climate_entity.async_set_preset_mode(PRESET_ECO)
    # Expect that no command is sent when the device is off.
    climate_entity.schedule_update_ha_state.assert_not_called()
    climate_entity.set_thing_state.assert_not_called()


@pytest.mark.asyncio
async def test_async_set_swing_mode(
    monkeypatch: pytest.MonkeyPatch,
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry,
) -> None:
    """Test setting swing modes in DaikinClimate."""
    # Create the DaikinClimate entity using the config entry.
    climate_entity = DaikinClimate(mock_config_entry)
    climate_entity.hass = hass
    climate_entity.entity_id = "climate.test_device"

    # Patch set_thing_state to be an AsyncMock.
    climate_entity.set_thing_state = AsyncMock()

    caplog.set_level("DEBUG")

    # Ensure the available swing modes are set as expected.
    monkeypatch.setattr(
        climate_entity, "_attr_swing_modes", {SWING_VERTICAL, SWING_OFF}
    )

    # --- Test valid swing mode: SWING_VERTICAL ---
    expected_json_vertical = json.dumps({"port1": {"v_swing": 1}})
    await climate_entity.async_set_swing_mode(SWING_VERTICAL)
    climate_entity.set_thing_state.assert_awaited_once_with(expected_json_vertical)
    climate_entity.set_thing_state.reset_mock()

    # --- Test valid swing mode: SWING_OFF ---
    expected_json_off = json.dumps({"port1": {"v_swing": 0}})
    await climate_entity.async_set_swing_mode(SWING_OFF)
    climate_entity.set_thing_state.assert_awaited_once_with(expected_json_off)
    climate_entity.set_thing_state.reset_mock()

    # --- Test unsupported swing mode ---
    caplog.clear()
    await climate_entity.async_set_swing_mode("INVALID_MODE")
    # Verify that an error is logged indicating an unsupported swing mode.
    assert any(
        "Unsupported swing mode: INVALID_MODE" in record.message
        for record in caplog.records
    ), "Expected 'Unsupported swing mode: INVALID_MODE' in logs"
    climate_entity.set_thing_state.assert_not_awaited()


@pytest.mark.asyncio
async def test_set_thing_state_success(hass: HomeAssistant, coordinator_climate) -> None:
    """Test that set_thing_state updates the entity state as expected."""
    # The fixture registers the Climate listener on a real coordinator.
    climate_entity = coordinator_climate
    climate_entity.hass = hass
    climate_entity.entity_id = "climate.test_device"

    # Patch async_write_ha_state so that no actual update is performed.
    climate_entity.async_write_ha_state = MagicMock()

    # Define the expected response from async_send_operation_data.
    # This response should update internal state accordingly.
    mock_response = {
        "port1": {
            "power": 1,
            "mode": 3,  # Should map to HVACMode.COOL
            "temperature": 22,
            "sensors": {"room_temp": 23},
            "fan": 5,  # Should map to "medium" (per your mapping)
            "v_swing": 1,  # Should yield SWING_VERTICAL (assume "vertical")
            "econo": 1,  # Should set preset mode to PRESET_ECO (assume "eco")
            "powerchill": 0,
        }
    }

    # Patch async_send_operation_data so that it returns our mock response.
    with patch(
        "custom_components.daikin_br.climate.async_send_operation_data",
        new=AsyncMock(return_value=mock_response),
    ):
        payload = json.dumps({"port1": {"temperature": 22}})
        await climate_entity.set_thing_state(payload)

    # Now verify the updated state via the public properties.
    assert climate_entity.power_state == 1, (
        f"Expected power_state 1, got {climate_entity.power_state}"
    )
    assert climate_entity.hvac_mode == HVACMode.COOL, (
        f"Expected HVACMode.COOL, got {climate_entity.hvac_mode}"
    )
    assert climate_entity.native_target_temperature == 22, (
        f"Expected target_temperature 22, got {climate_entity.native_target_temperature}"
    )
    assert climate_entity.native_current_temperature == 23, (
        f"Expected current_temperature 23, got {climate_entity.native_current_temperature}"
    )
    # For fan_mode, a value of 5 should map to "medium" according to your mapping.
    assert climate_entity.fan_mode == "medium", (
        f"Expected fan_mode 'medium', got {climate_entity.fan_mode}"
    )
    # For swing_mode, a value of 1 should yield SWING_VERTICAL.
    assert climate_entity.swing_mode == SWING_VERTICAL, (
        f"Expected swing_mode '{SWING_VERTICAL}', got {climate_entity.swing_mode}"
    )
    # For preset_mode, econo=1 and powerchill=0 should yield PRESET_ECO.
    assert climate_entity.preset_mode == PRESET_ECO, (
        f"Expected preset_mode '{PRESET_ECO}', got {climate_entity.preset_mode}"
    )

    assert climate_entity.coordinator.data is mock_response
    climate_entity.coordinator._update_method.assert_not_awaited()
    # Both existing mapping and callback writes are preserved in this change.
    assert climate_entity.async_write_ha_state.call_count == 2


@pytest.mark.asyncio
async def test_update_entity_properties(mock_config_entry) -> None:
    """Test that update_entity_properties updates internal state correctly."""
    # Instantiate the DaikinClimate entity using the config entry.
    climate_entity = DaikinClimate(mock_config_entry)
    # Ensure hass is set on the entity (if not already set by the fixture).
    climate_entity.hass = MagicMock()

    # Patch async_write_ha_state to avoid side effects.
    climate_entity.async_write_ha_state = MagicMock()

    # --- Test branch 1: When econo is 1 (preset ECO) ---
    status1 = {
        "port1": {
            "sensors": {"room_temp": 23},
            "temperature": 22,
            "power": 1,
            "mode": 3,  # Mode 3 should map to HVACMode.COOL
            "fan": 5,  # Fan value 5 should map to "medium" (per your mapping)
            "v_swing": 1,  # v_swing 1 should yield SWING_VERTICAL
            "econo": 1,  # Should set preset mode to PRESET_ECO
            "powerchill": 0,
        }
    }
    climate_entity.update_entity_properties(status1)
    # Verify public properties via getters.
    assert climate_entity.native_current_temperature == 23
    assert climate_entity.native_target_temperature == 22
    assert climate_entity.power_state == 1
    assert climate_entity.hvac_mode == HVACMode.COOL
    assert climate_entity.fan_mode == "medium"
    assert climate_entity.swing_mode == SWING_VERTICAL
    assert climate_entity.preset_mode == PRESET_ECO
    climate_entity.async_write_ha_state.assert_called_once()

    # --- Test branch 2: When powerchill is 1 (preset BOOST) ---
    climate_entity.async_write_ha_state.reset_mock()
    status2 = {
        "port1": {
            "sensors": {"room_temp": 24},
            "temperature": 23,
            "power": 1,
            "mode": 3,
            "fan": 5,
            "v_swing": 1,
            "econo": 0,
            "powerchill": 1,
        }
    }
    climate_entity.update_entity_properties(status2)
    assert climate_entity.preset_mode == PRESET_BOOST
    climate_entity.async_write_ha_state.assert_called_once()

    # --- Test branch 3: When both econo and powerchill are 0 (preset NONE) ---
    climate_entity.async_write_ha_state.reset_mock()
    status3 = {
        "port1": {
            "sensors": {"room_temp": 25},
            "temperature": 24,
            "power": 1,
            "mode": 3,
            "fan": 5,
            "v_swing": 1,
            "econo": 0,
            "powerchill": 0,
        }
    }
    climate_entity.update_entity_properties(status3)
    assert climate_entity.preset_mode == PRESET_NONE
    climate_entity.async_write_ha_state.assert_called_once()


@pytest.mark.asyncio
async def test_update_entity_properties_device_off(
    mock_config_entry, hass: HomeAssistant
) -> None:
    """Test update_entity_properties when the device is OFF."""
    # Create the DaikinClimate entity using the config entry fixture.
    climate_entity = DaikinClimate(mock_config_entry)
    climate_entity.hass = hass

    # Patch async_write_ha_state to avoid side effects.
    climate_entity.async_write_ha_state = MagicMock()

    # Simulate port_status data indicating the device is OFF.
    port_status = {
        "port1": {
            "sensors": {"room_temp": 23},
            "temperature": 22,
            "power": 0,  # Device is OFF
            "mode": 0,  # Expected to map to HVACMode.OFF
            "fan": 3,  # Fan speed 3 should map to "low" per your mapping
            "v_swing": 0,  # 0 -> SWING_OFF
            "econo": 0,  # No economy mode
            "powerchill": 0,  # No powerchill
        }
    }

    # Call update_entity_properties.
    climate_entity.update_entity_properties(port_status)

    # Verify that the public properties reflect the expected state.
    assert climate_entity.native_current_temperature == 23, (
        f"Expected current_temperature 23, got {climate_entity.native_current_temperature}"
    )
    assert climate_entity.native_target_temperature == 22, (
        f"Expected target_temperature 22, got {climate_entity.native_target_temperature}"
    )
    assert climate_entity.power_state == 0, (
        f"Expected power_state 0, got {climate_entity.power_state}"
    )
    assert climate_entity.hvac_mode == HVACMode.OFF, (
        f"Expected HVACMode.OFF, got {climate_entity.hvac_mode}"
    )
    # Assuming your mapping converts fan value 3 to "low".
    assert climate_entity.fan_mode == "low", (
        f"Expected fan_mode 'low', got {climate_entity.fan_mode}"
    )
    assert climate_entity.swing_mode == SWING_OFF, (
        f"Expected swing_mode {SWING_OFF}, got {climate_entity.swing_mode}"
    )
    assert climate_entity.preset_mode == PRESET_NONE, (
        f"Expected preset_mode {PRESET_NONE}, got {climate_entity.preset_mode}"
    )

    # Verify that async_write_ha_state was called once.
    climate_entity.async_write_ha_state.assert_called_once()


@pytest.mark.parametrize(
    ("hvac_value", "expected_mode"),
    [
        (0, HVACMode.OFF),
        (6, HVACMode.FAN_ONLY),
        (3, HVACMode.COOL),
        (2, HVACMode.DRY),
        (4, HVACMode.HEAT),
        (1, HVACMode.AUTO),
        (99, HVACMode.OFF),  # Unknown value should default to HVACMode.OFF
    ],
)
def test_map_hvac_mode(hvac_value, expected_mode) -> None:
    """Test map_hvac_mode method.

    This ensures that device-specific HVAC mode values are correctly mapped
    to Home Assistant HVAC modes.
    """
    # Call map_hvac_mode and check that it returns the expected mode.
    assert map_hvac_mode(hvac_value) == expected_mode


@pytest.mark.parametrize(
    ("fan_value", "expected_mode"),
    [
        (17, "auto"),
        (7, "high"),
        (6, "medium_high"),
        (5, "medium"),
        (4, "low_medium"),
        (3, "low"),
        (18, "quiet"),
        (99, "auto"),  # Unknown value should default to "auto"
    ],
)
def test_map_fan_speed(fan_value, expected_mode) -> None:
    """Test map_fan_speed method for correct fan speed mappings.

    This ensures that the device-specific fan speed values are correctly mapped
    to Home Assistant fan mode strings.
    """
    # Call map_fan_speed and check that it returns the expected mode.
    assert map_fan_speed(fan_value) == expected_mode


@pytest.mark.parametrize(
    ("temperature", "expected_temperature"),
    [
        (22, 22),  # Valid temperature.
        (30, 30),  # Valid upper limit.
        (16, 16),  # Valid lower limit.
        (50, 24),  # Extreme value (Fall back to default value).
        (None, 24),  # Edge case: None input. (Fall back to default value).
    ],
)
def test_target_temperature_property(
    temperature, expected_temperature, mock_config_entry
) -> None:
    """Test that update_entity_properties sets the target temperature correctly.

    A dummy device status dict with only the "temperature" key is used.
    """
    # Create the DaikinClimate entity using the mock config entry.
    climate_entity = DaikinClimate(mock_config_entry)
    climate_entity.hass = MagicMock()
    climate_entity.async_write_ha_state = MagicMock()

    # Build a dummy status dict simulating a device response with the given temperature.
    dummy_status = {"port1": {"temperature": temperature}}

    # Call update_entity_properties to update the internal state.
    climate_entity.update_entity_properties(dummy_status)

    # Assert that the public target_temperature property equals the expected value.
    assert climate_entity.native_target_temperature == expected_temperature


@pytest.mark.parametrize(
    ("swing_mode", "expected_swing_mode"),
    [
        (SWING_OFF, SWING_OFF),  # Swing off.
        (SWING_VERTICAL, SWING_VERTICAL),  # Vertical swing.
    ],
)
def test_swing_mode_property(
    monkeypatch: pytest.MonkeyPatch, swing_mode, expected_swing_mode, mock_config_entry
) -> None:
    """Test that the swing_mode property returns the correct swing mode."""
    # Create the DaikinClimate instance using the mock_config_entry fixture.
    climate_entity = DaikinClimate(mock_config_entry)

    # Use monkeypatch to override the underlying protected swing mode attribute.
    monkeypatch.setattr(climate_entity, "_attr_swing_mode", swing_mode)

    # Assert that the public swing_mode property returns the expected swing mode.
    assert climate_entity.swing_mode == expected_swing_mode


@pytest.mark.parametrize(
    ("preset_mode", "expected_preset_mode"),
    [
        (PRESET_ECO, PRESET_ECO),  # Economy mode.
        (PRESET_BOOST, PRESET_BOOST),  # Power chill mode.
        (PRESET_NONE, PRESET_NONE),  # No preset mode.
    ],
)
def test_preset_mode_property(
    monkeypatch: pytest.MonkeyPatch,
    preset_mode,
    expected_preset_mode,
    mock_config_entry,
) -> None:
    """Test that the preset_mode property returns the correct value."""
    # Create a DaikinClimate instance using the mock_config_entry fixture.
    climate_entity = DaikinClimate(mock_config_entry)

    # Override the underlying preset mode attribute.
    monkeypatch.setattr(climate_entity, "_attr_preset_mode", preset_mode)

    # Assert that the public preset_mode property returns the expected value.
    assert climate_entity.preset_mode == expected_preset_mode


def test_property_getters(mock_config_entry) -> None:
    """Test the property getters of DaikinClimate."""
    # Create the DaikinClimate entity using the mock_config_entry fixture.
    # The mock_config_entry fixture provides an entry with device_apn "TEST_APN",
    # host "192.168.1.100", api_key "VALID_KEY", device_name "TEST DEVICE", etc.
    climate_entity = DaikinClimate(mock_config_entry)

    # Verify that properties are derived correctly from the config entry.
    assert climate_entity.translation_key == "daikin_ac"
    assert climate_entity.unique_id == "TEST_APN"
    assert climate_entity.name is None
    unit_property = (
        "native_temperature_unit"
        if hasattr(ClimateEntity, "native_temperature_unit")
        else "temperature_unit"
    )
    assert getattr(climate_entity, unit_property) == UnitOfTemperature.CELSIUS
    assert climate_entity.min_temp == 10.0
    assert climate_entity.max_temp == 32.0
    assert climate_entity.target_temperature_step == 1.0


def test_temperature_api_compatibility(mock_config_entry, caplog) -> None:
    """Only older Core versions should see legacy temperature overrides."""
    # Import a fresh class so Core's deprecated override checks are also captured.
    spec = importlib.util.spec_from_file_location(
        "custom_components.daikin_br._climate_temperature_test",
        climate_module.__file__,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    entity_class = module.DaikinClimate
    entity = entity_class(mock_config_entry)
    entity.async_write_ha_state = MagicMock()
    native_api = hasattr(ClimateEntity, "native_temperature_unit")
    for name in (
        "temperature_unit",
        "current_temperature",
        "target_temperature",
        "target_temperature_high",
        "target_temperature_low",
    ):
        assert (name in entity_class.__dict__) is (
            not native_api and name in ("current_temperature", "target_temperature")
        )
        assert (f"_attr_{name}" in entity_class.__dict__) is (
            not native_api and name == "temperature_unit"
        )
        assert f"_attr_{name}" not in vars(entity)
    entity.update_entity_properties(
        {"port1": {"temperature": 22, "sensors": {"room_temp": 23}}}
    )
    assert entity.native_current_temperature == 23
    assert entity.native_target_temperature == 22
    if not native_api:
        assert entity.current_temperature == 23
        assert entity.target_temperature == 22
        assert entity.temperature_unit == UnitOfTemperature.CELSIUS
    assert not [
        record for record in caplog.records if record.levelno >= logging.WARNING
    ]


@pytest.mark.parametrize(
    ("units", "current", "target", "minimum", "maximum"),
    [(METRIC_SYSTEM, 23, 22, 18, 32), (US_CUSTOMARY_SYSTEM, 73, 72, 64, 90)],
)
def test_temperature_state_conversion(
    hass, mock_config_entry, caplog, units, current, target, minimum, maximum
) -> None:
    """Core converts published state while device temperatures stay in Celsius."""
    hass.config.units = units
    entity = DaikinClimate(mock_config_entry)
    entity.hass = hass
    entity.entity_id = "climate.test_temperature"
    entity.platform = MagicMock()
    entity._platform_state = EntityPlatformState.ADDED
    entity.update_entity_properties(
        {
            "port1": {
                "power": 1,
                "mode": 3,
                "temperature": 22,
                "sensors": {"room_temp": 23},
            }
        }
    )
    entity.async_write_ha_state()
    state = hass.states.get(entity.entity_id)
    assert state.attributes["current_temperature"] == current
    assert state.attributes["temperature"] == target
    assert state.attributes["min_temp"] == minimum
    assert state.attributes["max_temp"] == maximum
    assert state.attributes["target_temp_step"] == 1.0
    if hasattr(ClimateEntity, "native_temperature_unit"):
        assert state.attributes["temperature_unit"] == units.temperature_unit
        assert entity.native_temperature_unit == UnitOfTemperature.CELSIUS
    assert entity.native_current_temperature == 23
    assert entity.native_target_temperature == 22
    assert entity.min_temp == 18
    assert entity.max_temp == 32
    assert not [
        record for record in caplog.records if record.levelno >= logging.WARNING
    ]


def test_device_info(mock_config_entry) -> None:
    """Test the device_info property of DaikinClimate."""
    # Create the DaikinClimate entity using the config entry fixture.
    climate_entity = DaikinClimate(mock_config_entry)

    # DeviceInfo constructs a dict on older Core and a dataclass on newer Core.
    expected_device_info = DeviceInfo(
        identifiers={(DOMAIN, "TEST_APN")},
        name="TEST DEVICE",
        manufacturer="Daikin",
        model="Smart AC Series",
        sw_version="1.0.0",
    )
    assert climate_entity.device_info == expected_device_info


@pytest.mark.asyncio
async def test_set_thing_state_exception(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, coordinator_climate
) -> None:
    """Test that set_thing_state logs an error when async_send_operation_data fails."""
    entity = coordinator_climate
    entity.hass = hass
    entity.entity_id = "climate.test_device"

    # Patch async_write_ha_state to avoid actual HA state updates.
    entity.async_write_ha_state = MagicMock()

    caplog.set_level(logging.DEBUG)

    # Patch async_send_operation_data to simulate an error.
    with patch(
        "custom_components.daikin_br.climate.async_send_operation_data",
        new=AsyncMock(side_effect=Exception("Simulated error")),
    ):
        # Call set_thing_state with a dummy payload.
        await entity.set_thing_state(json.dumps({"port1": {"temperature": 22}}))

    # Verify that the error message was logged.
    assert "Failed to send command: Simulated error" in caplog.text


@pytest.mark.asyncio
async def test_async_set_preset_mode_unsupported(
    monkeypatch: pytest.MonkeyPatch,
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry,
) -> None:
    """Test unsupported preset mode."""
    # Create the DaikinClimate entity using the config entry fixture.
    climate_entity = DaikinClimate(mock_config_entry)
    climate_entity.hass = hass
    climate_entity.entity_id = "climate.test_device"

    # Use monkeypatch to simulate that the device is ON.
    monkeypatch.setattr(climate_entity, "_power_state", 1)

    # Patch schedule_update_ha_state (synchronous) and set_thing_state (async).
    climate_entity.schedule_update_ha_state = MagicMock()
    climate_entity.set_thing_state = AsyncMock()

    caplog.clear()

    # Call async_set_preset_mode with an unsupported preset value.
    await climate_entity.async_set_preset_mode("INVALID_PRESET")

    # Assert that an error log is produced.
    assert any(
        "Unsupported preset mode: INVALID_PRESET" in record.message
        for record in caplog.records
    ), f"Expected error log but got: {caplog.text}"

    # Ensure that neither schedule_update_ha_state nor set_thing_state was called.
    climate_entity.schedule_update_ha_state.assert_not_called()
    climate_entity.set_thing_state.assert_not_called()


@pytest.mark.asyncio
async def test_handle_coordinator_update_exception(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, mock_config_entry
) -> None:
    """Test that _handle_coordinator_update marks the entity as unavailable.

    When update_entity_properties fails.
    """
    # Create a DaikinClimate entity using the config entry fixture.
    entity = DaikinClimate(mock_config_entry)
    entity.hass = hass
    entity.entity_id = "climate.test_entity"

    # Patch update_entity_properties to raise an exception.
    entity.update_entity_properties = MagicMock(side_effect=Exception("Test exception"))

    # Simulate a coordinator update by calling the update handler.
    entity._handle_coordinator_update()

    # Verify that the entity is marked as unavailable.
    assert entity._attr_available is False

    # Verify that an error was logged.
    assert any(
        "Error updating entity properties" in record.message
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_async_set_hvac_mode_unsupported(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, mock_config_entry
) -> None:
    """Test unsupported HVAC mode."""
    # Create the DaikinClimate entity using the config entry fixture.
    entity = DaikinClimate(mock_config_entry)
    entity.hass = hass

    # Patch set_thing_state to be an AsyncMock.
    entity.set_thing_state = AsyncMock()

    # Call async_set_hvac_mode with an unsupported mode.
    await entity.async_set_hvac_mode("INVALID_MODE")

    # Verify that the error message is logged.
    assert "Unsupported HVAC mode: INVALID_MODE" in caplog.text
    # Ensure that set_thing_state was not called.
    entity.set_thing_state.assert_not_called()


@pytest.mark.asyncio
async def test_async_set_fan_mode_unsupported(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, mock_config_entry
) -> None:
    """Test unsupported fan mode."""
    # Create the DaikinClimate entity using the mock config entry fixture.
    entity = DaikinClimate(mock_config_entry)
    entity.hass = hass
    entity.set_thing_state = AsyncMock()

    # Call async_set_fan_mode with an invalid fan mode.
    await entity.async_set_fan_mode("INVALID_FAN")

    # Check that the expected error log is produced.
    assert "Unsupported fan mode" in caplog.text
    # Verify that no command was sent.
    entity.set_thing_state.assert_not_called()


@pytest.mark.asyncio
async def test_async_set_temperature_in_dry(
    monkeypatch: pytest.MonkeyPatch, hass: HomeAssistant, mock_config_entry
) -> None:
    """Test that setting temperature in DRY mode does not send a command."""
    # Create a DaikinClimate entity using the config entry fixture.
    climate_entity = DaikinClimate(mock_config_entry)
    climate_entity.hass = hass
    climate_entity.entity_id = "climate.test_device"

    # Patch async_write_ha_state and set_thing_state.
    climate_entity.async_write_ha_state = MagicMock()
    climate_entity.set_thing_state = AsyncMock()

    # Use monkeypatch to set the internal _hvac_mode to HVACMode.DRY.
    monkeypatch.setattr(climate_entity, "_hvac_mode", HVACMode.DRY)

    # Call async_set_temperature with a test temperature value.
    await climate_entity.async_set_temperature(**{ATTR_TEMPERATURE: 25})

    # Verify that set_thing_state was not called.
    climate_entity.set_thing_state.assert_not_called()

    # Assert that the target_temperature property returns the expected value.
    assert climate_entity.native_target_temperature == 25


@pytest.mark.asyncio
async def test_set_thing_state_preset_boost_and_none(
    hass: HomeAssistant, coordinator_climate
) -> None:
    """Test that set_thing_state updates the preset mode correctly.

    First, when powerchill equals 1, the preset mode should be PRESET_BOOST.
    Then, when both econo and powerchill equal 0, the preset mode should be PRESET_NONE.
    """
    climate_entity = coordinator_climate
    climate_entity.hass = hass
    climate_entity.entity_id = "climate.test_device"

    # Patch async_write_ha_state to avoid actual HA updates.
    climate_entity.async_write_ha_state = MagicMock()

    # Prepare a dummy payload (its content is irrelevant here).
    payload = json.dumps({"port1": {"temperature": 22}})

    # Create two dummy responses:
    # Response that should trigger PRESET_BOOST.
    response_boost = {
        "port1": {
            "power": 1,
            "mode": 3,  # COOL mode (for example)
            "temperature": 22,
            "sensors": {"room_temp": 23},
            "fan": 5,
            "v_swing": 1,
            "econo": 0,
            "powerchill": 1,  # This should set preset mode to PRESET_BOOST.
        }
    }
    # Response that should trigger PRESET_NONE.
    response_none = {
        "port1": {
            "power": 1,
            "mode": 3,
            "temperature": 22,
            "sensors": {"room_temp": 23},
            "fan": 5,
            "v_swing": 1,
            "econo": 0,
            "powerchill": 0,  # This should set preset mode to PRESET_NONE.
        }
    }

    # Patch async_send_operation_data to return our dummy responses sequentially.
    with patch(
        "custom_components.daikin_br.climate.async_send_operation_data",
        new=AsyncMock(side_effect=[response_boost, response_none]),
    ):
        # First call: Expect preset mode to be PRESET_BOOST.
        await climate_entity.set_thing_state(payload)
        assert climate_entity.preset_mode == PRESET_BOOST

        # Second call: Expect preset mode to be PRESET_NONE.
        await climate_entity.set_thing_state(payload)
        assert climate_entity.preset_mode == PRESET_NONE


@pytest.mark.asyncio
async def test_set_thing_state_preset_boost(
    hass: HomeAssistant, coordinator_climate
) -> None:
    """Test that set_thing_state updates the preset mode to PRESET_BOOST.

    When the response indicates that powerchill equals 1.
    """
    climate_entity = coordinator_climate
    climate_entity.hass = hass
    climate_entity.entity_id = "climate.test_device"
    # Patch async_write_ha_state so that no real HA update is attempted.
    climate_entity.async_write_ha_state = MagicMock()

    # Prepare a dummy response where econo=0 and powerchill=1.
    mock_response = {
        "port1": {
            "power": 1,
            "mode": 3,  # For example, COOL mode.
            "temperature": 22,
            "sensors": {"room_temp": 23},
            "fan": 5,  # Should map to "medium" per your mapping.
            "v_swing": 1,  # Expected to map to SWING_VERTICAL.
            "econo": 0,
            "powerchill": 1,  # This should trigger preset mode PRESET_BOOST.
        }
    }

    with patch(
        "custom_components.daikin_br.climate.async_send_operation_data",
        new=AsyncMock(return_value=mock_response),
    ):
        # Prepare a dummy payload (its content is not significant for the state update).
        payload = json.dumps({"port1": {"temperature": 22}})
        await climate_entity.set_thing_state(payload)

        # Verify that the public preset_mode property reflects PRESET_BOOST.
        assert climate_entity.preset_mode == PRESET_BOOST

    # Also verify that the public power_state property is updated to 1.
    assert climate_entity.power_state == 1


@pytest.mark.asyncio
async def test_set_thing_state_invalid_data_exception(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, coordinator_climate
) -> None:
    """Test that set_thing_state logs an error when InvalidDataException is raised."""
    entity = coordinator_climate
    entity.hass = hass
    entity.entity_id = "climate.test_device"

    # Patch async_write_ha_state to avoid actual HA state updates.
    entity.async_write_ha_state = MagicMock()

    payload = json.dumps({"port1": {"temperature": 22}})

    with patch(
        "custom_components.daikin_br.climate.async_send_operation_data",
        new=AsyncMock(side_effect=InvalidDataException("Invalid Data")),
    ):
        await entity.set_thing_state(payload)

    # Verify that the error message is logged.
    # The unique_id property comes from the config entry's device_apn.
    assert f"Error executing command {entity.unique_id}:" in caplog.text
    assert "Invalid Data" in caplog.text


@pytest.mark.asyncio
async def test_handle_coordinator_update_missing_data(
    hass: HomeAssistant, mock_config_entry
) -> None:
    """Test that _handle_coordinator_update sets _attr_available to False.

    When the coordinator data is missing the expected 'port1' key.
    """
    # Create the DaikinClimate entity using the config entry fixture.
    entity = DaikinClimate(mock_config_entry)
    entity.hass = hass
    # Patch async_write_ha_state to avoid side effects.
    entity.async_write_ha_state = MagicMock()

    # Simulate missing data by setting the dummy coordinator's data to an empty dict.
    mock_config_entry.runtime_data.data = {}

    # Call the coordinator update handler.
    entity._handle_coordinator_update()

    # Assert that the entity is marked as unavailable.
    assert entity._attr_available is False


@pytest.mark.asyncio
async def test_handle_coordinator_update_valid_calls_write_state(
    hass: HomeAssistant, mock_config_entry
) -> None:
    """Test that _handle_coordinator_update sets the entity as available.

    Calls update_entity_properties with valid data.
    """
    # Create the DaikinClimate entity using the config entry fixture.
    entity = DaikinClimate(mock_config_entry)
    entity.hass = hass
    entity.entity_id = "climate.test_entity"

    # Patch async_write_ha_state so we can count its calls without side effects.
    entity.async_write_ha_state = MagicMock()
    # Patch update_entity_properties so we can track its call.
    entity.update_entity_properties = MagicMock()

    # Set valid coordinator data (with "port1" present) in the runtime_data.
    mock_config_entry.runtime_data.data = {
        "port1": {"fw_ver": "1.0.0", "temperature": 24, "power": 1}
    }

    # Call the coordinator update handler.
    entity._handle_coordinator_update()

    # Verify that update_entity_properties was called with the valid data.
    entity.update_entity_properties.assert_called_once_with(
        mock_config_entry.runtime_data.data
    )
    # Verify that the entity is marked as available.
    assert entity.available is True


@pytest.mark.asyncio
async def test_async_turn_on_and_off(hass: HomeAssistant, mock_config_entry) -> None:
    """Test that async_turn_on and async_turn_off call set_thing_state with correct payload."""
    # Create the entity and set up hass/context
    climate_entity = DaikinClimate(mock_config_entry)
    climate_entity.hass = hass
    climate_entity.entity_id = "climate.test_device"

    # Patch set_thing_state to be an AsyncMock
    climate_entity.set_thing_state = AsyncMock()

    # --- Turn On ---
    await climate_entity.async_turn_on()
    expected_on = json.dumps(prepare_device_payload(power=1))
    climate_entity.set_thing_state.assert_awaited_once_with(expected_on)

    # Reset and test Turn Off
    climate_entity.set_thing_state.reset_mock()
    await climate_entity.async_turn_off()
    expected_off = json.dumps(prepare_device_payload(power=0))
    climate_entity.set_thing_state.assert_awaited_once_with(expected_off)


def test_swing_modes_without_coanda(mock_config_entry) -> None:
    """Test that Coanda is not offered when the device does not report it."""
    climate_entity = DaikinClimate(mock_config_entry)
    assert climate_entity.swing_modes == [SWING_OFF, SWING_VERTICAL]


def test_swing_modes_with_coanda(mock_config_entry, dummy_coordinator) -> None:
    """Test that Coanda is offered when the device reports it."""
    dummy_coordinator.data = {"port1": {"fw_ver": "1.0.0", "coanda": 0}}
    climate_entity = DaikinClimate(mock_config_entry)
    assert climate_entity.swing_modes == [SWING_OFF, SWING_VERTICAL, SWING_COANDA]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("swing_mode", "expected_payload"),
    [
        (SWING_OFF, {"v_swing": 0, "coanda": 0}),
        (SWING_VERTICAL, {"v_swing": 1, "coanda": 0}),
        (SWING_COANDA, {"v_swing": 0, "coanda": 1}),
    ],
)
async def test_async_set_swing_mode_with_coanda(
    hass: HomeAssistant,
    mock_config_entry,
    dummy_coordinator,
    swing_mode,
    expected_payload,
) -> None:
    """Test that swing modes set both v_swing and coanda on supported devices."""
    dummy_coordinator.data = {"port1": {"fw_ver": "1.0.0", "coanda": 0}}
    climate_entity = DaikinClimate(mock_config_entry)
    climate_entity.hass = hass
    climate_entity.entity_id = "climate.test_device"
    climate_entity.set_thing_state = AsyncMock()

    await climate_entity.async_set_swing_mode(swing_mode)

    climate_entity.set_thing_state.assert_awaited_once_with(
        json.dumps({"port1": expected_payload})
    )


@pytest.mark.parametrize(
    ("port_status", "expected_swing_mode"),
    [
        ({}, SWING_OFF),
        ({"v_swing": 0, "coanda": 0}, SWING_OFF),
        ({"v_swing": 1}, SWING_VERTICAL),
        ({"v_swing": 1, "coanda": 0}, SWING_VERTICAL),
        ({"v_swing": 0, "coanda": 1}, SWING_COANDA),
    ],
)
def test_map_swing_mode(port_status, expected_swing_mode) -> None:
    """Test mapping the device status to a swing mode."""
    assert map_swing_mode(port_status) == expected_swing_mode


@pytest.mark.parametrize(
    ("power", "mode", "expected_mode"),
    [
        (0, 0, HVACMode.OFF),
        (0, 7, HVACMode.OFF),
        (1, 0, HVACMode.AUTO),
        (1, 7, HVACMode.AUTO),
        (1, 1, HVACMode.AUTO),
        (1, 3, HVACMode.COOL),
        (1, 2, HVACMode.DRY),
        (1, 6, HVACMode.FAN_ONLY),
        (1, 4, HVACMode.HEAT),
    ],
)
@pytest.mark.asyncio
async def test_command_response_hvac_modes(
    coordinator_climate, power, mode, expected_mode
):
    """Command responses reach the existing mapper, including Auto 0 and 7."""
    response = {"port1": {"power": power, "mode": mode}}
    with patch(
        "custom_components.daikin_br.climate.async_send_operation_data",
        new=AsyncMock(return_value=response),
    ) as send_command, patch.object(
        coordinator_climate.coordinator, "async_request_refresh", new=AsyncMock()
    ) as request_refresh:
        await coordinator_climate.set_thing_state('{"port1": {"power": 1}}')

    send_command.assert_awaited_once_with(
        coordinator_climate._ip_address,
        coordinator_climate._device_key,
        '{"port1": {"power": 1}}',
        coordinator_climate._command_suffix,
    )
    assert coordinator_climate.coordinator.data is response
    assert coordinator_climate.power_state == power
    assert coordinator_climate.hvac_mode == expected_mode
    request_refresh.assert_not_awaited()


@pytest.mark.parametrize(
    "response",
    [
        None,
        False,
        [],
        "invalid",
        {},
        {"port1": None},
        {"port1": {}},
        {"port1": []},
        {"port1": [1]},
        {"port1": "invalid"},
        {"port1": 1},
    ],
)
@pytest.mark.asyncio
async def test_command_invalid_response_not_published(
    coordinator_climate, caplog, response
):
    """Reject invalid envelopes without changing coordinator data or notifying."""
    coordinator = coordinator_climate.coordinator
    previous_data = coordinator.data
    coordinator.last_update_success = False
    with patch(
        "custom_components.daikin_br.climate.async_send_operation_data",
        new=AsyncMock(return_value=response),
    ):
        await coordinator_climate.set_thing_state('{"port1": {"power": 1}}')

    assert coordinator.data is previous_data
    assert coordinator.last_update_success is False
    coordinator_climate.async_write_ha_state.assert_not_called()
    assert "Error executing command TEST_APN:" in caplog.text


@pytest.mark.parametrize(
    "error",
    [CommunicationErrorException(), InvalidDataException(), RuntimeError("failed")],
)
@pytest.mark.asyncio
async def test_command_error_not_published(coordinator_climate, error):
    """Command failures leave the coordinator snapshot and listeners untouched."""
    coordinator = coordinator_climate.coordinator
    previous_data = coordinator.data
    with patch(
        "custom_components.daikin_br.climate.async_send_operation_data",
        new=AsyncMock(side_effect=error),
    ):
        await coordinator_climate.set_thing_state('{"port1": {"power": 1}}')

    assert coordinator.data is previous_data
    coordinator_climate.async_write_ha_state.assert_not_called()


@pytest.mark.asyncio
async def test_periodic_poll_after_command(hass: HomeAssistant, coordinator_climate):
    """A command publication reschedules polling and the next poll updates Climate."""
    coordinator = coordinator_climate.coordinator
    command_response = {"port1": {"power": 1, "mode": 3, "temperature": 22}}
    polled_status = {
        "port1": {
            "power": 1,
            "mode": 7,
            "temperature": 25,
            "sensors": {"room_temp": 26},
            "fan": 3,
            "v_swing": 1,
            "econo": 0,
            "powerchill": 1,
        }
    }
    coordinator._update_method.return_value = polled_status
    with patch(
        "custom_components.daikin_br.climate.async_send_operation_data",
        new=AsyncMock(return_value=command_response),
    ):
        await coordinator_climate.set_thing_state('{"port1": {"temperature": 22}}')

    assert coordinator_climate.native_target_temperature == 22
    coordinator._update_method.assert_not_awaited()
    coordinator_climate.async_write_ha_state.reset_mock()
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=POLL_INTERVAL + 1)
    )
    await hass.async_block_till_done()

    coordinator._update_method.assert_awaited_once()
    assert coordinator.data is polled_status
    assert coordinator_climate.hvac_mode == HVACMode.AUTO
    assert coordinator_climate.native_target_temperature == 25
    assert coordinator_climate.native_current_temperature == 26
    assert coordinator_climate.fan_mode == "low"
    assert coordinator_climate.swing_mode == SWING_VERTICAL
    assert coordinator_climate.preset_mode == PRESET_BOOST
    assert coordinator_climate.async_write_ha_state.call_count == 2


@pytest.mark.asyncio
async def test_command_partial_response_uses_existing_defaults(coordinator_climate):
    """Nonempty port1 responses intentionally use the polling mapper defaults."""
    response = {"port1": {"power": 1}}
    with patch(
        "custom_components.daikin_br.climate.async_send_operation_data",
        new=AsyncMock(return_value=response),
    ):
        await coordinator_climate.set_thing_state('{"port1": {"power": 1}}')

    assert coordinator_climate.coordinator.data is response
    assert coordinator_climate.hvac_mode == HVACMode.AUTO
    assert coordinator_climate.native_target_temperature == 24
    assert coordinator_climate.native_current_temperature is None
    assert coordinator_climate.fan_mode == "auto"
    assert coordinator_climate.swing_mode == SWING_OFF
    assert coordinator_climate.preset_mode == PRESET_NONE


@pytest.mark.asyncio
async def test_command_conflicting_presets_use_polling_priority(coordinator_climate):
    """Command responses now share the existing polling mapper's Eco priority."""
    response = {"port1": {"power": 1, "mode": 3, "econo": 1, "powerchill": 1}}
    with patch(
        "custom_components.daikin_br.climate.async_send_operation_data",
        new=AsyncMock(return_value=response),
    ):
        await coordinator_climate.set_thing_state('{"port1": {"power": 1}}')

    assert coordinator_climate.preset_mode == PRESET_ECO


@pytest.mark.parametrize(
    ("coordinator_climate", "swing_mode", "expected_status"),
    [
        (True, SWING_COANDA, {"v_swing": 0, "coanda": 1}),
        (True, SWING_VERTICAL, {"v_swing": 1, "coanda": 0}),
        (True, SWING_OFF, {"v_swing": 0, "coanda": 0}),
        (False, SWING_VERTICAL, {"v_swing": 1}),
        (False, SWING_OFF, {"v_swing": 0}),
    ],
    indirect=["coordinator_climate"],
)
@pytest.mark.asyncio
async def test_swing_command_coordinator_sync(
    coordinator_climate, swing_mode, expected_status
):
    """Swing commands publish their responses through the registered listener."""
    response = {"port1": {"power": 1, "mode": 3, **expected_status}}
    with patch(
        "custom_components.daikin_br.climate.async_send_operation_data",
        new=AsyncMock(return_value=response),
    ) as send_command:
        await coordinator_climate.async_set_swing_mode(swing_mode)

    send_command.assert_awaited_once_with(
        coordinator_climate._ip_address,
        coordinator_climate._device_key,
        json.dumps({"port1": expected_status}),
        coordinator_climate._command_suffix,
    )
    assert coordinator_climate.coordinator.data is response
    assert coordinator_climate.swing_mode == swing_mode
    assert coordinator_climate.async_write_ha_state.call_count == 2
    coordinator_climate.coordinator._update_method.assert_not_awaited()


@pytest.mark.parametrize("coordinator_climate", [True], indirect=True)
@pytest.mark.parametrize(
    ("swing_status", "expected_mode"),
    [
        ({"v_swing": 0, "coanda": 1}, SWING_COANDA),
        ({"v_swing": 1, "coanda": 0}, SWING_VERTICAL),
        ({"v_swing": 0, "coanda": 0}, SWING_OFF),
        ({"v_swing": 1, "coanda": 1}, SWING_COANDA),
    ],
)
@pytest.mark.asyncio
async def test_periodic_poll_coanda_after_command(
    hass: HomeAssistant, coordinator_climate, swing_status, expected_mode
):
    """Scheduled polling still maps Coanda after a command publishes new data."""
    coordinator = coordinator_climate.coordinator
    command_response = {
        "port1": {"power": 1, "mode": 3, "v_swing": 0, "coanda": 0}
    }
    polled_status = {"port1": {"power": 1, "mode": 7, **swing_status}}
    coordinator._update_method.return_value = polled_status
    with patch(
        "custom_components.daikin_br.climate.async_send_operation_data",
        new=AsyncMock(return_value=command_response),
    ):
        await coordinator_climate.async_set_swing_mode(SWING_OFF)

    assert coordinator_climate.swing_mode == SWING_OFF
    coordinator_climate.async_write_ha_state.reset_mock()
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=POLL_INTERVAL + 1)
    )
    await hass.async_block_till_done()

    coordinator._update_method.assert_awaited_once()
    assert coordinator.data is polled_status
    assert coordinator_climate.swing_mode == expected_mode
    assert coordinator_climate.hvac_mode == HVACMode.AUTO
    assert coordinator_climate.async_write_ha_state.call_count == 2


@pytest.mark.parametrize("capabilities", [{"heat": 0}, {"heat": 1}, {"v_sw": 1}])
def test_hvac_modes_match_legacy_list(mock_config_entry, capabilities) -> None:
    """The /device heat flag does not affect the v1.3.7 mode list."""
    mock_config_entry.runtime_data.capabilities = capabilities
    climate_entity = DaikinClimate(mock_config_entry)
    assert climate_entity.hvac_modes == [
        HVACMode.OFF,
        HVACMode.FAN_ONLY,
        HVACMode.COOL,
        HVACMode.DRY,
        HVACMode.HEAT,
        HVACMode.AUTO,
    ]


def test_temperature_range_follows_mode(
    monkeypatch: pytest.MonkeyPatch, mock_config_entry
) -> None:
    """The dial limits match what the device accepts in each mode."""
    climate_entity = DaikinClimate(mock_config_entry)

    expected = {
        HVACMode.COOL: (18.0, 32.0),
        HVACMode.HEAT: (10.0, 30.0),
        HVACMode.AUTO: (18.0, 30.0),
    }
    for mode, limits in expected.items():
        monkeypatch.setattr(climate_entity, "_hvac_mode", mode)
        assert (climate_entity.min_temp, climate_entity.max_temp) == limits

    # Without a target temperature, a cooling-only unit never goes below 18°C.
    monkeypatch.setattr(climate_entity, "_hvac_mode", HVACMode.FAN_ONLY)
    mock_config_entry.runtime_data.capabilities = {"heat": 0}
    assert (climate_entity.min_temp, climate_entity.max_temp) == (18.0, 32.0)

"""Tests for AMPECO EV Charger coordinator."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.ampeco_ev_charger.const import (
    DEFAULT_ENABLE_KEEP_AWAKE,
    DEFAULT_MAX_CURRENT_A,
    DEFAULT_MIN_CHARGING_CURRENT,
)
from custom_components.ampeco_ev_charger.coordinator import (
    EVChargerDataUpdateCoordinator,
)


@pytest.fixture
def mock_config_entry():
    """Minimal config entry mock."""
    entry = MagicMock()
    entry.data = {
        "api_host": "https://example.charge.ampeco.tech",
        "chargepoint_id": "693968",
        "auth_token": "test_token",
        "evse_id": "test_evse_id",
    }
    return entry


@pytest.fixture
def coordinator(hass, mock_config_entry):
    """Coordinator with mocked API client."""
    with patch(
        "custom_components.ampeco_ev_charger.coordinator.async_get_clientsession"
    ):
        coord = EVChargerDataUpdateCoordinator(hass, config_entry=mock_config_entry)

    status = {
        "max_current_a": 16,
        "allowed_min_current_a": 6,
        "allowed_max_current_a": 16,
        "min_charging_current": 6,
        "enable_keep_awake": False,
    }
    coord.api_client.set_max_current = AsyncMock(return_value={"data": {}})
    coord.api_client.get_charger_status = AsyncMock(return_value={"data": status})
    coord.api_client.get_active_session = AsyncMock(return_value={})
    coord.async_refresh = AsyncMock()
    coord.data = {"status": status, "session": {}}
    return coord


async def test_set_max_current_uses_service_param(coordinator):
    """Explicit max_current param is sent with companion fields when idle."""
    await coordinator.set_max_current(10)

    coordinator.api_client.set_max_current.assert_awaited_once_with(
        10,
        min_charging_current=6,
        enable_keep_awake=False,
    )
    coordinator.async_refresh.assert_awaited_once()


async def test_set_max_current_defaults_when_status_empty(coordinator):
    """Defaults apply when idle and companion fields are missing from fresh status."""
    coordinator.api_client.get_charger_status = AsyncMock(
        return_value={
            "data": {
                "allowed_min_current_a": 6,
                "allowed_max_current_a": 16,
            }
        }
    )

    await coordinator.set_max_current()

    coordinator.api_client.set_max_current.assert_awaited_once_with(
        DEFAULT_MAX_CURRENT_A,
        min_charging_current=DEFAULT_MIN_CHARGING_CURRENT,
        enable_keep_awake=DEFAULT_ENABLE_KEEP_AWAKE,
    )


async def test_set_max_current_active_session_omits_unknown_companion_fields(
    coordinator,
):
    """During charging, do not send companion defaults that may stop the session."""
    coordinator.api_client.get_charger_status = AsyncMock(
        return_value={"data": {"max_current_a": 16}}
    )
    coordinator.api_client.get_active_session = AsyncMock(
        return_value={"session": {"id": "session-1"}}
    )

    await coordinator.set_max_current(10)

    coordinator.api_client.set_max_current.assert_awaited_once_with(
        10,
        min_charging_current=None,
        enable_keep_awake=None,
    )


async def test_set_max_current_active_session_preserves_reported_companion_fields(
    coordinator,
):
    """During charging, include companion fields when the API reports them."""
    coordinator.api_client.get_active_session = AsyncMock(
        return_value={"session": {"id": "session-1"}}
    )

    await coordinator.set_max_current(10)

    coordinator.api_client.set_max_current.assert_awaited_once_with(
        10,
        min_charging_current=6,
        enable_keep_awake=False,
    )


async def test_set_max_current_skips_when_unchanged(coordinator):
    """No PATCH when the charger already reports the target current."""
    await coordinator.set_max_current(16)

    coordinator.api_client.set_max_current.assert_not_awaited()


async def test_set_max_current_cooldown_during_active_session(coordinator):
    """Rapid calls during charging are rate-limited."""
    coordinator.api_client.get_active_session = AsyncMock(
        return_value={"session": {"id": "session-1"}}
    )
    coordinator.api_client.get_charger_status = AsyncMock(
        return_value={"data": {"max_current_a": 6}}
    )

    await coordinator.set_max_current(10)
    await coordinator.set_max_current(12)

    assert coordinator.api_client.set_max_current.await_count == 1


async def test_set_max_current_rejects_below_api_minimum(coordinator):
    """Values below 6 A are rejected (API minimum)."""
    with pytest.raises(HomeAssistantError, match="outside allowed range"):
        await coordinator.set_max_current(4)

    coordinator.api_client.set_max_current.assert_not_awaited()


async def test_set_max_current_rejects_out_of_range(coordinator):
    """Out-of-range values raise HomeAssistantError."""
    with pytest.raises(HomeAssistantError, match="outside allowed range"):
        await coordinator.set_max_current(40)

    coordinator.api_client.set_max_current.assert_not_awaited()


async def test_active_session_auth_failure_starts_coordinator_refresh(coordinator):
    """Background auth failure reaches the coordinator without self-cancellation."""
    from custom_components.ampeco_ev_charger.exceptions import AuthenticationError

    coordinator.api_client.get_active_session.side_effect = AuthenticationError
    coordinator._start_active_session_polling()
    task = coordinator._active_session_task
    await task

    coordinator.async_refresh.assert_awaited_once()
    assert not task.cancelled()
    assert not coordinator._active_session_running
    assert coordinator._active_session_task is None


async def test_shutdown_cancels_active_session_polling(coordinator):
    """Reloading must stop polling with the old token."""
    import asyncio

    task = asyncio.create_task(asyncio.sleep(3600))
    coordinator._active_session_running = True
    coordinator._active_session_task = task
    await coordinator.async_shutdown()
    await asyncio.gather(task, return_exceptions=True)

    assert task.cancelled()
    assert not coordinator._active_session_running
    assert coordinator._active_session_task is None

"""Tests for AMPECO EV Charger API client."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.ampeco_ev_charger.api_client import EVChargerApiClient


@pytest.fixture
def api_client():
    """Create an API client with a mocked aiohttp session."""
    session = MagicMock()
    client = EVChargerApiClient(
        host="https://example.charge.ampeco.tech",
        chargepoint_id="693968",
        auth_token="test_token",
        session=session,
    )
    client._make_request = AsyncMock(return_value={"data": {}})
    return client


async def test_set_max_current_patch(api_client):
    """PATCH charge point with snake_case body."""
    await api_client.set_max_current(
        16,
        min_charging_current=5,
        enable_keep_awake=False,
    )

    api_client._make_request.assert_awaited_once_with(
        "PATCH",
        "app/personal/charge-points/693968",
        headers=api_client._headers,
        json_data={
            "max_current_a": 16,
            "min_charging_current": 5,
            "enable_keep_awake": False,
        },
    )


async def test_set_max_current_max_only_payload(api_client):
    """PATCH may send only max_current_a during an active session."""
    await api_client.set_max_current(10)

    api_client._make_request.assert_awaited_once_with(
        "PATCH",
        "app/personal/charge-points/693968",
        headers=api_client._headers,
        json_data={"max_current_a": 10},
    )


async def test_set_max_current_preserves_companion_fields(api_client):
    """Companion fields are passed through to the PATCH body."""
    await api_client.set_max_current(
        10,
        min_charging_current=6,
        enable_keep_awake=True,
    )

    _, kwargs = api_client._make_request.await_args
    assert kwargs["json_data"] == {
        "max_current_a": 10,
        "min_charging_current": 6,
        "enable_keep_awake": True,
    }

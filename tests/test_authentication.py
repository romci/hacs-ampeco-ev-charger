"""Verify HTTP authentication failures reach Home Assistant's reauth handler."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ampeco_ev_charger.api_client import EVChargerApiClient
from custom_components.ampeco_ev_charger.const import DOMAIN
from custom_components.ampeco_ev_charger.exceptions import AuthenticationError


def unauthorized_client():
    """Use the real request path with a mocked HTTP 401 response."""
    response = MagicMock(status=401)
    session = MagicMock(request=AsyncMock(return_value=response))
    return EVChargerApiClient("https://example.test", "charger", "expired", session)


@pytest.mark.parametrize("method", ["get_charger_status", "get_active_session"])
async def test_http_401_is_authentication_error(method):
    """Neither the base client nor session fetching may swallow auth failures."""
    client = unauthorized_client()
    with pytest.raises(AuthenticationError):
        await getattr(client, method)()


async def test_setup_http_401_starts_reauth(hass, mock_config_entry_data):
    """An expired token during setup automatically prompts for reauthentication."""
    entry = MockConfigEntry(domain=DOMAIN, data=mock_config_entry_data)
    entry.add_to_hass(hass)
    with patch(
        "custom_components.ampeco_ev_charger.coordinator.EVChargerDataUpdateCoordinator._create_client",
        return_value=unauthorized_client(),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == config_entries.SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == entry.entry_id
    assert flows[0]["step_id"] == "reauth_confirm"


@pytest.mark.parametrize(
    "source", [config_entries.SOURCE_REAUTH, config_entries.SOURCE_RECONFIGURE]
)
async def test_token_replacement_preserves_registry(
    hass, mock_config_entry_data, mock_charger_status_response, source
):
    """A real unload/setup uses the new token and preserves entity/device IDs."""
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    entry = MockConfigEntry(domain=DOMAIN, data=mock_config_entry_data)
    entry.add_to_hass(hass)
    status = mock_charger_status_response["data"]
    with (
        patch(
            "custom_components.ampeco_ev_charger.coordinator.EVChargerDataUpdateCoordinator._async_update_data",
            return_value={"status": status, "session": {}},
        ),
        patch(
            "custom_components.ampeco_ev_charger.config_flow.validate_auth",
            return_value=[status],
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        registry = er.async_get(hass)
        devices = dr.async_get(hass)
        before_entities = set(registry.entities)
        before_devices = set(devices.devices)
        old_coordinator = hass.data[DOMAIN][entry.entry_id]
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": source, "entry_id": entry.entry_id},
            data=entry.data if source == config_entries.SOURCE_REAUTH else None,
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"auth_token": "replacement"}
        )
        await hass.async_block_till_done()

    assert result["type"].value == "abort"
    assert entry.state is ConfigEntryState.LOADED
    assert set(registry.entities) == before_entities
    assert set(devices.devices) == before_devices
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    coordinator = hass.data[DOMAIN][entry.entry_id]
    assert coordinator is not old_coordinator
    assert old_coordinator._shutdown_requested
    assert coordinator.api_client._headers["Authorization"] == "Bearer replacement"

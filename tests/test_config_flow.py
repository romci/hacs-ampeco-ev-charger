"""Test setup, reauthentication, and proactive token replacement."""

from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ampeco_ev_charger.config_flow import (
    CannotConnect,
    InvalidAuth,
    NoChargepointsFound,
    validate_auth,
)
from custom_components.ampeco_ev_charger.const import DOMAIN
from custom_components.ampeco_ev_charger.exceptions import (
    AuthenticationError,
)
from custom_components.ampeco_ev_charger.exceptions import (
    ConnectionError as ApiConnectionError,
)

FLOW = "custom_components.ampeco_ev_charger.config_flow"
CHARGEPOINTS = [
    {"id": "test_chargepoint_id", "name": "Test", "evses": [{"id": "test_evse_id"}]}
]


@pytest.fixture
def entry(hass, mock_config_entry_data):
    """Existing entry with no unique ID, as created by earlier releases."""
    entry = MockConfigEntry(
        domain=DOMAIN, data=mock_config_entry_data, title="My charger"
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture(
    params=[config_entries.SOURCE_REAUTH, config_entries.SOURCE_RECONFIGURE]
)
def source(request):
    """Exercise automatic and manual token replacement."""
    return request.param


async def start_flow(hass, entry, source):
    """Start a flow linked to the existing config entry."""
    return await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": source, "entry_id": entry.entry_id},
        data=entry.data if source == config_entries.SOURCE_REAUTH else None,
    )


async def test_replace_token(hass, entry, source):
    """Update only the selected entry's token and reload without duplicating it."""
    original_data = dict(entry.data)
    other = MockConfigEntry(
        domain=DOMAIN, data={**entry.data, "chargepoint_id": "other"}
    )
    other.add_to_hass(hass)
    result = await start_flow(hass, entry, source)
    assert result["type"] is FlowResultType.FORM
    assert "auth_token" in result["data_schema"].schema
    assert "test_auth_token" not in str(result["data_schema"])

    with (
        patch(f"{FLOW}.validate_auth", return_value=CHARGEPOINTS) as validate,
        patch.object(hass.config_entries, "async_reload", return_value=True) as reload,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"auth_token": "replacement"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == f"{source}_successful"
    assert entry.data == {**original_data, "auth_token": "replacement"}
    assert entry.title == "My charger"
    assert other.data["auth_token"] == "test_auth_token"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2
    validate.assert_awaited_once_with(hass, original_data["api_host"], "replacement")
    reload.assert_awaited_once_with(entry.entry_id)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (InvalidAuth, "invalid_auth"),
        (CannotConnect, "cannot_connect"),
        (NoChargepointsFound, "no_chargepoints"),
        (ValueError, "unknown"),
    ],
)
async def test_replacement_errors(hass, entry, source, error, expected):
    """Failed validation preserves the old token and permits retrying."""
    original_data = dict(entry.data)
    result = await start_flow(hass, entry, source)
    with (
        patch(f"{FLOW}.validate_auth", side_effect=error),
        patch.object(hass.config_entries, "async_reload") as reload,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"auth_token": "bad-token"}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": expected}
        assert entry.data == original_data
        reload.assert_not_called()

    with (
        patch(f"{FLOW}.validate_auth", return_value=CHARGEPOINTS),
        patch.object(hass.config_entries, "async_reload", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"auth_token": "replacement"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert entry.data["auth_token"] == "replacement"


@pytest.mark.parametrize(
    "chargepoints",
    [
        [{"id": "different-charger", "evses": [{"id": "test_evse_id"}]}],
        [{"id": "test_chargepoint_id", "evses": [{"id": "different-evse"}]}],
        [{"id": "test_chargepoint_id", "evses": []}],
    ],
)
async def test_replacement_requires_same_charger(hass, entry, source, chargepoints):
    """A different charger or EVSE cannot silently replace the existing device."""
    result = await start_flow(hass, entry, source)
    with patch(f"{FLOW}.validate_auth", return_value=chargepoints):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"auth_token": "other-account"}
        )
    assert result["errors"] == {"base": "charger_mismatch"}
    assert entry.data["auth_token"] == "test_auth_token"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (AuthenticationError, InvalidAuth),
        (ApiConnectionError, CannotConnect),
    ],
)
async def test_validate_api_errors(hass, error, expected):
    """Map API client failures to useful form errors."""
    with patch(f"{FLOW}.EVChargerApiClient._make_request", side_effect=error):
        with pytest.raises(expected):
            await validate_auth(hass, "https://example.test", "token")


@pytest.mark.parametrize("response", [{}, {"data": []}])
async def test_validate_empty_response(hass, response):
    """Reject missing data and empty charger lists."""
    with patch(f"{FLOW}.EVChargerApiClient._make_request", return_value=response):
        with pytest.raises(InvalidAuth if not response else NoChargepointsFound):
            await validate_auth(hass, "https://example.test", "token")


async def test_initial_setup(hass, mock_config_entry_data, mock_setup_entry):
    """Initial setup still selects a charger and creates an entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with patch(f"{FLOW}.validate_auth", return_value=CHARGEPOINTS):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "api_host": mock_config_entry_data["api_host"],
                "auth_token": "test_auth_token",
            },
        )
    assert result["step_id"] == "select_chargepoint"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"chargepoint_id": "test_chargepoint_id"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == mock_config_entry_data

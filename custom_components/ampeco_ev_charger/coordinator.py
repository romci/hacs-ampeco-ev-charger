"""DataUpdateCoordinator for EV Charger."""

from datetime import timedelta, datetime
import logging
import asyncio
import time
from typing import Any, Optional

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    DOMAIN,
    SCAN_INTERVAL,
    DEFAULT_TIMEOUT,
    IDLE_SCAN_INTERVAL,
    DEFAULT_MAX_CURRENT_A,
    DEFAULT_MIN_CHARGING_CURRENT,
    DEFAULT_ENABLE_KEEP_AWAKE,
    MIN_CURRENT_A,
    MAX_CURRENT_A,
    SET_MAX_CURRENT_ACTIVE_SESSION_COOLDOWN,
)
from .api_client import EVChargerApiClient
from .retry import AdaptivePollingStrategy
from .exceptions import AuthenticationError, NoActiveSessionError, AlreadyChargingError

_LOGGER = logging.getLogger(__name__)


class EVChargerDataUpdateCoordinator(DataUpdateCoordinator):
    """Class to manage fetching data from the API."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        config_entry,
    ) -> None:
        """Initialize coordinator."""
        self.polling_strategy = AdaptivePollingStrategy(hass)

        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=self.polling_strategy.update_interval,
        )

        self.api_client = self._create_client(hass, config_entry)

        # Initialize variables for active session polling
        self._active_session_task: asyncio.Task | None = None
        self._active_session_interval = timedelta(seconds=30)
        self._active_session_running = False
        self._set_max_current_lock = asyncio.Lock()
        self._last_set_max_current_at: float | None = None

    async def async_shutdown(self) -> None:
        """Stop active-session polling when this entry is unloaded or reloaded."""
        self._stop_active_session_polling()
        await super().async_shutdown()

    def _create_client(self, hass: HomeAssistant, config_entry) -> EVChargerApiClient:
        """Create API client instance."""
        return EVChargerApiClient(
            host=config_entry.data["api_host"],
            chargepoint_id=config_entry.data["chargepoint_id"],
            auth_token=config_entry.data["auth_token"],
            session=async_get_clientsession(hass),
        )

    async def _async_update_data(self) -> dict[str, Any]:
        """Update data via library."""
        try:
            _LOGGER.debug("Fetching charger status")
            charger_status = await self.api_client.get_charger_status()

            # Extract EVSE status
            evse = charger_status.get("data", {}).get("evses", [{}])[0]
            evse_status = evse.get("status", "unknown")

            # Get session data directly from charge_point info
            active_session = await self.api_client.get_active_session()
            has_session = bool(active_session.get("session", {}))

            # Start or stop session polling based on EVSE status and session existence
            if has_session and evse_status in ["charging", "preparing"]:
                _LOGGER.debug("Active session detected with status: %s", evse_status)
                self._start_active_session_polling()
            else:
                _LOGGER.debug("No active charging session or status is inactive")
                self._stop_active_session_polling()

            # Update polling strategy based on charging status
            is_charging = evse_status in ["charging", "preparing"]
            self.polling_strategy.update_charging_state(is_charging)

            # Update the coordinator's update interval
            old_interval = self.update_interval
            self.update_interval = self.polling_strategy.update_interval
            _LOGGER.debug(
                "Updated coordinator interval: %s -> %s",
                old_interval,
                self.update_interval,
            )

            return {
                "status": charger_status.get("data", {}),
                "session": active_session.get("session", {}),
            }

        except AuthenticationError as err:
            _LOGGER.error("Authentication failed: %s", str(err))
            self._stop_active_session_polling()
            raise ConfigEntryAuthFailed from err
        except Exception as err:
            _LOGGER.error("Update failed: %s", str(err))
            await self.polling_strategy.handle_error(err)
            raise UpdateFailed(f"Update failed: {err}") from err

    async def start_charging(
        self, evse_id: str, max_current: Optional[int] = None
    ) -> dict[str, Any]:
        """Start charging session.

        Args:
            evse_id: The ID of the EVSE to start charging
            max_current: Optional maximum charging current in amperes (6-16A)
        """
        _LOGGER.debug(
            f"Starting charging with EVSE ID: {evse_id}, max current: {max_current or 'default'}"
        )
        try:
            result = await self.api_client.start_charging(evse_id, max_current)
            self.polling_strategy.update_charging_state(True)
            await self.async_refresh()
            self._start_active_session_polling()
            return result
        except AlreadyChargingError as err:
            _LOGGER.info(
                "Attempted to start charging but a session is already active: %s", err
            )
            # We still want to refresh data and start polling
            self.polling_strategy.update_charging_state(True)
            await self.async_refresh()
            self._start_active_session_polling()
            # Return the current session data
            return self.data.get("session", {})

    async def stop_charging(self) -> dict[str, Any]:
        """Stop charging session."""
        try:
            result = await self.api_client.stop_charging()
            self.polling_strategy.update_charging_state(False)
            await self.async_refresh()
            self._stop_active_session_polling()
            return result
        except Exception as err:
            _LOGGER.error("Error stopping charging session: %s", str(err))
            # Force update data to get latest state
            await self.async_refresh()
            # Still stop polling since we attempted to stop
            self.polling_strategy.update_charging_state(False)
            self._stop_active_session_polling()
            # Re-raise the error for the service call handler
            raise

    async def set_max_current(self, max_current: int | None = None) -> dict[str, Any]:
        """Set maximum charging current on the charge point."""
        async with self._set_max_current_lock:
            charger_status = await self.api_client.get_charger_status()
            status = charger_status.get("data", {})
            active_session = await self.api_client.get_active_session()
            has_active_session = bool(active_session.get("session"))

            if max_current is not None:
                target = max_current
            elif status.get("max_current_a") is not None:
                target = int(status["max_current_a"])
            else:
                target = DEFAULT_MAX_CURRENT_A

            min_allowed = MIN_CURRENT_A
            max_allowed = MAX_CURRENT_A

            if target < min_allowed or target > max_allowed:
                raise HomeAssistantError(
                    f"Max current {target} A is outside allowed range "
                    f"({min_allowed}–{max_allowed} A)"
                )

            current = status.get("max_current_a")
            if current is not None and int(current) == target:
                _LOGGER.debug(
                    "Max current already %s A, skipping PATCH", target
                )
                return {}

            if has_active_session and self._last_set_max_current_at is not None:
                elapsed = time.monotonic() - self._last_set_max_current_at
                cooldown = SET_MAX_CURRENT_ACTIVE_SESSION_COOLDOWN.total_seconds()
                if elapsed < cooldown:
                    _LOGGER.info(
                        "Skipping set_max_current to %s A during active session "
                        "(cooldown, %.0fs remaining)",
                        target,
                        cooldown - elapsed,
                    )
                    return {}

            min_charging_current: int | None = None
            enable_keep_awake: bool | None = None

            if status.get("min_charging_current") is not None:
                min_charging_current = int(status["min_charging_current"])
            elif not has_active_session:
                min_charging_current = DEFAULT_MIN_CHARGING_CURRENT

            if status.get("enable_keep_awake") is not None:
                enable_keep_awake = bool(status["enable_keep_awake"])
            elif not has_active_session:
                enable_keep_awake = DEFAULT_ENABLE_KEEP_AWAKE

            _LOGGER.debug(
                "Setting max current to %s A (active_session=%s, min_charging_current=%s, "
                "enable_keep_awake=%s)",
                target,
                has_active_session,
                min_charging_current,
                enable_keep_awake,
            )

            result = await self.api_client.set_max_current(
                target,
                min_charging_current=min_charging_current,
                enable_keep_awake=enable_keep_awake,
            )
            self._last_set_max_current_at = time.monotonic()
            await self.async_refresh()
            return result

    def _start_active_session_polling(self) -> None:
        """Start the active session polling loop."""
        if not self._active_session_running:
            _LOGGER.debug("Starting active session polling loop")
            self._active_session_running = True
            self._active_session_task = asyncio.create_task(self._active_session_loop())

    def _stop_active_session_polling(self) -> None:
        """Stop the active session polling loop."""
        if self._active_session_running and self._active_session_task:
            _LOGGER.debug("Stopping active session polling loop")
            if self._active_session_task is not asyncio.current_task():
                self._active_session_task.cancel()
            self._active_session_task = None
            self._active_session_running = False

    async def _active_session_loop(self) -> None:
        """Loop to poll active session data every 30 seconds."""
        while self._active_session_running:
            try:
                _LOGGER.debug("Fetching active session data")
                active_session = await self.api_client.get_active_session()

                if active_session and active_session.get("session"):
                    session_data = active_session.get("session", {})
                    self.data["session"] = session_data
                    self.async_set_updated_data(self.data)

                    # Check if still in a charging state
                    charger_status = await self.api_client.get_charger_status()
                    evse = charger_status.get("data", {}).get("evses", [{}])[0]
                    evse_status = evse.get("status", "unknown")

                    if evse_status not in ["charging", "preparing"]:
                        _LOGGER.debug(
                            "EVSE not in charging/preparing state - session might have ended"
                        )
                        self._stop_active_session_polling()
                        await self.async_refresh()
                        break
                else:
                    _LOGGER.debug("No session found, stopping active session polling")
                    self._stop_active_session_polling()
                    await self.async_refresh()
                    break

            except AuthenticationError as err:
                _LOGGER.error(
                    "Authentication failed during active session polling: %s", str(err)
                )
                self._stop_active_session_polling()
                # Let the coordinator handle the auth failure and start reauth.
                await self.async_refresh()
                break
            except Exception as err:
                _LOGGER.error("Error during active session polling: %s", str(err))
                await self.polling_strategy.handle_error(err)
                # Don't immediately break the polling loop on general errors
                # It might be a temporary issue

            await asyncio.sleep(self._active_session_interval.total_seconds())

    async def manual_update_evse_status(self) -> None:
        """Manually trigger a data update for EVSE status."""
        _LOGGER.debug("Manually triggering EVSE status update")
        await self.async_refresh()

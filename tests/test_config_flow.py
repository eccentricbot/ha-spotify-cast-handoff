"""Config flow and lifecycle tests."""

from __future__ import annotations

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.spotify_cast_handoff.const import (
    CONF_SPOTIFY_ENTRY_ID,
    DOMAIN,
    SERVICE_TRANSFER,
)


async def _start(hass: HomeAssistant):
    hass.config.components.update({"cast", "spotify"})
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


async def test_abort_without_spotify(hass: HomeAssistant) -> None:
    """No core Spotify entry → abort, no credentials asked."""
    result = await _start(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_spotify"


async def test_single_spotify_entry_creates_directly(
    hass: HomeAssistant, spotify_entry: MockConfigEntry, cast_entry
) -> None:
    """One Spotify account → created without a form; only its entry id stored."""
    result = await _start(hass)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_SPOTIFY_ENTRY_ID: spotify_entry.entry_id}


async def test_multiple_spotify_entries_asks(
    hass: HomeAssistant, spotify_entry: MockConfigEntry, cast_entry
) -> None:
    """Multiple Spotify accounts → user picks one."""
    other = MockConfigEntry(domain="spotify", title="Partner", unique_id="other")
    other.add_to_hass(hass)
    result = await _start(hass)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SPOTIFY_ENTRY_ID: other.entry_id}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_SPOTIFY_ENTRY_ID: other.entry_id}


async def test_single_instance(hass: HomeAssistant, setup_integration) -> None:
    """Second add aborts."""
    result = await _start(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_setup_waits_for_cast(hass: HomeAssistant, spotify_entry: MockConfigEntry) -> None:
    """Cast integration not loaded → setup retries with a clear reason."""
    hass.config.components.update({"cast", "spotify"})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SPOTIFY_ENTRY_ID: spotify_entry.entry_id})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert "Cast" in (entry.reason or "")


async def test_unload_reload(hass: HomeAssistant, setup_integration) -> None:
    """Unload/reload works; service stays registered (HA best practice)."""
    entry = setup_integration
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert hass.services.has_service(DOMAIN, SERVICE_TRANSFER)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED


async def test_service_description_loads(hass: HomeAssistant, setup_integration) -> None:
    """services.yaml and translations parse and describe the action."""
    from homeassistant.helpers.service import async_get_all_descriptions

    desc = (await async_get_all_descriptions(hass))[DOMAIN][SERVICE_TRANSFER]
    assert set(desc["fields"]) == {"entity_id", "volume_level", "play"}

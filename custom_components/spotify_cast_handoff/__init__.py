"""Spotify Cast Handoff: move current Spotify playback onto Google Cast speakers."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import (
    ATTR_PLAY,
    ATTR_VOLUME_LEVEL,
    CAST_DOMAIN,
    CONF_DESKTOP_TOKEN,
    CONF_SPOTIFY_ENTRY_ID,
    DOMAIN,
    SERVICE_TRANSFER,
)
from .desktop_auth import DesktopTokenManager
from .handoff import async_handoff
from .spotify_api import SpotifyApi

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

TRANSFER_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Optional(ATTR_VOLUME_LEVEL): vol.All(vol.Coerce(float), vol.Range(min=0, max=1)),
        vol.Optional(ATTR_PLAY, default=True): cv.boolean,
    }
)


@dataclass
class HandoffRuntime:
    """Runtime data for the config entry."""

    desktop: DesktopTokenManager
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


type HandoffConfigEntry = ConfigEntry[HandoffRuntime]


def _err(key: str) -> HomeAssistantError:
    return HomeAssistantError(translation_domain=DOMAIN, translation_key=key)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the transfer service."""

    async def _transfer(call: ServiceCall) -> None:
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise _err("not_loaded")
        entry: HandoffConfigEntry = entries[0]

        spotify_entry = hass.config_entries.async_get_entry(entry.data[CONF_SPOTIFY_ENTRY_ID])
        if spotify_entry is None:
            raise _err("spotify_entry_missing")
        if spotify_entry.state is not ConfigEntryState.LOADED:
            raise _err("reauth_required")
        # Reuse the core integration's OAuth2Session so token refreshes share its
        # lock and are written back to its entry. We never store tokens ourselves.
        api = SpotifyApi(hass, spotify_entry.runtime_data.session)

        await async_handoff(
            hass,
            api,
            entry,
            call.data[ATTR_ENTITY_ID],
            call.data.get(ATTR_VOLUME_LEVEL),
            call.data[ATTR_PLAY],
        )

    hass.services.async_register(DOMAIN, SERVICE_TRANSFER, _transfer, schema=TRANSFER_SCHEMA)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: HandoffConfigEntry) -> bool:
    """Set up from a config entry."""
    if not hass.config_entries.async_loaded_entries(CAST_DOMAIN):
        raise ConfigEntryNotReady(translation_domain=DOMAIN, translation_key="cast_not_loaded")
    if hass.config_entries.async_get_entry(entry.data[CONF_SPOTIFY_ENTRY_ID]) is None:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="spotify_entry_missing"
        )
    if not entry.data.get(CONF_DESKTOP_TOKEN):
        # Entries from 0.1.x have no desktop sign-in yet; ask the user for it.
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="desktop_reauth_required"
        )
    entry.runtime_data = HandoffRuntime(desktop=DesktopTokenManager(hass, entry))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: HandoffConfigEntry) -> bool:
    """Unload a config entry."""
    return True

"""Core handoff logic: move the current Spotify session onto a Cast speaker."""

from __future__ import annotations

import asyncio
import time
import unicodedata
from typing import Any

from homeassistant.components.media_player import (
    ATTR_MEDIA_VOLUME_LEVEL,
    SERVICE_VOLUME_SET,
)
from homeassistant.components.media_player import DOMAIN as MP_DOMAIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .cast_wake import CastWakeError, async_wake
from .const import CAST_DOMAIN, DOMAIN, LOGGER, WAKE_POLL_INTERVAL, WAKE_TIMEOUT
from .desktop_auth import DesktopAuthConnectionError, DesktopAuthError
from .spotify_api import (
    SpotifyApi,
    SpotifyApiError,
    SpotifyAuthError,
    SpotifyConnectionError,
)


def _err(key: str, **placeholders: Any) -> HomeAssistantError:
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders={k: str(v) for k, v in placeholders.items()},
    )


def normalize_name(name: str) -> str:
    """Normalize a device name for comparison (unicode, case, whitespace)."""
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


def match_device(devices: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    """Return the single Spotify device whose name exactly matches `name`."""
    wanted = normalize_name(name)
    matches = [d for d in devices if normalize_name(str(d.get("name", ""))) == wanted]
    if len(matches) > 1:
        raise _err("ambiguous_device", name=name, count=len(matches))
    return matches[0] if matches else None


def resolve_cast_name(hass: HomeAssistant, entity_id: str) -> str:
    """Validate entity_id is an available Cast player; return its Cast name."""
    reg_entry = er.async_get(hass).async_get(entity_id)
    if reg_entry is None or reg_entry.platform != CAST_DOMAIN:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="not_cast_entity",
            translation_placeholders={"entity_id": entity_id},
        )
    state = hass.states.get(entity_id)
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        raise _err("speaker_unavailable", entity_id=entity_id)

    # The device registry name is the speaker's name in the Google Home app, which
    # is what Spotify shows. User renames in HA (name_by_user) are ignored.
    if reg_entry.device_id and (device := dr.async_get(hass).async_get(reg_entry.device_id)):
        if device.name:
            return device.name
    return reg_entry.original_name or state.name


def _seen(devices: list[dict[str, Any]]) -> str:
    """Names of the devices Spotify listed, for error messages."""
    return ", ".join(f'"{d.get("name", "?")}"' for d in devices) or "no devices"


async def _find_or_wake(
    hass: HomeAssistant, api: SpotifyApi, entry: ConfigEntry, entity_id: str, name: str
) -> dict[str, Any]:
    devices = await api.get_devices()
    device = match_device(devices, name)
    if device is not None:
        return device

    LOGGER.debug(
        "%s (%s) not in Spotify's device list (%s); signing it in",
        entity_id,
        name,
        _seen(devices),
    )
    try:
        device_id = await async_wake(
            hass, entity_id, entry.runtime_data.desktop.async_get_access_token
        )
    except CastWakeError as err:
        LOGGER.debug("Signing in %s failed: %s", entity_id, err)
        raise _err("wake_failed", name=name, reason=str(err)) from err

    deadline = time.monotonic() + WAKE_TIMEOUT
    while time.monotonic() < deadline:
        await asyncio.sleep(WAKE_POLL_INTERVAL)
        # Re-list every time: the device may take a moment to register.
        devices = await api.get_devices()
        by_id = [d for d in devices if d.get("id") == device_id]
        device = by_id[0] if by_id else match_device(devices, name)
        if device is not None:
            return device
    raise _err("device_not_found", name=name, seen=_seen(devices))


async def _set_volume(hass: HomeAssistant, entity_id: str, level: float) -> None:
    try:
        await hass.services.async_call(
            MP_DOMAIN,
            SERVICE_VOLUME_SET,
            {ATTR_ENTITY_ID: entity_id, ATTR_MEDIA_VOLUME_LEVEL: level},
            blocking=True,
        )
    except Exception as err:  # noqa: BLE001 - volume must never block the handoff
        LOGGER.warning("Could not set volume on %s: %s", entity_id, err)


async def async_handoff(
    hass: HomeAssistant,
    api: SpotifyApi,
    entry: ConfigEntry,
    entity_id: str,
    volume_level: float | None,
    play: bool,
) -> None:
    """Move the user's Spotify playback to the Cast speaker/group `entity_id`."""
    name = resolve_cast_name(hass, entity_id)
    runtime = entry.runtime_data
    async with runtime.lock:
        try:
            await _async_handoff_locked(hass, api, entry, entity_id, name, volume_level, play)
        except DesktopAuthError as err:
            # Desktop sign-in revoked/expired: prompt the user to sign in again.
            entry.async_start_reauth(hass)
            raise _err("desktop_reauth_required") from err
        except SpotifyAuthError as err:
            raise _err("reauth_required") from err
        except (SpotifyConnectionError, DesktopAuthConnectionError) as err:
            raise _err("cannot_connect") from err
        except SpotifyApiError as err:
            if err.status == 403 and err.reason == "PREMIUM_REQUIRED":
                raise _err("premium_required") from err
            if err.status == 403:
                raise _err("forbidden", message=err.message) from err
            raise _err("spotify_error", status=err.status, message=err.message) from err


async def _async_handoff_locked(
    hass: HomeAssistant,
    api: SpotifyApi,
    entry: ConfigEntry,
    entity_id: str,
    name: str,
    volume_level: float | None,
    play: bool,
) -> None:
    device = await _find_or_wake(hass, api, entry, entity_id, name)
    if device.get("is_restricted"):
        raise _err("device_restricted", name=name)

    if volume_level is not None:
        await _set_volume(hass, entity_id, volume_level)

    if device.get("is_active"):
        LOGGER.debug("Spotify is already playing on %s; nothing to transfer", name)
        return

    playback = await api.get_playback()
    try:
        await api.transfer(str(device["id"]), play)
    except SpotifyApiError as err:
        if err.status != 404:
            raise
        # The device may have vanished/re-registered between listing and transfer.
        devices = await api.get_devices()
        device = match_device(devices, name)
        if device is None:
            raise _err("device_not_found", name=name, seen=_seen(devices)) from err
        try:
            await api.transfer(str(device["id"]), play)
        except SpotifyApiError as err2:
            if err2.status == 404 and playback is None:
                raise _err("nothing_to_resume") from err2
            raise
    LOGGER.debug("Transferred Spotify playback to %s", name)

"""Edge-case tests for the transfer service."""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.spotify_cast_handoff.cast_wake import (
    CastWakeError,
    async_wake,
)
from custom_components.spotify_cast_handoff.const import DOMAIN, SERVICE_TRANSFER

from .conftest import (
    ACCESS_TOKEN,
    CLIENT_ERROR,
    NEW_ACCESS_TOKEN,
    REFRESH_TOKEN,
    SpotifyMock,
    device,
    spotify_error,
)

WAKE = "custom_components.spotify_cast_handoff.handoff.async_wake"
PLAYING = {"is_playing": True, "device": {"id": "phone", "name": "Phone"}}


async def _transfer(hass: HomeAssistant, entity_id: str, **extra) -> None:
    await hass.services.async_call(
        DOMAIN, SERVICE_TRANSFER, {"entity_id": entity_id, **extra}, blocking=True
    )


def _put_bodies(spotify: SpotifyMock) -> list:
    return [d for m, p, d, _ in spotify.calls if m == "PUT" and p == "/me/player"]


async def _expect(hass, entity_id, key, exc=HomeAssistantError, **extra):
    with pytest.raises(exc) as err:
        await _transfer(hass, entity_id, **extra)
    assert err.value.translation_key == key
    return err.value


@pytest.fixture
def kitchen(add_cast) -> str:
    """A single Cast speaker."""
    return add_cast("kitchen", "Kitchen speaker")


# ---------------------------------------------------------------- happy path


async def test_transfer_playing(
    hass: HomeAssistant,
    setup_integration,
    spotify: SpotifyMock,
    kitchen,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Visible speaker → PUT /me/player with device id and play=true."""
    spotify.devices([device("Phone", "phone", active=True), device("Kitchen speaker")])
    spotify.playback(PLAYING)
    await _transfer(hass, kitchen)
    assert _put_bodies(spotify) == [{"device_ids": ["dev1"], "play": True}]
    # The borrowed token is sent as a bearer header to Spotify only.
    assert aioclient_mock.mock_calls[-1][3]["Authorization"] == f"Bearer {ACCESS_TOKEN}"
    assert all(str(c[1]).startswith("https://api.spotify.com/") for c in aioclient_mock.mock_calls)


async def test_transfer_paused_play_false(
    hass: HomeAssistant, setup_integration, spotify, kitchen
) -> None:
    """play=false moves the session paused."""
    spotify.devices([device("Kitchen speaker")])
    spotify.playback({"is_playing": False})
    await _transfer(hass, kitchen, play=False)
    assert _put_bodies(spotify) == [{"device_ids": ["dev1"], "play": False}]


async def test_speaker_group(hass: HomeAssistant, setup_integration, spotify, add_cast) -> None:
    """Speaker groups are Cast entities too."""
    group = add_cast("downstairs", "Downstairs")
    spotify.devices([device("Downstairs", "grp")])
    await _transfer(hass, group)
    assert _put_bodies(spotify)[0]["device_ids"] == ["grp"]


async def test_nothing_playing_resumes_last_session(
    hass: HomeAssistant, setup_integration, spotify, kitchen
) -> None:
    """204 from /me/player but a recent session → transfer resumes it."""
    spotify.devices([device("Kitchen speaker")])
    spotify.playback(None)
    await _transfer(hass, kitchen)
    assert _put_bodies(spotify) == [{"device_ids": ["dev1"], "play": True}]


async def test_nothing_to_resume(hass: HomeAssistant, setup_integration, spotify, kitchen) -> None:
    """No playback and no recent session → clear error."""
    spotify.devices([device("Kitchen speaker")])
    spotify.playback(None)
    spotify.on(
        "PUT",
        "/me/player",
        spotify_error(404, "Player command failed: No active device found", "NO_ACTIVE_DEVICE"),
    )
    await _expect(hass, kitchen, "nothing_to_resume")


# ------------------------------------------------------------ target resolution


async def test_rejects_non_cast_entity(hass: HomeAssistant, setup_integration, spotify) -> None:
    """The Spotify media_player itself is not a valid target."""
    er.async_get(hass).async_get_or_create(
        "media_player", "spotify", "x", suggested_object_id="spotify_me"
    )
    hass.states.async_set("media_player.spotify_me", "playing")
    await _expect(hass, "media_player.spotify_me", "not_cast_entity", ServiceValidationError)
    assert spotify.calls == []


async def test_rejects_unknown_entity(hass: HomeAssistant, setup_integration, spotify) -> None:
    """Unregistered entity id."""
    await _expect(hass, "media_player.nope", "not_cast_entity", ServiceValidationError)


async def test_invalid_entity_id_format(hass: HomeAssistant, setup_integration) -> None:
    """Lists / garbage are rejected by the schema."""
    with pytest.raises(vol.Invalid):
        await _transfer(hass, "not an entity")


@pytest.mark.parametrize("state", ["unavailable", "unknown"])
async def test_speaker_offline(
    hass: HomeAssistant, setup_integration, spotify, add_cast, state
) -> None:
    """Offline speaker fails before contacting Spotify."""
    eid = add_cast("kitchen", "Kitchen speaker", state=state)
    await _expect(hass, eid, "speaker_unavailable")
    assert spotify.calls == []


@pytest.mark.parametrize(
    "spotify_name",
    ["kitchen speaker", "KITCHEN  Speaker", " Kitchen speaker ", "Ｋｉｔｃｈｅｎ speaker"],
)
async def test_name_normalization(
    hass: HomeAssistant, setup_integration, spotify, kitchen, spotify_name
) -> None:
    """Case, whitespace and unicode width differences still match."""
    spotify.devices([device(spotify_name)])
    await _transfer(hass, kitchen)
    assert len(_put_bodies(spotify)) == 1


async def test_ha_rename_ignored(hass: HomeAssistant, setup_integration, spotify, kitchen) -> None:
    """Renaming in HA (name_by_user / entity name) doesn't break matching."""
    ent = er.async_get(hass).async_get(kitchen)
    dr.async_get(hass).async_update_device(ent.device_id, name_by_user="Cooking area")
    er.async_get(hass).async_update_entity(kitchen, name="My kitchen")
    hass.states.async_set(kitchen, "idle", {"friendly_name": "My kitchen"})
    spotify.devices([device("Kitchen speaker")])
    await _transfer(hass, kitchen)
    assert len(_put_bodies(spotify)) == 1


async def test_duplicate_names_error(
    hass: HomeAssistant, setup_integration, spotify, kitchen
) -> None:
    """Two Spotify devices with the same name → refuse to guess."""
    spotify.devices([device("Kitchen speaker", "a"), device("kitchen speaker", "b")])
    err = await _expect(hass, kitchen, "ambiguous_device")
    assert err.translation_placeholders["count"] == "2"
    assert _put_bodies(spotify) == []


async def test_overlapping_names_exact_wins(
    hass: HomeAssistant, setup_integration, spotify, add_cast
) -> None:
    """'Downstairs' must not match 'Downstairs TV'."""
    group = add_cast("downstairs", "Downstairs")
    spotify.devices([device("Downstairs TV", "tv"), device("Downstairs", "grp")])
    await _transfer(hass, group)
    assert _put_bodies(spotify)[0]["device_ids"] == ["grp"]


async def test_already_active_is_noop(
    hass: HomeAssistant, setup_integration, spotify, kitchen, volume_calls
) -> None:
    """Target already playing → no transfer (no restart), volume still applied."""
    spotify.devices([device("Kitchen speaker", active=True)])
    await _transfer(hass, kitchen, volume_level=0.4)
    assert _put_bodies(spotify) == []
    assert len(volume_calls) == 1


async def test_restricted_device(hass: HomeAssistant, setup_integration, spotify, kitchen) -> None:
    """is_restricted → clear error."""
    spotify.devices([device("Kitchen speaker", restricted=True)])
    await _expect(hass, kitchen, "device_restricted")


# ---------------------------------------------------------------- playback content


@pytest.mark.parametrize(
    "message",
    [
        "Player command failed: Restriction violated",  # e.g. local file
        "Player command failed: Private session",
    ],
)
async def test_spotify_rejects_content(
    hass: HomeAssistant, setup_integration, spotify, kitchen, message
) -> None:
    """Content Spotify won't move → its message is surfaced readably."""
    spotify.devices([device("Kitchen speaker")])
    spotify.playback(PLAYING)
    spotify.on("PUT", "/me/player", spotify_error(400, message))
    err = await _expect(hass, kitchen, "spotify_error")
    assert err.translation_placeholders == {"status": "400", "message": message}


async def test_podcast_episode(hass: HomeAssistant, setup_integration, spotify, kitchen) -> None:
    """Episodes transfer like tracks."""
    spotify.devices([device("Kitchen speaker")])
    spotify.playback({"is_playing": True, "currently_playing_type": "episode"})
    await _transfer(hass, kitchen)
    assert len(_put_bodies(spotify)) == 1


# ---------------------------------------------------------------- wake path


async def test_wake_then_appears(hass: HomeAssistant, setup_integration, spotify, kitchen) -> None:
    """Missing → wake → appears on 3rd poll; uses the latest device id."""
    spotify.devices([], [], [device("Kitchen speaker", "old")], [device("Kitchen speaker", "new")])
    with patch(WAKE, AsyncMock()) as wake:
        # first list (before wake) empty, polls: [], [old] → found "old"
        await _transfer(hass, kitchen)
    wake.assert_awaited_once()
    assert _put_bodies(spotify)[0]["device_ids"] == ["old"]


async def test_device_id_changes_during_wake(
    hass: HomeAssistant, setup_integration, spotify, kitchen
) -> None:
    """If the id changes and the old one 404s, re-list and use the new id."""
    spotify.devices([], [device("Kitchen speaker", "old")], [device("Kitchen speaker", "new")])
    spotify.on("PUT", "/me/player", spotify_error(404, "Device not found"), {"status": 204})
    with patch(WAKE, AsyncMock()):
        await _transfer(hass, kitchen)
    assert [b["device_ids"] for b in _put_bodies(spotify)] == [["old"], ["new"]]


async def test_wake_timeout(hass: HomeAssistant, setup_integration, spotify, kitchen) -> None:
    """Never appears → device_not_found with retry guidance."""
    spotify.devices([])
    spotify.devices([device("Phone", "phone"), device("Living Room speaker", "lr")])
    with patch(WAKE, AsyncMock()):
        err = await _expect(hass, kitchen, "device_not_found")
    assert _put_bodies(spotify) == []
    # The error lists what Spotify saw, so name mismatches are diagnosable.
    assert err.translation_placeholders["seen"] == '"Phone", "Living Room speaker"'


async def test_wake_timeout_no_devices(
    hass: HomeAssistant, setup_integration, spotify, kitchen
) -> None:
    """Empty device list is reported explicitly."""
    with patch(WAKE, AsyncMock()):
        err = await _expect(hass, kitchen, "device_not_found")
    assert err.translation_placeholders["seen"] == "no devices"


async def test_wake_launch_fails(hass: HomeAssistant, setup_integration, spotify, kitchen) -> None:
    """App launch error → wake_failed."""
    spotify.devices([])
    with patch(WAKE, AsyncMock(side_effect=CastWakeError("x"))):
        await _expect(hass, kitchen, "wake_failed")


async def test_wake_group(hass: HomeAssistant, setup_integration, spotify, add_cast) -> None:
    """Groups wake the same way."""
    group = add_cast("downstairs", "Downstairs")
    spotify.devices([], [device("Downstairs", "grp")])
    with patch(WAKE, AsyncMock()) as wake:
        await _transfer(hass, group)
    assert wake.await_args.args[1] == group


async def test_async_wake_launches_spotify_app(hass: HomeAssistant) -> None:
    """async_wake starts only the Spotify receiver app; sends no credentials."""
    chromecast = MagicMock()
    entity = MagicMock(_chromecast=chromecast)
    hass.data["media_player"] = MagicMock(get_entity=MagicMock(return_value=entity))
    await async_wake(hass, "media_player.kitchen")
    chromecast.start_app.assert_called_once_with("CC32E753", timeout=10)


async def test_async_wake_busy_or_error(hass: HomeAssistant) -> None:
    """Launch exceptions (e.g. speaker busy / timeout) → CastWakeError."""
    chromecast = MagicMock()
    chromecast.start_app.side_effect = TimeoutError
    hass.data["media_player"] = MagicMock(
        get_entity=MagicMock(return_value=MagicMock(_chromecast=chromecast))
    )
    with pytest.raises(CastWakeError):
        await async_wake(hass, "media_player.kitchen")


async def test_async_wake_not_connected(hass: HomeAssistant) -> None:
    """No chromecast connection → CastWakeError."""
    hass.data["media_player"] = MagicMock(
        get_entity=MagicMock(return_value=MagicMock(_chromecast=None))
    )
    with pytest.raises(CastWakeError):
        await async_wake(hass, "media_player.kitchen")


# ---------------------------------------------------------------- API robustness


async def test_rate_limit_retry_then_success(
    hass: HomeAssistant, setup_integration, spotify, kitchen
) -> None:
    """429 with short Retry-After → one retry."""
    spotify.on(
        "GET",
        "/me/player/devices",
        {"status": 429, "headers": {"Retry-After": "2"}},
        {"json": {"devices": [device("Kitchen speaker")]}},
    )
    await _transfer(hass, kitchen)
    assert spotify.count("GET", "/me/player/devices") == 2


async def test_rate_limit_too_long(
    hass: HomeAssistant, setup_integration, spotify, kitchen
) -> None:
    """429 with long Retry-After → fail immediately."""
    spotify.on("GET", "/me/player/devices", {"status": 429, "headers": {"Retry-After": "120"}})
    await _expect(hass, kitchen, "spotify_error")
    assert spotify.count("GET", "/me/player/devices") == 1


async def test_rate_limit_twice(hass: HomeAssistant, setup_integration, spotify, kitchen) -> None:
    """Bounded: only a single retry."""
    spotify.on("GET", "/me/player/devices", {"status": 429, "headers": {"Retry-After": "1"}})
    await _expect(hass, kitchen, "spotify_error")
    assert spotify.count("GET", "/me/player/devices") == 2


async def test_server_error_retry(hass: HomeAssistant, setup_integration, spotify, kitchen) -> None:
    """5xx → one retry, then succeeds."""
    spotify.on(
        "GET",
        "/me/player/devices",
        {"status": 502},
        {"json": {"devices": [device("Kitchen speaker")]}},
    )
    await _transfer(hass, kitchen)


async def test_server_error_persistent(
    hass: HomeAssistant, setup_integration, spotify, kitchen
) -> None:
    """5xx twice → error."""
    spotify.on("GET", "/me/player/devices", {"status": 503})
    await _expect(hass, kitchen, "spotify_error")
    assert spotify.count("GET", "/me/player/devices") == 2


@pytest.mark.parametrize("exc", [CLIENT_ERROR, TimeoutError()])
async def test_network_failure(
    hass: HomeAssistant, setup_integration, spotify, kitchen, exc
) -> None:
    """Connection error / timeout → cannot_connect, no hang."""
    spotify.on("GET", "/me/player/devices", {"exc": exc})
    await _expect(hass, kitchen, "cannot_connect")


async def test_device_vanishes_mid_transfer(
    hass: HomeAssistant, setup_integration, spotify, kitchen
) -> None:
    """404 on transfer and device gone on re-list → device_not_found."""
    spotify.devices([device("Kitchen speaker")], [])
    spotify.playback(PLAYING)
    spotify.on("PUT", "/me/player", spotify_error(404, "Device not found"))
    await _expect(hass, kitchen, "device_not_found")


# ---------------------------------------------------------------- auth


async def test_premium_required(hass: HomeAssistant, setup_integration, spotify, kitchen) -> None:
    """403 PREMIUM_REQUIRED has its own message."""
    spotify.devices([device("Kitchen speaker")])
    spotify.on("PUT", "/me/player", spotify_error(403, "Premium required", "PREMIUM_REQUIRED"))
    await _expect(hass, kitchen, "premium_required")


async def test_other_forbidden(hass: HomeAssistant, setup_integration, spotify, kitchen) -> None:
    """Other 403 (e.g. missing scope) is distinct."""
    spotify.devices([device("Kitchen speaker")])
    spotify.on("PUT", "/me/player", spotify_error(403, "Insufficient client scope"))
    err = await _expect(hass, kitchen, "forbidden")
    assert err.translation_placeholders["message"] == "Insufficient client scope"


async def test_expired_token_refreshed_and_written_back(
    hass: HomeAssistant,
    setup_integration,
    spotify,
    kitchen,
    spotify_entry,
    oauth_impl,
    aioclient_mock,
) -> None:
    """Expired token → refreshed through the core entry's session, saved there."""
    hass.config_entries.async_update_entry(
        spotify_entry,
        data={**spotify_entry.data, "token": {**spotify_entry.data["token"], "expires_at": 0}},
    )
    spotify.devices([device("Kitchen speaker")])
    await _transfer(hass, kitchen)
    assert oauth_impl.refresh_calls == 1
    assert spotify_entry.data["token"]["access_token"] == NEW_ACCESS_TOKEN
    assert aioclient_mock.mock_calls[-1][3]["Authorization"] == f"Bearer {NEW_ACCESS_TOKEN}"
    # Nothing token-like is stored in our own entry.
    assert set(setup_integration.data) == {"spotify_entry_id"}


async def test_refresh_invalid_grant(
    hass: HomeAssistant, setup_integration, spotify, kitchen, spotify_entry, oauth_impl
) -> None:
    """Revoked access (invalid_grant) → reauth_required."""
    hass.config_entries.async_update_entry(
        spotify_entry,
        data={**spotify_entry.data, "token": {**spotify_entry.data["token"], "expires_at": 0}},
    )
    oauth_impl.refresh_error = aiohttp.ClientResponseError(
        MagicMock(), (), status=400, message="invalid_grant"
    )
    await _expect(hass, kitchen, "reauth_required")
    assert spotify.calls == []


async def test_401_from_api(hass: HomeAssistant, setup_integration, spotify, kitchen) -> None:
    """401 from the API → reauth_required."""
    spotify.on("GET", "/me/player/devices", spotify_error(401, "The access token expired"))
    await _expect(hass, kitchen, "reauth_required")


@pytest.mark.parametrize(
    "state",
    [ConfigEntryState.SETUP_RETRY, ConfigEntryState.SETUP_ERROR, ConfigEntryState.NOT_LOADED],
)
async def test_spotify_entry_not_loaded(
    hass: HomeAssistant, setup_integration, spotify, kitchen, spotify_entry, state
) -> None:
    """Core Spotify entry not loaded / needs reauth → clear error."""
    spotify_entry.mock_state(hass, state)
    await _expect(hass, kitchen, "reauth_required")


async def test_spotify_entry_removed(
    hass: HomeAssistant, setup_integration, spotify, kitchen, spotify_entry
) -> None:
    """Core Spotify entry deleted after setup → clear error."""
    spotify_entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
    await hass.config_entries.async_remove(spotify_entry.entry_id)
    await _expect(hass, kitchen, "spotify_entry_missing")


async def test_service_without_entry(hass: HomeAssistant, setup_integration, kitchen) -> None:
    """Our entry unloaded → not_loaded."""
    await hass.config_entries.async_unload(setup_integration.entry_id)
    await _expect(hass, kitchen, "not_loaded")


async def test_uses_selected_spotify_entry(
    hass: HomeAssistant, spotify, kitchen, cast_entry, spotify_entry
) -> None:
    """With several Spotify accounts, only the chosen one's session is used."""
    other = MockConfigEntry(domain="spotify", title="Partner", unique_id="o")
    other.add_to_hass(hass)
    other.mock_state(hass, ConfigEntryState.LOADED)
    other.runtime_data = MagicMock()  # would explode if used
    hass.config.components.update({"cast", "spotify"})
    entry = MockConfigEntry(domain=DOMAIN, data={"spotify_entry_id": spotify_entry.entry_id})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    spotify.devices([device("Kitchen speaker")])
    await _transfer(hass, kitchen)
    assert len(_put_bodies(spotify)) == 1


# ---------------------------------------------------------------- volume


async def test_volume_applied_via_cast(
    hass: HomeAssistant, setup_integration, spotify, kitchen, volume_calls
) -> None:
    """volume_level goes through media_player.volume_set on the cast entity."""
    spotify.devices([device("Kitchen speaker")])
    await _transfer(hass, kitchen, volume_level=0.3)
    assert volume_calls[0].data == {"entity_id": kitchen, "volume_level": 0.3}
    assert len(_put_bodies(spotify)) == 1


@pytest.mark.parametrize("level", [-0.1, 1.5, "loud"])
async def test_volume_out_of_range(
    hass: HomeAssistant, setup_integration, spotify, kitchen, level
) -> None:
    """Invalid volume rejected by schema before anything runs."""
    with pytest.raises(vol.Invalid):
        await _transfer(hass, kitchen, volume_level=level)
    assert spotify.calls == []


async def test_volume_failure_does_not_block(
    hass: HomeAssistant, setup_integration, spotify, kitchen, caplog
) -> None:
    """A failing volume_set logs a warning but the transfer still happens."""

    async def _boom(call):
        raise HomeAssistantError("cast offline")

    hass.services.async_register("media_player", "volume_set", _boom)
    spotify.devices([device("Kitchen speaker")])
    await _transfer(hass, kitchen, volume_level=0.5)
    assert len(_put_bodies(spotify)) == 1
    assert "Could not set volume" in caplog.text


# ---------------------------------------------------------------- concurrency


async def test_concurrent_calls_serialized(
    hass: HomeAssistant, setup_integration, spotify, kitchen
) -> None:
    """Two simultaneous calls → one wake; the second sees the device already active."""
    # Without the lock both calls would see an empty list and both would wake.
    spotify.devices([], [], [device("Kitchen speaker")], [device("Kitchen speaker", active=True)])
    in_wake = 0
    max_in_wake = 0

    async def _slow_wake(hass_, entity_id):
        nonlocal in_wake, max_in_wake
        in_wake += 1
        max_in_wake = max(max_in_wake, in_wake)
        await asyncio.sleep(0.02)
        in_wake -= 1

    with patch(WAKE, side_effect=_slow_wake) as wake:
        await asyncio.gather(_transfer(hass, kitchen), _transfer(hass, kitchen))
    assert wake.call_count == 1
    assert max_in_wake == 1
    assert len(_put_bodies(spotify)) == 1


# ---------------------------------------------------------------- security


async def test_no_tokens_in_logs(
    hass: HomeAssistant, setup_integration, spotify, kitchen, spotify_entry, caplog
) -> None:
    """Across success, refresh and error paths, no token appears at any log level."""
    caplog.set_level(logging.DEBUG)
    spotify.devices([device("Kitchen speaker")])
    await _transfer(hass, kitchen, volume_level=0.2)

    hass.config_entries.async_update_entry(
        spotify_entry,
        data={**spotify_entry.data, "token": {**spotify_entry.data["token"], "expires_at": 0}},
    )
    spotify.on("PUT", "/me/player", spotify_error(500, "oops"))
    with pytest.raises(HomeAssistantError):
        await _transfer(hass, kitchen)
    spotify.on("GET", "/me/player/devices", {"exc": CLIENT_ERROR})
    with pytest.raises(HomeAssistantError):
        await _transfer(hass, kitchen)
    with patch(WAKE, AsyncMock(side_effect=CastWakeError("x"))):
        spotify.devices([])
        with pytest.raises(HomeAssistantError):
            await _transfer(hass, kitchen)

    for secret in (ACCESS_TOKEN, REFRESH_TOKEN, NEW_ACCESS_TOKEN, "AT-secret", "RT-secret"):
        assert secret not in caplog.text

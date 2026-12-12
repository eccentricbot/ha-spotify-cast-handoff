"""Fixtures for Spotify Cast Handoff tests."""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import aiohttp
import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.config_entry_oauth2_flow import (
    AbstractOAuth2Implementation,
    OAuth2Session,
)
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_mock_service,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from custom_components.spotify_cast_handoff.const import (
    CONF_DESKTOP_TOKEN,
    CONF_SPOTIFY_ENTRY_ID,
    DOMAIN,
    SPOTIFY_API_BASE,
)

ACCESS_TOKEN = "AT-secret-access-123"
REFRESH_TOKEN = "RT-secret-refresh-456"
NEW_ACCESS_TOKEN = "AT-secret-new-789"
DESKTOP_ACCESS = "DT-secret-desktop-access"
DESKTOP_REFRESH = "DR-secret-desktop-refresh"


def desktop_token(expires_in: float = 3600) -> dict[str, Any]:
    """A stored desktop sign-in token."""
    return {
        "access_token": DESKTOP_ACCESS,
        "refresh_token": DESKTOP_REFRESH,
        "token_type": "Bearer",
        "scope": "streaming app-remote-control user-read-playback-state",
        "expires_at": time.time() + expires_in,
    }


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations."""
    return


@pytest.fixture(autouse=True)
def fast_timers():
    """Make wake polling and retry back-off instant."""
    with (
        patch("custom_components.spotify_cast_handoff.handoff.WAKE_TIMEOUT", 0.3),
        patch("custom_components.spotify_cast_handoff.handoff.WAKE_POLL_INTERVAL", 0.01),
        patch(
            "custom_components.spotify_cast_handoff.spotify_api.asyncio.sleep",
            _no_sleep,
        ),
    ):
        yield


_real_sleep = asyncio.sleep


async def _no_sleep(_delay: float) -> None:
    """Skip back-off delays but still yield to the event loop."""
    await _real_sleep(0)


class FakeImplementation(AbstractOAuth2Implementation):
    """OAuth implementation whose refresh we control."""

    def __init__(self) -> None:
        """Initialize."""
        self.refresh_calls = 0
        self.refresh_error: Exception | None = None

    @property
    def name(self) -> str:
        """Name."""
        return "fake"

    @property
    def domain(self) -> str:
        """Domain."""
        return "spotify"

    async def async_generate_authorize_url(self, flow_id: str) -> str:
        """Unused."""
        return "https://example.invalid"

    async def async_resolve_external_data(self, external_data: Any) -> dict:
        """Unused."""
        return {}

    async def _async_refresh_token(self, token: dict) -> dict:
        self.refresh_calls += 1
        if self.refresh_error:
            raise self.refresh_error
        return {
            **token,
            "access_token": NEW_ACCESS_TOKEN,
            "expires_in": 3600,
        }


@pytest.fixture
def oauth_impl() -> FakeImplementation:
    """Fake OAuth implementation."""
    return FakeImplementation()


@pytest.fixture
def spotify_entry(hass: HomeAssistant, oauth_impl: FakeImplementation) -> MockConfigEntry:
    """A loaded core Spotify config entry with a real OAuth2Session."""
    entry = MockConfigEntry(
        domain="spotify",
        title="Me",
        unique_id="spotify_user",
        data={
            "auth_implementation": "fake",
            "token": {
                "access_token": ACCESS_TOKEN,
                "refresh_token": REFRESH_TOKEN,
                "token_type": "Bearer",
                "expires_at": time.time() + 3600,
                "scope": "user-modify-playback-state user-read-playback-state",
            },
        },
    )
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.LOADED)
    entry.runtime_data = SimpleNamespace(session=OAuth2Session(hass, entry, oauth_impl))
    return entry


@pytest.fixture
def cast_entry(hass: HomeAssistant) -> MockConfigEntry:
    """A loaded Google Cast config entry."""
    entry = MockConfigEntry(domain="cast")
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.LOADED)
    return entry


@pytest.fixture
def add_cast(hass: HomeAssistant, cast_entry: MockConfigEntry):
    """Factory: register a Cast media_player with a Google Home device name."""

    def _add(object_id: str, cast_name: str, state: str = "idle") -> str:
        device = dr.async_get(hass).async_get_or_create(
            config_entry_id=cast_entry.entry_id,
            identifiers={("cast", object_id)},
            name=cast_name,
        )
        reg = er.async_get(hass).async_get_or_create(
            "media_player",
            "cast",
            object_id,
            suggested_object_id=object_id,
            device_id=device.id,
            config_entry=cast_entry,
        )
        hass.states.async_set(reg.entity_id, state, {"friendly_name": cast_name})
        return reg.entity_id

    return _add


@pytest.fixture
def volume_calls(hass: HomeAssistant):
    """Capture media_player.volume_set calls."""
    return async_mock_service(hass, "media_player", "volume_set")


@pytest.fixture
async def setup_integration(
    hass: HomeAssistant, spotify_entry: MockConfigEntry, cast_entry: MockConfigEntry
) -> MockConfigEntry:
    """Set up this integration (dependencies are pre-marked as loaded)."""
    hass.config.components.update({"cast", "spotify"})
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_SPOTIFY_ENTRY_ID: spotify_entry.entry_id,
            CONF_DESKTOP_TOKEN: desktop_token(),
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


class SpotifyMock:
    """Programmable fake of the Spotify Web API.

    Each (method, path) has a queue of responses; the last one repeats.
    """

    def __init__(self, aioclient_mock: AiohttpClientMocker) -> None:
        """Initialize."""
        self._queues: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        self.calls: list[tuple[str, str, Any, dict]] = []
        for method, path in (
            ("GET", "/me/player"),
            ("GET", "/me/player/devices"),
            ("PUT", "/me/player"),
        ):
            aioclient_mock.request(method, f"{SPOTIFY_API_BASE}{path}", side_effect=self._handler)
        self.devices([])
        self.playback(None)
        self.on("PUT", "/me/player", status=204)

    def on(self, method: str, path: str, *responses: dict | None, **one: Any) -> None:
        """Set responses for an endpoint (replaces existing queue)."""
        items = list(responses) if responses else [one]
        self._queues[(method, path)] = [r or {"status": 204} for r in items]

    def devices(self, *lists: list[dict]) -> None:
        """Queue device-list responses."""
        self.on(
            "GET",
            "/me/player/devices",
            *[{"json": {"devices": d}} for d in lists],
        )

    def playback(self, state: dict | None) -> None:
        """Set current playback (None → 204)."""
        self.on("GET", "/me/player", {"json": state} if state else {"status": 204})

    def count(self, method: str, path: str) -> int:
        """Count calls."""
        return sum(1 for m, p, *_ in self.calls if m == method and p == path)

    async def _handler(self, method: str, url: URL, data: Any):
        path = url.path.removeprefix(URL(SPOTIFY_API_BASE).path)
        self.calls.append((method.upper(), path, data, {}))
        queue = self._queues[(method.upper(), path)]
        spec = queue.pop(0) if len(queue) > 1 else queue[0]
        if "exc" in spec:
            raise spec["exc"]
        return AiohttpClientMockResponse(
            method,
            url,
            status=spec.get("status", 200),
            json=spec.get("json"),
            headers=spec.get("headers"),
        )


@pytest.fixture
def spotify(aioclient_mock: AiohttpClientMocker) -> SpotifyMock:
    """Fake Spotify Web API."""
    return SpotifyMock(aioclient_mock)


def device(
    name: str,
    dev_id: str = "dev1",
    *,
    active: bool = False,
    restricted: bool = False,
) -> dict[str, Any]:
    """Build a Spotify device payload."""
    return {
        "id": dev_id,
        "name": name,
        "type": "Speaker",
        "is_active": active,
        "is_restricted": restricted,
        "volume_percent": 50,
    }


def spotify_error(status: int, message: str, reason: str | None = None) -> dict:
    """Build an error response spec."""
    err: dict[str, Any] = {"status": status, "message": message}
    if reason:
        err["reason"] = reason
    return {"status": status, "json": {"error": err}}


CLIENT_ERROR = aiohttp.ClientConnectionError("boom")

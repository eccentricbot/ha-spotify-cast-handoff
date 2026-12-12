"""Minimal Spotify Web API client.

Authentication is borrowed from Home Assistant's core Spotify integration via its
OAuth2Session. This module never reads or stores a username, password or cookie,
and never logs request headers or tokens.
"""

from __future__ import annotations

import asyncio
import json as jsonlib
from typing import Any

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import OAuth2Session

from .const import LOGGER, MAX_RETRY_AFTER, REQUEST_TIMEOUT, SPOTIFY_API_BASE


class SpotifyApiError(Exception):
    """Spotify returned an error response."""

    def __init__(self, status: int, message: str, reason: str | None = None) -> None:
        """Initialize."""
        super().__init__(f"{status}: {message}")
        self.status = status
        self.message = message
        self.reason = reason


class SpotifyAuthError(Exception):
    """The borrowed Spotify login is no longer valid; user must re-authenticate."""


class SpotifyConnectionError(Exception):
    """Spotify could not be reached."""


class SpotifyApi:
    """Thin async wrapper over the endpoints this integration needs."""

    def __init__(self, hass: HomeAssistant, session: OAuth2Session) -> None:
        """Initialize."""
        self._hass = hass
        self._session = session

    async def _access_token(self) -> str:
        try:
            await self._session.async_ensure_token_valid()
        except aiohttp.ClientResponseError as err:
            if err.status in (400, 401, 403):
                raise SpotifyAuthError from None
            raise SpotifyConnectionError(f"token refresh failed ({err.status})") from None
        except (aiohttp.ClientError, TimeoutError) as err:
            raise SpotifyConnectionError(type(err).__name__) from None
        return str(self._session.token["access_token"])

    async def _request(self, method: str, path: str, json: dict[str, Any] | None = None) -> Any:
        """Send a request; retry once on 429 (bounded) or 5xx."""
        http = async_get_clientsession(self._hass)
        for attempt in range(2):
            token = await self._access_token()
            try:
                async with http.request(
                    method,
                    f"{SPOTIFY_API_BASE}{path}",
                    json=json,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
                ) as resp:
                    if resp.status == 204:
                        return None
                    body = _parse_json(await resp.text())
                    if resp.status < 300:
                        return body

                    error = body.get("error", {}) if isinstance(body, dict) else {}
                    if not isinstance(error, dict):
                        error = {"message": str(error)}
                    message = str(error.get("message") or getattr(resp, "reason", None) or "")
                    reason = error.get("reason")

                    if attempt == 0 and resp.status == 429:
                        retry_after = _retry_after(resp.headers.get("Retry-After"))
                        if retry_after is not None and retry_after <= MAX_RETRY_AFTER:
                            LOGGER.debug("Rate limited, retrying in %ss", retry_after)
                            await asyncio.sleep(retry_after)
                            continue
                    if attempt == 0 and resp.status >= 500:
                        LOGGER.debug("Spotify %s on %s, retrying", resp.status, path)
                        await asyncio.sleep(1)
                        continue
                    if resp.status == 401:
                        raise SpotifyAuthError
                    raise SpotifyApiError(resp.status, message, reason)
            except (aiohttp.ClientError, TimeoutError) as err:
                raise SpotifyConnectionError(type(err).__name__) from None
        raise SpotifyConnectionError("retries exhausted")  # pragma: no cover

    async def get_playback(self) -> dict[str, Any] | None:
        """Return current playback state, or None when nothing is active."""
        return await self._request("GET", "/me/player")

    async def get_devices(self) -> list[dict[str, Any]]:
        """Return the Spotify Connect devices visible to the account."""
        data = await self._request("GET", "/me/player/devices")
        return list((data or {}).get("devices", []))

    async def transfer(self, device_id: str, play: bool) -> None:
        """Transfer playback (track, position, queue, context) to a device."""
        await self._request("PUT", "/me/player", json={"device_ids": [device_id], "play": play})


def _parse_json(text: str) -> Any:
    if not text:
        return None
    try:
        return jsonlib.loads(text)
    except ValueError:
        return None


def _retry_after(value: str | None) -> int | None:
    try:
        return max(0, int(value)) if value is not None else None
    except ValueError:
        return None

"""Sign-in as Spotify's desktop app (OAuth 2.0 Authorization Code + PKCE).

Spotify only lets its own first-party desktop client mint the per-device
credentials a Google Cast speaker needs to join your account. The user signs in
on Spotify's own page; this module never sees a password or cookie. It stores
only the resulting OAuth token (in this integration's config entry) and never
logs it.

Unofficial: Spotify may change or block this at any time.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import secrets
import time
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_DESKTOP_TOKEN,
    DESKTOP_AUTHORIZE_URL,
    DESKTOP_CLIENT_ID,
    DESKTOP_REDIRECT_URI,
    DESKTOP_SCOPES,
    DESKTOP_TOKEN_URL,
    LOGGER,
    REQUEST_TIMEOUT,
)

EXPIRY_MARGIN = 60


class DesktopAuthError(Exception):
    """The desktop sign-in is invalid or revoked; the user must sign in again."""


class DesktopAuthConnectionError(Exception):
    """Spotify's accounts service could not be reached."""


class PastedUrlError(Exception):
    """The pasted redirect URL can't be used. `key` is a config-flow error key."""

    def __init__(self, key: str) -> None:
        """Initialize."""
        super().__init__(key)
        self.key = key


def new_pkce_pair() -> tuple[str, str]:
    """Return (code_verifier, code_challenge) per RFC 7636 (S256)."""
    verifier = secrets.token_urlsafe(64)[:128]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def authorize_url(challenge: str, state: str) -> str:
    """Build the Spotify sign-in URL the user opens in their browser."""
    query = {
        "client_id": DESKTOP_CLIENT_ID,
        "response_type": "code",
        "redirect_uri": DESKTOP_REDIRECT_URI,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
        "state": state,
        "scope": " ".join(DESKTOP_SCOPES),
    }
    return f"{DESKTOP_AUTHORIZE_URL}?{urlencode(query)}"


def parse_redirect(pasted: str, expected_state: str) -> str:
    """Extract the authorization code from the pasted redirect URL."""
    parts = urlsplit(pasted.strip())
    if f"{parts.scheme}://{parts.netloc}{parts.path}" != DESKTOP_REDIRECT_URI:
        raise PastedUrlError("invalid_url")
    query = parse_qs(parts.query)
    if "error" in query:
        raise PastedUrlError("access_denied")
    # Constant-time compare; a mismatch means the URL is from another attempt
    # (or was crafted), so refuse it (CSRF protection).
    if not secrets.compare_digest(query.get("state", [""])[0], expected_state):
        raise PastedUrlError("state_mismatch")
    code = query.get("code", [""])[0]
    if not code:
        raise PastedUrlError("invalid_url")
    return code


async def _token_request(hass: HomeAssistant, data: dict[str, str]) -> dict[str, Any]:
    http = async_get_clientsession(hass)
    try:
        async with http.post(
            DESKTOP_TOKEN_URL,
            data=data,
            timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
        ) as resp:
            try:
                body = await resp.json(content_type=None)
            except ValueError:
                body = None
            if resp.status in (400, 401, 403):
                # Log only Spotify's error code, never the request or response body.
                error = body.get("error") if isinstance(body, dict) else None
                LOGGER.debug("Desktop token request refused: %s", error)
                raise DesktopAuthError(str(error))
            if resp.status >= 300 or not isinstance(body, dict):
                raise DesktopAuthConnectionError(f"HTTP {resp.status}")
    except (aiohttp.ClientError, TimeoutError) as err:
        raise DesktopAuthConnectionError(type(err).__name__) from None
    if "access_token" not in body:
        raise DesktopAuthConnectionError("malformed token response")
    body["expires_at"] = time.time() + float(body.pop("expires_in", 3600))
    return body


async def async_exchange_code(hass: HomeAssistant, code: str, verifier: str) -> dict[str, Any]:
    """Exchange an authorization code for a token."""
    return await _token_request(
        hass,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": DESKTOP_REDIRECT_URI,
            "client_id": DESKTOP_CLIENT_ID,
            "code_verifier": verifier,
        },
    )


class DesktopTokenManager:
    """Keeps the desktop token fresh and persists refreshes to the config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize."""
        self._hass = hass
        self._entry = entry
        self._lock = asyncio.Lock()

    @property
    def _token(self) -> dict[str, Any]:
        return dict(self._entry.data[CONF_DESKTOP_TOKEN])

    async def async_get_access_token(self) -> str:
        """Return a valid access token, refreshing if needed."""
        async with self._lock:
            token = self._token
            if float(token.get("expires_at", 0)) > time.time() + EXPIRY_MARGIN:
                return str(token["access_token"])
            new = await _token_request(
                self._hass,
                {
                    "grant_type": "refresh_token",
                    "refresh_token": str(token["refresh_token"]),
                    "client_id": DESKTOP_CLIENT_ID,
                },
            )
            # Spotify may omit refresh_token when it hasn't rotated it.
            merged = {**token, **new}
            self._hass.config_entries.async_update_entry(
                self._entry, data={**self._entry.data, CONF_DESKTOP_TOKEN: merged}
            )
            return str(merged["access_token"])

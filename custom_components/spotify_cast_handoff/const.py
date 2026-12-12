"""Constants for Spotify Cast Handoff."""

from __future__ import annotations

import logging
from typing import Final

DOMAIN: Final = "spotify_cast_handoff"
LOGGER = logging.getLogger(__package__)

SPOTIFY_DOMAIN: Final = "spotify"
CAST_DOMAIN: Final = "cast"

CONF_SPOTIFY_ENTRY_ID: Final = "spotify_entry_id"

SERVICE_TRANSFER: Final = "transfer"
ATTR_VOLUME_LEVEL: Final = "volume_level"
ATTR_PLAY: Final = "play"

SPOTIFY_API_BASE: Final = "https://api.spotify.com/v1"
REQUEST_TIMEOUT: Final = 10
MAX_RETRY_AFTER: Final = 10

# Spotify's Cast receiver app id.
SPOTIFY_CAST_APP_ID: Final = "CC32E753"
WAKE_TIMEOUT: Final = 15.0
WAKE_POLL_INTERVAL: Final = 1.0

# --- Desktop sign-in (needed to sign idle Cast speakers into the account) ---
# Spotify only lets its own first-party desktop app mint device credentials for
# Cast speakers. This is unofficial and may stop working if Spotify changes it.
CONF_DESKTOP_TOKEN: Final = "desktop_token"
DESKTOP_CLIENT_ID: Final = "65b708073fc0480ea92a077233ca87bd"
DESKTOP_REDIRECT_URI: Final = "http://127.0.0.1:8080/login"
DESKTOP_AUTHORIZE_URL: Final = "https://accounts.spotify.com/authorize"
DESKTOP_TOKEN_URL: Final = "https://accounts.spotify.com/api/token"
# Deliberately minimal: no email, birthdate, playlist or library access.
DESKTOP_SCOPES: Final = ("streaming", "app-remote-control", "user-read-playback-state")

DEVICE_AUTH_URL: Final = "https://spclient.wg.spotify.com/device-auth/v1/refresh"
SPOTIFY_CAST_NAMESPACE: Final = "urn:x-cast:com.spotify.chromecast.secure.v1"
CAST_HANDSHAKE_TIMEOUT: Final = 20.0
GROUP_SETTLE_DELAY: Final = 3.0

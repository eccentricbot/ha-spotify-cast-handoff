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

# Spotify's Cast receiver app id. Launching it sends no credentials to the speaker.
SPOTIFY_CAST_APP_ID: Final = "CC32E753"
WAKE_TIMEOUT: Final = 15.0
WAKE_POLL_INTERVAL: Final = 1.0

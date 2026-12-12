"""Wake a Google Cast speaker by launching the Spotify receiver app on it.

Only the app is launched; no Spotify credentials are sent to the speaker. Whether
the speaker then appears in the account's Spotify Connect device list is decided
by Spotify, so callers must poll and handle the case where it never appears.
"""

from __future__ import annotations

from functools import partial

from homeassistant.components.media_player import DOMAIN as MP_DOMAIN
from homeassistant.core import HomeAssistant

from .const import LOGGER, SPOTIFY_CAST_APP_ID


class CastWakeError(Exception):
    """The Spotify app could not be launched on the speaker."""


async def async_wake(hass: HomeAssistant, entity_id: str) -> None:
    """Launch Spotify on the Cast device behind entity_id."""
    component = hass.data.get(MP_DOMAIN)
    entity = component.get_entity(entity_id) if component else None
    # The cast integration doesn't expose its Chromecast object publicly.
    chromecast = getattr(entity, "_chromecast", None)
    if chromecast is None:
        raise CastWakeError("Cast device not connected")
    try:
        await hass.async_add_executor_job(
            partial(chromecast.start_app, SPOTIFY_CAST_APP_ID, timeout=10)
        )
    except Exception as err:  # pychromecast raises a variety of types
        LOGGER.debug("Launching Spotify on %s failed: %s", entity_id, type(err).__name__)
        raise CastWakeError(type(err).__name__) from err

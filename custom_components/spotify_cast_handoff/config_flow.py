"""Config flow: pick which existing Spotify integration login to reuse."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
)

from .const import CONF_SPOTIFY_ENTRY_ID, DOMAIN, SPOTIFY_DOMAIN


class SpotifyCastHandoffConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose the Spotify account (no credentials are asked for here)."""
        spotify_entries = self.hass.config_entries.async_entries(SPOTIFY_DOMAIN)
        if not spotify_entries:
            return self.async_abort(reason="no_spotify")

        if user_input is None and len(spotify_entries) == 1:
            user_input = {CONF_SPOTIFY_ENTRY_ID: spotify_entries[0].entry_id}

        if user_input is not None:
            spotify_entry = self.hass.config_entries.async_get_entry(
                user_input[CONF_SPOTIFY_ENTRY_ID]
            )
            if spotify_entry is None or spotify_entry.domain != SPOTIFY_DOMAIN:
                return self.async_abort(reason="no_spotify")
            return self.async_create_entry(
                title=f"Spotify Cast Handoff ({spotify_entry.title})",
                data={CONF_SPOTIFY_ENTRY_ID: spotify_entry.entry_id},
            )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SPOTIFY_ENTRY_ID): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=e.entry_id, label=e.title)
                                for e in spotify_entries
                            ]
                        )
                    )
                }
            ),
        )

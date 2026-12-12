"""Config flow: pick the Spotify account to reuse, then the desktop sign-in."""

from __future__ import annotations

import secrets
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlow, ConfigFlowResult
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
)

from .const import CONF_DESKTOP_TOKEN, CONF_SPOTIFY_ENTRY_ID, DOMAIN, SPOTIFY_DOMAIN
from .desktop_auth import (
    DesktopAuthConnectionError,
    DesktopAuthError,
    PastedUrlError,
    async_exchange_code,
    authorize_url,
    new_pkce_pair,
    parse_redirect,
)

CONF_PASTED_URL = "pasted_url"


class SpotifyCastHandoffConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize."""
        self._data: dict[str, Any] = {}
        self._verifier = ""
        self._state = ""
        self._url = ""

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
            self._data = {CONF_SPOTIFY_ENTRY_ID: spotify_entry.entry_id}
            self.context["title_placeholders"] = {"name": spotify_entry.title}
            return await self.async_step_desktop()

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

    async def async_step_desktop(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Desktop sign-in: user opens a Spotify link, then pastes the redirect URL."""
        errors: dict[str, str] = {}
        if not self._verifier:
            self._new_attempt()

        if user_input is not None:
            try:
                code = parse_redirect(user_input[CONF_PASTED_URL], self._state)
                token = await async_exchange_code(self.hass, code, self._verifier)
            except PastedUrlError as err:
                errors["base"] = err.key
            except DesktopAuthError:
                errors["base"] = "code_rejected"
            except DesktopAuthConnectionError:
                errors["base"] = "cannot_connect"
            else:
                data = {**self._data, CONF_DESKTOP_TOKEN: token}
                if self.source == SOURCE_REAUTH:
                    return self.async_update_reload_and_abort(
                        self._get_reauth_entry(), data_updates={CONF_DESKTOP_TOKEN: token}
                    )
                return self.async_create_entry(title="Spotify Cast Handoff", data=data)
            if errors.get("base") in ("code_rejected", "state_mismatch"):
                # Codes are single-use; the user needs a fresh sign-in link.
                self._new_attempt()

        return self.async_show_form(
            step_id="desktop",
            data_schema=vol.Schema({vol.Required(CONF_PASTED_URL): TextSelector()}),
            description_placeholders={"url": self._url},
            errors=errors,
        )

    def _new_attempt(self) -> None:
        self._verifier, challenge = new_pkce_pair()
        self._state = secrets.token_urlsafe(24)
        self._url = authorize_url(challenge, self._state)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Desktop sign-in expired, was revoked, or was never done (0.1.x)."""
        self._data = {CONF_SPOTIFY_ENTRY_ID: entry_data[CONF_SPOTIFY_ENTRY_ID]}
        return await self.async_step_desktop()

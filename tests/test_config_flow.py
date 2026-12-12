"""Config flow (incl. desktop sign-in) and lifecycle tests."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.spotify_cast_handoff.const import (
    CONF_DESKTOP_TOKEN,
    CONF_SPOTIFY_ENTRY_ID,
    DESKTOP_TOKEN_URL,
    DOMAIN,
    SERVICE_TRANSFER,
)

from .conftest import desktop_token

REDIRECT = "http://127.0.0.1:8080/login"


async def _start(hass: HomeAssistant):
    hass.config.components.update({"cast", "spotify"})
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


def _state_of(result) -> str:
    url = result["description_placeholders"]["url"]
    return parse_qs(urlsplit(url).query)["state"][0]


def _mock_token(aioclient_mock: AiohttpClientMocker, status: int = 200, **json) -> None:
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        DESKTOP_TOKEN_URL,
        status=status,
        json=json
        or {
            "access_token": "DT-new",
            "refresh_token": "DR-new",
            "expires_in": 3600,
            "token_type": "Bearer",
        },
    )


async def test_abort_without_spotify(hass: HomeAssistant) -> None:
    """No core Spotify entry → abort, no credentials asked."""
    result = await _start(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_spotify"


async def test_full_flow(
    hass: HomeAssistant,
    spotify_entry: MockConfigEntry,
    cast_entry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """One Spotify account → desktop sign-in form → entry with token."""
    result = await _start(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "desktop"
    url = result["description_placeholders"]["url"]
    assert url.startswith("https://accounts.spotify.com/authorize?")

    _mock_token(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"pasted_url": f"{REDIRECT}?code=abc&state={_state_of(result)}"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_SPOTIFY_ENTRY_ID] == spotify_entry.entry_id
    assert result["data"][CONF_DESKTOP_TOKEN]["access_token"] == "DT-new"

    # The code exchange used PKCE with the code from the pasted URL, no secret.
    sent = aioclient_mock.mock_calls[-1][2]
    assert sent["code"] == "abc"
    assert sent["grant_type"] == "authorization_code"
    assert sent["code_verifier"]
    assert "client_secret" not in sent


async def test_multiple_spotify_entries_asks(
    hass: HomeAssistant, spotify_entry: MockConfigEntry, cast_entry
) -> None:
    """Multiple Spotify accounts → user picks one, then signs in."""
    other = MockConfigEntry(domain="spotify", title="Partner", unique_id="other")
    other.add_to_hass(hass)
    result = await _start(hass)
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SPOTIFY_ENTRY_ID: other.entry_id}
    )
    assert result["step_id"] == "desktop"


async def test_pasted_url_errors(
    hass: HomeAssistant,
    spotify_entry: MockConfigEntry,
    cast_entry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Wrong address, cancelled sign-in, stale state, rejected code, network error."""
    result = await _start(hass)
    flow_id = result["flow_id"]
    state = _state_of(result)

    async def paste(url: str):
        return await hass.config_entries.flow.async_configure(flow_id, {"pasted_url": url})

    result = await paste("https://example.com/login?code=x&state=" + state)
    assert result["errors"] == {"base": "invalid_url"}
    result = await paste(f"{REDIRECT}?state={state}")
    assert result["errors"] == {"base": "invalid_url"}
    result = await paste(f"{REDIRECT}?error=access_denied&state={state}")
    assert result["errors"] == {"base": "access_denied"}

    # A stale/forged state is refused and a fresh link is generated.
    result = await paste(f"{REDIRECT}?code=x&state=forged")
    assert result["errors"] == {"base": "state_mismatch"}
    assert _state_of(result) != state
    state = _state_of(result)

    _mock_token(aioclient_mock, status=400, error="invalid_grant")
    result = await paste(f"{REDIRECT}?code=used&state={state}")
    assert result["errors"] == {"base": "code_rejected"}
    assert _state_of(result) != state
    state = _state_of(result)

    _mock_token(aioclient_mock, status=503)
    result = await paste(f"{REDIRECT}?code=x&state={state}")
    assert result["errors"] == {"base": "cannot_connect"}

    # Whitespace around a correct paste is tolerated.
    _mock_token(aioclient_mock)
    result = await paste(f"  {REDIRECT}?code=ok&state={state}\n")
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_single_instance(hass: HomeAssistant, setup_integration) -> None:
    """Second add aborts."""
    result = await _start(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_reauth_updates_token(
    hass: HomeAssistant, setup_integration, aioclient_mock: AiohttpClientMocker
) -> None:
    """Re-sign-in replaces only the desktop token."""
    entry = setup_integration
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "desktop"
    _mock_token(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"pasted_url": f"{REDIRECT}?code=c&state={_state_of(result)}"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_DESKTOP_TOKEN]["access_token"] == "DT-new"
    assert entry.data[CONF_SPOTIFY_ENTRY_ID]


async def test_upgrade_from_0_1_asks_for_sign_in(
    hass: HomeAssistant, spotify_entry: MockConfigEntry, cast_entry
) -> None:
    """An entry from 0.1.x (no desktop token) triggers the sign-in prompt."""
    hass.config.components.update({"cast", "spotify"})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SPOTIFY_ENTRY_ID: spotify_entry.entry_id})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def test_setup_waits_for_cast(hass: HomeAssistant, spotify_entry: MockConfigEntry) -> None:
    """Cast integration not loaded → setup retries with a clear reason."""
    hass.config.components.update({"cast", "spotify"})
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_SPOTIFY_ENTRY_ID: spotify_entry.entry_id,
            CONF_DESKTOP_TOKEN: desktop_token(),
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert "Cast" in (entry.reason or "")


async def test_unload_reload(hass: HomeAssistant, setup_integration) -> None:
    """Unload/reload works; service stays registered (HA best practice)."""
    entry = setup_integration
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert hass.services.has_service(DOMAIN, SERVICE_TRANSFER)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED


async def test_service_description_loads(hass: HomeAssistant, setup_integration) -> None:
    """services.yaml and translations parse and describe the action."""
    from homeassistant.helpers.service import async_get_all_descriptions

    desc = (await async_get_all_descriptions(hass))[DOMAIN][SERVICE_TRANSFER]
    assert set(desc["fields"]) == {"entity_id", "volume_level", "play"}

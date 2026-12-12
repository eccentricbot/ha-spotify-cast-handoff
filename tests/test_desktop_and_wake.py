"""Desktop sign-in token handling and the Cast speaker sign-in handshake."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import time
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.spotify_cast_handoff.cast_wake import (
    CastWakeError,
    async_wake,
    spotify_device_id,
)
from custom_components.spotify_cast_handoff.const import (
    CONF_DESKTOP_TOKEN,
    DESKTOP_TOKEN_URL,
    DEVICE_AUTH_URL,
    DOMAIN,
    SERVICE_TRANSFER,
    SPOTIFY_CAST_NAMESPACE,
)
from custom_components.spotify_cast_handoff.desktop_auth import (
    DesktopAuthConnectionError,
    DesktopAuthError,
    PastedUrlError,
    authorize_url,
    new_pkce_pair,
    parse_redirect,
)

from .conftest import DESKTOP_ACCESS, DESKTOP_REFRESH, SpotifyMock, device

BLOB = "BLOB-secret-device-credential"

# ------------------------------------------------------------------ PKCE / URL


def test_pkce_pair() -> None:
    """Challenge is base64url(SHA-256(verifier)) without padding."""
    verifier, challenge = new_pkce_pair()
    assert 43 <= len(verifier) <= 128
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    assert challenge == expected.rstrip(b"=").decode()
    assert new_pkce_pair()[0] != verifier


def test_authorize_url_requests_minimal_scopes() -> None:
    """Only playback-related scopes; no email, birthdate, playlists or library."""
    q = parse_qs(urlsplit(authorize_url("chal", "st")).query)
    assert q["code_challenge_method"] == ["S256"]
    assert q["redirect_uri"] == ["http://127.0.0.1:8080/login"]
    assert set(q["scope"][0].split()) == {
        "streaming",
        "app-remote-control",
        "user-read-playback-state",
    }


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("http://127.0.0.1:8080/login?code=c&state=s", None),
        ("http://127.0.0.1:8080/other?code=c&state=s", "invalid_url"),
        ("http://evil.example/login?code=c&state=s", "invalid_url"),
        ("http://127.0.0.1:8080/login?code=c&state=x", "state_mismatch"),
        ("http://127.0.0.1:8080/login?state=s", "invalid_url"),
        ("http://127.0.0.1:8080/login?error=access_denied&state=s", "access_denied"),
        ("not a url", "invalid_url"),
    ],
)
def test_parse_redirect(url: str, key: str | None) -> None:
    """Pasted URL validation."""
    if key is None:
        assert parse_redirect(url, "s") == "c"
    else:
        with pytest.raises(PastedUrlError) as err:
            parse_redirect(url, "s")
        assert err.value.key == key


# ------------------------------------------------------------------ token manager


def _expire(hass: HomeAssistant, entry) -> None:
    token = {**entry.data[CONF_DESKTOP_TOKEN], "expires_at": time.time() - 1}
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_DESKTOP_TOKEN: token})


async def test_valid_token_no_refresh(
    hass: HomeAssistant, setup_integration, aioclient_mock: AiohttpClientMocker
) -> None:
    """A fresh token is used as-is."""
    mgr = setup_integration.runtime_data.desktop
    assert await mgr.async_get_access_token() == DESKTOP_ACCESS
    assert aioclient_mock.call_count == 0


async def test_refresh_keeps_refresh_token(
    hass: HomeAssistant, setup_integration, aioclient_mock: AiohttpClientMocker
) -> None:
    """Expired → refreshed, persisted; refresh_token kept when Spotify omits it."""
    entry = setup_integration
    _expire(hass, entry)
    aioclient_mock.post(DESKTOP_TOKEN_URL, json={"access_token": "DT-2", "expires_in": 3600})
    assert await entry.runtime_data.desktop.async_get_access_token() == "DT-2"
    stored = entry.data[CONF_DESKTOP_TOKEN]
    assert stored["access_token"] == "DT-2"
    assert stored["refresh_token"] == DESKTOP_REFRESH
    sent = aioclient_mock.mock_calls[-1][2]
    assert sent["grant_type"] == "refresh_token"
    assert "client_secret" not in sent


async def test_refresh_rotates_refresh_token(
    hass: HomeAssistant, setup_integration, aioclient_mock: AiohttpClientMocker, caplog
) -> None:
    """A rotated refresh token is stored; no token (old or new) is logged."""
    caplog.set_level(logging.DEBUG)
    entry = setup_integration
    _expire(hass, entry)
    aioclient_mock.post(
        DESKTOP_TOKEN_URL,
        json={"access_token": "DT-secret-2", "refresh_token": "DR-secret-2", "expires_in": 3600},
    )
    await entry.runtime_data.desktop.async_get_access_token()
    assert entry.data[CONF_DESKTOP_TOKEN]["refresh_token"] == "DR-secret-2"
    for secret in ("DT-secret", "DR-secret"):
        assert secret not in caplog.text


@pytest.mark.parametrize(
    ("status", "exc"),
    [(400, DesktopAuthError), (401, DesktopAuthError), (503, DesktopAuthConnectionError)],
)
async def test_refresh_failures(
    hass: HomeAssistant,
    setup_integration,
    aioclient_mock: AiohttpClientMocker,
    caplog,
    status,
    exc,
) -> None:
    """Revoked → DesktopAuthError; server trouble → connection error."""
    _expire(hass, setup_integration)
    aioclient_mock.post(DESKTOP_TOKEN_URL, status=status, json={"error": "invalid_grant"})
    caplog.set_level(logging.DEBUG)
    with pytest.raises(exc):
        await setup_integration.runtime_data.desktop.async_get_access_token()
    assert "DR-secret" not in caplog.text


# ------------------------------------------------------------------ Cast handshake


class FakeSpeaker:
    """Fake pychromecast Chromecast + socket client running Spotify's Cast app."""

    def __init__(
        self,
        name: str = "Kitchen speaker",
        cast_type: str = "audio",
        *,
        launch_ok: bool = True,
        answer_info: bool = True,
        add_user: str = "addUserResponse",
        reported_id: str | None = None,
    ) -> None:
        """Initialize."""
        self.name = name
        self.cast_type = cast_type
        self.socket_client = self
        self.receiver_controller = MagicMock()
        self.receiver_controller.launch_app.side_effect = self._launch_app
        self.app_namespaces: list[str] = []
        self.handlers: set = set()
        self.sent: list[dict] = []
        self.launch_ok = launch_ok
        self.answer_info = answer_info
        self.add_user = add_user
        self.reported_id = reported_id

    def register_handler(self, handler) -> None:
        self.handlers.add(handler)
        handler.registered(self)

    def unregister_handler(self, handler) -> None:
        self.handlers.discard(handler)

    def _launch_app(self, app_id, force_launch=False, callback_function=None):
        if self.launch_ok:
            self.app_namespaces.append(SPOTIFY_CAST_NAMESPACE)
        callback_function(self.launch_ok, None)

    def send_app_message(self, namespace, data, **_kwargs) -> None:
        assert namespace == SPOTIFY_CAST_NAMESPACE
        self.sent.append(data)
        (handler,) = self.handlers
        if data["type"] == "getInfo" and self.answer_info:
            handler.receive_message(
                None,
                {
                    "type": "getInfoResponse",
                    "payload": {
                        "clientID": "cast-client-id",
                        "deviceID": self.reported_id or data["payload"]["deviceID"],
                    },
                },
            )
        elif data["type"] == "addUser" and self.add_user:
            handler.receive_message(
                None,
                {"type": self.add_user, "payload": {"status": 1, "statusString": "x"}},
            )


@pytest.fixture
def speaker(hass: HomeAssistant):
    """Install a FakeSpeaker behind media_player.kitchen."""
    holder: dict[str, Any] = {"speaker": FakeSpeaker()}
    entity = MagicMock()
    type(entity)._chromecast = property(lambda _self: holder["speaker"])
    hass.data["media_player"] = MagicMock(get_entity=MagicMock(return_value=entity))
    return holder


async def _token() -> str:
    return DESKTOP_ACCESS


def _mock_device_auth(aioclient_mock: AiohttpClientMocker, status=200, body=None) -> None:
    aioclient_mock.post(
        DEVICE_AUTH_URL, status=status, json=body if body is not None else {"accessToken": BLOB}
    )


async def test_handshake_success(
    hass: HomeAssistant, speaker, aioclient_mock: AiohttpClientMocker
) -> None:
    """getInfo → device-auth → addUser → addUserResponse; returns device id."""
    _mock_device_auth(aioclient_mock)
    fake = speaker["speaker"]
    device_id = await async_wake(hass, "media_player.kitchen", _token)

    assert device_id == spotify_device_id("Kitchen speaker")
    assert [m["type"] for m in fake.sent] == ["getInfo", "addUser"]
    assert fake.sent[0]["payload"] == {
        "remoteName": "Kitchen speaker",
        "deviceID": device_id,
        "deviceAPI_isGroup": False,
    }
    assert fake.sent[1]["payload"] == {"blob": BLOB, "tokenType": "accessToken"}
    # device-auth called for exactly this speaker with the desktop token.
    _method, url, data, headers = aioclient_mock.mock_calls[-1]
    assert str(url) == DEVICE_AUTH_URL
    assert json.loads(data) == {"clientId": "cast-client-id", "deviceId": device_id}
    assert headers["Authorization"] == f"Bearer {DESKTOP_ACCESS}"
    # Handler is always removed from HA's Cast connection.
    assert fake.handlers == set()


async def test_handshake_group(
    hass: HomeAssistant, speaker, aioclient_mock: AiohttpClientMocker
) -> None:
    """Groups announce themselves as groups and wait for members to settle."""
    speaker["speaker"] = FakeSpeaker("Downstairs", cast_type="group")
    _mock_device_auth(aioclient_mock)
    with patch("custom_components.spotify_cast_handoff.cast_wake.GROUP_SETTLE_DELAY", 0):
        await async_wake(hass, "media_player.kitchen", _token)
    assert speaker["speaker"].sent[0]["payload"]["deviceAPI_isGroup"] is True


async def test_handshake_uses_reported_device_id(
    hass: HomeAssistant, speaker, aioclient_mock: AiohttpClientMocker
) -> None:
    """If the speaker reports a different id (e.g. group coordinator), use it."""
    speaker["speaker"] = FakeSpeaker(reported_id="coordinator-id")
    _mock_device_auth(aioclient_mock)
    assert await async_wake(hass, "media_player.kitchen", _token) == "coordinator-id"


@pytest.mark.parametrize(
    ("fake", "device_auth", "match"),
    [
        (FakeSpeaker(launch_ok=False), 200, "failed to launch"),
        (FakeSpeaker(add_user="addUserError"), 200, "addUserError: status=1"),
        (FakeSpeaker(add_user="transferError"), 200, "transferError"),
        (FakeSpeaker(), 500, "device-auth HTTP 500"),
        (FakeSpeaker(), 200, "no credential"),
    ],
)
async def test_handshake_failures(
    hass: HomeAssistant, speaker, aioclient_mock: AiohttpClientMocker, fake, device_auth, match
) -> None:
    """Every failure is a CastWakeError and the handler is still removed."""
    speaker["speaker"] = fake
    _mock_device_auth(aioclient_mock, device_auth, {} if match == "no credential" else None)
    with pytest.raises(CastWakeError, match=match):
        await async_wake(hass, "media_player.kitchen", _token)
    assert fake.handlers == set()


async def test_handshake_speaker_silent(
    hass: HomeAssistant, speaker, aioclient_mock: AiohttpClientMocker
) -> None:
    """Speaker never answers getInfo → bounded timeout."""
    speaker["speaker"] = FakeSpeaker(answer_info=False)
    with (
        patch("custom_components.spotify_cast_handoff.cast_wake.CAST_HANDSHAKE_TIMEOUT", 0.05),
        pytest.raises(CastWakeError, match="did not answer"),
    ):
        await async_wake(hass, "media_player.kitchen", _token)


async def test_handshake_desktop_401(
    hass: HomeAssistant, speaker, aioclient_mock: AiohttpClientMocker
) -> None:
    """device-auth 401 means the desktop sign-in is no longer valid."""
    _mock_device_auth(aioclient_mock, 401)
    with pytest.raises(DesktopAuthError):
        await async_wake(hass, "media_player.kitchen", _token)


async def test_handshake_not_connected(hass: HomeAssistant, speaker) -> None:
    """No Cast connection → CastWakeError."""
    speaker["speaker"] = None
    with pytest.raises(CastWakeError, match="not connected"):
        await async_wake(hass, "media_player.kitchen", _token)


# ------------------------------------------------------------------ end to end


async def test_idle_speaker_end_to_end(
    hass: HomeAssistant,
    setup_integration,
    spotify: SpotifyMock,
    add_cast,
    aioclient_mock: AiohttpClientMocker,
    caplog,
) -> None:
    """Idle speaker: signed in, appears under its id, playback transferred; no secrets logged."""
    caplog.set_level(logging.DEBUG)
    eid = add_cast("kitchen", "Kitchen speaker")
    fake = FakeSpeaker()
    entity = MagicMock(_chromecast=fake)
    hass.data["media_player"] = MagicMock(get_entity=MagicMock(return_value=entity))
    dev_id = spotify_device_id("Kitchen speaker")
    spotify.devices([device("NDP10", "phone", active=True)], [device("Kitchen speaker", dev_id)])
    _mock_device_auth(aioclient_mock)

    await hass.services.async_call(DOMAIN, SERVICE_TRANSFER, {"entity_id": eid}, blocking=True)

    puts = [d for m, p, d, _ in spotify.calls if m == "PUT"]
    assert puts == [{"device_ids": [dev_id], "play": True}]
    for secret in (BLOB, DESKTOP_ACCESS, DESKTOP_REFRESH):
        assert secret not in caplog.text


async def test_desktop_revoked_prompts_reauth(
    hass: HomeAssistant,
    setup_integration,
    spotify: SpotifyMock,
    add_cast,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Revoked desktop sign-in → clear error and a re-sign-in prompt in HA."""
    eid = add_cast("kitchen", "Kitchen speaker")
    entry = setup_integration
    _expire(hass, entry)
    aioclient_mock.post(DESKTOP_TOKEN_URL, status=400, json={"error": "invalid_grant"})
    hass.data["media_player"] = MagicMock(
        get_entity=MagicMock(return_value=MagicMock(_chromecast=FakeSpeaker()))
    )
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(DOMAIN, SERVICE_TRANSFER, {"entity_id": eid}, blocking=True)
    assert err.value.translation_key == "desktop_reauth_required"
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == ["reauth"]

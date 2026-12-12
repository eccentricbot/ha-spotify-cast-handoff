"""Sign an idle Google Cast speaker into the user's Spotify account.

Handshake (over Home Assistant's existing Cast connection to the speaker):
1. Launch Spotify's Cast app and send `getInfo` with the speaker's name/id.
2. The speaker answers `getInfoResponse` with its clientID/deviceID.
3. Using the desktop sign-in token, ask Spotify's device-auth service for a
   short-lived credential for exactly that device.
4. Send it to the speaker in `addUser`; `addUserResponse` means the speaker is
   now a Spotify Connect device on the account and can receive a transfer.

Nothing secret is logged. The per-device credential goes only to the speaker.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

import aiohttp
from homeassistant.components.media_player import DOMAIN as MP_DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pychromecast.controllers import BaseController

from .const import (
    CAST_HANDSHAKE_TIMEOUT,
    DEVICE_AUTH_URL,
    GROUP_SETTLE_DELAY,
    LOGGER,
    REQUEST_TIMEOUT,
    SPOTIFY_CAST_APP_ID,
    SPOTIFY_CAST_NAMESPACE,
)
from .desktop_auth import DesktopAuthConnectionError, DesktopAuthError


class CastWakeError(Exception):
    """The speaker could not be signed in to Spotify."""


def spotify_device_id(name: str) -> str:
    """Device id Spotify's Cast app registers a speaker under."""
    return hashlib.md5(name.encode()).hexdigest()  # noqa: S324 - id, not security


class SpotifyCastController(BaseController):
    """Minimal controller for Spotify's Cast app; hands replies to asyncio."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        """Initialize."""
        super().__init__(SPOTIFY_CAST_NAMESPACE, SPOTIFY_CAST_APP_ID)
        self._loop = loop
        self.info: asyncio.Future[dict[str, Any]] = loop.create_future()
        self.added: asyncio.Future[None] = loop.create_future()

    def _resolve(self, fut: asyncio.Future, result: Any = None, exc: Exception | None = None):
        def _set() -> None:
            if fut.done():
                return
            if exc is not None:
                fut.set_exception(exc)
            else:
                fut.set_result(result)

        self._loop.call_soon_threadsafe(_set)

    def receive_message(self, _message: Any, data: dict) -> bool:
        """Called on pychromecast's socket thread."""
        msg_type = data.get("type")
        payload = data.get("payload") or {}
        LOGGER.debug("Spotify Cast app message: %s", msg_type)  # type only
        if msg_type == "getInfoResponse":
            self._resolve(self.info, payload)
        elif msg_type == "addUserResponse":
            self._resolve(self.added)
        elif msg_type in ("addUserError", "transferError"):
            detail = ", ".join(
                f"{k}={payload[k]}"
                for k in ("status", "statusString", "spotifyError")
                if k in payload
            )
            err = CastWakeError(f"{msg_type}: {detail}" if detail else msg_type)
            self._resolve(self.added, exc=err)
            self._resolve(self.info, exc=err)
        return True


async def _device_credential(
    hass: HomeAssistant, desktop_token: str, client_id: str, device_id: str
) -> str:
    http = async_get_clientsession(hass)
    try:
        async with http.post(
            DEVICE_AUTH_URL,
            # Matches what Spotify's own Cast sender sends (JSON as text/plain).
            data=json.dumps({"clientId": client_id, "deviceId": device_id}),
            headers={
                "Authorization": f"Bearer {desktop_token}",
                "Content-Type": "text/plain;charset=UTF-8",
            },
            timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
        ) as resp:
            if resp.status == 401:
                raise DesktopAuthError("device-auth 401")
            if resp.status >= 300:
                raise CastWakeError(f"device-auth HTTP {resp.status}")
            body = await resp.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError, ValueError) as err:
        raise CastWakeError(f"device-auth {type(err).__name__}") from None
    blob = body.get("accessToken") if isinstance(body, dict) else None
    if not blob:
        raise CastWakeError("device-auth returned no credential")
    return str(blob)


async def async_wake(
    hass: HomeAssistant,
    entity_id: str,
    get_desktop_token: Callable[[], Awaitable[str]],
) -> str:
    """Sign the Cast speaker behind entity_id into Spotify; return its device id."""
    component = hass.data.get(MP_DOMAIN)
    entity = component.get_entity(entity_id) if component else None
    # The cast integration doesn't expose its Chromecast object publicly.
    chromecast = getattr(entity, "_chromecast", None)
    if chromecast is None:
        raise CastWakeError("Cast device not connected")

    name = str(chromecast.name)
    is_group = getattr(chromecast, "cast_type", None) == "group"
    controller = SpotifyCastController(hass.loop)
    socket_client = chromecast.socket_client

    launched: asyncio.Future[bool] = hass.loop.create_future()

    def _launched(success: bool, _response: dict | None) -> None:
        controller._resolve(launched, success)

    get_info = {
        "type": "getInfo",
        "payload": {
            "remoteName": name,
            "deviceID": spotify_device_id(name),
            "deviceAPI_isGroup": is_group,
        },
    }

    await hass.async_add_executor_job(socket_client.register_handler, controller)
    try:
        await hass.async_add_executor_job(partial(controller.launch, callback_function=_launched))
        async with asyncio.timeout(CAST_HANDSHAKE_TIMEOUT):
            if not await launched:
                raise CastWakeError("Spotify app failed to launch")
            if is_group:
                # Groups fan the launch out to members; let that settle.
                await asyncio.sleep(GROUP_SETTLE_DELAY)
            await hass.async_add_executor_job(controller.send_message, get_info)
            info = await controller.info
        device_id = str(info.get("deviceID") or spotify_device_id(name))
        credential = await _device_credential(
            hass, await get_desktop_token(), str(info.get("clientID", "")), device_id
        )
        await hass.async_add_executor_job(
            controller.send_message,
            {"type": "addUser", "payload": {"blob": credential, "tokenType": "accessToken"}},
        )
        async with asyncio.timeout(CAST_HANDSHAKE_TIMEOUT):
            await controller.added
    except TimeoutError:
        raise CastWakeError("speaker did not answer the Spotify app") from None
    except (DesktopAuthError, DesktopAuthConnectionError, CastWakeError):
        raise
    except Exception as err:  # pychromecast raises a variety of types
        raise CastWakeError(type(err).__name__) from None
    finally:
        await hass.async_add_executor_job(socket_client.unregister_handler, controller)

    LOGGER.debug("Signed %s into Spotify", entity_id)
    return device_id

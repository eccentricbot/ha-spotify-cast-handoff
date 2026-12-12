# Spotify Cast Handoff

A Home Assistant custom integration that moves whatever you're playing on Spotify (on your phone, laptop, anywhere) onto a Google Home / Google Cast speaker or speaker group. It keeps the same track, position, queue and playlist.

## Security

Two Spotify sign-ins are used. **Neither asks for, stores, or sends your password or browser cookies.**

1. **Playback control**: reuses the login of Home Assistant's built-in Spotify integration (Spotify's official OAuth). This integration stores only the *ID* of that entry; its token stays there.
2. **Waking idle speakers (desktop sign-in)**: Spotify only lets *its own desktop app* sign a Google speaker into your account, so during setup you sign in on Spotify's page *as that app* (OAuth with PKCE). The resulting token is stored in this integration's config entry, like any Home Assistant integration's token.
   - Requested permissions are deliberately minimal: `streaming`, `app-remote-control`, `user-read-playback-state`. No email, birthdate, playlist or library access.
   - It is used for one thing: asking Spotify for a short-lived credential for the specific speaker being woken, which is sent only to that speaker on your local network.
   - ⚠️ This is **unofficial**: it relies on how Spotify's own apps work, not a public API, and may stop working without notice if Spotify changes it. The same method is used by [Spotcast](https://github.com/Mincka/spotcast) and SpotifyPlus.

Also:
- Network traffic goes only to `api.spotify.com`, `accounts.spotify.com`, `spclient.wg.spotify.com` (all HTTPS) and your speakers on the local network.
- No token or speaker credential is ever logged, at any level; tests enforce this.
- To revoke access at any time: <https://www.spotify.com/account/apps/>. Home Assistant will then prompt you to sign in again.

## Requirements

- Spotify **Premium** (Spotify's API only allows playback control for Premium accounts).
- Home Assistant 2025.1 or newer.
- The built-in **Spotify** integration, set up and working.
- The built-in **Google Cast** integration, with your speakers discovered.

## Installation (HACS)

1. HACS → ⋮ → **Custom repositories** → add `https://github.com/eccentricbot/ha-spotify-cast-handoff`, category **Integration**.
2. Install **Spotify Cast Handoff**, then restart Home Assistant.
3. **Settings → Devices & services → Add integration → Spotify Cast Handoff.** If you have several Spotify accounts connected, pick one.
4. **Desktop sign-in:** open the link shown, sign in to Spotify, and approve. Your browser then goes to an address starting with `http://127.0.0.1:8080/login?code=…` that **fails to load. That's expected.** Copy that full address from the address bar and paste it into Home Assistant. (Upgrading from 0.1.x? Home Assistant will show a "Reconfigure" prompt for this step.)

## Usage

Action: `spotify_cast_handoff.transfer`

| Field | Required | Description |
|---|---|---|
| `entity_id` | yes | A Google Cast `media_player` (single speaker or speaker group) |
| `volume_level` | no | 0–1, set on the speaker before playback moves |
| `play` | no (default `true`) | `false` moves the session paused |

```yaml
action: spotify_cast_handoff.transfer
data:
  entity_id: media_player.kitchen_speaker
  volume_level: 0.3
```

If nothing is playing, your most recent Spotify session is resumed on the speaker.

## Behavior & troubleshooting

| Situation | What happens |
|---|---|
| Speaker is already playing your Spotify session | Nothing is restarted; only the volume is applied |
| Speaker idle / not listed by Spotify | It is signed into your account over the local network, then playback is transferred |
| Speaker can't be signed in | Error naming the reason (e.g. the speaker refused or didn't answer) |
| Two speakers with the same name | Error. Rename one in the Google Home app (Spotify uses Google Home names) |
| Speaker offline | Error before contacting Spotify |
| Built-in Spotify login expired or revoked | Error. Re-authenticate the built-in Spotify integration |
| Desktop sign-in expired or revoked | Error, and Home Assistant prompts you to sign in again |
| Volume fails to set | Warning in the log; playback still moves |

Speaker matching uses the name from the **Google Home app** (what Spotify shows), so renaming the entity in Home Assistant doesn't break it.

Waking a speaker signs it into **your** Spotify account. If someone else in the house was using it with their account, their playback there stops.

## Credits

The Cast speaker sign-in handshake follows the protocol documented by the [Spotcast](https://github.com/Mincka/spotcast) project (Apache-2.0).

## Development

```bash
uv venv -p 3.13 .venv && uv pip install -p .venv -r requirements_test.txt
.venv/bin/pytest -q
.venv/bin/ruff check custom_components tests
```

CI (`.github/workflows/validate.yaml`) runs hassfest, HACS validation, ruff and pytest on every push.


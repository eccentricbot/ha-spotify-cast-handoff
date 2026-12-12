# Spotify Cast Handoff

A Home Assistant custom integration that moves whatever you're playing on Spotify (on your phone, laptop, anywhere) onto a Google Home / Google Cast speaker or speaker group. It keeps the same track, position, queue and playlist.

## Security

- **No password, username or cookie is ever requested, stored or sent.** This integration reuses the login of Home Assistant's built-in Spotify integration, which uses Spotify's official OAuth login on Spotify's own website.
- The token stays in the built-in Spotify integration's config entry. This integration stores only the *ID* of that entry, and token refreshes are written back there.
- Network traffic goes only to `api.spotify.com` (HTTPS) and to your speakers on the local network.
- When waking an idle speaker, only the Spotify app is launched on it; **no credentials are sent to the speaker**.
- Tokens never appear in logs at any level; a test enforces this.
- To revoke access at any time: <https://www.spotify.com/account/apps/>.

## Requirements

- Spotify **Premium** (Spotify's API only allows playback control for Premium accounts).
- Home Assistant 2025.1 or newer.
- The built-in **Spotify** integration, set up and working.
- The built-in **Google Cast** integration, with your speakers discovered.

## Installation (HACS)

1. HACS → ⋮ → **Custom repositories** → add `https://github.com/eccentricbot/ha-spotify-cast-handoff`, category **Integration**.
2. Install **Spotify Cast Handoff**, then restart Home Assistant.
3. **Settings → Devices & services → Add integration → Spotify Cast Handoff.** If you have several Spotify accounts connected, pick one. No login is asked for.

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
| Speaker not listed by Spotify (idle) | The Spotify app is launched on it, then it waits up to 15 s for Spotify to list it |
| Still not listed | Error: *open Spotify on that speaker once from your phone, then retry* |
| Two speakers with the same name | Error. Rename one in the Google Home app (Spotify uses Google Home names) |
| Speaker offline | Error before contacting Spotify |
| Login expired or revoked | Error. Re-authenticate the built-in Spotify integration |
| Volume fails to set | Warning in the log; playback still moves |

Speaker matching uses the name from the **Google Home app** (what Spotify shows), so renaming the entity in Home Assistant doesn't break it.

**Known limitation:** Without your Spotify web credentials (deliberately not used), whether a fully idle Google speaker can be woken depends on Spotify. If it can't, play to the speaker once from the Spotify app; after that it normally stays reachable.

## Development

```bash
uv venv -p 3.13 .venv && uv pip install -p .venv -r requirements_test.txt
.venv/bin/pytest -q
.venv/bin/ruff check custom_components tests
```

CI (`.github/workflows/validate.yaml`) runs hassfest, HACS validation, ruff and pytest on every push.


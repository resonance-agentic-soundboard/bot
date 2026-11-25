# Discord Bot Setup & Slash Commands

## Discord Slash Commands

- `/join` — Joins the invoking member's active voice channel (or moves there) and attaches the inbound voice receiver.
- `/leave` — Clears active playback, stops listening, and disconnects from voice.
- `/status` — Reports voice connection, inbound listener status, STT mute state, RX packet/DAVE counters, and cached sound count.
- `/mute` / `/listen` — Pauses or resumes Agent STT transcription without disconnecting VC or blocking reminders, join greetings, or soundboard SFX.
- `/character [name]` — Lists available Agent character profiles or triggers an in-character voice/identity handoff.
- `/gratification <target> <message>` — Queues a silent spoken greeting delivered in VC the next time the target user joins.
- `/help` — Shows a private, client-only embed summarizing Resonance's user-facing commands and voice features.

## Discord Developer Portal Setup

1. Go to the [Discord Developer Portal](https://discord.com/developers/applications) and create an application. (App verification is not required for self-hosted deployments under 100 servers.)
2. Open the **Bot** tab and click **Reset Token** to obtain `DISCORD_TOKEN`.
   - Under **Privileged Gateway Intents**, enable **Server Members Intent** so Resonance can resolve spoken recipient names across all server members (falls back to VC/history caches if disabled).
3. Open **OAuth2 → URL Generator** (or configure an **Installation** link):
   - **Scopes**: `bot`, `applications.commands`
   - **Bot Permissions**: `View Channels`, `Send Messages`, `Embed Links`, `Connect`, `Speak`, `Use Voice Activity`, `Change Nickname`, `Manage Roles` (Permission Integer: `372263936`).
   - *(Or use the **Invite to Server** / **Re-invite / Update Permissions** button directly in the Bot Gateway Web UI, which auto-generates the OAuth2 URL or enriches a shared Install Link with required permissions and optional Server ID.)*
4. `DISCORD_GUILD_ID` is optional: leave it blank to auto-detect your server on join and sync slash commands immediately, or set it in `.env` or the Bot Gateway UI to pre-select a specific Server ID in the invite prompt.

## Container & Firewall Requirements

- **System Dependencies**: `ffmpeg` and `libopus0` (installed via the module Dockerfile).
- **Inbound TCP**: Port `8443` reachable by the Agent container and Web UI browser.
- **Outbound UDP**: Allow outbound ephemeral UDP traffic so Discord encrypted voice (RTP / DAVE E2EE) streams are not blocked by host or router NAT/firewalls.

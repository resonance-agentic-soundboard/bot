# Resonance Discord Bot Gateway

The Bot Gateway (`resonance_discord_bot`, port `8443`) connects to Discord Voice Channels, mixes outbound SFX + TTS PCM streams, captures inbound voice packets for the Agent, and relays transcript/reminder webhooks.

## Core Capabilities

- **Voice Receive & DAVE E2EE**: Connects with `discord-ext-voice-recv` (`VoiceRecvClient`) and `davey` decryption patching, resamples incoming 48kHz stereo PCM per speaker to 16kHz mono, and streams frames + JSON control events over `/ws/audio-in`.
- **Real-Time Audio Mixer**: `SoundboardMixer` mixes local cached soundboard clips (`CUT` / `STACK`) with sequential Agent TTS playback (`stop_playing()` / `vc._player` guards ensure playback transitions never stop inbound listening).
- **Discord Identity & Webhooks**: Syncs bot guild nickname/avatar and transcript/reminder webhook identities when the active Agent character switches.
- **Voice Channel Role Auto-Sync**: Grants and removes a configurable Discord role (default `@Chatting`) whenever human members enter or leave a configured voice channel (favouring Channel ID, defaulting to `Chat`), even when the bot is not in VC.
- **Slash Commands**: `/join`, `/leave`, `/status`, `/mute`, `/listen`, `/character`, `/gratification`, and `/help`.

## Key Endpoints

- `GET /api/health` & `GET /api/voice/diag` — gateway readiness, VC connection/listening state, DAVE/RTP counters, and cached sound count.
- `POST /api/play`, `POST /api/stop`, `POST /api/tts/stream`, `POST /api/tts/interrupt` — soundboard and TTS mixer controls.
- `POST /api/sounds/cache`, `POST /api/sounds/sync`, `DELETE /api/sounds/{sound_id}`, `GET /api/manifest` — local sound cache management.
- `POST /api/voice/reset-listener` — cycles or reconnects the `voice_recv` receiver sink.
- `GET /api/role-sync/options` & `POST /api/role-sync/sync` — inspect guild voice channels/roles/permissions and trigger VC participant role reconciliation.
- `POST /api/notify`, `POST /api/bot/identity`, `GET|POST /api/config`, `GET /api/logs/stream` — Agent webhook relay, identity sync, config, and SSE logs.
- `WS /ws/audio-in` — bidirectional PCM + control bridge to Agent.

See `README_discord.md` for Discord Developer Portal and network setup notes.

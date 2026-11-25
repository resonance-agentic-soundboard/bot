import asyncio
import json
import struct
import time
from typing import Any, Dict, Optional, Set

import discord
import numpy as np
from discord.ext import voice_recv

from .audio import audio_hub, mixer
from .dave_patch import (
    VOICE_PATCH_STATUS,
    attach_raw_udp_probe,
    detach_raw_udp_probe,
    get_vc_diag_snapshot,
    listener_health_issue,
)
from .settings import logger, runtime_state
from .telemetry import bot_telemetry, emit_vc_warn_throttled
from .vc_stats import VOICE_LIB_VERSIONS, vc_rx_stats

_bound_bot: Optional[Any] = None


def bind_bot(client: Any) -> None:
    global _bound_bot
    _bound_bot = client


class AgentForwardingSink(voice_recv.AudioSink):
    """Receives decoded 48kHz stereo PCM per user and forwards 16kHz mono frames to Agent."""

    def __init__(self) -> None:
        super().__init__()
        self._last_voice_log_ts: Dict[str, float] = {}
        self._last_drop_log_ts: Dict[str, float] = {}
        self._seen_active_users: Set[str] = set()

    def wants_opus(self) -> bool:
        return False

    def write(self, user: Optional[discord.User], data: voice_recv.VoiceData) -> None:
        try:
            vc = self.voice_client
            if user is None:
                pkt = getattr(data, "packet", None)
                ssrc = getattr(data, "ssrc", None) or (getattr(pkt, "ssrc", None) if pkt else None)
                user = _bound_bot.resolve_vc_user(vc, ssrc=ssrc) if _bound_bot else None
                if user is None:
                    vc_rx_stats.record_user_none()
                    emit_vc_warn_throttled(
                        f"user_none:{ssrc}",
                        "VC",
                        f"Dropped VC packet (user=None, ssrc={ssrc}) — unable to map speaker",
                    )
                    return

            if getattr(user, "bot", False):
                return

            pcm_48k = getattr(data, "pcm", None)
            if not pcm_48k or len(pcm_48k) < 12:
                vc_rx_stats.record_empty_pcm()
                emit_vc_warn_throttled(
                    f"empty_pcm:{getattr(user, 'id', '?')}",
                    "VC",
                    f"Dropped empty/short PCM frame for {getattr(user, 'display_name', user)} (bytes={len(pcm_48k) if pcm_48k else 0})",
                    interval=15.0,
                    level="WARN" if vc_rx_stats.rx_packets_total == 0 else "DEBUG",
                )
                return

            stereo = np.frombuffer(pcm_48k, dtype=np.int16)
            if stereo.size % 2 != 0:
                stereo = stereo[:-1]
            mono_48k = stereo.reshape(-1, 2).mean(axis=1)

            ch = getattr(vc, "channel", None)
            user_id = str(user.id)
            user_name = getattr(user, "display_name", None) or getattr(user, "name", user_id)
            ch_name = getattr(ch, "name", "VC")
            has_clients = audio_hub.has_clients()

            rms = float(np.sqrt(np.mean(mono_48k * mono_48k))) if mono_48k.size else 0.0
            vc_rx_stats.record_rx(voice=(rms >= 250.0), rms=rms, sub_vad=(250.0 <= rms < 580.0))

            if user_id not in self._seen_active_users and rms > 0.0:
                self._seen_active_users.add(user_id)
                dest_label = "Agent" if has_clients else "no Agent connected"
                bot_telemetry.emit(
                    "VOICE",
                    f"VC audio active from {user_name} (#{ch_name}, rms={int(rms)}) -> {dest_label}",
                    "INFO",
                )

            if rms >= 250.0:
                now = time.monotonic()
                if has_clients:
                    if (not audio_hub.agent_transcription_muted) and (now - self._last_voice_log_ts.get(user_id, 0.0)) >= 4.0:
                        self._last_voice_log_ts[user_id] = now
                        bot_telemetry.emit(
                            "VOICE",
                            f"Received VC input from {user_name} (#{ch_name}, rms={int(rms)}) -> Agent",
                            "INFO",
                        )
                    elif audio_hub.agent_transcription_muted and (now - self._last_voice_log_ts.get(user_id, 0.0)) >= 12.0:
                        self._last_voice_log_ts[user_id] = now
                        bot_telemetry.emit(
                            "VOICE",
                            f"VC audio from {user_name} (#{ch_name}) received while STT muted",
                            "INFO",
                        )
                else:
                    if (now - self._last_drop_log_ts.get(user_id, 0.0)) >= 10.0:
                        self._last_drop_log_ts[user_id] = now
                        bot_telemetry.emit(
                            "VOICE",
                            f"VC input from {user_name} (#{ch_name}) dropped (no Agent connected)",
                            "WARN",
                        )
            elif 80.0 <= rms < 250.0:
                emit_vc_warn_throttled(
                    f"quiet_vc_audio:{user_id}",
                    "VOICE",
                    f"VC audio from {user_name} (#{ch_name}) below voiced threshold (rms={int(rms)} < 250)",
                    interval=15.0,
                    level="INFO",
                )

            if not has_clients:
                return

            mono_16k = mono_48k[::3].astype(np.int16).tobytes()
            avatar_asset = getattr(user, "display_avatar", None)
            meta = json.dumps(
                {
                    "userId": user_id,
                    "userName": user_name,
                    "avatarUrl": str(avatar_asset.url) if avatar_asset else "",
                    "channelId": str(ch.id) if ch else "default",
                    "channelName": ch_name,
                }
            ).encode("utf-8")

            framed = struct.pack(">I", len(meta)) + meta + mono_16k
            audio_hub.push_frame(framed)
        except Exception as exc:
            emit_vc_warn_throttled(
                "sink_write_exc",
                "VC",
                f"AgentForwardingSink write error: {type(exc).__name__}: {exc}",
            )

    def cleanup(self) -> None:
        pass


def send_udp_pinhole_once(vc: Optional[voice_recv.VoiceRecvClient]) -> bool:
    if vc is None or not vc.is_connected() or mixer.active_count() > 0:
        return False
    state = getattr(vc, "_connection", None)
    if state is None or not getattr(state, "secret_key", None):
        return False
    dave_ver = getattr(state, "dave_protocol_version", 0) or 0
    dave_session = getattr(state, "dave_session", None)
    if dave_ver > 0 and (dave_session is None or not getattr(dave_session, "ready", False)):
        return False
    try:
        # 20ms Opus DTX silence frame keeps NAT & Discord UDP media return path open
        vc.send_audio_packet(b"\xf8\xff\xfe", encode=False)
        return True
    except Exception as exc:
        logger.debug("VC UDP keepalive send skipped/failed: %s", exc)
        return False


async def send_udp_pinhole_burst(
    vc: Optional[voice_recv.VoiceRecvClient],
    reason: str,
    count: int = 3,
    delay: float = 0.2,
) -> None:
    if vc is None or not vc.is_connected():
        return
    for _ in range(15):
        if not vc.is_connected():
            return
        if send_udp_pinhole_once(vc):
            sent = 1
            for _ in range(max(0, count - 1)):
                await asyncio.sleep(delay)
                if not vc.is_connected():
                    return
                if send_udp_pinhole_once(vc):
                    sent += 1
            logger.debug("Sent %d UDP pinhole silence frame(s) (%s)", sent, reason)
            return
        await asyncio.sleep(0.2)


def schedule_udp_pinhole_burst(vc: Optional[voice_recv.VoiceRecvClient], reason: str) -> None:
    loop = runtime_state.main_loop
    if loop is None or vc is None:
        return
    try:
        running = asyncio.get_running_loop()
        if running is loop:
            loop.create_task(send_udp_pinhole_burst(vc, reason))
            return
    except RuntimeError:
        pass
    try:
        loop.call_soon_threadsafe(
            lambda: asyncio.create_task(send_udp_pinhole_burst(vc, reason))
        )
    except Exception:
        pass


async def recover_listener_after_state_change(reason: str) -> None:
    await asyncio.sleep(0.35)
    vc = _bound_bot.get_connected_vc() if _bound_bot else None
    if vc and vc.is_connected():
        reattach_listening_if_lost(vc, reason)
        await send_udp_pinhole_burst(vc, reason)


def ensure_listening(vc: voice_recv.VoiceRecvClient) -> None:
    try:
        setattr(vc, "_resonance_want_listening", True)
    except Exception:
        pass
    if _bound_bot:
        for m in list(getattr(vc.channel, "members", []) or []):
            _bound_bot.cache_vc_member(m)

    health_issue = listener_health_issue(vc)
    if vc.is_listening() and health_issue in ("router_dead", "socket_probe_detached", "reader_socket_detached", "missing_reader"):
        ch_name = getattr(getattr(vc, "channel", None), "name", "VC")
        if health_issue == "router_dead":
            vc_rx_stats.record_router_restart()
        emit_vc_warn_throttled(
            f"reset_stale_listener:{health_issue}",
            "VC",
            f"Resetting stale voice receiver on #{ch_name} (reason={health_issue})",
            interval=3.0,
            level="WARN",
        )
        detach_raw_udp_probe(vc)
        try:
            vc.stop_listening()
        except Exception as exc:
            logger.debug("stop_listening during stale reset raised: %s", exc)

    attach_raw_udp_probe(vc)
    if not vc.is_listening():
        vc.listen(AgentForwardingSink())
        diag = get_vc_diag_snapshot(vc)
        logger.info(
            "Started VC audio receive sink on '%s' (mode=%s, dave_v=%s, ready=%s, epoch=%s, opus=%s, deaf=%s/%s, libs=%s)",
            vc.channel.name,
            diag["voiceMode"],
            diag["daveProtocolVersion"],
            diag["daveReady"],
            diag["daveEpoch"],
            diag["opusLoaded"],
            diag["vcDeaf"],
            diag["vcSelfDeaf"],
            VOICE_LIB_VERSIONS,
        )
        bot_telemetry.emit(
            "VC",
            (
                f"Voice receiver attached on #{vc.channel.name} "
                f"(mode={diag['voiceMode'] or '?'}, DAVE v{diag['daveProtocolVersion']}, "
                f"ready={diag['daveReady']}, epoch={diag['daveEpoch']}, "
                f"opus={diag['opusLoaded']}, deaf={diag['vcDeaf'] or diag['vcSelfDeaf']}, "
                f"router={diag['vcRouterAlive']}, "
                f"davey={VOICE_LIB_VERSIONS.get('davey') or 'missing'}, "
                f"voice_recv={VOICE_LIB_VERSIONS.get('discord-ext-voice-recv') or '?'})"
            ),
            "INFO",
        )
        if diag["vcDeaf"] or diag["vcSelfDeaf"]:
            emit_vc_warn_throttled(
                "attached_while_deaf",
                "VC",
                f"Bot is deafened in #{vc.channel.name} (deaf={diag['vcDeaf']}, self_deaf={diag['vcSelfDeaf']}) — Discord will not send inbound audio",
                interval=15.0,
                level="WARN",
            )
        if (
            diag["voiceMode"] == "aead_aes256_gcm_rtpsize"
            and not VOICE_PATCH_STATUS.get("supportsAesGcmNative")
            and not VOICE_PATCH_STATUS.get("supportsAesGcmFallback")
        ):
            emit_vc_warn_throttled(
                "unsupported_aes_gcm_mode",
                "VC",
                "Discord negotiated aead_aes256_gcm_rtpsize without decryptor support — inbound VC audio will fail",
                interval=15.0,
                level="ERROR",
            )
        schedule_udp_pinhole_burst(vc, "ensure_listening")


def reattach_listening_if_lost(vc: Optional[voice_recv.VoiceRecvClient], context: str) -> bool:
    if vc is None or not vc.is_connected():
        return False
    if not getattr(vc, "_resonance_want_listening", False):
        return False
    issue = listener_health_issue(vc)
    if issue is not None:
        ch_name = getattr(getattr(vc, "channel", None), "name", "VC")
        emit_vc_warn_throttled(
            f"reattach_listen:{context}:{issue}",
            "VC",
            f"Voice receiver unhealthy ({context}, reason={issue}) — re-attaching listener on #{ch_name}",
            interval=3.0,
            level="WARN",
        )
        ensure_listening(vc)
        schedule_udp_pinhole_burst(vc, f"reattach:{context}")
        return True
    return False


def on_mixer_playback_finished(exc: Optional[Exception]) -> None:
    if exc is not None:
        err_desc = f"{type(exc).__name__}: {exc}"
        vc_rx_stats.record_tx_error(err_desc)
        logger.error("AudioPlayer playback finished with error: %s", err_desc, exc_info=exc)
        bot_telemetry.emit("VC", f"VC AudioPlayer error: {err_desc}", "ERROR")
    loop = runtime_state.main_loop
    if loop is not None and _bound_bot is not None:
        try:
            loop.call_soon_threadsafe(
                reattach_listening_if_lost,
                _bound_bot.get_connected_vc(),
                "playback_finished",
            )
        except Exception:
            pass


def ensure_vc_playing_mixer(vc: voice_recv.VoiceRecvClient, context: str) -> None:
    reattach_listening_if_lost(vc, context)

    state = getattr(vc, "_connection", None)
    dave_ver = getattr(state, "dave_protocol_version", 0) if state is not None else 0
    dave_session = getattr(state, "dave_session", None) if state is not None else None
    if dave_ver > 0 and (dave_session is None or not getattr(dave_session, "ready", False)):
        emit_vc_warn_throttled(
            "tx_dave_not_ready",
            "VC",
            f"Starting {context} playback while DAVE v{dave_ver} session is not ready (ready={getattr(dave_session, 'ready', None)})",
        )

    player = getattr(vc, "_player", None)
    if player is not None and not player.is_alive():
        # Never call vc.stop() on VoiceRecvClient: its stop() calls stop_listening() and kills audio RX.
        stop_playing = getattr(vc, "stop_playing", None)
        if callable(stop_playing):
            try:
                stop_playing()
            except Exception:
                pass
        elif not hasattr(vc, "stop_listening"):
            try:
                vc.stop()
            except Exception:
                pass
        if getattr(vc, "_player", None) is player:
            try:
                vc._player = None
            except Exception:
                pass
        vc.play(mixer, after=on_mixer_playback_finished)
        return
    if not vc.is_playing():
        vc.play(mixer, after=on_mixer_playback_finished)

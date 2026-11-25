import sys
from typing import Any, Dict, List, Optional, Tuple

import discord
from discord.ext import voice_recv
from discord.ext.voice_recv import opus as _vr_opus

from .settings import logger
from .telemetry import bot_telemetry, emit_vc_warn_throttled
from .vc_stats import VOICE_LIB_VERSIONS, vc_rx_stats

try:
    import davey
except ImportError:
    davey = None


VOICE_PATCH_STATUS: Dict[str, Any] = {
    "opusLoaded": False,
    "packetDecoderPatched": False,
    "packetDecryptorFound": False,
    "packetDecryptorPatched": False,
    "supportsAesGcmNative": False,
    "supportsAesGcmFallback": False,
    "audioReaderFound": False,
    "audioReaderPatched": False,
    "packetRouterFound": False,
    "packetRouterPatched": False,
    "reorderedModesClasses": [],
}


def _find_voice_recv_symbol(symbol_name: str) -> Any:
    search_modules: List[str] = [
        "discord.ext.voice_recv.reader",
        "discord.ext.voice_recv.opus",
        "discord.ext.voice_recv.rtp",
        "discord.ext.voice_recv.gateway",
        "discord.ext.voice_recv.voice_client",
        "discord.ext.voice_recv",
    ]
    for loaded_name in list(sys.modules.keys()):
        if loaded_name.startswith("discord.ext.voice_recv") and loaded_name not in search_modules:
            search_modules.append(loaded_name)

    for mod_name in search_modules:
        try:
            mod = __import__(mod_name, fromlist=[symbol_name])
            candidate = getattr(mod, symbol_name, None)
            if candidate is not None:
                return candidate
        except Exception:
            continue
    return None


def _extract_decryptor_secret_key(decryptor_self: Any) -> Optional[bytes]:
    for attr in ("secret_key", "_secret_key", "key", "_key"):
        val = getattr(decryptor_self, attr, None)
        if isinstance(val, (bytes, bytearray, memoryview)) and len(val) in (16, 24, 32):
            return bytes(val)
    box = getattr(decryptor_self, "box", None)
    if box is not None:
        for attr in ("_key", "key"):
            val = getattr(box, attr, None)
            if isinstance(val, (bytes, bytearray, memoryview)) and len(val) in (16, 24, 32):
                return bytes(val)
        if isinstance(box, (bytes, bytearray, memoryview)) and len(box) in (16, 24, 32):
            return bytes(box)
    return None


def _ensure_opus_loaded() -> None:
    if discord.opus.is_loaded():
        return
    import os
    from pathlib import Path

    candidates: List[str] = []
    env_opus = (os.getenv("RESONANCE_OPUS_PATH") or "").strip()
    if env_opus:
        candidates.append(env_opus)
    for lib_name in (
        "libopus-0.dll",
        "opus.dll",
        "libopus.dll",
        "libopus.0.dylib",
        "libopus.dylib",
        "/opt/homebrew/lib/libopus.dylib",
        "/usr/local/lib/libopus.dylib",
        "libopus.so.0",
        "libopus.so",
    ):
        candidates.append(lib_name)

    for cand in candidates:
        if not cand:
            continue
        if Path(cand).is_absolute() and not Path(cand).exists():
            continue
        try:
            discord.opus.load_opus(cand)
            if discord.opus.is_loaded():
                logger.info("Loaded Opus library: %s", cand)
                return
        except Exception:
            continue

    load_default = getattr(discord.opus, "_load_default", None)
    if callable(load_default):
        try:
            load_default()
        except Exception as exc:
            logger.warning("Could not pre-load default libopus: %s", exc)


def apply_dave_voice_recv_patch() -> None:
    _ensure_opus_loaded()
    VOICE_PATCH_STATUS["opusLoaded"] = bool(discord.opus.is_loaded())

    decoder_cls = getattr(_vr_opus, "PacketDecoder", None) or _find_voice_recv_symbol("PacketDecoder")
    if decoder_cls is not None and not getattr(decoder_cls, "_dave_patched", False):
        orig_decode = decoder_cls._decode_packet

        def _safe_dave_decode_packet(self, packet):
            if packet and getattr(packet, "decrypted_data", None) and len(packet.decrypted_data) > 3:
                vc = getattr(self.sink, "voice_client", None)
                state = getattr(vc, "_connection", None) if vc is not None else None
                dave_session = getattr(state, "dave_session", None) if state is not None else None
                dave_version = getattr(state, "dave_protocol_version", 0) if state is not None else 0

                if dave_session is not None and dave_version > 0 and davey is not None:
                    user_id = getattr(self, "_cached_id", None) or (
                        vc._get_id_from_ssrc(self.ssrc) if vc else None
                    )
                    if not user_id:
                        vc_rx_stats.record_unmapped_ssrc()
                        emit_vc_warn_throttled(
                            f"unmapped_ssrc:{self.ssrc}",
                            "VC",
                            f"Unmapped SSRC {self.ssrc} during DAVE E2EE decode (dropping frame until speaker sync)",
                        )
                        packet.decrypted_data = b"\xf8\xff\xfe"
                    else:
                        self._cached_id = user_id
                        try:
                            packet.decrypted_data = dave_session.decrypt(
                                int(user_id),
                                davey.MediaType.audio,
                                packet.decrypted_data,
                            )
                        except Exception as exc:
                            can_pass = getattr(dave_session, "can_passthrough", None)
                            passthrough_ok = False
                            if callable(can_pass):
                                try:
                                    passthrough_ok = bool(can_pass(int(user_id)))
                                except Exception:
                                    passthrough_ok = False
                            if not passthrough_ok:
                                err_desc = f"ssrc={self.ssrc} uid={user_id}: {type(exc).__name__}: {exc}"
                                vc_rx_stats.record_dave_error(err_desc)
                                emit_vc_warn_throttled(
                                    f"dave_decrypt:{user_id}",
                                    "VC",
                                    f"DAVE E2EE decrypt error ({err_desc})",
                                )
                                packet.decrypted_data = b"\xf8\xff\xfe"
            try:
                return orig_decode(self, packet)
            except Exception as exc:
                vc_rx_stats.record_opus_error()
                emit_vc_warn_throttled(
                    f"opus_decode:{getattr(self, 'ssrc', '?')}",
                    "VC",
                    f"Opus decode error on SSRC {getattr(self, 'ssrc', '?')}: {type(exc).__name__}: {exc}",
                )
                return packet, b"\x00" * 3840

        decoder_cls._decode_packet = _safe_dave_decode_packet
        decoder_cls._dave_patched = True
        logger.info("Applied DAVE E2EE decryption patch to voice_recv")
    VOICE_PATCH_STATUS["packetDecoderPatched"] = bool(
        decoder_cls is not None and getattr(decoder_cls, "_dave_patched", False)
    )

    # Locate PacketDecryptor to surface transport decrypt errors, add AES-256-GCM fallback,
    # and prioritize XChaCha20 across discord.py classes.
    decryptor_cls = _find_voice_recv_symbol("PacketDecryptor")
    VOICE_PATCH_STATUS["packetDecryptorFound"] = decryptor_cls is not None

    if decryptor_cls is not None and not getattr(decryptor_cls, "_resonance_patched", False):
        supports_aes_gcm_native = hasattr(decryptor_cls, "_decrypt_rtp_aead_aes256_gcm_rtpsize")
        VOICE_PATCH_STATUS["supportsAesGcmNative"] = supports_aes_gcm_native

        if not supports_aes_gcm_native:
            try:
                from cryptography.hazmat.primitives.ciphers.aead import AESGCM

                def _decrypt_rtp_aead_aes256_gcm_rtpsize(self, packet):
                    key = _extract_decryptor_secret_key(self)
                    if not key:
                        raise RuntimeError("Missing secret_key for aead_aes256_gcm_rtpsize decryption")
                    raw_data = bytes(getattr(packet, "data", b"") or b"")
                    header = bytes(getattr(packet, "header", b"") or b"")
                    if len(raw_data) < 20:
                        raise ValueError(f"Short AES-GCM RTP payload ({len(raw_data)} bytes)")
                    nonce_tail = raw_data[-4:]
                    if getattr(packet, "extended", False):
                        aad = header + raw_data[:4]
                        ciphertext = raw_data[4:-4]
                    else:
                        aad = header
                        ciphertext = raw_data[:-4]
                    cipher = getattr(self, "_resonance_aesgcm", None)
                    if cipher is None:
                        cipher = AESGCM(key)
                        self._resonance_aesgcm = cipher
                    nonce_front = nonce_tail + (b"\x00" * 8)
                    try:
                        return cipher.decrypt(nonce_front, ciphertext, aad)
                    except Exception:
                        nonce_back = (b"\x00" * 8) + nonce_tail
                        return cipher.decrypt(nonce_back, ciphertext, aad)

                def _decrypt_rtcp_aead_aes256_gcm_rtpsize(self, data):
                    key = _extract_decryptor_secret_key(self)
                    if not key:
                        raise RuntimeError("Missing secret_key for aead_aes256_gcm_rtpsize RTCP decryption")
                    raw = bytes(data or b"")
                    if len(raw) < 28:
                        raise ValueError(f"Short AES-GCM RTCP payload ({len(raw)} bytes)")
                    aad = raw[:8]
                    nonce_tail = raw[-4:]
                    ciphertext = raw[8:-4]
                    cipher = getattr(self, "_resonance_aesgcm", None)
                    if cipher is None:
                        cipher = AESGCM(key)
                        self._resonance_aesgcm = cipher
                    try:
                        return cipher.decrypt(nonce_tail + (b"\x00" * 8), ciphertext, aad)
                    except Exception:
                        return cipher.decrypt((b"\x00" * 8) + nonce_tail, ciphertext, aad)

                decryptor_cls._decrypt_rtp_aead_aes256_gcm_rtpsize = _decrypt_rtp_aead_aes256_gcm_rtpsize
                if not hasattr(decryptor_cls, "_decrypt_rtcp_aead_aes256_gcm_rtpsize"):
                    decryptor_cls._decrypt_rtcp_aead_aes256_gcm_rtpsize = _decrypt_rtcp_aead_aes256_gcm_rtpsize
                VOICE_PATCH_STATUS["supportsAesGcmFallback"] = True
                logger.info("Installed AES-256-GCM (_rtpsize) fallback decryptor on PacketDecryptor")
            except Exception as exc:
                logger.warning("Could not install AES-256-GCM fallback decryptor: %s", exc)

        orig_decrypt_rtp = getattr(decryptor_cls, "decrypt_rtp", None)
        if callable(orig_decrypt_rtp):
            def _guarded_decrypt_rtp(self, packet):
                try:
                    return orig_decrypt_rtp(self, packet)
                except Exception as exc:
                    mode = getattr(self, "mode", "?")
                    err_desc = f"mode={mode}: {type(exc).__name__}: {exc}"
                    vc_rx_stats.record_transport_error(err_desc)
                    emit_vc_warn_throttled(
                        f"transport_decrypt:{mode}:{type(exc).__name__}",
                        "VC",
                        f"RTP transport decrypt error ({err_desc})",
                    )
                    raise

            decryptor_cls.decrypt_rtp = _guarded_decrypt_rtp

        decryptor_cls._resonance_patched = True

    VOICE_PATCH_STATUS["packetDecryptorPatched"] = bool(
        decryptor_cls is not None and getattr(decryptor_cls, "_resonance_patched", False)
    )

    reordered_classes: List[str] = []
    mode_targets: List[Tuple[str, Any]] = []
    try:
        from discord import voice_state as _d_vs
        mode_targets.append(("VoiceConnectionState", getattr(_d_vs, "VoiceConnectionState", None)))
    except Exception:
        pass
    try:
        from discord import voice_client as _d_vc
        mode_targets.append(("discord.voice_client.VoiceClient", getattr(_d_vc, "VoiceClient", None)))
    except Exception:
        pass
    mode_targets.append(("discord.VoiceClient", getattr(discord, "VoiceClient", None)))
    mode_targets.append(("voice_recv.VoiceRecvClient", getattr(voice_recv, "VoiceRecvClient", None)))

    for cls_label, target_cls in mode_targets:
        if target_cls is None:
            continue
        raw_modes = getattr(target_cls, "supported_modes", None)
        if not isinstance(raw_modes, (tuple, list)):
            continue
        modes = tuple(raw_modes)
        if "aead_xchacha20_poly1305_rtpsize" in modes and modes[0] != "aead_xchacha20_poly1305_rtpsize":
            reordered = ("aead_xchacha20_poly1305_rtpsize",) + tuple(
                m for m in modes if m != "aead_xchacha20_poly1305_rtpsize"
            )
            try:
                setattr(target_cls, "supported_modes", reordered)
                reordered_classes.append(cls_label)
            except Exception as exc:
                logger.debug("Could not reorder supported_modes on %s: %s", cls_label, exc)
    VOICE_PATCH_STATUS["reorderedModesClasses"] = reordered_classes
    if reordered_classes:
        logger.info("Prioritized aead_xchacha20_poly1305_rtpsize on %s", ", ".join(reordered_classes))

    reader_cls = _find_voice_recv_symbol("AudioReader")
    VOICE_PATCH_STATUS["audioReaderFound"] = reader_cls is not None
    if reader_cls is not None and not getattr(reader_cls, "_resonance_patched", False):
        orig_callback = getattr(reader_cls, "callback", None)
        if callable(orig_callback):
            def _guarded_reader_callback(self, packet_data: bytes):
                try:
                    return orig_callback(self, packet_data)
                except Exception as exc:
                    err_desc = f"{type(exc).__name__}: {exc}"
                    vc_rx_stats.record_reader_error(err_desc)
                    emit_vc_warn_throttled(
                        f"reader_cb:{type(exc).__name__}",
                        "VC",
                        f"AudioReader callback error (dropping packet): {err_desc}",
                    )
                    return None

            reader_cls.callback = _guarded_reader_callback
            reader_cls._resonance_patched = True
    VOICE_PATCH_STATUS["audioReaderPatched"] = bool(
        reader_cls is not None and getattr(reader_cls, "_resonance_patched", False)
    )

    router_cls = _find_voice_recv_symbol("PacketRouter")
    VOICE_PATCH_STATUS["packetRouterFound"] = router_cls is not None
    if router_cls is not None and not getattr(router_cls, "_resonance_patched", False):
        run_attr = "_do_run" if callable(getattr(router_cls, "_do_run", None)) else "run"
        orig_router_run = getattr(router_cls, run_attr, None)
        if callable(orig_router_run):
            def _guarded_router_run(self, *args, **kwargs):
                try:
                    return orig_router_run(self, *args, **kwargs)
                except Exception as exc:
                    err_desc = f"{type(exc).__name__}: {exc}"
                    vc_rx_stats.record_router_error(err_desc)
                    emit_vc_warn_throttled(
                        f"router_crash:{type(exc).__name__}",
                        "VC",
                        f"Voice PacketRouter crashed: {err_desc}",
                        interval=2.0,
                        level="ERROR",
                    )
                    raise

            setattr(router_cls, run_attr, _guarded_router_run)
            router_cls._resonance_patched = True
    VOICE_PATCH_STATUS["packetRouterPatched"] = bool(
        router_cls is not None and getattr(router_cls, "_resonance_patched", False)
    )

    if not getattr(voice_recv.VoiceRecvClient, "_resonance_tx_patched", False):
        orig_send = voice_recv.VoiceRecvClient.send_audio_packet

        def _instrumented_send_audio_packet(self, data: bytes, *, encode: bool = True) -> None:
            try:
                orig_send(self, data, encode=encode)
                vc_rx_stats.record_tx(len(data))
            except Exception as exc:
                err_desc = f"{type(exc).__name__}: {exc}"
                vc_rx_stats.record_tx_error(err_desc)
                emit_vc_warn_throttled(
                    f"tx_send:{type(exc).__name__}",
                    "VC",
                    f"Outbound VC audio send error: {err_desc}",
                    level="ERROR",
                )
                raise

        voice_recv.VoiceRecvClient.send_audio_packet = _instrumented_send_audio_packet
        voice_recv.VoiceRecvClient._resonance_tx_patched = True


def log_voice_patch_status() -> None:
    patch_missing = [
        k for k in ("packetDecoderPatched", "packetDecryptorPatched", "audioReaderPatched")
        if not VOICE_PATCH_STATUS.get(k)
    ]
    bot_telemetry.emit(
        "VC",
        (
            f"Voice patch status: decoder={VOICE_PATCH_STATUS['packetDecoderPatched']}, "
            f"decryptor={VOICE_PATCH_STATUS['packetDecryptorPatched']} "
            f"(aes_native={VOICE_PATCH_STATUS['supportsAesGcmNative']}, aes_fallback={VOICE_PATCH_STATUS['supportsAesGcmFallback']}), "
            f"reader={VOICE_PATCH_STATUS['audioReaderPatched']}, router={VOICE_PATCH_STATUS['packetRouterPatched']}, "
            f"opus={VOICE_PATCH_STATUS['opusLoaded']}, modes_reordered={VOICE_PATCH_STATUS['reorderedModesClasses'] or 'none'}"
        ),
        "WARN" if patch_missing else "INFO",
    )


def get_vc_diag_snapshot(vc: Optional[voice_recv.VoiceRecvClient]) -> Dict[str, Any]:
    state = getattr(vc, "_connection", None) if vc is not None else None
    dave_session = getattr(state, "dave_session", None) if state is not None else None
    dave_ver = getattr(state, "dave_protocol_version", 0) if state is not None else 0
    dave_ready = getattr(dave_session, "ready", None) if dave_session is not None else None
    dave_epoch = getattr(dave_session, "epoch", None) if dave_session is not None else None
    reader = getattr(vc, "_reader", None) if vc is not None else None
    router = getattr(reader, "router", None) if reader is not None else None
    ssrc_map = getattr(vc, "_ssrc_to_id", None) if vc is not None else None
    guild_me = getattr(getattr(vc, "guild", None), "me", None) if vc is not None else None
    me_voice = getattr(guild_me, "voice", None) if guild_me is not None else None
    listeners = getattr(state, "_listeners", None) if state is not None else None
    probe = getattr(vc, "_resonance_raw_probe", None) if vc is not None else None
    raw_probe_attached = bool(probe is not None and listeners is not None and probe in listeners)
    return {
        "voiceMode": getattr(state, "mode", None) if state is not None else None,
        "daveProtocolVersion": dave_ver,
        "daveReady": dave_ready,
        "daveEpoch": dave_epoch,
        "opusLoaded": discord.opus.is_loaded(),
        "voiceEndpointIp": getattr(state, "endpoint_ip", None) if state is not None else None,
        "voicePort": getattr(state, "voice_port", None) if state is not None else None,
        "secretKeyPresent": bool(getattr(state, "secret_key", None)) if state is not None else False,
        "mappedSsrcs": len(ssrc_map) if isinstance(ssrc_map, dict) else 0,
        "vcDeaf": bool(getattr(me_voice, "deaf", False)) if me_voice is not None else False,
        "vcSelfDeaf": bool(getattr(me_voice, "self_deaf", False)) if me_voice is not None else False,
        "vcReaderPresent": reader is not None,
        "vcRouterAlive": (reader is not None and (router is None or router.is_alive())) if vc is not None else None,
        "vcRawProbeAttached": raw_probe_attached if vc is not None else False,
        "vcSocketListenersCount": len(listeners) if hasattr(listeners, "__len__") else None,
        "voicePatchStatus": VOICE_PATCH_STATUS,
        "voiceLibVersions": VOICE_LIB_VERSIONS,
    }


def detach_raw_udp_probe(vc: Optional[voice_recv.VoiceRecvClient]) -> None:
    if vc is None:
        return
    probe = getattr(vc, "_resonance_raw_probe", None)
    state = getattr(vc, "_connection", None)
    if probe is not None and state is not None:
        remover = getattr(state, "remove_socket_listener", None)
        if callable(remover):
            try:
                remover(probe)
            except Exception:
                pass
    try:
        setattr(vc, "_resonance_raw_probe", None)
    except Exception:
        pass


def attach_raw_udp_probe(vc: voice_recv.VoiceRecvClient) -> None:
    state = getattr(vc, "_connection", None)
    adder = getattr(state, "add_socket_listener", None) if state is not None else None
    if not callable(adder):
        return

    existing_probe = getattr(vc, "_resonance_raw_probe", None)
    listeners = getattr(state, "_listeners", None)
    if existing_probe is not None and listeners is not None:
        try:
            if existing_probe in listeners:
                return
        except Exception:
            pass

    detach_raw_udp_probe(vc)

    def _raw_udp_probe(data: bytes) -> None:
        if not data:
            return
        # RTP v2 packets have (b0 >> 6) == 2; RTCP uses PT 200-204 (byte 1)
        is_rtp = len(data) >= 12 and (data[0] >> 6) == 2 and data[1] not in (200, 201, 202, 203, 204)
        vc_rx_stats.record_raw_udp(is_rtp=is_rtp)

    try:
        adder(_raw_udp_probe)
        setattr(vc, "_resonance_raw_probe", _raw_udp_probe)
    except Exception as exc:
        logger.debug("Failed to attach raw UDP probe: %s", exc)


def listener_health_issue(vc: Optional[voice_recv.VoiceRecvClient]) -> Optional[str]:
    if vc is None or not vc.is_connected():
        return "disconnected"
    if not vc.is_listening():
        return "not_listening"
    reader = getattr(vc, "_reader", None)
    if reader is None:
        return "missing_reader"
    router = getattr(reader, "router", None)
    if router is not None and callable(getattr(router, "is_alive", None)) and not router.is_alive():
        return "router_dead"
    state = getattr(vc, "_connection", None)
    listeners = getattr(state, "_listeners", None) if state is not None else None
    if listeners is not None:
        try:
            probe = getattr(vc, "_resonance_raw_probe", None)
            reader_cb = getattr(reader, "callback", None)
            if probe is not None and probe not in listeners:
                return "socket_probe_detached"
            if reader_cb is not None and reader_cb not in listeners:
                return "reader_socket_detached"
        except Exception:
            pass
    return None

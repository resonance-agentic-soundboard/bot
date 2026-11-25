import asyncio
import json
import threading
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

import discord
import numpy as np
from discord.ext import voice_recv
from fastapi import WebSocket

from .settings import (
    FRAME_BYTES,
    SAMPLES_PER_FRAME,
    bot_config,
    clamp_volume,
    runtime_state,
)
from .sound_store import SoundStore, store
from .telemetry import bot_telemetry

BROWSER_STREAM_PREBUFFER_FRAMES = 3   # ~60ms jitter cushion on stream start
BROWSER_STREAM_MAX_FRAMES = 20        # ~400ms bounded jitter cap


class SoundboardMixer(discord.AudioSource):
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tracks: List[Dict[str, Any]] = []
        self._active_tts: Optional[Dict[str, Any]] = None
        self._tts_queue: List[Dict[str, Any]] = []
        self._tts_tail_silence_frames: int = 0
        self._browser_stream_buffer: Deque[bytes] = deque()
        self._browser_stream_remainder: bytes = b""
        self._browser_stream_active: bool = False
        self._browser_stream_muted: bool = False
        self._browser_stream_prebuffering: bool = False
        self._browser_stream_source: str = "display"
        self._browser_stream_packets_in: int = 0
        self._browser_stream_dropped_frames: int = 0

    def add_track(
        self,
        filepath: Path,
        sound_id: str,
        volume: float = 1.0,
        stack_mode: bool = False,
    ) -> None:
        clamped_vol = clamp_volume(volume)
        ffmpeg_source = discord.FFmpegPCMAudio(str(filepath))

        with self._lock:
            if not stack_mode:
                self._cleanup_sfx_locked()
            self._tracks.append(
                {
                    "id": sound_id,
                    "source": ffmpeg_source,
                    "volume": clamped_vol,
                }
            )

    def enqueue_tts(
        self,
        filepath: Path,
        volume: float = 1.0,
        cleanup_path: Optional[Path] = None,
    ) -> int:
        clamped_vol = clamp_volume(volume)
        ffmpeg_source = discord.FFmpegPCMAudio(str(filepath))
        item = {
            "source": ffmpeg_source,
            "volume": clamped_vol,
            "cleanup_path": cleanup_path,
        }
        with self._lock:
            self._tts_queue.append(item)
            self._tts_tail_silence_frames = 2
            return len(self._tts_queue) + (1 if self._active_tts else 0)

    def start_browser_stream(self, source_type: str = "display") -> None:
        with self._lock:
            self._browser_stream_buffer.clear()
            self._browser_stream_remainder = b""
            self._browser_stream_active = True
            self._browser_stream_muted = False
            self._browser_stream_prebuffering = True
            self._browser_stream_source = (source_type or "display").strip() or "display"
            self._browser_stream_packets_in = 0
            self._browser_stream_dropped_frames = 0

    def set_browser_stream_source(self, source_type: str) -> None:
        with self._lock:
            self._browser_stream_source = (source_type or "display").strip() or "display"

    def set_browser_stream_muted(self, muted: bool) -> None:
        with self._lock:
            self._browser_stream_muted = bool(muted)

    def push_browser_audio_bytes(self, data: bytes) -> Tuple[int, int]:
        if not data:
            with self._lock:
                return len(self._browser_stream_buffer), self._browser_stream_dropped_frames
        with self._lock:
            if not self._browser_stream_active:
                return 0, self._browser_stream_dropped_frames
            self._browser_stream_packets_in += 1
            buf = self._browser_stream_remainder + data
            usable_end = (len(buf) // FRAME_BYTES) * FRAME_BYTES
            for offset in range(0, usable_end, FRAME_BYTES):
                self._browser_stream_buffer.append(buf[offset : offset + FRAME_BYTES])
            self._browser_stream_remainder = buf[usable_end:]

            while len(self._browser_stream_buffer) > BROWSER_STREAM_MAX_FRAMES:
                self._browser_stream_buffer.popleft()
                self._browser_stream_dropped_frames += 1

            if self._browser_stream_prebuffering and len(self._browser_stream_buffer) >= BROWSER_STREAM_PREBUFFER_FRAMES:
                self._browser_stream_prebuffering = False

            return len(self._browser_stream_buffer), self._browser_stream_dropped_frames

    def _stop_browser_stream_locked(self) -> None:
        self._browser_stream_active = False
        self._browser_stream_muted = False
        self._browser_stream_prebuffering = False
        self._browser_stream_buffer.clear()
        self._browser_stream_remainder = b""

    def stop_browser_stream(self) -> None:
        with self._lock:
            self._stop_browser_stream_locked()

    def browser_stream_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            buffered_frames = len(self._browser_stream_buffer)
            return {
                "active": self._browser_stream_active,
                "muted": self._browser_stream_muted,
                "source": self._browser_stream_source,
                "bufferedFrames": buffered_frames,
                "bufferedMs": buffered_frames * 20,
                "droppedFrames": self._browser_stream_dropped_frames,
                "packetsIn": self._browser_stream_packets_in,
                "volume": float(bot_config.get("browser_stream_volume", 1.0)),
            }

    def stop_tts(self) -> None:
        with self._lock:
            self._cleanup_tts_locked()
            self._tts_tail_silence_frames = 0

    def stop_all(self) -> None:
        with self._lock:
            self._cleanup_sfx_locked()
            self._cleanup_tts_locked()
            self._stop_browser_stream_locked()
            self._tts_tail_silence_frames = 0

    def active_count(self) -> int:
        with self._lock:
            return (
                len(self._tracks)
                + (1 if self._active_tts else 0)
                + (1 if self._browser_stream_active else 0)
            )

    def tts_queue_count(self) -> int:
        with self._lock:
            return len(self._tts_queue) + (1 if self._active_tts else 0)

    @staticmethod
    def _dispose_track(track: Dict[str, Any]) -> None:
        try:
            track["source"].cleanup()
        except Exception:
            pass
        c_path: Optional[Path] = track.get("cleanup_path")
        if c_path and c_path.exists():
            try:
                c_path.unlink()
            except Exception:
                pass

    def _cleanup_sfx_locked(self) -> None:
        for track in self._tracks:
            self._dispose_track(track)
        self._tracks.clear()

    def _cleanup_tts_locked(self) -> None:
        if self._active_tts:
            self._dispose_track(self._active_tts)
            self._active_tts = None
        for item in self._tts_queue:
            self._dispose_track(item)
        self._tts_queue.clear()

    def _read_tts_samples_locked(self) -> Optional[np.ndarray]:
        while True:
            if self._active_tts is None:
                if not self._tts_queue:
                    return None
                self._active_tts = self._tts_queue.pop(0)
                self._tts_tail_silence_frames = 2

            chunk = self._active_tts["source"].read()
            if not chunk:
                self._dispose_track(self._active_tts)
                self._active_tts = None
                continue

            raw_len = len(chunk) & ~1
            is_final = len(chunk) < FRAME_BYTES
            if is_final:
                chunk = chunk[:raw_len] + (b"\x00" * (FRAME_BYTES - raw_len))

            samples = np.frombuffer(chunk, dtype=np.int16).astype(np.int32)
            vol = self._active_tts["volume"]
            if vol != 1.0:
                samples = (samples * vol).astype(np.int32)

            if is_final and not self._tts_queue and raw_len >= 8:
                valid_samples = (raw_len // 4) * 2
                fade_frames = min(valid_samples // 2, 120)
                if fade_frames > 1:
                    ramp = np.linspace(1.0, 0.0, fade_frames, dtype=np.float32)
                    fade_start = valid_samples - fade_frames * 2
                    samples[fade_start:valid_samples:2] = (samples[fade_start:valid_samples:2] * ramp).astype(np.int32)
                    samples[fade_start + 1 : valid_samples : 2] = (
                        samples[fade_start + 1 : valid_samples : 2] * ramp
                    ).astype(np.int32)

            if is_final:
                self._dispose_track(self._active_tts)
                self._active_tts = None

            return samples

    def _read_browser_stream_samples_locked(self) -> Optional[np.ndarray]:
        if not self._browser_stream_active:
            return None
        if self._browser_stream_prebuffering:
            return None
        if not self._browser_stream_buffer:
            return None

        frame = self._browser_stream_buffer.popleft()
        if self._browser_stream_muted:
            return None

        vol = float(bot_config.get("browser_stream_volume", 1.0))
        if vol <= 0.0:
            return None

        samples = np.frombuffer(frame, dtype=np.int16).astype(np.int32)
        if vol != 1.0:
            samples = (samples * vol).astype(np.int32)
        return samples

    def read(self) -> bytes:
        with self._lock:
            has_sfx = bool(self._tracks)
            has_tts = self._active_tts is not None or bool(self._tts_queue)
            has_stream = self._browser_stream_active

            if not has_sfx and not has_tts and not has_stream:
                if self._tts_tail_silence_frames > 0:
                    self._tts_tail_silence_frames -= 1
                    return b"\x00" * FRAME_BYTES
                return b""

            mixed = np.zeros(SAMPLES_PER_FRAME, dtype=np.int32)
            surviving_tracks: List[Dict[str, Any]] = []

            for track in self._tracks:
                chunk = track["source"].read()
                if not chunk:
                    self._dispose_track(track)
                    continue

                is_final_chunk = len(chunk) < FRAME_BYTES
                if is_final_chunk:
                    chunk = chunk + (b"\x00" * (FRAME_BYTES - len(chunk)))

                samples = np.frombuffer(chunk, dtype=np.int16).astype(np.int32)
                if track["volume"] != 1.0:
                    samples = (samples * track["volume"]).astype(np.int32)

                mixed += samples

                if is_final_chunk:
                    self._dispose_track(track)
                else:
                    surviving_tracks.append(track)

            self._tracks = surviving_tracks

            tts_samples = self._read_tts_samples_locked()
            if tts_samples is not None:
                mixed += tts_samples

            stream_samples = self._read_browser_stream_samples_locked()
            if stream_samples is not None:
                mixed += stream_samples

            if (
                not surviving_tracks
                and self._active_tts is None
                and not self._tts_queue
                and not self._browser_stream_active
                and not np.any(mixed)
            ):
                if self._tts_tail_silence_frames > 0:
                    self._tts_tail_silence_frames -= 1
                    return b"\x00" * FRAME_BYTES
                return b""

            clipped = np.clip(mixed, -32768, 32767).astype(np.int16)
            return clipped.tobytes()

    def cleanup(self) -> None:
        pass


class BrowserStreamManager:
    """Tracks the active WebSocket broadcaster piping browser PCM audio into SoundboardMixer."""

    def __init__(self, target_mixer: SoundboardMixer) -> None:
        self._mixer = target_mixer
        self._lock = asyncio.Lock()
        self._active_ws: Optional[WebSocket] = None
        self._session_id: Optional[str] = None

    async def register_session(self, ws: WebSocket, source_type: str = "display") -> str:
        old_ws: Optional[WebSocket] = None
        async with self._lock:
            old_ws = self._active_ws
            session_id = uuid.uuid4().hex[:10]
            self._active_ws = ws
            self._session_id = session_id
            self._mixer.start_browser_stream(source_type=source_type)

        if old_ws is not None and old_ws is not ws:
            try:
                await old_ws.send_text(
                    json.dumps(
                        {
                            "type": "replaced",
                            "reason": "Replaced by a newer browser audio stream session.",
                        }
                    )
                )
            except Exception:
                pass
            try:
                await old_ws.close(code=1000)
            except Exception:
                pass
            bot_telemetry.emit("STREAM", "Previous browser audio session replaced by new broadcaster", "INFO")

        bot_telemetry.emit("STREAM", f"Browser audio stream started (source={source_type}, sid={session_id})", "INFO")
        return session_id

    async def unregister_session(self, session_id: str, reason: str = "disconnected") -> None:
        did_stop = False
        async with self._lock:
            if self._session_id == session_id:
                self._active_ws = None
                self._session_id = None
                self._mixer.stop_browser_stream()
                did_stop = True
        if did_stop:
            bot_telemetry.emit("STREAM", f"Browser audio stream ended ({reason}, sid={session_id})", "INFO")

    async def stop_active(self, reason: str = "stopped_by_server") -> bool:
        ws_to_close: Optional[WebSocket] = None
        old_sid: Optional[str] = None
        async with self._lock:
            ws_to_close = self._active_ws
            old_sid = self._session_id
            self._active_ws = None
            self._session_id = None
            was_active = ws_to_close is not None or self._mixer.browser_stream_snapshot().get("active", False)
            self._mixer.stop_browser_stream()

        if ws_to_close is not None:
            try:
                await ws_to_close.send_text(json.dumps({"type": "stopped", "reason": reason}))
            except Exception:
                pass
            try:
                await ws_to_close.close(code=1000)
            except Exception:
                pass
        if was_active:
            bot_telemetry.emit("STREAM", f"Browser audio stream stopped ({reason}, sid={old_sid or '-'})", "INFO")
        return was_active

    def build_status_payload(
        self,
        vc: Optional[voice_recv.VoiceRecvClient],
        error: Optional[str] = None,
    ) -> Dict[str, Any]:
        snap = self._mixer.browser_stream_snapshot()
        return {
            "type": "status",
            "vcConnected": bool(vc and vc.is_connected()),
            "channelName": vc.channel.name if (vc and vc.channel) else None,
            "error": error,
            **snap,
        }


class AudioStreamHub:
    """
    Decoupled audio + JSON control hub for optional /ws/audio-in subscribers.
    Operates independently whether zero, one, or multiple Agent clients are connected.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clients: Set[Tuple[asyncio.Queue, asyncio.Queue]] = set()
        self._pending_requests: Dict[str, asyncio.Future] = {}
        self.agent_transcription_muted: bool = False
        self.agent_characters: List[Dict[str, Any]] = []
        self.agent_active_character_id: str = ""

    def register(self) -> Tuple[asyncio.Queue, asyncio.Queue]:
        audio_q: asyncio.Queue = asyncio.Queue(maxsize=300)
        ctrl_q: asyncio.Queue = asyncio.Queue(maxsize=200)
        pair = (audio_q, ctrl_q)
        with self._lock:
            self._clients.add(pair)
        return pair

    def unregister(self, pair: Tuple[asyncio.Queue, asyncio.Queue]) -> None:
        with self._lock:
            self._clients.discard(pair)
            no_clients = len(self._clients) == 0
            if no_clients:
                self.agent_transcription_muted = False
                self.agent_characters = []
                self.agent_active_character_id = ""
                pending = list(self._pending_requests.values())
                self._pending_requests.clear()
            else:
                pending = []
        for fut in pending:
            if not fut.done():
                fut.set_result(None)

    def get_cached_characters(self) -> Tuple[List[Dict[str, Any]], str]:
        with self._lock:
            return [dict(c) for c in self.agent_characters], self.agent_active_character_id

    def has_clients(self) -> bool:
        with self._lock:
            return len(self._clients) > 0

    def push_frame(self, payload: bytes) -> None:
        loop = runtime_state.main_loop
        if loop is None:
            return
        with self._lock:
            if not self._clients:
                return
            clients = list(self._clients)

        for audio_q, _ctrl_q in clients:
            def _enqueue(target_q=audio_q):
                if target_q.full():
                    try:
                        target_q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                try:
                    target_q.put_nowait(payload)
                except asyncio.QueueFull:
                    pass

            loop.call_soon_threadsafe(_enqueue)

    def send_control(self, event_type: str, data: Dict[str, Any], req_id: Optional[str] = None) -> bool:
        loop = runtime_state.main_loop
        if loop is None:
            return False
        with self._lock:
            if not self._clients:
                return False
            clients = list(self._clients)

        envelope: Dict[str, Any] = {"type": event_type, "data": data}
        if req_id:
            envelope["reqId"] = req_id
        encoded = json.dumps(envelope)

        for _audio_q, ctrl_q in clients:
            def _enqueue_ctrl(target_q=ctrl_q, text=encoded):
                if target_q.full():
                    try:
                        target_q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                try:
                    target_q.put_nowait(text)
                except asyncio.QueueFull:
                    pass

            loop.call_soon_threadsafe(_enqueue_ctrl)
        return True

    async def request_control(
        self,
        event_type: str,
        data: Dict[str, Any],
        timeout: float = 4.0,
    ) -> Optional[Dict[str, Any]]:
        if not self.has_clients():
            return None
        loop = asyncio.get_running_loop()
        req_id = uuid.uuid4().hex[:12]
        fut: asyncio.Future = loop.create_future()
        with self._lock:
            self._pending_requests[req_id] = fut

        sent = self.send_control(event_type, data, req_id=req_id)
        if not sent:
            with self._lock:
                self._pending_requests.pop(req_id, None)
            return None

        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            return None
        finally:
            with self._lock:
                self._pending_requests.pop(req_id, None)

    def handle_client_text(self, raw_text: str) -> None:
        try:
            msg = json.loads(raw_text)
        except Exception:
            return
        if not isinstance(msg, dict):
            return

        msg_type = msg.get("type")
        if msg_type == "agent.state":
            data = msg.get("data") if isinstance(msg.get("data"), dict) else {}
            if "transcriptionMuted" in data:
                self.agent_transcription_muted = bool(data["transcriptionMuted"])
            if "activeCharacterId" in data or isinstance(data.get("characters"), list):
                with self._lock:
                    if "activeCharacterId" in data:
                        self.agent_active_character_id = str(data.get("activeCharacterId") or "")
                    if isinstance(data.get("characters"), list):
                        self.agent_characters = [
                            {
                                "id": str(c.get("id") or ""),
                                "name": str(c.get("name") or c.get("id") or ""),
                                "discordNickname": str(c.get("discordNickname") or ""),
                            }
                            for c in data["characters"]
                            if isinstance(c, dict) and c.get("id")
                        ]
            return

        if msg_type == "ack":
            if "muted" in msg:
                self.agent_transcription_muted = bool(msg["muted"])
            req_id = msg.get("reqId")
            if req_id:
                with self._lock:
                    fut = self._pending_requests.pop(str(req_id), None)
                if fut and not fut.done():
                    fut.set_result(msg)


mixer = SoundboardMixer()
browser_stream_manager = BrowserStreamManager(mixer)
audio_hub = AudioStreamHub()

__all__ = [
    "BROWSER_STREAM_PREBUFFER_FRAMES",
    "BROWSER_STREAM_MAX_FRAMES",
    "SoundboardMixer",
    "BrowserStreamManager",
    "AudioStreamHub",
    "SoundStore",
    "store",
    "mixer",
    "browser_stream_manager",
    "audio_hub",
]

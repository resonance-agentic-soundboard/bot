import asyncio
import logging
import re
import threading
import time
from collections import deque
from typing import Any, Deque, Dict, List, Optional, Set

from .extensions import bot_extensions
from .settings import DISCORD_TOKEN, bot_config, logger, runtime_state

_vc_warn_throttle_lock = threading.Lock()
_vc_warn_throttle_ts: Dict[str, float] = {}
_CLOSE_CODE_RE = re.compile(r"\b(?:code|close(?:d)?(?:\s+with)?(?:\s+code)?)\s*[:=]?\s*(\d{4})\b", re.IGNORECASE)


def sanitize_log_text(text: str) -> str:
    cleaned = str(text or "")
    for secret_key in ("discord_token", "discord_webhook_url", "reminder_webhook_url"):
        val = str(bot_config.get(secret_key, "") or "").strip()
        if val and len(val) > 8 and val in cleaned:
            cleaned = cleaned.replace(val, "[REDACTED]")
    if DISCORD_TOKEN and len(DISCORD_TOKEN) > 8 and DISCORD_TOKEN in cleaned:
        cleaned = cleaned.replace(DISCORD_TOKEN, "[REDACTED]")
    return cleaned


class BotTelemetryStore:
    """Thread-safe structured log ring buffer with async SSE fan-out for the Bot Gateway."""

    def __init__(self, max_events: int = 2000) -> None:
        self._lock = threading.Lock()
        self._events: Deque[Dict[str, Any]] = deque(maxlen=max_events)
        self._counter: int = 0
        self._subscribers: Set[asyncio.Queue] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    @staticmethod
    def _push_ring(q: asyncio.Queue, ev: Dict[str, Any]) -> None:
        if q.full():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            q.put_nowait(ev)
        except asyncio.QueueFull:
            pass

    def emit(
        self,
        category: str,
        message: str,
        level: str = "INFO",
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        lvl = level.upper()
        cat = category.upper()
        safe_message = sanitize_log_text(message)
        raw_ev: Dict[str, Any] = {
            "id": 0,
            "ts": time.time(),
            "level": lvl,
            "category": cat,
            "message": safe_message,
            "meta": meta,
        }
        filtered = bot_extensions.filter_telemetry_event(raw_ev)
        if filtered is None:
            return raw_ev

        final_lvl = str(filtered.get("level") or lvl).upper()
        final_cat = str(filtered.get("category") or cat).upper()
        final_msg = sanitize_log_text(str(filtered.get("message") or safe_message))
        final_meta = filtered.get("meta")

        with self._lock:
            self._counter += 1
            ev: Dict[str, Any] = {
                "id": self._counter,
                "ts": float(filtered.get("ts") or raw_ev["ts"]),
                "level": final_lvl,
                "category": final_cat,
                "message": final_msg,
                "meta": final_meta,
            }
            self._events.append(ev)
            subs = list(self._subscribers)

        if final_lvl == "ERROR":
            logger.error("[%s] %s", final_cat, final_msg)
        elif final_lvl == "WARN":
            logger.warning("[%s] %s", final_cat, final_msg)
        elif final_lvl == "INFO":
            logger.info("[%s] %s", final_cat, final_msg)

        if self._loop and subs:
            for q in subs:
                try:
                    self._loop.call_soon_threadsafe(self._push_ring, q, ev)
                except Exception:
                    pass
        return ev

    def recent(self, limit: int = 500) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._events)
        return items[-max(1, min(limit, 2000)):]

    def clear(self) -> None:
        with self._lock:
            self._events.clear()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=2000)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._subscribers.discard(q)


bot_telemetry = BotTelemetryStore()


def emit_vc_warn_throttled(
    key: str,
    category: str,
    message: str,
    interval: float = 10.0,
    level: str = "WARN",
) -> None:
    now = time.monotonic()
    with _vc_warn_throttle_lock:
        if (now - _vc_warn_throttle_ts.get(key, 0.0)) < interval:
            return
        _vc_warn_throttle_ts[key] = now
    bot_telemetry.emit(category, message, level)


_GATEWAY_INFO_KEYWORDS = (
    "shard",
    "gateway",
    "reconnect",
    "resume",
    "close",
    "websocket",
    "session",
    "identify",
    "ready",
    "disconnect",
    "attempt",
    "error",
    "exception",
    "fail",
    "timeout",
)


class DiscordVoiceTelemetryHandler(logging.Handler):
    """Forwards discord.py client/gateway/voice lifecycle warnings, errors, and key gateway INFO logs into bot_telemetry."""

    def emit(self, record: logging.LogRecord) -> None:
        is_gateway_logger = record.name in ("discord.client", "discord.gateway")
        if record.levelno < logging.INFO:
            return
        if record.levelno < logging.WARNING and not is_gateway_logger:
            return
        try:
            msg = self.format(record)
            if record.levelno < logging.WARNING:
                lower = msg.lower()
                if not any(kw in lower for kw in _GATEWAY_INFO_KEYWORDS):
                    return

            if record.exc_info and record.exc_info[1] is not None:
                exc_obj = record.exc_info[1]
                exc_summary = f"{type(exc_obj).__name__}: {exc_obj}"
                if exc_summary not in msg:
                    msg = f"{msg} — {exc_summary}"

            msg = sanitize_log_text(msg)
            if is_gateway_logger:
                match = _CLOSE_CODE_RE.search(msg)
                if match:
                    try:
                        runtime_state.last_close_code = int(match.group(1))
                    except ValueError:
                        pass
                if record.levelno >= logging.ERROR or "exception" in msg.lower() or "failed" in msg.lower():
                    runtime_state.last_close_reason = msg[:260]

            category = "DISCORD" if is_gateway_logger else "VC"
            lvl = (
                "ERROR"
                if record.levelno >= logging.ERROR
                else ("WARN" if record.levelno >= logging.WARNING else "INFO")
            )
            interval = 2.0 if record.levelno < logging.WARNING else 4.0
            key = f"pylog:{record.name}:{record.lineno}:{record.levelno}"
            emit_vc_warn_throttled(
                key,
                category,
                f"[{record.name}] {msg[:360]}",
                interval=interval,
                level=lvl,
            )
        except Exception:
            pass


def install_voice_logging_bridge() -> None:
    handler = DiscordVoiceTelemetryHandler()
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(message)s"))
    for log_name in (
        "discord.ext.voice_recv",
        "discord.ext.voice_recv.reader",
        "discord.ext.voice_recv.router",
        "discord.ext.voice_recv.opus",
        "discord.voice_state",
        "discord.voice_client",
        "discord.player",
        "discord.gateway",
        "discord.client",
    ):
        target_logger = logging.getLogger(log_name)
        if not any(isinstance(h, DiscordVoiceTelemetryHandler) for h in target_logger.handlers):
            target_logger.addHandler(handler)
        if target_logger.level == logging.NOTSET or target_logger.level > logging.INFO:
            target_logger.setLevel(logging.INFO)

import asyncio
import traceback
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

import discord
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

import bot_app.audio as _bot_audio
from bot_app.audio import mixer, store
from bot_app.commands import register_commands
from bot_app.dave_patch import detach_raw_udp_probe
from bot_app.discord_client import bot
from bot_app.extensions import bot_extensions
from bot_app.routes import ALL_ROUTERS
from bot_app.settings import BOT_PORT, DATA_DIR, bot_config, get_discord_token, logger, runtime_state
from bot_app.sound_store import SoundStore
from bot_app.telemetry import bot_telemetry
from bot_app.vc_listener import reattach_listening_if_lost, send_udp_pinhole_once

register_commands(bot)

_bot_task = None
_bot_ever_started = False


async def _vc_udp_keepalive_loop() -> None:
    while True:
        await asyncio.sleep(15.0)
        vc = bot.get_connected_vc()
        if vc and vc.is_connected():
            reattach_listening_if_lost(vc, "keepalive")
            send_udp_pinhole_once(vc)


def _apply_members_intent(bot_client: Any, members_intent: bool) -> None:
    if hasattr(bot_client, "set_members_intent"):
        bot_client.set_members_intent(bool(members_intent))
        return
    conn = getattr(bot_client, "_connection", None)
    priv_intents = getattr(conn, "_intents", None) if conn is not None else None
    if priv_intents is not None and hasattr(priv_intents, "members"):
        priv_intents.members = bool(members_intent)
    elif conn is not None and getattr(conn, "intents", None) is not None:
        conn.intents.members = bool(members_intent)


def _apply_message_content_intent(bot_client: Any, message_content_intent: bool) -> None:
    if hasattr(bot_client, "set_message_content_intent"):
        bot_client.set_message_content_intent(bool(message_content_intent))
        return
    conn = getattr(bot_client, "_connection", None)
    priv_intents = getattr(conn, "_intents", None) if conn is not None else None
    if priv_intents is not None and hasattr(priv_intents, "message_content"):
        priv_intents.message_content = bool(message_content_intent)
    elif conn is not None and getattr(conn, "intents", None) is not None and hasattr(conn.intents, "message_content"):
        conn.intents.message_content = bool(message_content_intent)


def _format_exception_with_origin(exc: BaseException) -> str:
    base = f"{type(exc).__name__}: {exc}"
    tb = exc.__traceback__
    if tb is None:
        return base
    try:
        frames = traceback.extract_tb(tb)
        if not frames:
            return base
        tail = " -> ".join(f"{Path(f.filename).name}:{f.lineno}({f.name})" for f in frames[-2:])
        return f"{base} [{tail}]"
    except Exception:
        return base


async def _reset_discord_client_for_restart(
    bot_client: Any,
    *,
    members_intent: bool,
    message_content_intent: Optional[bool] = None,
) -> None:
    missing_sentinel = getattr(getattr(discord, "utils", None), "MISSING", None)

    try:
        if hasattr(bot_client, "is_closed") and not bot_client.is_closed():
            await bot_client.close()
    except Exception as exc:
        logger.debug("bot.close() skipped during reset: %s", exc)

    # discord.py Client.clear() calls self._ready.clear() unconditionally;
    # if _ready is still MISSING (e.g., closed before _async_setup_hook ran),
    # initialize it first so _connection.clear() and http.clear() still execute.
    if missing_sentinel is not None and getattr(bot_client, "_ready", None) is missing_sentinel:
        bot_client._ready = asyncio.Event()

    if hasattr(bot_client, "clear"):
        try:
            bot_client.clear()
        except Exception as exc:
            logger.debug("bot.clear() skipped during reset: %s", exc)

    # Client.close() -> HTTPClient.close() closes aiohttp's ClientSession AND its
    # TCPConnector (connector_owner=True by default). HTTPClient.static_login() only
    # creates a new TCPConnector when self.connector is None, otherwise it passes the
    # closed connector to a new ClientSession and immediately fails with
    # "RuntimeError: Session is closed". Always clear stale connector/session here.
    http_client = getattr(bot_client, "http", None)
    if http_client is not None:
        session_attr = "_HTTPClient__session"
        old_session = getattr(http_client, session_attr, None)
        if old_session is not None and old_session is not missing_sentinel:
            if not getattr(old_session, "closed", True) and hasattr(old_session, "close"):
                try:
                    await old_session.close()
                except Exception:
                    pass
            try:
                setattr(http_client, session_attr, missing_sentinel)
            except Exception:
                pass

        old_connector = getattr(http_client, "connector", None)
        if old_connector is not None:
            if not getattr(old_connector, "closed", True) and hasattr(old_connector, "close"):
                try:
                    await old_connector.close()
                except Exception:
                    pass
            http_client.connector = None

    # Client.close() sets self.loop = MISSING, whereas Client.login() only runs
    # _async_setup_hook() when self.loop is _loop (_LoopSentinel). Re-bind the
    # running loop via _async_setup_hook() whenever loop was reset to MISSING.
    current_loop = getattr(bot_client, "loop", None)
    if missing_sentinel is not None and current_loop is missing_sentinel:
        hook = getattr(bot_client, "_async_setup_hook", None)
        if callable(hook):
            await hook()
        else:
            running_loop = asyncio.get_running_loop()
            bot_client.loop = running_loop
            if http_client is not None and getattr(http_client, "loop", None) is missing_sentinel:
                http_client.loop = running_loop
            conn = getattr(bot_client, "_connection", None)
            if conn is not None and getattr(conn, "loop", None) is missing_sentinel:
                conn.loop = running_loop

    _apply_members_intent(bot_client, members_intent)
    if message_content_intent is not None:
        _apply_message_content_intent(bot_client, message_content_intent)


async def _run_discord_bot(
    token: str,
    *,
    initial_members_intent: bool = True,
    initial_message_content_intent: Optional[bool] = None,
) -> None:
    global _bot_ever_started
    supports_msg_content = hasattr(bot, "message_content_intent_enabled")
    want_members = bool(initial_members_intent)
    want_msg_content = (
        bool(runtime_state.preferred_message_content_intent)
        if initial_message_content_intent is None
        else bool(initial_message_content_intent)
    )

    runtime_state.bot_error = None
    runtime_state.bot_warning = None
    runtime_state.intent_fallback_active = not want_members
    runtime_state.message_content_fallback_active = bool(supports_msg_content and not want_msg_content)
    runtime_state.gateway_phase = "connecting"
    runtime_state.reconnect_attempts = 0
    runtime_state.last_close_code = None
    runtime_state.last_close_reason = None

    _apply_members_intent(bot, want_members)
    if supports_msg_content:
        _apply_message_content_intent(bot, want_msg_content)
    _bot_ever_started = True

    try:
        await bot.start(token)
    except discord.errors.PrivilegedIntentsRequired:
        fallback_steps = []
        if supports_msg_content and want_msg_content and want_members:
            fallback_steps.append((True, False))
        if want_members or (supports_msg_content and want_msg_content):
            fallback_steps.append((False, False))
        if not fallback_steps:
            fallback_steps.append((False, False))

        last_exc: Optional[BaseException] = None
        for idx, (fb_members, fb_msg_content) in enumerate(fallback_steps):
            if fb_members and not fb_msg_content:
                warn_msg = (
                    "Message Content Intent is not enabled in the Discord Developer Portal — "
                    "falling back with @Res mentions active. Enable 'Message Content Intent' under "
                    "Bot -> Privileged Gateway Intents for 'hey res' wake phrases & channel history context."
                )
                reason_label = "Disallowed privileged intent (Message Content Intent)"
            else:
                warn_msg = (
                    "Server Members Intent is not enabled in the Discord Developer Portal — "
                    "falling back to default intents. Enable 'Server Members Intent' under "
                    "Bot -> Privileged Gateway Intents for full member lookup, then click Reconnect."
                )
                reason_label = "Disallowed privileged intent (Server Members Intent)"

            logger.warning(warn_msg)
            bot_telemetry.emit("DISCORD", warn_msg, "WARN")
            runtime_state.intent_fallback_active = not fb_members
            runtime_state.message_content_fallback_active = bool(supports_msg_content and not fb_msg_content)
            runtime_state.bot_warning = warn_msg
            runtime_state.bot_error = None
            runtime_state.gateway_phase = "fallback_retry"
            runtime_state.last_close_code = 4014
            runtime_state.last_close_reason = reason_label
            try:
                await _reset_discord_client_for_restart(
                    bot,
                    members_intent=fb_members,
                    message_content_intent=fb_msg_content if supports_msg_content else None,
                )
                await asyncio.sleep(0.5)
                await bot.start(token)
                last_exc = None
                break
            except asyncio.CancelledError:
                raise
            except discord.errors.PrivilegedIntentsRequired as next_priv_exc:
                last_exc = next_priv_exc
                if idx + 1 < len(fallback_steps):
                    continue
            except Exception as exc:
                last_exc = exc
                break

        if last_exc is not None:
            runtime_state.gateway_phase = "error"
            runtime_state.bot_error = _format_exception_with_origin(last_exc)
            logger.exception("Discord bot failed to start after intent fallback")
            bot_telemetry.emit("DISCORD", f"Discord client failed after intent fallback: {runtime_state.bot_error}", "ERROR")
    except discord.errors.LoginFailure as exc:
        runtime_state.gateway_phase = "error"
        runtime_state.bot_error = f"Invalid Discord Bot Token ({type(exc).__name__}): {exc}"
        logger.error("Discord login failed: %s", exc)
        bot_telemetry.emit("DISCORD", runtime_state.bot_error, "ERROR")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        runtime_state.gateway_phase = "error"
        runtime_state.bot_error = _format_exception_with_origin(exc)
        logger.exception("Discord bot failed to start")
        bot_telemetry.emit("DISCORD", f"Discord client failed: {runtime_state.bot_error}", "ERROR")


async def ensure_discord_client_running(
    *,
    force_restart: bool = False,
    members_intent: Optional[bool] = None,
    message_content_intent: Optional[bool] = None,
) -> bool:
    global _bot_task, _bot_ever_started
    token, _source = get_discord_token()
    if force_restart and _bot_task is not None and not _bot_task.done():
        try:
            await bot.close()
        except Exception:
            pass
        _bot_task.cancel()
        try:
            await _bot_task
        except (asyncio.CancelledError, Exception):
            pass
        _bot_task = None

    if not token:
        runtime_state.gateway_phase = "idle"
        runtime_state.bot_error = (
            "Discord Bot Token is not configured yet. Add it in Bot Gateway Setup or .env."
        )
        return False

    desired_intent = (
        runtime_state.preferred_members_intent
        if members_intent is None
        else bool(members_intent)
    )
    runtime_state.preferred_members_intent = desired_intent

    desired_msg_content = (
        runtime_state.preferred_message_content_intent
        if message_content_intent is None
        else bool(message_content_intent)
    )
    runtime_state.preferred_message_content_intent = desired_msg_content
    supports_msg_content = hasattr(bot, "message_content_intent_enabled")

    if _bot_task is None or _bot_task.done():
        is_closed = bool(hasattr(bot, "is_closed") and bot.is_closed())
        if _bot_ever_started or is_closed:
            await _reset_discord_client_for_restart(
                bot,
                members_intent=desired_intent,
                message_content_intent=desired_msg_content if supports_msg_content else None,
            )
        else:
            _apply_members_intent(bot, desired_intent)
            if supports_msg_content:
                _apply_message_content_intent(bot, desired_msg_content)
        runtime_state.bot_error = None
        _bot_ever_started = True
        _bot_task = asyncio.create_task(
            _run_discord_bot(
                token,
                initial_members_intent=desired_intent,
                initial_message_content_intent=desired_msg_content if supports_msg_content else None,
            )
        )
        return True
    return True


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _bot_task
    loop = asyncio.get_running_loop()
    runtime_state.main_loop = loop
    runtime_state.ensure_discord_started = ensure_discord_client_running
    bot_telemetry.set_loop(loop)
    cached_cnt = sum(1 for s in store.manifest.values() if s.get("cached"))
    bot_telemetry.emit(
        "SYSTEM",
        f"Resonance Bot Gateway started on :{BOT_PORT} ({cached_cnt}/{len(store.manifest)} cached sounds)",
        "INFO",
    )
    token, _source = get_discord_token()
    if not token:
        warn_msg = "DISCORD_TOKEN is not configured yet — add your Discord bot token in Bot Gateway or .env."
        runtime_state.bot_error = warn_msg
        logger.warning(warn_msg)
        bot_telemetry.emit("DISCORD", warn_msg, "WARN")
    else:
        await ensure_discord_client_running()

    keepalive_task = asyncio.create_task(_vc_udp_keepalive_loop())
    try:
        yield
    finally:
        keepalive_task.cancel()
        mixer.stop_all()
        vc = bot.get_connected_vc()
        if vc:
            try:
                setattr(vc, "_resonance_want_listening", False)
            except Exception:
                pass
            detach_raw_udp_probe(vc)
            if vc.is_listening():
                vc.stop_listening()
        try:
            await bot.close()
        except Exception:
            pass
        if _bot_task is not None:
            _bot_task.cancel()


def create_app() -> FastAPI:
    application = FastAPI(title="Resonance Discord Bot Relay", lifespan=lifespan)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    for router in ALL_ROUTERS:
        application.include_router(router)

    bot_extensions.bind_fastapi_app(
        application,
        {
            "bot": bot,
            "store_cls": SoundStore,
            "mixer_cls": getattr(_bot_audio, "SoundboardMixer", type(mixer)),
            "store": store,
            "mixer": mixer,
            "audio_hub": getattr(_bot_audio, "audio_hub", None),
            "bot_telemetry": bot_telemetry,
            "bot_config": bot_config,
            "runtime_state": runtime_state,
            "data_dir": DATA_DIR,
        },
    )

    web_dir = Path(__file__).parent / "web"
    if web_dir.exists():
        application.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")
    return application


app = create_app()

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=BOT_PORT)
import asyncio
import json
from typing import Optional

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from ..audio import audio_hub, browser_stream_manager, mixer
from ..discord_client import bot
from ..settings import API_KEY, bot_config, clamp_volume, logger
from ..telemetry import bot_telemetry
from ..vc_listener import ensure_vc_playing_mixer

router = APIRouter()


@router.websocket("/ws/audio-in")
async def ws_audio_in(websocket: WebSocket, api_key: Optional[str] = Query(default=None)):
    if API_KEY and api_key != API_KEY:
        await websocket.close(code=1008)
        return

    await websocket.accept()
    pair = audio_hub.register()
    audio_q, ctrl_q = pair
    logger.info("Resonance Agent connected to /ws/audio-in")
    bot_telemetry.emit("SYSTEM", "Agent audio & control bridge connected (/ws/audio-in)", "INFO")

    async def _writer_loop() -> None:
        audio_task = asyncio.create_task(audio_q.get())
        ctrl_task = asyncio.create_task(ctrl_q.get())
        try:
            while True:
                done, _ = await asyncio.wait(
                    {ctrl_task, audio_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if ctrl_task in done:
                    ctrl_text = ctrl_task.result()
                    ctrl_task = asyncio.create_task(ctrl_q.get())
                    await websocket.send_text(ctrl_text)
                    while not ctrl_q.empty():
                        await websocket.send_text(ctrl_q.get_nowait())
                if audio_task in done:
                    frame = audio_task.result()
                    audio_task = asyncio.create_task(audio_q.get())
                    await websocket.send_bytes(frame)
        finally:
            audio_task.cancel()
            ctrl_task.cancel()

    async def _reader_loop() -> None:
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            text = msg.get("text")
            if text:
                audio_hub.handle_client_text(text)

    writer = asyncio.create_task(_writer_loop())
    reader = asyncio.create_task(_reader_loop())
    try:
        done, pending = await asyncio.wait(
            {writer, reader},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for t in pending:
            t.cancel()
        for t in done:
            exc = t.exception()
            if exc and not isinstance(exc, (WebSocketDisconnect, asyncio.CancelledError)):
                raise exc
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.debug("Audio WS closed: %s", exc)
    finally:
        writer.cancel()
        reader.cancel()
        audio_hub.unregister(pair)
        logger.info("Resonance Agent disconnected from /ws/audio-in")
        bot_telemetry.emit("SYSTEM", "Agent audio & control bridge disconnected (/ws/audio-in)", "WARN")


async def _handle_browser_audio_ws(websocket: WebSocket) -> None:
    await websocket.accept()
    vc = bot.get_connected_vc()
    if not vc or not vc.is_connected():
        await websocket.send_text(
            json.dumps(
                browser_stream_manager.build_status_payload(
                    None,
                    error="Bot is not in a voice channel. Use /join in Discord first.",
                )
            )
        )
        await websocket.close(code=1000)
        return

    session_id = await browser_stream_manager.register_session(websocket, source_type="display")
    ensure_vc_playing_mixer(vc, "STREAM")

    try:
        await websocket.send_text(json.dumps(browser_stream_manager.build_status_payload(vc)))
    except Exception:
        await browser_stream_manager.unregister_session(session_id, "send_init_failed")
        return

    stop_reason = "disconnected"

    async def _status_reporter() -> None:
        nonlocal stop_reason
        while True:
            await asyncio.sleep(0.35)
            cur_vc = bot.get_connected_vc()
            if not cur_vc or not cur_vc.is_connected():
                stop_reason = "vc_disconnected"
                try:
                    await websocket.send_text(
                        json.dumps(
                            {
                                "type": "stopped",
                                "reason": "vc_disconnected",
                                "error": "Bot left the Discord voice channel.",
                            }
                        )
                    )
                except Exception:
                    pass
                try:
                    await websocket.close(code=1000)
                except Exception:
                    pass
                break
            await websocket.send_text(json.dumps(browser_stream_manager.build_status_payload(cur_vc)))

    reporter = asyncio.create_task(_status_reporter())
    try:
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            pcm_bytes = msg.get("bytes")
            if pcm_bytes:
                cur_vc = bot.get_connected_vc()
                if not cur_vc or not cur_vc.is_connected():
                    stop_reason = "vc_disconnected"
                    break
                mixer.push_browser_audio_bytes(pcm_bytes)
                ensure_vc_playing_mixer(cur_vc, "STREAM")
                continue

            text = msg.get("text")
            if text:
                try:
                    ctrl = json.loads(text)
                except Exception:
                    continue
                if not isinstance(ctrl, dict):
                    continue
                cmd_type = str(ctrl.get("type") or "").strip().lower()
                if cmd_type == "hello":
                    src = str(ctrl.get("sourceType") or "display").strip() or "display"
                    device_label = str(ctrl.get("deviceLabel") or "").strip()
                    mixer.set_browser_stream_source(src)
                    if device_label:
                        bot_telemetry.emit("STREAM", f"Browser stream source active: {src} ({device_label})", "INFO")
                    await websocket.send_text(
                        json.dumps(browser_stream_manager.build_status_payload(bot.get_connected_vc()))
                    )
                elif cmd_type == "mute":
                    muted = bool(ctrl.get("muted"))
                    mixer.set_browser_stream_muted(muted)
                    bot_telemetry.emit("STREAM", f"Browser audio stream {'muted' if muted else 'unmuted'}", "INFO")
                    await websocket.send_text(
                        json.dumps(browser_stream_manager.build_status_payload(bot.get_connected_vc()))
                    )
                elif cmd_type == "volume":
                    vol = clamp_volume(ctrl.get("volume", 1.0))
                    bot_config.update({"browser_stream_volume": vol})
                    await websocket.send_text(
                        json.dumps(browser_stream_manager.build_status_payload(bot.get_connected_vc()))
                    )
                elif cmd_type == "ping":
                    await websocket.send_text(
                        json.dumps(
                            {
                                **browser_stream_manager.build_status_payload(bot.get_connected_vc()),
                                "type": "pong",
                            }
                        )
                    )
                elif cmd_type == "stop":
                    stop_reason = "stopped_by_client"
                    break
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.debug("Browser audio WS closed: %s", exc)
    finally:
        reporter.cancel()
        await browser_stream_manager.unregister_session(session_id, reason=stop_reason)


@router.websocket("/ws/browser-audio")
async def ws_browser_audio(websocket: WebSocket):
    await _handle_browser_audio_ws(websocket)


@router.websocket("/api/ws/browser-audio")
async def ws_browser_audio_api_alias(websocket: WebSocket):
    await _handle_browser_audio_ws(websocket)

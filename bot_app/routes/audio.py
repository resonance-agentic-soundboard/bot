import asyncio
import uuid
from typing import Optional

from fastapi import APIRouter, Header, HTTPException

from ..audio import browser_stream_manager, mixer, store
from ..discord_client import bot
from ..schemas import (
    CacheSoundRequest,
    PlayRequest,
    SyncLibraryRequest,
    TTSStreamRequest,
)
from ..settings import (
    TTS_TMP_DIR,
    bot_config,
    clamp_volume,
    decode_audio_data_uri,
)
from ..soundboard_panel import soundboard_panel_manager
from ..telemetry import bot_telemetry
from ..vc_listener import ensure_vc_playing_mixer
from .deps import verify_api_key

router = APIRouter()


@router.get("/api/manifest")
async def get_manifest(x_api_key: Optional[str] = Header(default=None)):
    verify_api_key(x_api_key)
    return {"sounds": list(store.manifest.values())}


@router.post("/api/play")
async def play_sound(
    req: PlayRequest, x_api_key: Optional[str] = Header(default=None)
):
    verify_api_key(x_api_key)

    vc = bot.get_connected_vc()
    if not vc:
        bot_telemetry.emit("SFX", f"Rejected play '{req.soundId}' — not in a voice channel", "WARN")
        raise HTTPException(
            status_code=409,
            detail="Bot is not in a voice channel. Use /join in Discord first.",
        )

    cached_file = store.resolve_cached_file(req.soundId)
    if not cached_file or not cached_file.exists():
        bot_telemetry.emit("SFX", f"Cache miss for '{req.soundId}' (HTTP 404)", "WARN")
        raise HTTPException(status_code=404, detail="Sound not found in bot cache")

    manifest_entry = store.manifest.get(req.soundId, {})
    manifest_vol = float(manifest_entry.get("volume", 1.0)) if isinstance(manifest_entry, dict) else 1.0
    sfx_master = float(bot_config.get("default_sfx_volume", 1.0))

    base_vol = req.volume if req.volume is not None else manifest_vol
    effective_vol = clamp_volume(float(base_vol) * sfx_master)

    mixer.add_track(
        filepath=cached_file,
        sound_id=req.soundId,
        volume=effective_vol,
        stack_mode=req.stackMode,
    )

    ensure_vc_playing_mixer(vc, "SFX")

    title = (manifest_entry.get("title") if isinstance(manifest_entry, dict) else None) or req.title or req.soundId
    mode_label = "STACK" if req.stackMode else "CUT"
    bot_telemetry.emit(
        "SFX",
        f"Playing \"{title}\" ({req.soundId}, vol={int(round(effective_vol * 100))}%, mode={mode_label})",
        "INFO",
    )

    return {
        "status": "playing",
        "soundId": req.soundId,
        "stackMode": req.stackMode,
        "activeStreams": mixer.active_count(),
    }


@router.post("/api/stop")
async def stop_all_sounds(x_api_key: Optional[str] = Header(default=None)):
    verify_api_key(x_api_key)
    await browser_stream_manager.stop_active("panic_stop")
    mixer.stop_all()
    bot_telemetry.emit("SFX", "Stopped all active playback", "INFO")
    return {"status": "stopped"}


@router.post("/api/browser-audio/stop")
async def stop_browser_audio_stream():
    was_active = await browser_stream_manager.stop_active("api_stop")
    return {"status": "stopped" if was_active else "idle"}


@router.post("/api/tts/stream")
async def stream_tts_chunk(
    req: TTSStreamRequest, x_api_key: Optional[str] = Header(default=None)
):
    verify_api_key(x_api_key)

    vc = bot.get_connected_vc()
    if not vc:
        bot_telemetry.emit("TTS", "Rejected TTS audio chunk — not in a voice channel", "WARN")
        raise HTTPException(
            status_code=409,
            detail="Bot is not in a voice channel. Use /join in Discord first.",
        )

    raw_bytes, ext = decode_audio_data_uri(req.audioData, default_ext="wav")
    TTS_TMP_DIR.mkdir(parents=True, exist_ok=True)
    tmp_path = TTS_TMP_DIR / f"tts_{uuid.uuid4().hex}.{ext}"
    tmp_path.write_bytes(raw_bytes)

    tts_master = float(bot_config.get("default_tts_volume", 1.0))
    caller_vol = float(req.volume) if req.volume is not None else 1.0
    effective_vol = clamp_volume(caller_vol * tts_master)

    queued = mixer.enqueue_tts(
        filepath=tmp_path,
        volume=effective_vol,
        cleanup_path=tmp_path,
    )

    ensure_vc_playing_mixer(vc, "TTS")

    bot_telemetry.emit(
        "TTS",
        f"Queued TTS chunk ({len(raw_bytes) / 1024:.1f} KB .{ext}, vol={int(round(effective_vol * 100))}%, queue={queued})",
        "INFO",
    )

    return {"status": "queued", "queuedChunks": queued}


@router.post("/api/tts/interrupt")
async def interrupt_tts(x_api_key: Optional[str] = Header(default=None)):
    verify_api_key(x_api_key)
    mixer.stop_tts()
    bot_telemetry.emit("TTS", "TTS playback interrupted & queue cleared", "WARN")
    return {"status": "interrupted"}


@router.post("/api/sounds/cache")
async def cache_single_sound(
    req: CacheSoundRequest, x_api_key: Optional[str] = Header(default=None)
):
    verify_api_key(x_api_key)
    saved_path = store.save_sound(
        sound_id=req.soundId,
        title=req.title,
        category=req.category or "General",
        tags=req.tags,
        profiles=req.profiles,
        desc=req.desc or "",
        audio_data=req.audioData,
        source_url=req.sourceUrl,
        source_time=req.sourceTime,
        volume=req.volume if req.volume is not None else 1.0,
    )
    bot_telemetry.emit("CACHE", f"Cached \"{req.title}\" ({req.soundId})", "INFO")
    asyncio.create_task(soundboard_panel_manager.refresh_live_panel(reason="sound_cached"))
    return {
        "status": "cached",
        "soundId": req.soundId,
        "hasAudio": saved_path is not None and saved_path.exists(),
    }


@router.post("/api/sounds/sync")
async def sync_library(
    req: SyncLibraryRequest, x_api_key: Optional[str] = Header(default=None)
):
    verify_api_key(x_api_key)
    if req.profiles is not None or req.activeProfileId is not None or req.activeProfileName is not None:
        soundboard_panel_manager.sync_profile_state(
            profiles=req.profiles,
            active_profile_id=req.activeProfileId,
            active_profile_name=req.activeProfileName,
        )
    synced = 0
    for item in req.sounds:
        store.save_sound(
            sound_id=item.soundId,
            title=item.title,
            category=item.category or "General",
            tags=item.tags,
            profiles=item.profiles,
            desc=item.desc or "",
            audio_data=item.audioData,
            source_url=item.sourceUrl,
            source_time=item.sourceTime,
            volume=item.volume if item.volume is not None else 1.0,
        )
        synced += 1
    bot_telemetry.emit("CACHE", f"Synced soundboard library ({synced} sounds)", "INFO")
    asyncio.create_task(soundboard_panel_manager.refresh_live_panel(reason="library_sync"))
    return {"status": "synced", "count": synced}


@router.delete("/api/sounds/{sound_id}")
async def delete_cached_sound(
    sound_id: str, x_api_key: Optional[str] = Header(default=None)
):
    verify_api_key(x_api_key)
    deleted = store.delete_sound(sound_id)
    if deleted:
        bot_telemetry.emit("CACHE", f"Removed cached sound '{sound_id}'", "INFO")
        asyncio.create_task(soundboard_panel_manager.refresh_live_panel(reason="sound_deleted"))
    return {"status": "deleted" if deleted else "not_found", "soundId": sound_id}

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from .settings import (
    CACHE_DIR,
    MANIFEST_PATH,
    clamp_volume,
    decode_audio_data_uri,
    logger,
)


class SoundStore:
    def __init__(self, cache_dir: Path, manifest_path: Path) -> None:
        self.cache_dir = cache_dir
        self.manifest_path = manifest_path
        self.manifest: Dict[str, Dict[str, Any]] = self._load_manifest()

    def _load_manifest(self) -> Dict[str, Dict[str, Any]]:
        if self.manifest_path.exists():
            try:
                return json.loads(self.manifest_path.read_text(encoding="utf-8"))
            except Exception as exc:
                logger.warning("Failed to read manifest.json, starting fresh: %s", exc)
        return {}

    def _save_manifest(self) -> None:
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        self.manifest_path.write_text(
            json.dumps(self.manifest, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    @staticmethod
    def _sanitize_id(sound_id: str) -> str:
        safe = re.sub(r"[^a-zA-Z0-9_-]", "_", sound_id)
        if not safe:
            raise ValueError("Invalid soundId")
        return safe

    def resolve_cached_file(self, sound_id: str) -> Optional[Path]:
        safe_id = self._sanitize_id(sound_id)
        matches = list(self.cache_dir.glob(f"{safe_id}.*"))
        return matches[0] if matches else None

    def delete_sound(self, sound_id: str) -> bool:
        existed = sound_id in self.manifest
        self.manifest.pop(sound_id, None)
        try:
            cached = self.resolve_cached_file(sound_id)
            if cached and cached.exists():
                cached.unlink()
                existed = True
        except Exception:
            pass
        self._save_manifest()
        return existed

    def save_sound(
        self,
        sound_id: str,
        title: str,
        category: str = "General",
        tags: Optional[List[str]] = None,
        profiles: Optional[List[str]] = None,
        desc: str = "",
        audio_data: Optional[str] = None,
        source_url: Optional[str] = None,
        source_time: Optional[str] = None,
        volume: float = 1.0,
    ) -> Optional[Path]:
        safe_id = self._sanitize_id(sound_id)
        saved_path = self.resolve_cached_file(safe_id)

        if audio_data:
            raw_bytes, ext = decode_audio_data_uri(audio_data, default_ext="audio")

            if saved_path and saved_path.exists():
                saved_path.unlink()

            self.cache_dir.mkdir(parents=True, exist_ok=True)
            saved_path = self.cache_dir / f"{safe_id}.{ext}"
            saved_path.write_bytes(raw_bytes)

        self.manifest[sound_id] = {
            "soundId": sound_id,
            "title": title,
            "category": category,
            "tags": tags or [],
            "profiles": profiles or ["*"],
            "desc": desc,
            "sourceUrl": source_url,
            "sourceTime": source_time,
            "volume": clamp_volume(volume),
            "cached": saved_path is not None and saved_path.exists(),
        }
        self._save_manifest()
        return saved_path


store = SoundStore(CACHE_DIR, MANIFEST_PATH)

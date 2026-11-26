import importlib
import importlib.util
import logging
import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger("resonance-bot.extensions")

_TRUE_VALUES = {"1", "true", "yes", "on"}


def is_hosted_mode() -> bool:
    return os.getenv("RESONANCE_HOSTED_MODE", "").strip().lower() in _TRUE_VALUES


class BotExtensionHost:
    """
    Lightweight, zero-overhead hook registry for optional private server modules.
    When no extension module is configured or installed, Resonance runs in
    standard single-owner MIT open-source mode with zero behavioral change.
    """

    def __init__(self) -> None:
        self._loaded: bool = False
        self._module_name: str = ""
        self._plugin: Any = None
        self._telemetry_filter: Optional[Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]] = None
        self._discord_event_handler: Optional[Callable[[str, Any], Any]] = None
        self._entitlement_checker: Optional[Callable[[Optional[str], str], bool]] = None

    def is_loaded(self) -> bool:
        return self._loaded

    def module_name(self) -> str:
        return self._module_name

    def _resolve_module(self) -> Optional[Any]:
        spec_name = os.getenv("RESONANCE_SERVER_MODULE", "").strip()
        module_dir = os.getenv("RESONANCE_SERVER_MODULE_DIR", "").strip()

        if not spec_name and not module_dir:
            return None

        if module_dir:
            resolved_dir = str(Path(module_dir).expanduser().resolve())
            if resolved_dir not in sys.path:
                sys.path.insert(0, resolved_dir)
            if not spec_name:
                spec_name = "server_manager.plugin"

        try:
            return importlib.import_module(spec_name)
        except Exception as exc:
            logger.error("Failed to load bot extension '%s': %s", spec_name, exc)
            return None

    def bind_fastapi_app(self, app: Any, context: Dict[str, Any]) -> bool:
        if self._loaded:
            return True
        mod = self._resolve_module()
        if mod is None:
            return False

        registrar = getattr(mod, "register_bot_extension", None)
        if not callable(registrar):
            logger.warning("Extension module '%s' does not define register_bot_extension()", mod)
            return False

        try:
            hooks = registrar(app=app, **context) or {}
            self._plugin = mod
            self._module_name = getattr(mod, "__name__", "server_manager")
            self._telemetry_filter = hooks.get("telemetry_filter")
            self._discord_event_handler = hooks.get("discord_event_handler")
            self._entitlement_checker = hooks.get("entitlement_checker")
            self._loaded = True
            logger.info("Loaded Resonance Bot server extension: %s", self._module_name)
            return True
        except Exception as exc:
            logger.exception("Error initializing bot extension '%s': %s", mod, exc)
            return False

    def filter_telemetry_event(self, event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if callable(self._telemetry_filter):
            try:
                return self._telemetry_filter(event)
            except Exception:
                return event
        return event

    async def dispatch_discord_event(self, event_name: str, payload: Any) -> None:
        if not callable(self._discord_event_handler):
            return
        try:
            result = self._discord_event_handler(event_name, payload)
            if hasattr(result, "__await__"):
                await result
        except Exception as exc:
            logger.debug("Extension discord_event_handler error (%s): %s", event_name, exc)

    def check_entitlement(self, guild_id: Optional[str], feature: str = "soundboard") -> bool:
        if callable(self._entitlement_checker):
            try:
                return bool(self._entitlement_checker(guild_id, feature))
            except Exception:
                return False
        return True


bot_extensions = BotExtensionHost()

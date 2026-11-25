from .audio import router as audio_router
from .config import router as config_router
from .guilds import router as guilds_router
from .health import router as health_router
from .soundboard import router as soundboard_router
from .voice import router as voice_router
from .ws import router as ws_router

ALL_ROUTERS = (
    ws_router,
    health_router,
    audio_router,
    soundboard_router,
    guilds_router,
    voice_router,
    config_router,
)

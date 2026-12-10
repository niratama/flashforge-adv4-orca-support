"""Main entrypoint starting FastAPI (HTTP :8000), TCP :8899, and camera HTTP :8080 proxies together."""

from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from typing import AsyncIterator

from fastapi import FastAPI
import uvicorn

from proxy.config import Settings, settings as default_settings
from proxy.core.camera import CameraStreamManager, camera_manager as default_camera
from proxy.core.history import (
    BackgroundMonitor,
    SnapshotManager,
    TemperatureHistory,
    build_history_services,
)
from proxy.core.session import PrinterSession, session_manager as default_session
from proxy.servers.camera_proxy import start_camera_proxy
from proxy.servers.rest_api import create_api_router
from proxy.servers.tcp_proxy import start_tcp_proxy

class _StatusPollingAccessFilter(logging.Filter):
    """Suppress noisy uvicorn access logs for successful GET /api/v1/status polls."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return not ('"GET /api/v1/status' in msg and '" 200' in msg)


def configure_logging(debug_logging: bool = False) -> None:
    level = logging.DEBUG if debug_logging else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        force=True,
    )
    access_logger = logging.getLogger("uvicorn.access")
    access_logger.filters = [
        f for f in access_logger.filters if not isinstance(f, _StatusPollingAccessFilter)
    ]
    if not debug_logging:
        access_logger.addFilter(_StatusPollingAccessFilter())


configure_logging(default_settings.debug_logging)
logger = logging.getLogger("adventurer4.main")


def create_app(
    cfg: Settings = default_settings,
    session: PrinterSession = default_session,
    camera: CameraStreamManager = default_camera,
    *,
    enable_tcp_proxy: bool = True,
    enable_camera: bool = True,
    enable_camera_proxy: bool | None = None,
    enable_monitor: bool = True,
    temp_history: TemperatureHistory | None = None,
    snapshot_manager: SnapshotManager | None = None,
) -> FastAPI:
    camera_proxy_enabled = (
        cfg.enable_camera_proxy if enable_camera_proxy is None else enable_camera_proxy
    )
    if temp_history is None or snapshot_manager is None:
        default_hist, default_snap = build_history_services(cfg)
        temp_history = temp_history or default_hist
        snapshot_manager = snapshot_manager or default_snap
    monitor = BackgroundMonitor(
        session=session,
        camera=camera,
        temp_history=temp_history,
        snapshot_manager=snapshot_manager,
    )

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        configure_logging(cfg.debug_logging)
        if enable_camera:
            camera.start()
        if enable_monitor:
            monitor.start()
        if enable_tcp_proxy:
            fastapi_app.state.tcp_server = await start_tcp_proxy(cfg=cfg, session=session)
        if camera_proxy_enabled:
            fastapi_app.state.camera_server = await start_camera_proxy(cfg=cfg, camera=camera)
        try:
            yield
        finally:
            if enable_monitor:
                await monitor.stop()
            if enable_camera:
                camera.stop()
            camera_server = getattr(fastapi_app.state, "camera_server", None)
            if camera_server is not None:
                camera_server.close()
                await camera_server.wait_closed()
            tcp_server = getattr(fastapi_app.state, "tcp_server", None)
            if tcp_server is not None:
                tcp_server.close()
                await tcp_server.wait_closed()
            await session.close()

    fastapi_app = FastAPI(
        title="Adventurer 4 Bridge Gateway",
        version="0.4.1",
        lifespan=lifespan,
    )
    fastapi_app.state.temp_history = temp_history
    fastapi_app.state.snapshot_manager = snapshot_manager
    fastapi_app.state.monitor = monitor
    fastapi_app.include_router(
        create_api_router(
            session=session,
            camera=camera,
            cfg=cfg,
            temp_history=temp_history,
            snapshot_manager=snapshot_manager,
        )
    )
    return fastapi_app


app = create_app()

if __name__ == "__main__":
    configure_logging(default_settings.debug_logging)
    uvicorn.run(
        "proxy.main:app",
        host="0.0.0.0",
        port=default_settings.proxy_http_port,
        log_level="debug" if default_settings.debug_logging else "info",
    )

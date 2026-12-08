"""Single-connection MJPEG camera aggregator and fan-out relay."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, AsyncGenerator

from proxy.config import Settings, settings as default_settings

logger = logging.getLogger("adventurer4.camera")


class CameraStreamManager:
    def __init__(self, cfg: Settings | None = None) -> None:
        self._cfg = cfg or default_settings
        self._latest_jpeg: bytes | None = None
        self._latest_frame_at: float = 0.0
        self._running: bool = False
        self._worker_task: asyncio.Task[None] | None = None
        self._upstream_connected: bool = False
        self._active_clients: int = 0
        self._auto_snapshot_active: bool = False
        self._last_error: str | None = None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._worker_task = asyncio.create_task(self._capture_loop())

    def stop(self) -> None:
        self._running = False
        self._upstream_connected = False
        if self._worker_task and not self._worker_task.done():
            self._worker_task.cancel()

    def set_auto_snapshot_active(self, active: bool) -> None:
        self._auto_snapshot_active = bool(active)

    def request_reconnect(self) -> None:
        """Force the upstream MJPEG reader to drop and reconnect immediately."""
        if not self._running:
            return
        if self._worker_task and not self._worker_task.done():
            self._worker_task.cancel()
        self._worker_task = asyncio.create_task(self._capture_loop())

    def get_status(self) -> dict[str, Any]:
        """Return current upstream/client relay status for UI visualization."""
        age = (
            round(max(0.0, time.time() - self._latest_frame_at), 1)
            if self._latest_frame_at > 0
            else None
        )
        return {
            "upstream_connected": self._upstream_connected,
            "active_clients": self._active_clients,
            "auto_snapshot_active": self._auto_snapshot_active,
            "has_frame": self._latest_jpeg is not None,
            "last_frame_age_seconds": age,
            "last_error": self._last_error,
        }

    async def _capture_loop(self) -> None:
        import httpx

        backoff = 1.0
        while self._running:
            try:
                logger.info("Connecting to MJPEG stream: %s", self._cfg.printer_cam_url)
                async with httpx.AsyncClient(timeout=None) as client:
                    async with client.stream("GET", self._cfg.printer_cam_url) as response:
                        if response.status_code != 200:
                            raise RuntimeError(f"Camera returned HTTP {response.status_code}")

                        self._upstream_connected = True
                        self._last_error = None
                        buffer = bytearray()
                        backoff = 1.0
                        async for chunk in response.aiter_bytes():
                            if not self._running:
                                break
                            buffer.extend(chunk)
                            while True:
                                soi = buffer.find(b"\xff\xd8")
                                if soi == -1:
                                    if len(buffer) > 4:
                                        del buffer[:-2]
                                    break
                                if soi > 0:
                                    del buffer[:soi]
                                eoi = buffer.find(b"\xff\xd9", 2)
                                if eoi == -1:
                                    if len(buffer) > 4 * 1024 * 1024:
                                        buffer.clear()
                                    break
                                self._latest_jpeg = bytes(buffer[: eoi + 2])
                                self._latest_frame_at = time.time()
                                self._last_error = None
                                del buffer[: eoi + 2]
            except asyncio.CancelledError:
                if asyncio.current_task() is self._worker_task:
                    self._upstream_connected = False
                break
            except Exception as exc:
                if asyncio.current_task() is self._worker_task:
                    self._upstream_connected = False
                    self._last_error = str(exc)
                logger.warning("Camera stream disconnected: %s. Retrying in %.1fs...", exc, backoff)
                try:
                    await asyncio.sleep(backoff)
                except asyncio.CancelledError:
                    break
                backoff = min(backoff * 2.0, 30.0)
            else:
                if asyncio.current_task() is self._worker_task:
                    self._upstream_connected = False
                if self._running:
                    try:
                        await asyncio.sleep(1.5)
                    except asyncio.CancelledError:
                        break

    def get_latest_frame(self) -> bytes | None:
        return self._latest_jpeg

    async def stream_generator(self) -> AsyncGenerator[bytes, None]:
        self._active_clients += 1
        try:
            while self._running:
                frame = self._latest_jpeg
                if frame:
                    yield (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        + f"Content-Length: {len(frame)}\r\n\r\n".encode("ascii")
                        + frame
                        + b"\r\n"
                    )
                await asyncio.sleep(0.066)
        finally:
            self._active_clients = max(0, self._active_clients - 1)


camera_manager = CameraStreamManager()

"""Single-connection MJPEG camera aggregator and fan-out relay."""

from __future__ import annotations

import asyncio
import logging
from typing import AsyncGenerator

from proxy.config import Settings, settings as default_settings

logger = logging.getLogger("adventurer4.camera")


class CameraStreamManager:
    def __init__(self, cfg: Settings | None = None) -> None:
        self._cfg = cfg or default_settings
        self._latest_jpeg: bytes | None = None
        self._running: bool = False
        self._worker_task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._worker_task = asyncio.create_task(self._capture_loop())

    def stop(self) -> None:
        self._running = False
        if self._worker_task and not self._worker_task.done():
            self._worker_task.cancel()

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
                                del buffer[: eoi + 2]
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Camera stream disconnected: %s. Retrying in %.1fs...", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)

    def get_latest_frame(self) -> bytes | None:
        return self._latest_jpeg

    async def stream_generator(self) -> AsyncGenerator[bytes, None]:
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


camera_manager = CameraStreamManager()

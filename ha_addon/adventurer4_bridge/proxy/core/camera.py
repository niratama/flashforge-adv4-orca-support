"""Single-connection MJPEG camera aggregator and fan-out relay."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, AsyncGenerator

from proxy.config import Settings, settings as default_settings

logger = logging.getLogger("adventurer4.camera")


class CameraStreamManager:
    def __init__(
        self,
        cfg: Settings | None = None,
        *,
        connect_timeout: float = 5.0,
        read_timeout: float = 10.0,
        frame_stall_timeout: float = 15.0,
    ) -> None:
        self._cfg = cfg or default_settings
        self._connect_timeout = max(1.0, float(connect_timeout))
        self._read_timeout = max(1.0, float(read_timeout))
        self._frame_stall_timeout = max(self._read_timeout, float(frame_stall_timeout))
        self._latest_jpeg: bytes | None = None
        self._latest_frame_at: float = 0.0
        self._frame_seq: int = 0
        self._frame_event: asyncio.Event | None = None
        self._running: bool = False
        self._worker_task: asyncio.Task[None] | None = None
        self._upstream_connected: bool = False
        self._active_clients: int = 0
        self._auto_snapshot_active: bool = False
        self._last_error: str | None = None

    def _notify_frame(self) -> None:
        event = self._frame_event
        if event is not None:
            event.set()
            self._frame_event = asyncio.Event()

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
        self._notify_frame()

    def set_auto_snapshot_active(self, active: bool) -> None:
        self._auto_snapshot_active = bool(active)

    def request_reconnect(self) -> None:
        """Force the upstream MJPEG reader to drop and reconnect immediately."""
        if not self._running:
            return
        self._upstream_connected = False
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
        timeout = httpx.Timeout(
            connect=self._connect_timeout,
            read=self._read_timeout,
            write=5.0,
            pool=5.0,
        )
        while self._running:
            try:
                logger.info("Connecting to MJPEG stream: %s", self._cfg.printer_cam_url)
                async with httpx.AsyncClient(timeout=timeout) as client:
                    async with client.stream("GET", self._cfg.printer_cam_url) as response:
                        if response.status_code != 200:
                            raise RuntimeError(f"Camera returned HTTP {response.status_code}")

                        self._upstream_connected = True
                        self._last_error = None
                        buffer = bytearray()
                        backoff = 1.0
                        last_frame_mono = time.monotonic()
                        chunk_iter = response.aiter_bytes()
                        while self._running:
                            try:
                                chunk = await asyncio.wait_for(
                                    chunk_iter.__anext__(),
                                    timeout=self._read_timeout,
                                )
                            except StopAsyncIteration:
                                break
                            except asyncio.TimeoutError as exc:
                                raise TimeoutError(
                                    f"Camera stream read timed out after {self._read_timeout:.1f}s"
                                ) from exc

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
                                self._frame_seq += 1
                                self._last_error = None
                                last_frame_mono = time.monotonic()
                                del buffer[: eoi + 2]
                                self._notify_frame()

                            if (time.monotonic() - last_frame_mono) > self._frame_stall_timeout:
                                raise TimeoutError(
                                    f"Camera frame stalled for >{self._frame_stall_timeout:.1f}s"
                                )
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
        last_sent_seq = 0
        try:
            # Send the latest frame immediately if one is already available and fresh.
            if self._latest_jpeg and (
                self._latest_frame_at <= 0
                or (time.time() - self._latest_frame_at) <= self._frame_stall_timeout
            ):
                frame = self._latest_jpeg
                last_sent_seq = self._frame_seq
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    + f"Content-Length: {len(frame)}\r\n\r\n".encode("ascii")
                    + frame
                    + b"\r\n"
                )

            while self._running:
                if self._frame_seq == last_sent_seq:
                    if self._frame_event is None:
                        self._frame_event = asyncio.Event()
                    event = self._frame_event
                    try:
                        await asyncio.wait_for(event.wait(), timeout=2.0)
                    except asyncio.TimeoutError:
                        continue
                if not self._running:
                    break
                if self._frame_seq != last_sent_seq and self._latest_jpeg:
                    frame = self._latest_jpeg
                    last_sent_seq = self._frame_seq
                    yield (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        + f"Content-Length: {len(frame)}\r\n\r\n".encode("ascii")
                        + frame
                        + b"\r\n"
                    )
        finally:
            self._active_clients = max(0, self._active_clients - 1)


camera_manager = CameraStreamManager()

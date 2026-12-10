"""mjpg-streamer compatible HTTP :8080 camera proxy for Home Assistant integrations.

Exposes the single upstream camera stream managed by ``CameraStreamManager`` on
port 8080 (e.g. ``/?action=stream`` and ``/?action=snapshot``) so integrations
such as ``joseffallman/hass_flashforge`` that expect a Flashforge printer's
built-in port 8080 camera endpoint can consume the shared stream without
competing for the printer's single-connection camera slot.
"""

from __future__ import annotations

import asyncio
import logging
from urllib.parse import parse_qs, urlsplit

from proxy.config import Settings, settings as default_settings
from proxy.core.camera import CameraStreamManager, camera_manager as default_camera

logger = logging.getLogger("adventurer4.camera_proxy")

_MAX_REQUEST_LINE_BYTES = 8192
_MAX_HEADER_LINES = 64
_HEADER_READ_TIMEOUT = 10.0
_WRITE_DRAIN_TIMEOUT = 10.0

_STREAM_PATHS = {"/", "/stream", "/mjpeg", "/api/v1/stream"}
_SNAPSHOT_PATHS = {"/snapshot", "/api/v1/snapshot"}


async def _send_response(
    writer: asyncio.StreamWriter,
    status: str,
    headers: list[tuple[str, str]],
    body: bytes = b"",
    *,
    head_only: bool = False,
) -> None:
    lines = [f"HTTP/1.1 {status}"]
    for key, value in headers:
        lines.append(f"{key}: {value}")
    raw = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
    writer.write(raw)
    if body and not head_only:
        writer.write(body)
    await asyncio.wait_for(writer.drain(), timeout=_WRITE_DRAIN_TIMEOUT)


def _resolve_endpoint(target: str) -> str | None:
    """Map request target to 'stream', 'snapshot', or None (404)."""
    parsed = urlsplit(target)
    path = parsed.path or "/"
    query = parse_qs(parsed.query, keep_blank_values=True)
    action_values = query.get("action")
    action = action_values[0].strip().lower() if action_values else ""

    if action:
        if action == "stream" and path in _STREAM_PATHS:
            return "stream"
        if action == "snapshot" and path in (_STREAM_PATHS | _SNAPSHOT_PATHS):
            return "snapshot"
        return None

    if path in _SNAPSHOT_PATHS:
        return "snapshot"
    if path in _STREAM_PATHS:
        return "stream"
    return None


async def handle_camera_client(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    camera: CameraStreamManager = default_camera,
) -> None:
    addr = writer.get_extra_info("peername")
    try:
        try:
            request_line = await asyncio.wait_for(
                reader.readline(), timeout=_HEADER_READ_TIMEOUT
            )
        except asyncio.TimeoutError:
            return

        if not request_line:
            return
        if len(request_line) > _MAX_REQUEST_LINE_BYTES:
            await _send_response(
                writer,
                "414 URI Too Long",
                [("Content-Type", "text/plain"), ("Content-Length", "12"), ("Connection", "close")],
                b"URI Too Long",
            )
            return

        parts = request_line.decode("latin-1").strip().split()
        if len(parts) < 2:
            await _send_response(
                writer,
                "400 Bad Request",
                [("Content-Type", "text/plain"), ("Content-Length", "11"), ("Connection", "close")],
                b"Bad Request",
            )
            return

        method, target = parts[0].upper(), parts[1]

        # Drain request headers up to the blank line.
        for _ in range(_MAX_HEADER_LINES):
            try:
                header_line = await asyncio.wait_for(
                    reader.readline(), timeout=_HEADER_READ_TIMEOUT
                )
            except asyncio.TimeoutError:
                return
            if not header_line or header_line in {b"\r\n", b"\n"}:
                break

        if method not in {"GET", "HEAD"}:
            body = b"Method Not Allowed"
            await _send_response(
                writer,
                "405 Method Not Allowed",
                [
                    ("Allow", "GET, HEAD"),
                    ("Content-Type", "text/plain"),
                    ("Content-Length", str(len(body))),
                    ("Connection", "close"),
                ],
                body,
            )
            return

        endpoint = _resolve_endpoint(target)
        head_only = method == "HEAD"

        if endpoint is None:
            body = b"Not Found"
            await _send_response(
                writer,
                "404 Not Found",
                [
                    ("Content-Type", "text/plain"),
                    ("Content-Length", str(len(body))),
                    ("Connection", "close"),
                ],
                body,
                head_only=head_only,
            )
            return

        if endpoint == "snapshot":
            frame = camera.get_latest_frame()
            if not frame:
                body = b"Camera frame unavailable"
                await _send_response(
                    writer,
                    "503 Service Unavailable",
                    [
                        ("Content-Type", "text/plain"),
                        ("Content-Length", str(len(body))),
                        ("Cache-Control", "no-store"),
                        ("Connection", "close"),
                    ],
                    body,
                    head_only=head_only,
                )
                return

            await _send_response(
                writer,
                "200 OK",
                [
                    ("Content-Type", "image/jpeg"),
                    ("Content-Length", str(len(frame))),
                    ("Cache-Control", "no-store, no-cache, must-revalidate"),
                    ("Pragma", "no-cache"),
                    ("Connection", "close"),
                ],
                frame,
                head_only=head_only,
            )
            return

        # endpoint == "stream"
        logger.debug("Camera proxy stream client connected: %s (%s)", addr, target)
        await _send_response(
            writer,
            "200 OK",
            [
                ("Content-Type", "multipart/x-mixed-replace; boundary=frame"),
                (
                    "Cache-Control",
                    "no-store, no-cache, must-revalidate, pre-check=0, post-check=0, max-age=0",
                ),
                ("Pragma", "no-cache"),
                ("Connection", "close"),
            ],
        )
        if head_only:
            return

        async for chunk in camera.stream_generator():
            if writer.is_closing():
                break
            writer.write(chunk)
            await asyncio.wait_for(writer.drain(), timeout=_WRITE_DRAIN_TIMEOUT)

    except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError, asyncio.TimeoutError, OSError):
        pass
    except Exception as exc:
        logger.debug("Camera proxy connection error for %s: %s", addr, exc)
    finally:
        try:
            writer.close()
            await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
        except Exception:
            pass
        logger.debug("Camera proxy client disconnected: %s", addr)


async def start_camera_proxy(
    cfg: Settings = default_settings,
    camera: CameraStreamManager = default_camera,
    host: str = "0.0.0.0",
) -> asyncio.Server:
    server = await asyncio.start_server(
        lambda r, w: handle_camera_client(r, w, camera=camera),
        host,
        cfg.proxy_camera_port,
    )
    bound_port = cfg.proxy_camera_port
    if server.sockets:
        bound_port = int(server.sockets[0].getsockname()[1])
    logger.info("Camera HTTP proxy listening on %s:%s", host, bound_port)
    return server

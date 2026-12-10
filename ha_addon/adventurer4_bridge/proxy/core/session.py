"""Single-session asyncio TCP 8899 manager with exclusive locking and status caching."""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import struct
import time
from typing import Any, Callable

from proxy.config import Settings, settings as default_settings
from proxy.core.protocol import (
    CHUNK_PAYLOAD_SIZE,
    build_transfer_packet,
    extract_job_metadata,
    is_print_awaiting_confirmation,
    map_simple_state,
    normalize_storage_path,
    parse_m105,
    parse_m114,
    parse_m115,
    parse_m119,
    parse_m27,
    sanitize_filename,
    wrap_gcode_as_gx,
)

logger = logging.getLogger("adventurer4.session")


class PrinterNotReadyError(RuntimeError):
    """Raised when a motion or print-start command is requested while printer is not READY."""

_CACHE_INVALIDATING_PREFIXES = (
    "~M23",
    "~M24",
    "~M25",
    "~M26",
    "~M28",
    "~M104",
    "~M106",
    "~M107",
    "~M112",
    "~M140",
    "~M146",
    "~M663",
    "~M17",
    "~M18",
    "~G1",
    "~G28",
)


class PrinterSession:
    """Owns the single TCP 8899 session to Flashforge Adventurer 4."""

    def __init__(self, cfg: Settings | None = None) -> None:
        self._cfg = cfg or default_settings
        self._lock = asyncio.Lock()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._idle_task: asyncio.Task[None] | None = None

        self._cached_status: dict[str, Any] = {}
        self._cache_timestamp: float = 0.0
        self._last_connect_error: str | None = None
        self._last_connect_error_ts: float = 0.0
        self._last_job_metadata: dict[str, Any] | None = None

    @property
    def cfg(self) -> Settings:
        return self._cfg

    @property
    def lock(self) -> asyncio.Lock:
        return self._lock

    async def _connect_internal(self) -> None:
        if self._writer is not None and not self._writer.is_closing():
            return
        now = time.monotonic()
        cooldown = max(1.0, float(self._cfg.status_cache_ttl))
        if (
            self._last_connect_error is not None
            and (now - self._last_connect_error_ts) < cooldown
        ):
            raise ConnectionError(self._last_connect_error)
        logger.info(
            "Connecting to Adventurer 4 (%s:%s)...",
            self._cfg.printer_ip,
            self._cfg.printer_tcp_port,
        )
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self._cfg.printer_ip, self._cfg.printer_tcp_port),
                timeout=3.0,
            )
            sock = self._writer.get_extra_info("socket")
            if sock is not None:
                try:
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass

            self._writer.write(b"~M601 S1\r\n")
            await asyncio.wait_for(self._writer.drain(), timeout=5.0)
            resp = await asyncio.wait_for(self._reader.readuntil(b"ok\r\n"), timeout=5.0)
            text = resp.decode("utf-8", errors="replace").strip()
            logger.debug("M601 handshake response: %s", text)
            if "control failed" in text.lower():
                await self._force_close()
                raise RuntimeError(f"Printer rejected control session: {text}")
            self._last_connect_error = None
            self._last_connect_error_ts = 0.0
        except Exception as exc:
            await self._force_close()
            self._last_connect_error = str(exc) or exc.__class__.__name__
            self._last_connect_error_ts = time.monotonic()
            raise

    async def _force_close(self) -> None:
        writer = self._writer
        self._reader = None
        self._writer = None
        if writer is not None:
            try:
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
            except Exception:
                pass

    async def _disconnect_internal(self) -> None:
        if self._writer is None:
            return
        logger.info("Session idle timeout reached; sending ~M602...")
        try:
            self._writer.write(b"~M602\r\n")
            await asyncio.wait_for(self._writer.drain(), timeout=2.0)
            if self._reader is not None:
                await asyncio.wait_for(self._reader.readuntil(b"ok\r\n"), timeout=2.0)
        except Exception as exc:
            logger.warning("Error during ~M602 logout: %s", exc)
        finally:
            await self._force_close()

    async def close(self) -> None:
        if self._idle_task and not self._idle_task.done():
            self._idle_task.cancel()
        async with self._lock:
            await self._disconnect_internal()

    def _reset_idle_timer(self) -> None:
        if self._idle_task and not self._idle_task.done():
            self._idle_task.cancel()
        if self._cfg.session_idle_timeout > 0:
            self._idle_task = asyncio.create_task(self._idle_worker())

    async def _idle_worker(self) -> None:
        try:
            await asyncio.sleep(self._cfg.session_idle_timeout)
            async with self._lock:
                await self._disconnect_internal()
        except asyncio.CancelledError:
            pass

    def invalidate_cache(self) -> None:
        self._cache_timestamp = 0.0

    async def _execute_raw_locked(self, cmd: str, timeout: float = 5.0) -> str:
        clean_cmd = cmd.strip() + "\r\n"
        for attempt in range(2):
            was_connected = self._writer is not None and not self._writer.is_closing()
            try:
                await self._connect_internal()
                assert self._writer is not None and self._reader is not None
                self._writer.write(clean_cmd.encode("utf-8"))
                await asyncio.wait_for(self._writer.drain(), timeout=timeout)
                resp = await asyncio.wait_for(
                    self._reader.readuntil(b"ok\r\n"), timeout=timeout
                )
                self._reset_idle_timer()
                return resp.decode("utf-8", errors="replace")
            except Exception as exc:
                logger.warning("TCP command error (attempt %d, cmd=%r): %s", attempt + 1, cmd, exc)
                await self._force_close()
                if not was_connected or attempt == 1:
                    raise
        raise RuntimeError("Unreachable")

    async def execute_command(self, cmd: str, timeout: float = 5.0) -> str:
        """Execute a single text command inside the exclusive session lock."""
        async with self._lock:
            upper = cmd.strip().upper()
            if any(upper.startswith(prefix) for prefix in _CACHE_INVALIDATING_PREFIXES):
                self._cache_timestamp = 0.0
            return await self._execute_raw_locked(cmd, timeout=timeout)

    async def get_info(self) -> dict[str, str]:
        raw = await self.execute_command("~M115", timeout=5.0)
        return parse_m115(raw)

    def _matching_job_metadata(self, current_file: Any) -> dict[str, Any] | None:
        meta = self._last_job_metadata
        if not meta or not isinstance(current_file, str) or not current_file.strip():
            return None
        current_name = current_file.strip().replace("\\", "/").rsplit("/", 1)[-1]
        if current_name == meta.get("filename"):
            return meta
        return None

    async def ensure_ready_for_motion(self) -> None:
        """Verify printer MachineStatus is strictly READY before motion/print-start commands."""
        raw = await self.execute_command("~M119", timeout=5.0)
        st = parse_m119(raw)
        machine_status = str(st.get("machine_status") or "").strip().upper()
        if machine_status != "READY":
            raise PrinterNotReadyError(
                f"Motion commands are only allowed when READY (current: {machine_status or 'UNKNOWN'})"
            )

    async def get_unified_status(self) -> dict[str, Any]:
        """Fetch full printer status with short TTL caching."""
        now = time.monotonic()
        if now - self._cache_timestamp < self._cfg.status_cache_ttl and self._cached_status:
            return dict(self._cached_status)

        async with self._lock:
            now = time.monotonic()
            if now - self._cache_timestamp < self._cfg.status_cache_ttl and self._cached_status:
                return dict(self._cached_status)

            m119_raw = await self._execute_raw_locked("~M119", timeout=5.0)
            m105_raw = await self._execute_raw_locked("~M105", timeout=5.0)
            m27_raw = await self._execute_raw_locked("~M27", timeout=5.0)
            try:
                m114_raw = await self._execute_raw_locked("~M114", timeout=3.0)
                position = parse_m114(m114_raw)
            except Exception:
                position = None

            st = parse_m119(m119_raw)
            temps = parse_m105(m105_raw)
            prog = parse_m27(m27_raw)
            machine_status = st["machine_status"]
            move_mode = st["move_mode"]
            if machine_status == "BUILDING_FROM_SD" and move_mode != "READY":
                prog["is_printing"] = True
            elif machine_status in {"READY", "BUILDING_COMPLETED"}:
                prog["is_printing"] = False

            data: dict[str, Any] = {
                "connected": True,
                "machine_status": machine_status,
                "move_mode": move_mode,
                "led": st["led"],
                "current_file": st["current_file"],
                "temperatures": temps,
                "progress": prog,
                "position": position,
                "job_metadata": self._matching_job_metadata(st["current_file"]),
                # Flat convenience fields compatible with legacy doc schema
                "state": map_simple_state(machine_status, move_mode),
                "nozzle_temp": temps["nozzle"]["actual"],
                "nozzle_target": temps["nozzle"]["target"],
                "bed_temp": temps["bed"]["actual"],
                "bed_target": temps["bed"]["target"],
                "progress_percent": prog["percent"],
            }
            awaiting_confirm = is_print_awaiting_confirmation(data)
            data["print_awaiting_confirmation"] = awaiting_confirm
            if awaiting_confirm:
                prog["is_printing"] = False
                data["state"] = "completed"
            self._cached_status = data
            self._cache_timestamp = time.monotonic()
            return dict(data)

    async def move_axis_relative(
        self, axis: str, delta: float, feedrate: int = 3000
    ) -> str:
        axis_clean = axis.strip().upper()
        if axis_clean not in {"X", "Y", "Z"}:
            raise ValueError(f"Unsupported axis: {axis!r}")
        if not -250.0 <= float(delta) <= 250.0:
            raise ValueError("Axis move delta must be within +/-250 mm")
        feed = max(60, min(int(feedrate), 6000))

        async with self._lock:
            self._cache_timestamp = 0.0
            await self._execute_raw_locked("~G91", timeout=5.0)
            try:
                resp = await self._execute_raw_locked(
                    f"~G1 {axis_clean}{float(delta):.2f} F{feed}", timeout=10.0
                )
            finally:
                try:
                    await self._execute_raw_locked("~G90", timeout=5.0)
                except Exception as exc:
                    logger.warning("Failed to restore absolute mode (~G90): %s", exc)
            return resp

    async def capture_with_led(
        self,
        get_frame_fn: Callable[[], bytes | None],
        settle_seconds: float = 0.5,
    ) -> bytes | None:
        """Atomically turn on LED (if off), capture latest frame, and restore LED state."""
        async with self._lock:
            was_led_on = False
            try:
                m119_raw = await self._execute_raw_locked("~M119", timeout=3.0)
                was_led_on = bool(parse_m119(m119_raw).get("led"))
            except Exception:
                was_led_on = False

            turned_on = False
            try:
                if not was_led_on:
                    await self._execute_raw_locked("~M146 r255 g255 b255 F0", timeout=3.0)
                    turned_on = True
                    await asyncio.sleep(settle_seconds)
                return get_frame_fn()
            finally:
                if turned_on:
                    try:
                        await self._execute_raw_locked("~M146 r0 g0 b0 F0", timeout=3.0)
                    except Exception as exc:
                        logger.warning("Failed to restore LED off after snapshot: %s", exc)

    async def list_files(self) -> list[dict[str, str]]:
        """Fetch internal storage file list via ~M661 binary response."""
        async with self._lock:
            try:
                await self._connect_internal()
                assert self._writer is not None and self._reader is not None
                self._writer.write(b"~M661\r\n")
                await asyncio.wait_for(self._writer.drain(), timeout=10.0)
                await asyncio.wait_for(self._reader.readuntil(b"ok\r\n"), timeout=10.0)
                header = await asyncio.wait_for(self._reader.readexactly(8), timeout=10.0)
                magic, count = struct.unpack(">4sI", header)
                if magic != b"D\xaa\xaaD" or count > 5000:
                    raise RuntimeError(f"Unexpected M661 header: magic={magic!r} count={count}")
                files: list[dict[str, str]] = []
                for _ in range(count):
                    entry_hdr = await asyncio.wait_for(self._reader.readexactly(8), timeout=10.0)
                    delim, length = struct.unpack(">4sI", entry_hdr)
                    if delim != b"::\xa3\xa3" or length > 1024:
                        raise RuntimeError(f"Invalid M661 entry header: delim={delim!r} len={length}")
                    path_bytes = await asyncio.wait_for(self._reader.readexactly(length), timeout=10.0)
                    path = path_bytes.decode("utf-8", errors="replace")
                    files.append({"path": path, "name": path.rsplit("/", 1)[-1]})
                self._reset_idle_timer()
                return files
            except Exception:
                await self._force_close()
                raise

    async def get_file_thumbnail(self, file_path: str) -> bytes | None:
        """Fetch embedded 80x60 BMP thumbnail via ~M662 binary response."""
        norm_path = normalize_storage_path(file_path)
        async with self._lock:
            try:
                await self._connect_internal()
                assert self._writer is not None and self._reader is not None
                self._writer.write(f"~M662 {norm_path}\r\n".encode("utf-8"))
                await asyncio.wait_for(self._writer.drain(), timeout=10.0)
                header_txt = await asyncio.wait_for(self._reader.readuntil(b"ok\r\n"), timeout=10.0)
                if b"error" in header_txt.lower():
                    self._reset_idle_timer()
                    return None
                try:
                    header_bin = await asyncio.wait_for(self._reader.readexactly(8), timeout=2.0)
                except asyncio.TimeoutError:
                    self._reset_idle_timer()
                    return None
                magic, bmp_len = struct.unpack(">4sI", header_bin)
                if magic != b"**\xa2\xa2" or bmp_len == 0 or bmp_len > 256 * 1024:
                    await self._force_close()
                    return None
                bmp = await asyncio.wait_for(self._reader.readexactly(bmp_len), timeout=10.0)
                self._reset_idle_timer()
                return bmp if bmp.startswith(b"BM") else None
            except Exception:
                await self._force_close()
                raise

    async def start_existing_print(self, file_path: str) -> str:
        norm_path = normalize_storage_path(file_path)
        name = norm_path[len("/data/") :]
        await self.execute_command(f"~M23 0:/user/{name}", timeout=30.0)
        return name

    async def transfer_file(
        self,
        filename: str,
        data: bytes,
        *,
        auto_start: bool = True,
        transfer_mode: str | None = None,
    ) -> dict[str, Any]:
        """Wrap plain G-code as .gx if needed and transfer via ~M28..~M29 (and ~M23)."""
        safe_name = sanitize_filename(filename)
        if not safe_name.lower().endswith(".gx"):
            stem, _ = os.path.splitext(safe_name)
            safe_name = f"{stem}.gx"
        gx_data = wrap_gcode_as_gx(data)
        total_size = len(gx_data)
        remote_path = f"0:/user/{safe_name}"
        mode = (transfer_mode or self._cfg.transfer_mode or "raw").strip().lower()

        async with self._lock:
            self._cache_timestamp = 0.0
            try:
                await self._execute_raw_locked(f"~M28 {total_size} {remote_path}", timeout=30.0)
                assert self._writer is not None and self._reader is not None

                for seq, offset in enumerate(range(0, total_size, CHUNK_PAYLOAD_SIZE)):
                    chunk = gx_data[offset : offset + CHUNK_PAYLOAD_SIZE]
                    if mode == "packet":
                        payload = build_transfer_packet(seq, chunk)
                    elif mode == "trailer":
                        payload = build_transfer_packet(seq, chunk, crc_trailer=True)
                    else:
                        payload = chunk
                    self._writer.write(payload)
                    await asyncio.wait_for(self._writer.drain(), timeout=15.0)
                    if mode in {"packet", "trailer"}:
                        await asyncio.wait_for(self._reader.readuntil(b"ok\r\n"), timeout=10.0)
                    else:
                        # Real ADV4 firmware requires brief pacing and does not ACK raw chunks.
                        await asyncio.sleep(0.003)

                if mode == "raw":
                    await asyncio.sleep(0.15)

                await self._execute_raw_locked("~M29", timeout=30.0)
                if auto_start:
                    await self._execute_raw_locked(f"~M23 {remote_path}", timeout=30.0)
            except Exception:
                await self._force_close()
                raise

        try:
            self._last_job_metadata = extract_job_metadata(safe_name, gx_data)
        except Exception as exc:
            logger.debug("Failed to extract job metadata for %s: %s", safe_name, exc)

        return {
            "status": "success",
            "filename": safe_name,
            "remote_path": remote_path,
            "bytes_transferred": total_size,
            "started": bool(auto_start),
        }


session_manager = PrinterSession()

"""Zero-dependency HTTP client for the Home Assistant Adventurer 4 Bridge proxy.

Implements the same public interface as ``FlashforgeClient`` using only Python's
standard library so it can be shared between the OrcaSlicer 2.5.0+ plugin and
``scripts/adv4_cli.py``.
"""

from __future__ import annotations

import http.client
import io
import json
import logging
import os
import urllib.parse
import uuid
from typing import Any, Callable

from flashforge_client import (
    DEFAULT_METADATA_SCAN_BYTES,
    FlashforgeClient,
    FlashforgeError,
    FlashforgeTransferCancelledError,
)

logger = logging.getLogger(__name__)


def normalize_proxy_url(url: str) -> str:
    """Validate and normalize an HTTP/HTTPS proxy base URL (without trailing slash)."""
    cleaned = str(url or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Unsupported proxy URL scheme or host: {url!r}")
    return cleaned


class _MultipartUploadStream(io.RawIOBase):
    """Streaming multipart/form-data body that reports upload progress and checks cancellation."""

    def __init__(
        self,
        prefix: bytes,
        payload: bytes,
        suffix: bytes,
        *,
        progress_callback: Callable[[int, int], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> None:
        self._parts = (prefix, payload, suffix)
        self._part_index = 0
        self._part_offset = 0
        self._payload_len = len(payload)
        self._payload_sent = 0
        self._total_len = len(prefix) + len(payload) + len(suffix)
        self._progress_callback = progress_callback
        self._cancel_check = cancel_check
        self._last_reported = -1

    @property
    def content_length(self) -> int:
        return self._total_len

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        if self._cancel_check is not None and self._cancel_check():
            raise FlashforgeTransferCancelledError("File transfer cancelled")

        if size is None or size < 0:
            size = 65536

        out = bytearray()
        while len(out) < size and self._part_index < len(self._parts):
            part = self._parts[self._part_index]
            remaining = len(part) - self._part_offset
            take = min(size - len(out), remaining)
            out.extend(part[self._part_offset : self._part_offset + take])
            self._part_offset += take

            if self._part_index == 1 and take > 0:
                self._payload_sent += take
                if self._progress_callback is not None and (
                    self._payload_sent == self._payload_len
                    or self._payload_sent - self._last_reported >= 32768
                ):
                    self._last_reported = self._payload_sent
                    self._progress_callback(self._payload_sent, self._payload_len)

            if self._part_offset >= len(part):
                self._part_index += 1
                self._part_offset = 0

        return bytes(out)


class ProxyFlashforgeClient:
    """Drop-in HTTP REST client compatible with ``FlashforgeClient``."""

    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        timeout: float = 5.0,
        transfer_timeout: float = 120.0,
        metadata_scan_bytes: int | None = DEFAULT_METADATA_SCAN_BYTES,
    ) -> None:
        self.base_url = normalize_proxy_url(base_url)
        self.api_key = str(api_key).strip() if api_key else None
        self.timeout = float(timeout)
        self.transfer_timeout = float(transfer_timeout)
        self.metadata_scan_bytes = metadata_scan_bytes

        parsed = urllib.parse.urlparse(self.base_url)
        self._scheme = parsed.scheme.lower()
        self.host = parsed.hostname or ""
        self.port = parsed.port or (443 if self._scheme == "https" else 80)
        self._base_path = parsed.path.rstrip("/")

    @property
    def camera_stream_url(self) -> str:
        return f"{self.base_url}/api/v1/stream"

    @property
    def camera_snapshot_url(self) -> str:
        return f"{self.base_url}/api/v1/snapshot"

    def close(self) -> None:
        """No persistent TCP control session is owned by the HTTP client."""
        return None

    # ------------------------------------------------------------------
    # Low-level HTTP helpers (uses http.client directly to avoid per-URL
    # urllib.Request audit prompts inside OrcaSlicer plugins)
    # ------------------------------------------------------------------

    def _build_headers(
        self,
        extra: dict[str, str] | None = None,
    ) -> dict[str, str]:
        headers = {"User-Agent": "flashforge-adv4-proxy-client/0.1"}
        if self.api_key:
            headers["X-Api-Key"] = self.api_key
        if extra:
            headers.update(extra)
        return headers

    def _open_connection(self, timeout: float) -> http.client.HTTPConnection:
        if self._scheme == "https":
            return http.client.HTTPSConnection(self.host, self.port, timeout=timeout)
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout)

    def _request_bytes(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, bytes, str]:
        req_path = f"{self._base_path}{path}" if self._base_path else path
        req_headers = self._build_headers(headers)
        effective_timeout = self.timeout if timeout is None else float(timeout)
        conn = self._open_connection(effective_timeout)
        try:
            if isinstance(body, _MultipartUploadStream):
                conn.putrequest(method.upper(), req_path)
                for key, val in req_headers.items():
                    conn.putheader(key, val)
                conn.endheaders()
                while True:
                    chunk = body.read(65536)
                    if not chunk:
                        break
                    conn.send(chunk)
            else:
                conn.request(method.upper(), req_path, body=body, headers=req_headers)

            resp = conn.getresponse()
            status = int(resp.status)
            raw_body = resp.read()
            content_type = resp.getheader("Content-Type", "") or ""
        except FlashforgeTransferCancelledError:
            raise
        except (http.client.HTTPException, TimeoutError, OSError) as exc:
            raise FlashforgeError(
                f"Failed to reach HA proxy at {self.base_url} ({method} {path}): {exc}"
            ) from exc
        finally:
            try:
                conn.close()
            except Exception:
                pass

        if status >= 400:
            raw_err = raw_body.decode("utf-8", errors="replace")
            detail = raw_err
            try:
                parsed_err = json.loads(raw_err)
                if isinstance(parsed_err, dict):
                    detail = str(
                        parsed_err.get("detail") or parsed_err.get("error") or raw_err
                    )
            except Exception:
                pass
            raise FlashforgeError(
                f"HA proxy HTTP {status} ({method} {path}): {detail}"
            )
        return status, raw_body, content_type

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        body: bytes | None = None
        headers: dict[str, str] = {"Accept": "application/json"}
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        _, raw, _ = self._request_bytes(
            method, path, body=body, headers=headers, timeout=timeout
        )
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise FlashforgeError(
                f"Invalid JSON response from HA proxy ({method} {path}): {exc}"
            ) from exc
        if not isinstance(decoded, dict):
            raise FlashforgeError(
                f"Unexpected JSON payload type from HA proxy ({method} {path})"
            )
        return decoded

    # ------------------------------------------------------------------
    # Normalization helpers
    # ------------------------------------------------------------------

    @staticmethod
    def normalize_status_payload(raw: dict[str, Any]) -> dict[str, Any]:
        """Convert HA proxy /api/v1/status payload into FlashforgeClient.get_full_status() format."""
        if "temperatures" in raw and "progress" in raw and "machine_status" in raw:
            normalized = dict(raw)
            normalized.setdefault("connected", True)
            normalized.setdefault("move_mode", "UNKNOWN")
            normalized.setdefault("led", None)
            normalized.setdefault("current_file", None)
            normalized.setdefault("position", None)
            return normalized

        # Fallback mapping for minimal/doc-style proxy responses.
        state_map = {
            "printing": ("BUILDING_FROM_SD", "MOVING"),
            "paused": ("PAUSED", "PAUSED"),
            "completed": ("BUILDING_COMPLETED", "READY"),
            "idle": ("READY", "READY"),
            "error": ("ERROR", "UNKNOWN"),
        }
        state_key = str(raw.get("state") or "").strip().lower()
        default_machine, default_move = state_map.get(state_key, ("UNKNOWN", "UNKNOWN"))
        machine_status = str(raw.get("machine_status") or default_machine)
        move_mode = str(raw.get("move_mode") or default_move)
        progress_pct = float(raw.get("progress_percent") or 0.0)
        is_printing = machine_status in {"BUILDING_FROM_SD", "PAUSED"}

        return {
            "connected": bool(raw.get("connected", True)),
            "machine_status": machine_status,
            "move_mode": move_mode,
            "led": raw.get("led"),
            "current_file": raw.get("current_file"),
            "temperatures": {
                "nozzle": {
                    "actual": raw.get("nozzle_temp"),
                    "target": raw.get("nozzle_target"),
                },
                "bed": {
                    "actual": raw.get("bed_temp"),
                    "target": raw.get("bed_target"),
                },
            },
            "progress": {
                "is_printing": is_printing,
                "bytes_printed": int(raw.get("bytes_printed") or 0),
                "bytes_total": int(raw.get("bytes_total") or 0),
                "percent": round(progress_pct, 1),
                "layer_current": raw.get("layer_current"),
                "layer_total": raw.get("layer_total"),
            },
            "position": raw.get("position"),
        }

    # ------------------------------------------------------------------
    # FlashforgeClient-compatible API
    # ------------------------------------------------------------------

    def send_command(
        self,
        cmd: str,
        timeout: float | None = None,
        quiet: bool = False,
    ) -> str:
        del quiet
        data = self._request_json(
            "POST", "/api/v1/raw", payload={"command": cmd}, timeout=timeout
        )
        return str(data.get("response", ""))

    def get_info(self) -> dict[str, str]:
        try:
            data = self._request_json("GET", "/api/v1/info")
            if isinstance(data.get("info"), dict):
                return {str(k): str(v) for k, v in data["info"].items()}
            return {str(k): str(v) for k, v in data.items()}
        except FlashforgeError:
            raw = self.send_command("~M115")
            return FlashforgeClient.parse_info(raw)

    def get_full_status(self) -> dict[str, Any]:
        data = self._request_json("GET", "/api/v1/status")
        return self.normalize_status_payload(data)

    def get_status(self, quiet: bool = False) -> dict[str, Any]:
        del quiet
        full = self.get_full_status()
        return {
            "machine_status": full.get("machine_status", "UNKNOWN"),
            "move_mode": full.get("move_mode", "UNKNOWN"),
            "led": full.get("led"),
            "current_file": full.get("current_file"),
        }

    def get_temperatures(
        self, quiet: bool = False
    ) -> dict[str, dict[str, float | None]]:
        del quiet
        return dict(self.get_full_status().get("temperatures") or {})

    def get_progress(self, quiet: bool = False) -> dict[str, Any]:
        del quiet
        return dict(self.get_full_status().get("progress") or {})

    def get_position(self, quiet: bool = False) -> dict[str, float | None]:
        del quiet
        pos = self.get_full_status().get("position")
        if isinstance(pos, dict):
            return pos
        raw = self.send_command("~M114")
        return FlashforgeClient.parse_position(raw)

    def _post_control(
        self,
        action: str,
        payload: dict[str, Any] | None = None,
    ) -> str:
        data = self._request_json(
            "POST", f"/api/v1/control/{action}", payload=payload
        )
        return str(data.get("response", "ok"))

    def pause_print(self) -> str:
        return self._post_control("pause")

    def resume_print(self) -> str:
        return self._post_control("resume")

    def cancel_print(self) -> str:
        return self._post_control("cancel")

    def set_led(self, on: bool) -> str:
        return self._post_control("led_on" if on else "led_off")

    def set_nozzle_temp(self, temp: int) -> str:
        temp_val = int(temp)
        if not 0 <= temp_val <= 265:
            raise ValueError("Nozzle temperature must be between 0 and 265 C")
        return self._post_control("nozzle_temp", {"temperature": temp_val})

    def set_bed_temp(self, temp: int) -> str:
        temp_val = int(temp)
        if not 0 <= temp_val <= 110:
            raise ValueError("Bed temperature must be between 0 and 110 C")
        return self._post_control("bed_temp", {"temperature": temp_val})

    def set_print_speed(self, percent: int) -> str:
        speed_val = int(percent)
        if not 10 <= speed_val <= 200:
            raise ValueError("Print speed must be between 10 and 200%")
        return self._post_control("print_speed", {"percent": speed_val})

    def set_fan(self, on: bool) -> str:
        return self._post_control("fan_on" if on else "fan_off")

    def enable_steppers(self) -> str:
        return self._post_control("steppers_enable")

    def disable_steppers(self) -> str:
        return self._post_control("steppers_disable")

    def emergency_stop(self) -> str:
        return self._post_control("emergency_stop")

    def home_axes(self, axes: str = "") -> str:
        cleaned = "".join(ch for ch in axes.upper() if ch in {"X", "Y", "Z"})
        return self._post_control("home", {"axes": cleaned})

    def move_axis_relative(
        self, axis: str, delta: float, feedrate: int = 3000
    ) -> str:
        axis_clean = axis.strip().upper()
        if axis_clean not in {"X", "Y", "Z"}:
            raise ValueError(f"Unsupported axis: {axis!r}")
        if not -250.0 <= float(delta) <= 250.0:
            raise ValueError("Axis move delta must be within +/-250 mm")
        feed = max(60, min(int(feedrate), 6000))
        return self._post_control(
            "move",
            {"axis": axis_clean, "delta": float(delta), "feedrate": feed},
        )

    def list_files(self) -> list[dict[str, str]]:
        data = self._request_json("GET", "/api/v1/files", timeout=max(self.timeout, 15.0))
        files = data.get("files")
        if not isinstance(files, list):
            return []
        out: list[dict[str, str]] = []
        for item in files:
            if isinstance(item, dict):
                path = str(item.get("path") or "")
                name = str(item.get("name") or path.rsplit("/", 1)[-1])
                if path or name:
                    out.append({"path": path, "name": name})
        return out

    def get_file_thumbnail(self, file_path: str) -> bytes | None:
        norm_path = FlashforgeClient.normalize_storage_path(file_path)
        query = urllib.parse.urlencode({"path": norm_path})
        try:
            status, body, _ = self._request_bytes(
                "GET",
                f"/api/v1/files/thumbnail?{query}",
                timeout=max(self.timeout, 15.0),
            )
        except FlashforgeError as exc:
            if "HTTP 404" in str(exc):
                return None
            raise
        if status == 200 and body.startswith(b"BM"):
            return body
        return None

    def start_existing_print(self, file_path: str) -> str:
        norm_path = FlashforgeClient.normalize_storage_path(file_path)
        data = self._request_json(
            "POST",
            "/api/v1/files/start",
            payload={"path": norm_path},
            timeout=max(self.timeout, 15.0),
        )
        return str(data.get("filename") or norm_path.rsplit("/", 1)[-1])

    def get_snapshot(
        self,
        with_led: bool = False,
        timeout: float | None = None,
    ) -> bytes:
        flag = "true" if with_led else "false"
        _, body, _ = self._request_bytes(
            "GET",
            f"/api/v1/snapshot?with_led={flag}",
            timeout=timeout if timeout is not None else max(self.timeout, 10.0),
        )
        return body

    def reconnect_camera(self, timeout: float | None = None) -> dict[str, Any]:
        """Request the HA proxy to drop and reconnect its upstream camera stream."""
        return self._request_json(
            "POST",
            "/api/v1/camera/reconnect",
            timeout=timeout if timeout is not None else self.timeout,
        )

    def send_file(
        self,
        filename: str,
        data: bytes,
        start_print: bool = False,
        transfer_mode: str | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> str:
        del transfer_mode
        if cancel_check is not None and cancel_check():
            raise FlashforgeTransferCancelledError("File transfer cancelled before start")

        safe_name = FlashforgeClient.sanitize_filename(filename)
        if not safe_name.lower().endswith(".gx"):
            stem, _ = os.path.splitext(safe_name)
            safe_name = f"{stem}.gx"
        gx_bytes = FlashforgeClient.wrap_gcode_as_gx(
            data, metadata_scan_bytes=self.metadata_scan_bytes
        )

        boundary = f"----Adv4ProxyBoundary{uuid.uuid4().hex}"
        auto_start_str = "true" if start_print else "false"
        prefix = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="auto_start"\r\n\r\n'
            f"{auto_start_str}\r\n"
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{safe_name}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8")
        suffix = f"\r\n--{boundary}--\r\n".encode("utf-8")

        stream = _MultipartUploadStream(
            prefix,
            gx_bytes,
            suffix,
            progress_callback=progress_callback,
            cancel_check=cancel_check,
        )
        headers = {
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(stream.content_length),
            "Accept": "application/json",
        }
        _, raw, _ = self._request_bytes(
            "POST",
            "/api/v1/print",
            body=stream,
            headers=headers,
            timeout=max(self.transfer_timeout, 120.0),
        )
        try:
            resp_data = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise FlashforgeError(f"Invalid JSON from /api/v1/print: {exc}") from exc
        if isinstance(resp_data, dict) and resp_data.get("filename"):
            return str(resp_data["filename"])
        return safe_name

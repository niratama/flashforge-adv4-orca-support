"""Configuration loader for HAOS (/data/options.json) with env fallbacks."""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path

logger = logging.getLogger("adventurer4.config")


@dataclass
class Settings:
    printer_ip: str = "192.168.1.50"
    printer_tcp_port: int = 8899
    printer_cam_url: str = "http://192.168.1.50:8080/?action=stream"
    session_idle_timeout: float = 10.0
    status_cache_ttl: float = 2.5
    proxy_tcp_port: int = 8899
    proxy_http_port: int = 8000
    proxy_camera_port: int = 8080
    api_key: str = ""
    transfer_mode: str = "raw"
    enable_octoprint_compat: bool = True
    enable_camera_proxy: bool = True
    debug_logging: bool = False
    max_upload_bytes: int = 104857600
    history_temperature_hours: float = 4.0
    history_sample_interval_seconds: float = 5.0
    snapshot_enabled: bool = True
    snapshot_only_while_printing: bool = True
    snapshot_interval_seconds: int = 60
    snapshot_max_count: int = 200
    snapshot_dir: str = "/data/snapshots"


def load_settings(options_path: Path | None = None) -> Settings:
    haos_options_path = options_path or Path("/data/options.json")
    if haos_options_path.exists():
        try:
            with haos_options_path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                logger.info("Loaded configuration from %s", haos_options_path)
                valid_fields = set(Settings.__dataclass_fields__)
                filtered = {k: v for k, v in data.items() if k in valid_fields}
                return Settings(**filtered)
        except Exception as exc:
            logger.error("Failed to parse %s: %s", haos_options_path, exc)

    return Settings(
        printer_ip=os.getenv("PRINTER_IP", "192.168.1.50"),
        printer_tcp_port=int(os.getenv("PRINTER_TCP_PORT", "8899")),
        printer_cam_url=os.getenv(
            "PRINTER_CAM_URL",
            f"http://{os.getenv('PRINTER_IP', '192.168.1.50')}:8080/?action=stream",
        ),
        session_idle_timeout=float(os.getenv("SESSION_IDLE_TIMEOUT", "10.0")),
        status_cache_ttl=float(os.getenv("STATUS_CACHE_TTL", "2.5")),
        proxy_tcp_port=int(os.getenv("PROXY_TCP_PORT", "8899")),
        proxy_http_port=int(os.getenv("PROXY_HTTP_PORT", "8000")),
        proxy_camera_port=int(os.getenv("PROXY_CAMERA_PORT", "8080")),
        api_key=os.getenv("ADV4_PROXY_API_KEY", os.getenv("BRIDGE_API_KEY", "")),
        transfer_mode=os.getenv("FLASHFORGE_TRANSFER_MODE", "raw"),
        enable_octoprint_compat=os.getenv("ENABLE_OCTOPRINT_COMPAT", "true").lower()
        in {"1", "true", "yes", "on"},
        enable_camera_proxy=os.getenv("ENABLE_CAMERA_PROXY", "true").lower()
        in {"1", "true", "yes", "on"},
        debug_logging=os.getenv("DEBUG_LOGGING", "false").lower()
        in {"1", "true", "yes", "on"},
        max_upload_bytes=int(os.getenv("MAX_UPLOAD_BYTES", "104857600")),
        history_temperature_hours=float(os.getenv("HISTORY_TEMPERATURE_HOURS", "4.0")),
        history_sample_interval_seconds=float(
            os.getenv("HISTORY_SAMPLE_INTERVAL_SECONDS", "5.0")
        ),
        snapshot_enabled=os.getenv("SNAPSHOT_ENABLED", "true").lower()
        in {"1", "true", "yes", "on"},
        snapshot_only_while_printing=os.getenv(
            "SNAPSHOT_ONLY_WHILE_PRINTING", "true"
        ).lower()
        in {"1", "true", "yes", "on"},
        snapshot_interval_seconds=int(os.getenv("SNAPSHOT_INTERVAL_SECONDS", "60")),
        snapshot_max_count=int(os.getenv("SNAPSHOT_MAX_COUNT", "200")),
        snapshot_dir=os.getenv("SNAPSHOT_DIR", "/data/snapshots"),
    )


settings = load_settings()

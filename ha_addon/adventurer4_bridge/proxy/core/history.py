"""Temperature history ring buffer, snapshot persistence, and asyncio background monitor."""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime
import logging
from pathlib import Path
import re
import threading
import time
from typing import Any

from proxy.config import Settings, settings as default_settings
from proxy.core.camera import CameraStreamManager
from proxy.core.protocol import is_actively_printing, sanitize_temperature
from proxy.core.session import PrinterSession

logger = logging.getLogger("adventurer4.history")

_SAFE_SNAPSHOT_RE = re.compile(r"^[A-Za-z0-9_.-]+\.jpg$")


class TemperatureHistory:
    """Thread-safe in-memory ring buffer for nozzle and bed temperature samples."""

    def __init__(
        self,
        retention_hours: float = 4.0,
        sample_interval_seconds: float = 5.0,
    ) -> None:
        self.retention_hours = max(0.05, float(retention_hours))
        self.retention_seconds = self.retention_hours * 3600.0
        self.sample_interval_seconds = max(0.5, float(sample_interval_seconds))
        self._lock = threading.Lock()
        self._samples: deque[dict[str, Any]] = deque()
        self._last_recorded_at: float = 0.0

    def needs_sample(self, now: float | None = None) -> bool:
        ts = time.time() if now is None else now
        with self._lock:
            return (ts - self._last_recorded_at) >= self.sample_interval_seconds

    def record(self, status: dict[str, Any], now: float | None = None) -> bool:
        if not status.get("connected"):
            return False

        temps = status.get("temperatures") or {}
        nozzle = temps.get("nozzle") or {}
        bed = temps.get("bed") or {}
        raw_values = (
            nozzle.get("actual"),
            nozzle.get("target"),
            bed.get("actual"),
            bed.get("target"),
        )
        nozzle_actual, nozzle_target, bed_actual, bed_target = (
            sanitize_temperature(v) for v in raw_values
        )
        if any(
            raw_v is not None and san_v is None
            for raw_v, san_v in zip(raw_values, (nozzle_actual, nozzle_target, bed_actual, bed_target))
        ):
            logger.warning("Skipping temperature history sample with out-of-range value: %r", temps)
            return False
        if nozzle_actual is None and bed_actual is None:
            return False

        ts = time.time() if now is None else float(now)
        with self._lock:
            if (ts - self._last_recorded_at) < self.sample_interval_seconds:
                return False

            self._samples.append(
                {
                    "ts": int(ts * 1000),
                    "nozzle_actual": nozzle_actual,
                    "nozzle_target": nozzle_target,
                    "bed_actual": bed_actual,
                    "bed_target": bed_target,
                }
            )
            self._last_recorded_at = ts
            self._prune_locked(ts)
            return True

    def _prune_locked(self, now: float) -> None:
        cutoff_ms = int((now - self.retention_seconds) * 1000)
        while self._samples and self._samples[0]["ts"] < cutoff_ms:
            self._samples.popleft()

    def get_samples(self, now: float | None = None) -> list[dict[str, Any]]:
        ts = time.time() if now is None else float(now)
        with self._lock:
            self._prune_locked(ts)
            return list(self._samples)

    def to_payload(self, now: float | None = None) -> dict[str, Any]:
        return {
            "retention_hours": self.retention_hours,
            "sample_interval_seconds": self.sample_interval_seconds,
            "samples": self.get_samples(now=now),
        }


class SnapshotManager:
    """Persist and prune JPEG camera snapshots on disk."""

    def __init__(
        self,
        snapshot_dir: Path | str,
        enabled: bool = True,
        only_while_printing: bool = True,
        interval_seconds: float = 60.0,
        max_count: int = 200,
    ) -> None:
        self.snapshot_dir = Path(snapshot_dir)
        self.enabled = bool(enabled)
        self.only_while_printing = bool(only_while_printing)
        self.interval_seconds = max(1.0, float(interval_seconds))
        self.max_count = max(1, int(max_count))
        self._lock = threading.Lock()
        self._last_saved_at: float = 0.0

    def is_due(self, now: float | None = None) -> bool:
        ts = time.time() if now is None else now
        with self._lock:
            return (ts - self._last_saved_at) >= self.interval_seconds

    def save_frame(
        self, jpeg_bytes: bytes, timestamp: float | None = None
    ) -> dict[str, Any]:
        if not jpeg_bytes:
            raise ValueError("Empty JPEG frame")

        ts = time.time() if timestamp is None else float(timestamp)
        dt = datetime.fromtimestamp(ts)
        millis = int((ts % 1.0) * 1000)
        filename = f"{dt.strftime('%Y%m%d_%H%M%S')}_{millis:03d}.jpg"

        with self._lock:
            self.snapshot_dir.mkdir(parents=True, exist_ok=True)
            target = self.snapshot_dir / filename
            counter = 1
            while target.exists():
                filename = f"{dt.strftime('%Y%m%d_%H%M%S')}_{millis:03d}_{counter}.jpg"
                target = self.snapshot_dir / filename
                counter += 1

            tmp_path = target.with_suffix(".jpg.tmp")
            tmp_path.write_bytes(jpeg_bytes)
            tmp_path.replace(target)
            self._last_saved_at = ts
            self._prune_locked()

            return {
                "filename": filename,
                "url": f"./api/v1/snapshots/{filename}",
                "timestamp": int(ts * 1000),
                "label": dt.strftime("%Y-%m-%d %H:%M:%S"),
                "size": len(jpeg_bytes),
            }

    def _prune_locked(self) -> None:
        if not self.snapshot_dir.exists():
            return
        files = sorted(
            (p for p in self.snapshot_dir.iterdir() if p.is_file() and p.suffix.lower() == ".jpg"),
            key=lambda p: p.name,
        )
        excess = len(files) - self.max_count
        for old_file in files[: max(0, excess)]:
            try:
                old_file.unlink()
            except OSError as exc:
                logger.warning("Failed to prune snapshot %s: %s", old_file, exc)

    def list_snapshots(self) -> list[dict[str, Any]]:
        with self._lock:
            if not self.snapshot_dir.exists():
                return []
            files = sorted(
                (
                    p
                    for p in self.snapshot_dir.iterdir()
                    if p.is_file() and _SAFE_SNAPSHOT_RE.match(p.name)
                ),
                key=lambda p: p.name,
                reverse=True,
            )
            items: list[dict[str, Any]] = []
            for p in files:
                stat = p.stat()
                dt = datetime.fromtimestamp(stat.st_mtime)
                items.append(
                    {
                        "filename": p.name,
                        "url": f"./api/v1/snapshots/{p.name}",
                        "timestamp": int(stat.st_mtime * 1000),
                        "label": dt.strftime("%Y-%m-%d %H:%M:%S"),
                        "size": stat.st_size,
                    }
                )
            return items

    def get_snapshot_path(self, filename: str) -> Path | None:
        if not _SAFE_SNAPSHOT_RE.match(filename) or Path(filename).name != filename:
            return None
        candidate = (self.snapshot_dir / filename).resolve()
        try:
            candidate.relative_to(self.snapshot_dir.resolve())
        except ValueError:
            return None
        return candidate if candidate.is_file() else None

    def to_payload(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "only_while_printing": self.only_while_printing,
            "interval_seconds": self.interval_seconds,
            "max_count": self.max_count,
            "snapshots": self.list_snapshots(),
        }


class BackgroundMonitor:
    """Asyncio background loop recording temperature history and periodic snapshots."""

    def __init__(
        self,
        session: PrinterSession,
        camera: CameraStreamManager,
        temp_history: TemperatureHistory,
        snapshot_manager: SnapshotManager,
        poll_interval: float | None = None,
    ) -> None:
        self._session = session
        self._camera = camera
        self._temp_history = temp_history
        self._snapshot_manager = snapshot_manager
        self._poll_interval = max(
            1.0,
            float(
                poll_interval
                if poll_interval is not None
                else temp_history.sample_interval_seconds
            ),
        )
        self._running = False
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._running = False
        self._camera.set_auto_snapshot_active(False)
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None

    def observe_status(self, status: dict[str, Any]) -> None:
        """Record temperature sample and update auto-snapshot demand flag."""
        self._temp_history.record(status)
        active_print = is_actively_printing(status)
        should_snap = self._snapshot_manager.enabled and (
            active_print or not self._snapshot_manager.only_while_printing
        )
        self._camera.set_auto_snapshot_active(should_snap)
        if should_snap and self._snapshot_manager.is_due():
            frame = self._camera.get_latest_frame()
            if frame:
                try:
                    self._snapshot_manager.save_frame(frame)
                except Exception as exc:
                    logger.warning("Auto snapshot save failed: %s", exc)

    async def _loop(self) -> None:
        while self._running:
            try:
                status = await self._session.get_unified_status()
                self.observe_status(status)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("Background monitor poll skipped: %s", exc)
                self._camera.set_auto_snapshot_active(
                    self._snapshot_manager.enabled
                    and not self._snapshot_manager.only_while_printing
                )
            try:
                await asyncio.sleep(self._poll_interval)
            except asyncio.CancelledError:
                break


def build_history_services(
    cfg: Settings | None = None,
) -> tuple[TemperatureHistory, SnapshotManager]:
    effective = cfg or default_settings
    temp_history = TemperatureHistory(
        retention_hours=effective.history_temperature_hours,
        sample_interval_seconds=effective.history_sample_interval_seconds,
    )
    snapshot_manager = SnapshotManager(
        snapshot_dir=effective.snapshot_dir,
        enabled=effective.snapshot_enabled,
        only_while_printing=effective.snapshot_only_while_printing,
        interval_seconds=effective.snapshot_interval_seconds,
        max_count=effective.snapshot_max_count,
    )
    return temp_history, snapshot_manager

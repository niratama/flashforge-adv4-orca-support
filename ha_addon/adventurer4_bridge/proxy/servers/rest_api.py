"""HTTP REST API (/api/v1/*) and OctoPrint-compatible upload API."""

from __future__ import annotations

import hmac
from pathlib import Path
from typing import Any

from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    UploadFile,
)
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel

from proxy.config import Settings, settings as default_settings
from proxy.core.camera import CameraStreamManager, camera_manager as default_camera
from proxy.core.history import (
    SnapshotManager,
    TemperatureHistory,
    build_history_services,
)
from proxy.core.session import (
    PrinterNotReadyError,
    PrinterSession,
    session_manager as default_session,
)


class RawCommandRequest(BaseModel):
    command: str


class StartFileRequest(BaseModel):
    path: str


def _parse_bool_flag(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


async def _read_upload_bounded(
    upload: UploadFile,
    max_bytes: int,
    chunk_size: int = 65536,
) -> bytes:
    """Read an uploaded file in chunks, enforcing max_bytes incrementally."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=413, detail="Uploaded file exceeds max_upload_bytes"
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _verify_key(
    configured_key: str,
    x_api_key: str | None,
    authorization: str | None,
    query_key: str | None = None,
) -> bool:
    if not configured_key:
        return True
    if x_api_key and hmac.compare_digest(configured_key, x_api_key):
        return True
    if authorization:
        scheme, _, token = authorization.strip().partition(" ")
        if scheme.lower() == "bearer" and token and hmac.compare_digest(configured_key, token):
            return True
    if query_key and hmac.compare_digest(configured_key, query_key):
        return True
    return False


_WEB_INDEX_PATH = Path(__file__).resolve().parent.parent / "web" / "index.html"


def create_api_router(
    session: PrinterSession = default_session,
    camera: CameraStreamManager = default_camera,
    cfg: Settings = default_settings,
    *,
    temp_history: TemperatureHistory | None = None,
    snapshot_manager: SnapshotManager | None = None,
) -> APIRouter:
    router = APIRouter()
    if temp_history is None or snapshot_manager is None:
        default_hist, default_snap = build_history_services(cfg)
        temp_history = temp_history or default_hist
        snapshot_manager = snapshot_manager or default_snap

    @router.get("/", response_class=FileResponse, include_in_schema=False)
    def web_dashboard() -> FileResponse:
        if not _WEB_INDEX_PATH.is_file():
            raise HTTPException(status_code=404, detail="Web UI asset not found")
        return FileResponse(_WEB_INDEX_PATH, media_type="text/html; charset=utf-8")

    async def require_api_key(
        x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
        authorization: str | None = Header(default=None, alias="Authorization"),
        api_key: str | None = Query(default=None),
    ) -> None:
        if not _verify_key(cfg.api_key, x_api_key, authorization, api_key):
            raise HTTPException(status_code=401, detail="Invalid or missing API key")

    # ------------------------------------------------------------------
    # Native Hybrid Gateway REST API (/api/v1/*)
    # ------------------------------------------------------------------

    @router.get("/api/v1/status", dependencies=[Depends(require_api_key)])
    async def get_status() -> dict[str, Any]:
        try:
            status = await session.get_unified_status()
            temp_history.record(status)
            status["camera"] = camera.get_status()
            return status
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @router.get("/api/v1/info", dependencies=[Depends(require_api_key)])
    async def get_info() -> dict[str, Any]:
        try:
            return {"info": await session.get_info()}
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @router.get("/api/v1/snapshot", dependencies=[Depends(require_api_key)])
    async def get_snapshot(with_led: bool = Query(default=False)) -> Response:
        if with_led:
            try:
                frame = await session.capture_with_led(camera.get_latest_frame)
            except Exception as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
        else:
            frame = camera.get_latest_frame()

        if not frame:
            raise HTTPException(status_code=503, detail="Camera frame unavailable")
        return Response(
            content=frame,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/api/v1/stream", dependencies=[Depends(require_api_key)])
    async def get_stream() -> StreamingResponse:
        return StreamingResponse(
            camera.stream_generator(),
            media_type="multipart/x-mixed-replace; boundary=frame",
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate",
                "Pragma": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @router.post("/api/v1/camera/reconnect", dependencies=[Depends(require_api_key)])
    async def reconnect_camera() -> dict[str, Any]:
        camera.request_reconnect()
        return {"ok": True}

    @router.get("/api/v1/history/temperature", dependencies=[Depends(require_api_key)])
    async def get_temperature_history() -> dict[str, Any]:
        return temp_history.to_payload()

    @router.get("/api/v1/snapshots", dependencies=[Depends(require_api_key)])
    async def list_snapshots() -> dict[str, Any]:
        return snapshot_manager.to_payload()

    @router.post("/api/v1/snapshots", status_code=201, dependencies=[Depends(require_api_key)])
    async def capture_snapshot(
        with_led: bool = Query(default=False),
        payload: dict[str, Any] | None = Body(default=None),
    ) -> dict[str, Any]:
        use_led = with_led
        if payload and "with_led" in payload:
            use_led = _parse_bool_flag(payload.get("with_led"), default=False)
        if use_led:
            try:
                frame = await session.capture_with_led(camera.get_latest_frame)
            except Exception as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
        else:
            frame = camera.get_latest_frame()

        if not frame:
            raise HTTPException(status_code=503, detail="Camera frame unavailable")
        try:
            saved = snapshot_manager.save_frame(frame)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {"ok": True, "snapshot": saved}

    @router.get("/api/v1/snapshots/{filename}", dependencies=[Depends(require_api_key)])
    async def get_saved_snapshot(filename: str) -> Response:
        snap_path = snapshot_manager.get_snapshot_path(filename)
        if snap_path is None:
            raise HTTPException(status_code=404, detail="Snapshot not found")
        return Response(content=snap_path.read_bytes(), media_type="image/jpeg")

    @router.post("/api/v1/print", dependencies=[Depends(require_api_key)])
    async def start_print(
        file: UploadFile = File(...),
        auto_start: str = Form(default="true"),
    ) -> dict[str, Any]:
        data = await _read_upload_bounded(file, cfg.max_upload_bytes)
        filename = file.filename or "print_job.gcode"
        try:
            return await session.transfer_file(
                filename=filename,
                data=data,
                auto_start=_parse_bool_flag(auto_start),
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @router.post("/api/v1/control/{action}", dependencies=[Depends(require_api_key)])
    async def control_action(
        action: str,
        payload: dict[str, Any] | None = Body(default=None),
    ) -> dict[str, Any]:
        act = action.strip().lower()
        body = payload or {}

        simple_map = {
            "pause": "~M25",
            "resume": "~M24",
            "cancel": "~M26",
            "led_on": "~M146 r255 g255 b255 F0",
            "led_off": "~M146 r0 g0 b0 F0",
            "fan_on": "~M106",
            "fan_off": "~M107",
            "steppers_enable": "~M17",
            "steppers_disable": "~M18",
            "emergency_stop": "~M112",
        }
        try:
            if act in {"steppers_enable", "steppers_disable", "home", "move"}:
                await session.ensure_ready_for_motion()

            if act in simple_map:
                res = await session.execute_command(simple_map[act])
            elif act == "nozzle_temp":
                temp = int(body["temperature"])
                if not 0 <= temp <= 265:
                    raise HTTPException(status_code=400, detail="Temperature must be 0..265")
                res = await session.execute_command(f"~M104 S{temp} T0")
            elif act == "bed_temp":
                temp = int(body["temperature"])
                if not 0 <= temp <= 110:
                    raise HTTPException(status_code=400, detail="Temperature must be 0..110")
                res = await session.execute_command(f"~M140 S{temp}")
            elif act == "print_speed":
                percent = int(body["percent"])
                if not 10 <= percent <= 200:
                    raise HTTPException(status_code=400, detail="Print speed must be 10..200")
                res = await session.execute_command(f"~M663 S{percent}")
            elif act == "home":
                axes = "".join(
                    ch for ch in str(body.get("axes") or "").upper() if ch in {"X", "Y", "Z"}
                )
                cmd = f"~G28 {' '.join(axes)}" if axes else "~G28"
                res = await session.execute_command(cmd, timeout=30.0)
            elif act == "move":
                res = await session.move_axis_relative(
                    axis=str(body["axis"]),
                    delta=float(body["delta"]),
                    feedrate=int(body.get("feedrate", 3000)),
                )
            else:
                raise HTTPException(status_code=400, detail=f"Unsupported action: {action}")
        except HTTPException:
            raise
        except PrinterNotReadyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"Invalid parameters: {exc}") from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        return {"action": act, "response": res.strip()}

    @router.get("/api/v1/files", dependencies=[Depends(require_api_key)])
    async def list_files() -> dict[str, Any]:
        try:
            files = await session.list_files()
            return {"count": len(files), "files": files}
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @router.get("/api/v1/files/thumbnail", dependencies=[Depends(require_api_key)])
    async def get_file_thumbnail(path: str = Query(...)) -> Response:
        try:
            bmp = await session.get_file_thumbnail(path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if not bmp:
            raise HTTPException(status_code=404, detail="Thumbnail not found")
        return Response(content=bmp, media_type="image/bmp")

    @router.post("/api/v1/files/start", dependencies=[Depends(require_api_key)])
    async def start_existing_file(req: StartFileRequest) -> dict[str, Any]:
        try:
            await session.ensure_ready_for_motion()
            name = await session.start_existing_print(req.path)
            return {"status": "success", "filename": name}
        except PrinterNotReadyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @router.post("/api/v1/raw", dependencies=[Depends(require_api_key)])
    async def execute_raw(req: RawCommandRequest) -> dict[str, Any]:
        try:
            res = await session.execute_command(req.command)
            return {"response": res}
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # Optional OctoPrint-compatible API (for plugin-less OrcaSlicer upload)
    # ------------------------------------------------------------------

    if cfg.enable_octoprint_compat:

        @router.get("/api/version", dependencies=[Depends(require_api_key)])
        async def octoprint_version() -> dict[str, str]:
            return {
                "api": "0.1",
                "server": "1.9.0",
                "text": "OctoPrint 1.9.0 (Adventurer 4 HA Bridge)",
            }

        @router.get("/api/settings", dependencies=[Depends(require_api_key)])
        async def octoprint_settings() -> dict[str, Any]:
            return {
                "api": {"enabled": True},
                "webcam": {"streamUrl": "/api/v1/stream"},
            }

        @router.post("/api/files/local", dependencies=[Depends(require_api_key)])
        async def octoprint_upload_local(
            file: UploadFile = File(...),
            print_flag: str = Form(default="false", alias="print"),
        ) -> dict[str, Any]:
            data = await _read_upload_bounded(file, cfg.max_upload_bytes)
            filename = file.filename or "print_job.gcode"
            should_print = _parse_bool_flag(print_flag)
            try:
                result = await session.transfer_file(
                    filename=filename,
                    data=data,
                    auto_start=should_print,
                )
            except Exception as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            return {
                "done": True,
                "files": {
                    "local": {
                        "name": result["filename"],
                        "path": result["filename"],
                        "origin": "local",
                        "size": result["bytes_transferred"],
                    }
                },
                "started": should_print,
            }

    return router

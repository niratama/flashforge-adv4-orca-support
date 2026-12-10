"""Integration tests for the HAOS Adventurer 4 Bridge proxy."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
import unittest

ADDON_ROOT = Path(__file__).resolve().parent.parent
if str(ADDON_ROOT) not in sys.path:
    sys.path.insert(0, str(ADDON_ROOT))

from proxy.config import Settings  # noqa: E402
from proxy.core.camera import CameraStreamManager  # noqa: E402
from proxy.core.session import PrinterSession  # noqa: E402
from proxy.servers.camera_proxy import start_camera_proxy  # noqa: E402
from proxy.servers.tcp_proxy import start_tcp_proxy  # noqa: E402
from tests.mock_printer import MockAdventurer4Printer  # noqa: E402


class TestHAProxyCoreAndTcp(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.mock = MockAdventurer4Printer()
        self.printer_port = await self.mock.start()
        self.cfg = Settings(
            printer_ip="127.0.0.1",
            printer_tcp_port=self.printer_port,
            session_idle_timeout=5.0,
            status_cache_ttl=1.0,
            proxy_tcp_port=0,
            proxy_camera_port=0,
            api_key="secret-key",
            transfer_mode="raw",
        )
        self.session = PrinterSession(cfg=self.cfg)
        self.camera = CameraStreamManager(cfg=self.cfg)
        self.camera._latest_jpeg = b"\xff\xd8mock-jpeg-data\xff\xd9"

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.mock.stop()

    async def test_unified_status_and_raw_file_transfer(self) -> None:
        status = await self.session.get_unified_status()
        self.assertEqual(status["machine_status"], "READY")
        self.assertEqual(status["temperatures"]["nozzle"]["actual"], 205.2)
        self.assertEqual(status["progress"]["percent"], 25.0)
        self.assertEqual(status["progress"]["layer_current"], 5)
        self.assertEqual(status["position"]["x"], 10.0)

        res = await self.session.transfer_file(
            "demo.gcode",
            b"; layer_height = 0.2\nM104 S210\nM140 S60\nG28\n",
            auto_start=True,
        )
        self.assertEqual(res["filename"], "demo.gx")
        self.assertTrue(res["started"])
        self.assertIn("0:/user/demo.gx", self.mock.uploaded_files)
        self.assertTrue(self.mock.uploaded_files["0:/user/demo.gx"].startswith(b"xgcode 1.0"))
        self.assertIn("0:/user/demo.gx", self.mock.started_files)

    async def test_wrap_gcode_injects_flashforge_layer_comments(self) -> None:
        from proxy.core.protocol import wrap_gcode_as_gx
        import struct

        orca_gcode = (
            b"; total layer number: 2\n"
            b"; layer_height = 0.2\n"
            b"; filament_type = PETG\n"
            b";LAYER_CHANGE\n;Z:0.2\n;HEIGHT:0.2\nG1 X1 Y1 E1\n"
            b";LAYER_CHANGE\n;Z:0.4\n;HEIGHT:0.2\nG1 X2 Y2 E2\n"
        )
        gx = wrap_gcode_as_gx(orca_gcode)
        self.assertEqual(struct.unpack_from("<H", gx, 0x38)[0], 0xFF07)
        body = gx[struct.unpack_from("<I", gx, 0x14)[0] :]
        self.assertTrue(body.startswith(b";layer_total_count: 2\n;layer_count: 2\n"))
        self.assertEqual(body.count(b";layer:0.20\n"), 2)

        # Idempotent when FlashForge layer comments already exist.
        gx2 = wrap_gcode_as_gx(body)
        body2 = gx2[struct.unpack_from("<I", gx2, 0x14)[0] :]
        self.assertEqual(body2, body)

    async def test_wrap_gcode_folds_g92_extrusion_resets(self) -> None:
        from proxy.core.protocol import wrap_gcode_as_gx
        import struct

        gcode = (
            b"M82\n"
            b"G1 X10 Y10 E20\n"
            b"G1 E16 F1500\n"
            b"G92 E0\n"
            b"G1 E4 F1200\n"
            b"G1 X20 Y20 E10\n"
        )
        gx = wrap_gcode_as_gx(gcode)
        body = gx[struct.unpack_from("<I", gx, 0x14)[0] :]
        self.assertIn(b"; folded: G92 E0\n", body)
        self.assertIn(b"G1 E20.00000 F1200\n", body)
        self.assertIn(b"G1 X20 Y20 E26.00000\n", body)

    async def test_web_ui_asset_exists_and_uses_ingress_safe_relative_paths(self) -> None:
        index_html = (ADDON_ROOT / "proxy" / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("./api/v1/status", index_html)
        self.assertIn("./api/v1/stream", index_html)
        self.assertIn("./api/v1/print", index_html)
        self.assertIn("progress-layer", index_html)
        self.assertNotIn('"/api/v1/', index_html)
        self.assertNotIn("api_key=", index_html)

    async def test_offline_printer_fails_fast_without_retrying_initial_connect(self) -> None:
        offline_cfg = Settings(
            printer_ip="127.0.0.1",
            printer_tcp_port=1,
            status_cache_ttl=2.5,
        )
        offline_session = PrinterSession(cfg=offline_cfg)
        attempts = 0
        orig_open = asyncio.open_connection

        async def _counting_open(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            return await orig_open(*args, **kwargs)

        asyncio.open_connection = _counting_open  # type: ignore[assignment]
        try:
            with self.assertRaises(OSError):
                await offline_session.get_unified_status()
            self.assertEqual(attempts, 1)

            # Second call within cooldown fails fast without another TCP connect attempt.
            with self.assertRaises(ConnectionError):
                await offline_session.get_unified_status()
            self.assertEqual(attempts, 1)
        finally:
            asyncio.open_connection = orig_open  # type: ignore[assignment]
            await offline_session.close()

    async def test_snapshot_with_led_does_not_deadlock_and_restores_led(self) -> None:
        self.assertFalse(self.mock.led_on)
        frame = await asyncio.wait_for(
            self.session.capture_with_led(self.camera.get_latest_frame, settle_seconds=0.01),
            timeout=3.0,
        )
        self.assertEqual(frame, b"\xff\xd8mock-jpeg-data\xff\xd9")
        self.assertFalse(self.mock.led_on)

    async def test_files_list_and_thumbnail(self) -> None:
        files = await self.session.list_files()
        self.assertEqual(len(files), 2)
        self.assertEqual(files[0]["name"], "test_cube.gx")
        bmp = await self.session.get_file_thumbnail("/data/test_cube.gx")
        self.assertIsNotNone(bmp)
        assert bmp is not None
        self.assertTrue(bmp.startswith(b"BM"))

    async def test_tcp_proxy_virtualizes_session_and_serializes_with_api(self) -> None:
        tcp_server = await start_tcp_proxy(cfg=self.cfg, session=self.session, host="127.0.0.1")
        tcp_port = int(tcp_server.sockets[0].getsockname()[1])
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", tcp_port)
            writer.write(b"~M601 S1\r\n")
            await writer.drain()
            m601 = await reader.readuntil(b"ok\r\n")
            self.assertIn(b"Control Success", m601)

            # Interleave TCP proxy command and direct session status concurrently.
            writer.write(b"~M105\r\n")
            await writer.drain()
            m105_task = asyncio.create_task(reader.readuntil(b"ok\r\n"))
            status_task = asyncio.create_task(self.session.get_unified_status())
            m105_resp, status = await asyncio.gather(m105_task, status_task)

            self.assertIn(b"T0:205.2", m105_resp)
            self.assertEqual(status["temperatures"]["bed"]["actual"], 59.8)

            writer.write(b"~M602\r\n")
            await writer.drain()
            m602 = await reader.readuntil(b"ok\r\n")
            self.assertIn(b"Logout Success", m602)
            writer.close()
            await writer.wait_closed()
        finally:
            tcp_server.close()
            await tcp_server.wait_closed()


class TestHACameraProxy(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.cfg = Settings(
            printer_ip="127.0.0.1",
            proxy_camera_port=0,
            api_key="secret-key",
        )
        self.camera = CameraStreamManager(cfg=self.cfg)
        self.camera._running = True
        self.camera._latest_jpeg = b"\xff\xd8mock-jpeg-8080\xff\xd9"
        self.server = await start_camera_proxy(
            cfg=self.cfg, camera=self.camera, host="127.0.0.1"
        )
        self.port = int(self.server.sockets[0].getsockname()[1])

    async def asyncTearDown(self) -> None:
        self.camera._running = False
        self.server.close()
        await self.server.wait_closed()

    async def _raw_request(
        self, request: bytes, *, read_until_eof: bool = True
    ) -> tuple[bytes, bytes]:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        try:
            writer.write(request)
            await writer.drain()
            raw_headers = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=3.0)
            if read_until_eof:
                body = await asyncio.wait_for(reader.read(), timeout=3.0)
            else:
                body = await asyncio.wait_for(reader.read(4096), timeout=3.0)
            return raw_headers, body
        finally:
            writer.close()
            await writer.wait_closed()

    async def test_stream_endpoint_serves_mjpeg_frames(self) -> None:
        headers, chunk = await self._raw_request(
            b"GET /?action=stream HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n\r\n",
            read_until_eof=False,
        )
        self.assertIn(b"HTTP/1.1 200 OK", headers)
        self.assertIn(b"Content-Type: multipart/x-mixed-replace; boundary=frame", headers)
        self.assertIn(b"--frame\r\n", chunk)
        self.assertIn(b"Content-Type: image/jpeg\r\n", chunk)
        self.assertIn(b"\xff\xd8mock-jpeg-8080\xff\xd9", chunk)

    async def test_root_path_and_head_stream_work(self) -> None:
        headers, body = await self._raw_request(
            b"HEAD /?action=stream HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n\r\n",
            read_until_eof=True,
        )
        self.assertIn(b"HTTP/1.1 200 OK", headers)
        self.assertIn(b"Content-Type: multipart/x-mixed-replace; boundary=frame", headers)
        self.assertEqual(body, b"")

        root_headers, root_chunk = await self._raw_request(
            b"GET / HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n\r\n",
            read_until_eof=False,
        )
        self.assertIn(b"HTTP/1.1 200 OK", root_headers)
        self.assertIn(b"\xff\xd8mock-jpeg-8080\xff\xd9", root_chunk)

    async def test_snapshot_endpoint_and_unavailable_503(self) -> None:
        headers, body = await self._raw_request(
            b"GET /?action=snapshot HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n\r\n",
            read_until_eof=True,
        )
        self.assertIn(b"HTTP/1.1 200 OK", headers)
        self.assertIn(b"Content-Type: image/jpeg", headers)
        self.assertEqual(body, b"\xff\xd8mock-jpeg-8080\xff\xd9")

        self.camera._latest_jpeg = None
        headers_503, _ = await self._raw_request(
            b"GET /?action=snapshot HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n\r\n",
            read_until_eof=True,
        )
        self.assertIn(b"HTTP/1.1 503 Service Unavailable", headers_503)

    async def test_unknown_path_404_and_post_405(self) -> None:
        headers_404, _ = await self._raw_request(
            b"GET /?action=unknown HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n\r\n",
            read_until_eof=True,
        )
        self.assertIn(b"HTTP/1.1 404 Not Found", headers_404)

        headers_405, _ = await self._raw_request(
            b"POST /?action=stream HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n\r\n",
            read_until_eof=True,
        )
        self.assertIn(b"HTTP/1.1 405 Method Not Allowed", headers_405)

    async def test_multiple_concurrent_stream_clients(self) -> None:
        results = await asyncio.gather(
            self._raw_request(
                b"GET /?action=stream HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n\r\n",
                read_until_eof=False,
            ),
            self._raw_request(
                b"GET /?action=stream HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n\r\n",
                read_until_eof=False,
            ),
        )
        for headers, chunk in results:
            self.assertIn(b"HTTP/1.1 200 OK", headers)
            self.assertIn(b"\xff\xd8mock-jpeg-8080\xff\xd9", chunk)


class TestHASyncedFeatures(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.mock = MockAdventurer4Printer()
        self.printer_port = await self.mock.start()
        self.cfg = Settings(
            printer_ip="127.0.0.1",
            printer_tcp_port=self.printer_port,
            session_idle_timeout=5.0,
            status_cache_ttl=0.0,
            proxy_tcp_port=0,
            proxy_camera_port=0,
            api_key="secret-key",
            transfer_mode="raw",
        )
        self.session = PrinterSession(cfg=self.cfg)
        self.camera = CameraStreamManager(cfg=self.cfg)
        self.camera._latest_jpeg = b"\xff\xd8mock-jpeg-data\xff\xd9"

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.mock.stop()

    async def test_awaiting_confirmation_and_job_metadata_and_ready_guard(self) -> None:
        from proxy.core.session import PrinterNotReadyError

        await self.session.transfer_file(
            "part.gcode",
            b"; estimated printing time (normal mode) = 1h 5m\n"
            b"; filament used [mm] = 2500.0\n"
            b"; layer_height = 0.2\n"
            b"M104 S215\nM140 S60\nG28\n",
            auto_start=True,
        )

        # Simulate print finished at 100% with nozzle/bed targets at 0, awaiting OK on printer
        self.mock.machine_status = "BUILDING_FROM_SD"
        self.mock.current_file = "part.gx"
        self.mock.nozzle_target = 0.0
        self.mock.bed_target = 0.0
        self.mock.bytes_printed = 1000
        self.mock.bytes_total = 1000

        status = await self.session.get_unified_status()
        self.assertTrue(status["print_awaiting_confirmation"])
        self.assertFalse(status["progress"]["is_printing"])
        self.assertEqual(status["state"], "completed")
        self.assertIsNotNone(status["job_metadata"])
        self.assertEqual(status["job_metadata"]["filename"], "part.gx")
        self.assertEqual(status["job_metadata"]["print_time"], 3900)

        # READY guard rejects motion while machine_status != READY
        with self.assertRaises(PrinterNotReadyError):
            await self.session.ensure_ready_for_motion()

        self.mock.machine_status = "READY"
        await self.session.ensure_ready_for_motion()

    async def test_history_snapshots_and_camera_status(self) -> None:
        import tempfile
        from proxy.core.history import SnapshotManager, TemperatureHistory

        hist = TemperatureHistory(retention_hours=1.0, sample_interval_seconds=1.0)
        recorded = hist.record(
            {
                "connected": True,
                "temperatures": {
                    "nozzle": {"actual": 210.0, "target": 215.0},
                    "bed": {"actual": 60.0, "target": 60.0},
                },
            },
            now=1000.0,
        )
        self.assertTrue(recorded)
        payload = hist.to_payload(now=1005.0)
        self.assertEqual(len(payload["samples"]), 1)
        self.assertEqual(payload["samples"][0]["nozzle_actual"], 210.0)

        with tempfile.TemporaryDirectory() as tmpdir:
            mgr = SnapshotManager(snapshot_dir=Path(tmpdir), max_count=2)
            s1 = mgr.save_frame(b"\xff\xd8one\xff\xd9", timestamp=1000.0)
            s2 = mgr.save_frame(b"\xff\xd8two\xff\xd9", timestamp=1001.0)
            s3 = mgr.save_frame(b"\xff\xd8three\xff\xd9", timestamp=1002.0)
            listed = mgr.list_snapshots()
            self.assertEqual(len(listed), 2)
            self.assertEqual(listed[0]["filename"], s3["filename"])
            self.assertIsNone(mgr.get_snapshot_path("../escape.jpg"))
            self.assertIsNone(mgr.get_snapshot_path(s1["filename"]))
            self.assertIsNotNone(mgr.get_snapshot_path(s2["filename"]))

        cam_status = self.camera.get_status()
        self.assertTrue(cam_status["has_frame"])
        self.assertEqual(cam_status["active_clients"], 0)

    def test_web_ui_includes_synced_features(self) -> None:
        html = (ADDON_ROOT / "proxy" / "web" / "index.html").read_text(encoding="utf-8")
        for token in (
            "印刷完了（確認待ち）",
            "temp-chart",
            "snapshot-preview",
            "adv4_bridge_temp_range",
            "adv4_bridge_camera_enabled",
            "camera-stream-retry-btn",
            "startFetchMjpegStream",
            "captureSnapshot(true)",
            "job-meta-card",
            "if (open && !wasOpen)",
            "sanitizeTempSample",
            "TEMP_MAX_C = 350",
            "STREAM_STALL_TIMEOUT_MS",
            "SNAPSHOT_FETCH_TIMEOUT_MS",
        ):
            self.assertIn(token, html)

    def test_parse_m105_and_history_reject_out_of_range_temperatures(self) -> None:
        from proxy.core.history import TemperatureHistory
        from proxy.core.protocol import parse_m105

        bad = parse_m105("CMD M105 Received.\r\nT0:0/0 B:0/1675435\r\nok\r\n")
        self.assertEqual(
            bad,
            {"nozzle": {"actual": None, "target": None}, "bed": {"actual": None, "target": None}},
        )

        over = parse_m105("CMD M105 Received.\r\nT0:350.1/210 B:60/60\r\nok\r\n")
        self.assertIsNone(over["nozzle"]["actual"])
        self.assertIsNone(over["bed"]["actual"])

        boundary = parse_m105("CMD M105 Received.\r\nT0:0/350 B:350/0\r\nok\r\n")
        self.assertEqual(boundary["nozzle"], {"actual": 0.0, "target": 350.0})
        self.assertEqual(boundary["bed"], {"actual": 350.0, "target": 0.0})

        hist = TemperatureHistory(retention_hours=1.0, sample_interval_seconds=1.0)
        self.assertFalse(
            hist.record(
                {
                    "connected": True,
                    "temperatures": {
                        "nozzle": {"actual": 0.0, "target": 0.0},
                        "bed": {"actual": 0.0, "target": 1675435.0},
                    },
                },
                now=1000.0,
            )
        )
        self.assertEqual(hist.get_samples(now=1001.0), [])

    async def test_camera_stream_manager_reconnects_on_read_timeout(self) -> None:
        import asyncio
        import sys
        import types
        from unittest.mock import patch
        from proxy.core.camera import CameraStreamManager

        attempts = 0
        captured_timeouts: list[dict[str, float]] = []

        class _FakeTimeout:
            def __init__(self, **kwargs: float) -> None:
                captured_timeouts.append(kwargs)

        class _FakeResponse:
            status_code = 200

            def __init__(self, attempt_num: int) -> None:
                self._attempt = attempt_num

            async def __aenter__(self) -> "_FakeResponse":
                return self

            async def __aexit__(self, *args: object) -> None:
                return None

            async def aiter_bytes(self):  # type: ignore[no-untyped-def]
                if self._attempt == 1:
                    await asyncio.sleep(5.0)
                else:
                    yield b"\xff\xd8RECOVERED\xff\xd9"
                    await asyncio.sleep(0.5)

        class _FakeAsyncClient:
            def __init__(self, timeout: object = None) -> None:
                self.timeout = timeout

            async def __aenter__(self) -> "_FakeAsyncClient":
                return self

            async def __aexit__(self, *args: object) -> None:
                return None

            def stream(self, method: str, url: str) -> _FakeResponse:
                nonlocal attempts
                del method, url
                attempts += 1
                return _FakeResponse(attempts)

        fake_httpx = types.SimpleNamespace(
            Timeout=_FakeTimeout,
            AsyncClient=_FakeAsyncClient,
        )

        cam_cfg = Settings(printer_cam_url="http://127.0.0.1:8080/?action=stream")
        cam = CameraStreamManager(
            cam_cfg, connect_timeout=1.0, read_timeout=1.0, frame_stall_timeout=1.0
        )
        with patch.dict(sys.modules, {"httpx": fake_httpx}):
            cam.start()
            try:
                deadline = asyncio.get_running_loop().time() + 4.5
                while asyncio.get_running_loop().time() < deadline:
                    if cam.get_latest_frame() == b"\xff\xd8RECOVERED\xff\xd9":
                        break
                    await asyncio.sleep(0.05)
                self.assertGreaterEqual(attempts, 2)
                self.assertEqual(cam.get_latest_frame(), b"\xff\xd8RECOVERED\xff\xd9")
                self.assertTrue(captured_timeouts)
                self.assertEqual(captured_timeouts[0]["read"], 1.0)
                self.assertEqual(captured_timeouts[0]["connect"], 1.0)
            finally:
                cam.stop()
                await asyncio.sleep(0.05)


if __name__ == "__main__":
    unittest.main()

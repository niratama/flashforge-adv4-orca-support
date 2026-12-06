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


if __name__ == "__main__":
    unittest.main()

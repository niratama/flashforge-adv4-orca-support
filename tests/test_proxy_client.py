"""Unit tests for ProxyFlashforgeClient, BridgeController proxy mode, and adv4_cli proxy mode."""

from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from bridge_controller import BridgeController
from flashforge_client import FlashforgeError, FlashforgeTransferCancelledError
from proxy_client import ProxyFlashforgeClient
import scripts.adv4_cli as adv4_cli


class _MockHAProxyHandler(BaseHTTPRequestHandler):
    expected_api_key: str = "test-secret"
    requests_log: list[tuple[str, str, dict[str, str], bytes]] = []

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _check_auth(self) -> bool:
        if not self.expected_api_key:
            return True
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        provided = self.headers.get("X-Api-Key") or (query.get("api_key") or [None])[0]
        if provided != self.expected_api_key:
            self._send_json(401, {"detail": "Invalid or missing API key"})
            return False
        return True

    def _send_json(self, code: int, payload: dict) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        if not self._check_auth():
            return
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        self.requests_log.append(("GET", self.path, dict(self.headers), b""))

        if parsed.path == "/api/v1/status":
            self._send_json(
                200,
                {
                    "connected": True,
                    "machine_status": "READY",
                    "move_mode": "READY",
                    "led": False,
                    "current_file": None,
                    "temperatures": {
                        "nozzle": {"actual": 25.5, "target": 0.0},
                        "bed": {"actual": 24.0, "target": 0.0},
                    },
                    "progress": {
                        "is_printing": False,
                        "bytes_printed": 0,
                        "bytes_total": 0,
                        "percent": 0.0,
                        "layer_current": 0,
                        "layer_total": 0,
                    },
                    "position": {"x": 1.0, "y": 2.0, "z": 3.0, "a": 0.0, "b": 0.0},
                },
            )
            return
        if parsed.path == "/api/v1/info":
            self._send_json(200, {"info": {"Machine Type": "Flashforge Adventurer 4 Series"}})
            return
        if parsed.path == "/api/v1/files":
            self._send_json(
                200,
                {
                    "count": 1,
                    "files": [{"path": "/data/cube.gx", "name": "cube.gx"}],
                },
            )
            return
        if parsed.path == "/api/v1/files/thumbnail":
            bmp = b"BM" + b"\x00" * 64
            self.send_response(200)
            self.send_header("Content-Type", "image/bmp")
            self.send_header("Content-Length", str(len(bmp)))
            self.end_headers()
            self.wfile.write(bmp)
            return
        if parsed.path == "/api/v1/snapshot":
            with_led = (query.get("with_led") or ["false"])[0]
            jpeg = b"\xff\xd8" + (b"LED_ON" if with_led == "true" else b"LED_OFF") + b"\xff\xd9"
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpeg)))
            self.end_headers()
            self.wfile.write(jpeg)
            return
        self._send_json(404, {"detail": "Not found"})

    def do_POST(self) -> None:  # noqa: N802
        if not self._check_auth():
            return
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length > 0 else b""
        self.requests_log.append(("POST", self.path, dict(self.headers), body))

        if self.path == "/api/v1/camera/reconnect":
            self._send_json(200, {"ok": True})
            return
        if self.path == "/api/v1/print":
            self._send_json(
                200,
                {
                    "status": "success",
                    "filename": "sample.gx",
                    "bytes_transferred": len(body),
                    "started": True,
                },
            )
            return
        if self.path.startswith("/api/v1/control/"):
            action = self.path.rsplit("/", 1)[-1]
            self._send_json(200, {"action": action, "response": "ok"})
            return
        if self.path == "/api/v1/files/start":
            data = json.loads(body.decode("utf-8"))
            self._send_json(
                200, {"status": "success", "filename": data["path"].rsplit("/", 1)[-1]}
            )
            return
        if self.path == "/api/v1/raw":
            self._send_json(200, {"response": "ok\r\n"})
            return
        self._send_json(404, {"detail": "Not found"})


class TestProxyClientIntegration(unittest.TestCase):
    def setUp(self) -> None:
        _MockHAProxyHandler.expected_api_key = "test-secret"
        _MockHAProxyHandler.requests_log = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockHAProxyHandler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_status_controls_files_snapshot_and_auth(self) -> None:
        bad_client = ProxyFlashforgeClient(base_url=self.base_url, api_key="wrong")
        with self.assertRaises(FlashforgeError) as ctx:
            bad_client.get_full_status()
        self.assertIn("401", str(ctx.exception))

        client = ProxyFlashforgeClient(base_url=self.base_url, api_key="test-secret")
        status = client.get_full_status()
        self.assertEqual(status["machine_status"], "READY")
        self.assertEqual(status["temperatures"]["nozzle"]["actual"], 25.5)
        self.assertEqual(status["position"]["z"], 3.0)

        self.assertEqual(client.pause_print(), "ok")
        self.assertEqual(client.set_led(True), "ok")
        self.assertEqual(client.set_nozzle_temp(210), "ok")
        self.assertEqual(client.set_bed_temp(60), "ok")
        self.assertEqual(client.set_print_speed(110), "ok")
        self.assertEqual(client.home_axes("XY"), "ok")
        self.assertEqual(client.move_axis_relative("Z", 10.0), "ok")

        files = client.list_files()
        self.assertEqual(files, [{"path": "/data/cube.gx", "name": "cube.gx"}])
        bmp = client.get_file_thumbnail("/data/cube.gx")
        self.assertIsNotNone(bmp)
        assert bmp is not None
        self.assertTrue(bmp.startswith(b"BM"))
        self.assertEqual(client.start_existing_print("/data/cube.gx"), "cube.gx")

        snap = client.get_snapshot(with_led=True)
        self.assertIn(b"LED_ON", snap)

    def test_send_file_wraps_gx_and_reports_progress_and_cancel(self) -> None:
        client = ProxyFlashforgeClient(base_url=self.base_url, api_key="test-secret")
        progress_events: list[tuple[int, int]] = []
        saved = client.send_file(
            "sample.gcode",
            b"; layer_height = 0.2\nG28\n",
            start_print=True,
            progress_callback=lambda sent, total: progress_events.append((sent, total)),
        )
        self.assertEqual(saved, "sample.gx")
        self.assertTrue(progress_events)
        self.assertEqual(progress_events[-1][0], progress_events[-1][1])

        post_bodies = [b for m, p, _, b in _MockHAProxyHandler.requests_log if m == "POST" and p == "/api/v1/print"]
        self.assertEqual(len(post_bodies), 1)
        self.assertIn(b"xgcode 1.0", post_bodies[0])

        with self.assertRaises(FlashforgeTransferCancelledError):
            client.send_file(
                "cancelled.gcode",
                b"G28\n",
                cancel_check=lambda: True,
            )

    def test_bridge_controller_uses_proxy_client_and_stream_url(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                "printer": {
                    "ip": "192.168.1.100",
                    "port": 8899,
                    "camera_url": "http://192.168.1.100:8080/?action=stream",
                },
                "proxy": {
                    "enabled": True,
                    "url": self.base_url,
                    "api_key": "test-secret",
                },
                "server": {"enabled": False, "host": "127.0.0.1", "port": 5000},
                "camera": {"snapshot_enabled": False, "snapshot_dir": "snapshots"},
                "history": {"temperature_hours": 1.0, "sample_interval_seconds": 5.0},
            }
            ctrl = BridgeController(config=cfg, base_dir=Path(tmp), start_background=False)
            self.assertTrue(ctrl.uses_proxy)
            self.assertIsInstance(ctrl.client, ProxyFlashforgeClient)
            self.assertEqual(ctrl.camera_url, f"{self.base_url}/api/v1/stream")
            self.assertNotIn("api_key=", ctrl.camera_url)
            self.assertEqual(ctrl.camera_relay._headers, {"X-Api-Key": "test-secret"})
            status = ctrl.get_printer_status()
            self.assertTrue(status["connected"])
            self.assertEqual(status["machine_status"], "READY")

            reconnect_res = ctrl.reconnect_camera()
            self.assertTrue(reconnect_res["ok"])
            self.assertTrue(reconnect_res["proxy_reconnected"])
            self.assertTrue(
                any(
                    method == "POST" and path == "/api/v1/camera/reconnect"
                    for method, path, _, _ in _MockHAProxyHandler.requests_log
                )
            )

    def test_adv4_cli_proxy_and_direct_override(self) -> None:
        parser = adv4_cli.build_parser()
        with tempfile.TemporaryDirectory() as tmp:
            out_jpg = Path(tmp) / "snap.jpg"
            with patch.dict(
                os.environ,
                {
                    "ADV4_PROXY_URL": self.base_url,
                    "ADV4_PROXY_API_KEY": "test-secret",
                },
                clear=False,
            ):
                args = parser.parse_args(["--json", "snapshot", "--led", "--out", str(out_jpg)])
                cfg = adv4_cli.load_cli_config(args)
                self.assertTrue(cfg["proxy"]["enabled"])
                self.assertEqual(cfg["proxy"]["url"], self.base_url)
                rc = adv4_cli.cmd_snapshot(args, cfg)
                self.assertEqual(rc, 0)
                self.assertIn(b"LED_ON", out_jpg.read_bytes())

                direct_args = parser.parse_args(["--direct", "status"])
                direct_cfg = adv4_cli.load_cli_config(direct_args)
                self.assertFalse(direct_cfg["proxy"]["enabled"])

                bad_args = parser.parse_args(["--proxy-url", "ftp://bad-host", "status"])
                with self.assertRaises(adv4_cli.CliError):
                    adv4_cli.load_cli_config(bad_args)


if __name__ == "__main__":
    unittest.main()

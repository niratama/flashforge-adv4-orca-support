"""Tests for bridge_services (TemperatureHistory, SnapshotManager, CameraRelay) and endpoints."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock

from app import create_app
from bridge_services import CameraRelay, SnapshotManager, TemperatureHistory
from orca_plugin.server import BridgeServer


class _FakeStreamResponse:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)
        self.closed = False

    def read(self, _n: int = 8192) -> bytes:
        if not self._chunks:
            return b""
        return self._chunks.pop(0)

    def close(self) -> None:
        self.closed = True


class TestBridgeServices(unittest.TestCase):
    def test_temperature_history_records_throttles_and_prunes(self) -> None:
        hist = TemperatureHistory(retention_hours=1.0, sample_interval_seconds=5.0)
        connected_status = {
            "connected": True,
            "temperatures": {
                "nozzle": {"actual": 205.2, "target": 210.0},
                "bed": {"actual": 59.8, "target": 60.0},
            },
        }
        disconnected_status = {
            "connected": False,
            "temperatures": {
                "nozzle": {"actual": None, "target": None},
                "bed": {"actual": None, "target": None},
            },
        }

        self.assertFalse(hist.record(disconnected_status, now=1000.0))
        self.assertTrue(hist.record(connected_status, now=1000.0))
        # Within 5s interval -> throttled
        self.assertFalse(hist.record(connected_status, now=1003.0))
        # After 5s -> recorded
        self.assertTrue(hist.record(connected_status, now=1006.0))
        self.assertEqual(len(hist.get_samples(now=1006.0)), 2)

        # After >1h (3600s) from t=1000 -> first sample pruned, second remains
        samples = hist.get_samples(now=4602.0)
        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0]["ts"], 1006000)

    def test_snapshot_manager_save_prune_and_path_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            mgr = SnapshotManager(snapshot_dir=Path(tmpdir), max_count=2)
            s1 = mgr.save_frame(b"\xff\xd8frame1\xff\xd9", timestamp=1700000001.100)
            s2 = mgr.save_frame(b"\xff\xd8frame2\xff\xd9", timestamp=1700000002.200)
            s3 = mgr.save_frame(b"\xff\xd8frame3\xff\xd9", timestamp=1700000003.300)

            listed = mgr.list_snapshots()
            self.assertEqual(len(listed), 2)
            self.assertEqual([item["filename"] for item in listed], [s3["filename"], s2["filename"]])
            self.assertIsNone(mgr.get_snapshot_path(s1["filename"]))
            self.assertIsNotNone(mgr.get_snapshot_path(s3["filename"]))
            self.assertIsNone(mgr.get_snapshot_path("../escape.jpg"))
            self.assertIsNone(mgr.get_snapshot_path("sub/file.jpg"))

    def test_camera_relay_parses_chunked_mjpeg_and_streams(self) -> None:
        jpeg1 = b"\xff\xd8\xff\xe0FRAME1\xff\xd9"
        jpeg2 = b"\xff\xd8\xff\xe0FRAME2\xff\xd9"
        raw_stream = (
            b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
            + jpeg1
            + b"\r\n--frame\r\nContent-Type: image/jpeg\r\n\r\n"
            + jpeg2
            + b"\r\n"
        )
        # Split across odd byte boundaries
        chunks = [raw_stream[i : i + 7] for i in range(0, len(raw_stream), 7)]
        calls = 0

        def fake_opener(_url: str, timeout: float = 5.0) -> _FakeStreamResponse:
            nonlocal calls
            calls += 1
            return _FakeStreamResponse(chunks if calls == 1 else [])

        relay = CameraRelay("http://127.0.0.1:8080/?action=stream", opener=fake_opener, idle_grace_seconds=0.2)
        try:
            frame = relay.get_latest_frame(wait_timeout=2.0)
            self.assertIn(frame, (jpeg1, jpeg2))

            gen = relay.iter_mjpeg_frames(frame_timeout=0.5)
            first_part = next(gen)
            self.assertIn(b"Content-Type: image/jpeg", first_part)
            self.assertTrue(first_part.startswith(b"--frame\r\n"))
            gen.close()
        finally:
            relay.stop()

    def test_flask_endpoints_for_history_and_snapshots(self) -> None:
        mock_client = MagicMock()
        mock_client.get_full_status.return_value = {
            "connected": True,
            "machine_status": "BUILDING_FROM_SD",
            "move_mode": "MOVING",
            "led": True,
            "current_file": "test.gx",
            "temperatures": {
                "nozzle": {"actual": 210.0, "target": 210.0},
                "bed": {"actual": 60.0, "target": 60.0},
            },
            "progress": {"is_printing": True, "bytes_printed": 50, "bytes_total": 100, "percent": 50.0},
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = {
                "printer": {"ip": "192.168.1.100", "camera_url": "http://192.168.1.100:8080/?action=stream"},
                "server": {"host": "127.0.0.1", "port": 5000},
                "camera": {"snapshot_dir": tmpdir, "snapshot_max_count": 10},
                "history": {"temperature_hours": 4.0, "sample_interval_seconds": 1.0},
            }
            app = create_app(config=cfg, client=mock_client, start_background=False)
            services = app.config["BRIDGE_SERVICES"]
            services["camera_relay"]._publish_frame(b"\xff\xd8TESTJPEG\xff\xd9")

            client = app.test_client()
            # Trigger status poll -> records temperature history & includes camera relay status
            status_res = client.get("/api/printer/status")
            self.assertEqual(status_res.status_code, 200)
            status_json = status_res.get_json()
            self.assertIn("camera", status_json)
            self.assertTrue(status_json["camera"]["has_frame"])
            hist_res = client.get("/api/history/temperature")
            self.assertEqual(hist_res.status_code, 200)
            hist_data = hist_res.get_json()
            self.assertEqual(hist_data["retention_hours"], 4.0)
            self.assertEqual(len(hist_data["samples"]), 1)

            # Capture snapshot via POST
            cap_res = client.post("/api/camera/snapshots")
            self.assertEqual(cap_res.status_code, 201)
            snap_name = cap_res.get_json()["snapshot"]["filename"]

            # List and fetch snapshot
            list_res = client.get("/api/camera/snapshots")
            self.assertEqual(len(list_res.get_json()["snapshots"]), 1)
            img_res = client.get(f"/api/camera/snapshots/{snap_name}")
            self.assertEqual(img_res.status_code, 200)
            self.assertEqual(img_res.data, b"\xff\xd8TESTJPEG\xff\xd9")
            img_res.close()

            # Reconnect endpoint
            self.assertEqual(client.post("/api/camera/reconnect").status_code, 200)

            # Live tuning endpoints
            self.assertEqual(
                client.post("/api/printer/temperature/nozzle", json={"target": 230}).status_code,
                200,
            )
            mock_client.set_nozzle_temp.assert_called_once_with(230)
            self.assertEqual(
                client.post("/api/printer/temperature/bed", json={"target": 60}).status_code,
                200,
            )
            mock_client.set_bed_temp.assert_called_once_with(60)
            self.assertEqual(
                client.post("/api/printer/speed", json={"percent": 90}).status_code,
                200,
            )
            mock_client.set_print_speed.assert_called_once_with(90)
            self.assertEqual(
                client.post("/api/printer/speed", json={}).status_code,
                400,
            )

            services["monitor"].stop()

    def test_plugin_server_endpoints_for_history_and_snapshots(self) -> None:
        mock_client = MagicMock()
        mock_client.get_full_status.return_value = {
            "connected": True,
            "machine_status": "READY",
            "move_mode": "READY",
            "led": False,
            "current_file": None,
            "temperatures": {
                "nozzle": {"actual": 25.0, "target": 0.0},
                "bed": {"actual": 24.0, "target": 0.0},
            },
            "progress": {"is_printing": False, "bytes_printed": 0, "bytes_total": 0, "percent": 0.0},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = {
                "printer": {"ip": "127.0.0.1", "camera_url": "http://127.0.0.1:8080/?action=stream"},
                "server": {"host": "127.0.0.1", "port": 0},
                "camera": {"snapshot_dir": tmpdir, "snapshot_max_count": 10},
                "history": {"temperature_hours": 4.0, "sample_interval_seconds": 1.0},
            }
            server = BridgeServer(config=cfg, client=mock_client, start_background=False)
            port = server.start()
            try:
                server.camera_relay._publish_frame(b"\xff\xd8PLUGINJPEG\xff\xd9")
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/printer/status", timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/history/temperature", timeout=3) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(len(data["samples"]), 1)

                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/camera/snapshots",
                    data=b"",
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3) as resp:
                    self.assertEqual(resp.status, 201)
                    snap_name = json.loads(resp.read().decode("utf-8"))["snapshot"]["filename"]

                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/camera/snapshots/{snap_name}", timeout=3
                ) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.read(), b"\xff\xd8PLUGINJPEG\xff\xd9")
            finally:
                server.stop()

    def test_camera_relay_rejects_non_http_scheme(self) -> None:
        from bridge_services import CameraRelay

        with self.assertRaises(ValueError):
            CameraRelay(camera_url="file:///etc/passwd")

    def test_print_awaiting_confirmation_and_actively_printing_detection(self) -> None:
        from bridge_services import is_actively_printing, is_print_awaiting_confirmation

        printing_99 = {
            "connected": True,
            "machine_status": "BUILDING_FROM_SD",
            "progress": {"is_printing": True, "percent": 99.0},
            "temperatures": {
                "nozzle": {"actual": 220.0, "target": 220.0},
                "bed": {"actual": 55.0, "target": 55.0},
            },
        }
        finishing_100_hot = {
            "connected": True,
            "machine_status": "BUILDING_FROM_SD",
            "progress": {"is_printing": True, "percent": 100.0},
            "temperatures": {
                "nozzle": {"actual": 220.0, "target": 220.0},
                "bed": {"actual": 55.0, "target": 55.0},
            },
        }
        awaiting_ok = {
            "connected": True,
            "machine_status": "BUILDING_FROM_SD",
            "progress": {"is_printing": True, "percent": 100.0},
            "temperatures": {
                "nozzle": {"actual": 180.0, "target": 0.0},
                "bed": {"actual": 54.0, "target": 0.0},
            },
        }
        ready = {
            "connected": True,
            "machine_status": "READY",
            "progress": {"is_printing": False, "percent": 0.0},
            "temperatures": {
                "nozzle": {"actual": 30.0, "target": 0.0},
                "bed": {"actual": 25.0, "target": 0.0},
            },
        }

        self.assertFalse(is_print_awaiting_confirmation(printing_99))
        self.assertTrue(is_actively_printing(printing_99))

        self.assertFalse(is_print_awaiting_confirmation(finishing_100_hot))
        self.assertTrue(is_actively_printing(finishing_100_hot))

        self.assertTrue(is_print_awaiting_confirmation(awaiting_ok))
        self.assertFalse(is_actively_printing(awaiting_ok))

        self.assertFalse(is_print_awaiting_confirmation(ready))
        self.assertFalse(is_actively_printing(ready))

    def test_print_completion_notifier_transitions_and_modes(self) -> None:
        from bridge_services import PrintCompletionNotifier

        def _make_status(
            machine_status: str,
            percent: float,
            nozzle_target: float,
            bed_target: float,
            filename: str | None = "benchy.gx",
        ) -> dict:
            return {
                "connected": True,
                "machine_status": machine_status,
                "current_file": filename,
                "progress": {"is_printing": machine_status == "BUILDING_FROM_SD", "percent": percent},
                "temperatures": {
                    "nozzle": {"actual": 180.0, "target": nozzle_target},
                    "bed": {"actual": 50.0, "target": bed_target},
                },
            }

        os_calls: list[tuple[str, str]] = []
        orca_calls: list[tuple[str, str]] = []

        notifier = PrintCompletionNotifier(
            mode="both",
            os_notify_fn=lambda t, m: (os_calls.append((t, m)) or True),
            orca_notify_fn=lambda t, m: orca_calls.append((t, m)),
            async_dispatch=False,
        )

        # Already awaiting confirmation at startup -> must NOT notify
        self.assertFalse(notifier.observe_status(_make_status("BUILDING_FROM_SD", 100.0, 0.0, 0.0)))
        self.assertEqual(os_calls, [])
        self.assertEqual(orca_calls, [])

        # Active print -> 100% still heating -> awaiting confirmation (fires once)
        self.assertFalse(notifier.observe_status(_make_status("BUILDING_FROM_SD", 50.0, 220.0, 60.0)))
        self.assertFalse(notifier.observe_status(_make_status("BUILDING_FROM_SD", 100.0, 220.0, 60.0)))
        self.assertTrue(notifier.observe_status(_make_status("BUILDING_FROM_SD", 100.0, 0.0, 0.0)))
        self.assertEqual(len(os_calls), 1)
        self.assertEqual(len(orca_calls), 1)
        self.assertIn("benchy.gx", os_calls[0][1])

        # Subsequent polls while still awaiting confirmation -> no duplicate
        self.assertFalse(notifier.observe_status(_make_status("BUILDING_FROM_SD", 100.0, 0.0, 0.0)))
        self.assertEqual(len(os_calls), 1)

        # User presses OK -> READY -> new print -> paused -> cancelled (READY) -> no notify
        self.assertFalse(notifier.observe_status(_make_status("READY", 0.0, 0.0, 0.0, None)))
        self.assertFalse(notifier.observe_status(_make_status("BUILDING_FROM_SD", 20.0, 210.0, 60.0, "cube.gx")))
        self.assertFalse(notifier.observe_status(_make_status("PAUSED", 20.0, 210.0, 60.0, "cube.gx")))
        self.assertFalse(notifier.observe_status(_make_status("READY", 0.0, 0.0, 0.0, None)))
        self.assertEqual(len(os_calls), 1)

        # Next print completes via BUILDING_COMPLETED -> fires again
        self.assertFalse(notifier.observe_status(_make_status("BUILDING_FROM_SD", 80.0, 210.0, 60.0, "box.gx")))
        self.assertTrue(notifier.observe_status(_make_status("BUILDING_COMPLETED", 100.0, 0.0, 0.0, "box.gx")))
        self.assertEqual(len(os_calls), 2)
        self.assertEqual(len(orca_calls), 2)

        # Mode filtering: none / os / orca
        for mode, expect_os, expect_orca in (
            ("none", 0, 0),
            ("os", 1, 0),
            ("orca", 0, 1),
        ):
            oc: list[tuple[str, str]] = []
            rc: list[tuple[str, str]] = []
            n = PrintCompletionNotifier(
                mode=mode,
                os_notify_fn=lambda t, m, _oc=oc: (_oc.append((t, m)) or True),
                orca_notify_fn=lambda t, m, _rc=rc: _rc.append((t, m)),
                async_dispatch=False,
            )
            n.notify("T", "M")
            self.assertEqual(len(oc), expect_os, f"mode={mode}")
            self.assertEqual(len(rc), expect_orca, f"mode={mode}")

    def test_send_os_notification_windows_uses_fixed_command_and_stdin(self) -> None:
        import base64
        from bridge_services import WINDOWS_TOAST_COMMAND, send_os_notification

        captured: dict = {}

        class _FakeProc:
            returncode = 0

            def communicate(self, input=None, timeout=None):  # noqa: A002
                captured["stdin"] = input
                captured["timeout"] = timeout
                return (b"", b"")

        def _fake_popen(args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            return _FakeProc()

        ok = send_os_notification(
            "印刷が完了しました",
            "test_part.gx",
            platform="win32",
            popen_fn=_fake_popen,
        )
        self.assertTrue(ok)
        self.assertEqual(captured["args"], WINDOWS_TOAST_COMMAND)
        script_text = captured["stdin"].decode("utf-8")
        self.assertIn("ToastNotificationManager", script_text)
        self.assertIn(base64.b64encode("印刷が完了しました".encode("utf-8")).decode("ascii"), script_text)
        self.assertIn(base64.b64encode("test_part.gx".encode("utf-8")).decode("ascii"), script_text)

    def test_temperature_history_rejects_out_of_range_samples(self) -> None:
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
        self.assertTrue(
            hist.record(
                {
                    "connected": True,
                    "temperatures": {
                        "nozzle": {"actual": 210.0, "target": 210.0},
                        "bed": {"actual": 60.0, "target": 60.0},
                    },
                },
                now=1002.0,
            )
        )
        self.assertEqual(len(hist.get_samples(now=1003.0)), 1)

    def test_local_web_ui_includes_api_key_temp_and_timeout_guards(self) -> None:
        html = (Path(__file__).resolve().parent.parent / "templates" / "index.html").read_text(
            encoding="utf-8"
        )
        for token in (
            "if (shouldOpen && !wasOpen)",
            "TEMP_MAX_C = 350",
            "sanitizeTempSample",
            "STREAM_STALL_TIMEOUT_MS",
            "SNAPSHOT_FETCH_TIMEOUT_MS",
            "new AbortController()",
        ):
            self.assertIn(token, html)


if __name__ == "__main__":
    unittest.main()

"""Unit tests for scripts/adv4_cli.py."""

from __future__ import annotations

import io
import json
import os
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import scripts.adv4_cli as adv4_cli


SAMPLE_MACHINE = {
    "type": "machine",
    "name": "Flashforge Adventurer 4 0.4 nozzle",
    "from": "User",
    "inherits": "",
    "nozzle_diameter": ["0.4"],
    "retraction_length": ["5.5"],
}

SAMPLE_PROCESS = {
    "type": "process",
    "name": "0.20mm FP5 Adv4 0.4mm PLA Standard",
    "from": "User",
    "inherits": "",
    "layer_height": "0.2",
    "outer_wall_speed": "25",
}

SAMPLE_FILAMENT = {
    "type": "filament",
    "name": "FP5 Adv4 0.4mm PLA",
    "from": "User",
    "inherits": "",
    "filament_type": ["PLA"],
    "nozzle_temperature": ["220"],
    "nozzle_temperature_initial_layer": ["220"],
    "hot_plate_temp": ["55"],
    "filament_flow_ratio": ["0.94"],
    "filament_retraction_length": ["5.5"],
}

SAMPLE_GCODE = (
    "; estimated printing time (normal mode) = 12m 34s\n"
    "; filament used [mm] = 1234.5\n"
    "; layer_height = 0.2\n"
    "; outer_wall_speed = 25\n"
    "M140 S55\n"
    "M104 S205\n"
    "G28\n"
)


class TestAdv4CliConfigAndProfiles(unittest.TestCase):
    def test_config_precedence_cli_over_env_over_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "config.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "printer": {"ip": "10.0.0.1", "port": 8899},
                        "cli": {"orca_bin": "/opt/from-file/orca-slicer"},
                    }
                ),
                encoding="utf-8",
            )
            parser = adv4_cli.build_parser()
            args = parser.parse_args(
                ["--config", str(cfg_file), "--ip", "10.0.0.3", "status"]
            )
            with mock.patch.dict(
                os.environ,
                {
                    "XDG_CONFIG_HOME": tmp,
                    "ADV4_IP": "10.0.0.2",
                    "ORCA_SLICER_BIN": "/usr/local/bin/orca-slicer",
                },
                clear=False,
            ):
                cfg = adv4_cli.load_cli_config(args)

            self.assertEqual(cfg["printer"]["ip"], "10.0.0.3")
            self.assertEqual(cfg["cli"]["orca_bin"], "/usr/local/bin/orca-slicer")
            client = adv4_cli.build_client(cfg)
            self.assertEqual(client.host, "10.0.0.3")
            self.assertEqual(client.port, 8899)

    def test_user_xdg_env_file_loaded_and_overridden_by_process_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            xdg_dir = Path(tmp) / "xdg"
            env_dir = xdg_dir / "flashforge-adv4"
            env_dir.mkdir(parents=True)
            (env_dir / "env").write_text(
                '# comment\n'
                'export ADV4_PROXY_URL="http://192.168.1.99:8000"\n'
                "ADV4_PROXY_API_KEY='file-secret'\n",
                encoding="utf-8",
            )
            cfg_file = Path(tmp) / "config.json"
            cfg_file.write_text(json.dumps({"printer": {"ip": "10.0.0.1"}}), encoding="utf-8")

            parser = adv4_cli.build_parser()
            args = parser.parse_args(["--config", str(cfg_file), "status"])
            clean_env = {
                k: v
                for k, v in os.environ.items()
                if k not in {"ADV4_PROXY_URL", "A4_PROXY_URL", "ADV4_PROXY_API_KEY"}
            }
            clean_env["XDG_CONFIG_HOME"] = str(xdg_dir)
            with mock.patch.dict(os.environ, clean_env, clear=True):
                cfg = adv4_cli.load_cli_config(args)
            self.assertTrue(cfg["proxy"]["enabled"])
            self.assertEqual(cfg["proxy"]["url"], "http://192.168.1.99:8000")
            self.assertEqual(cfg["proxy"]["api_key"], "file-secret")

            # Process environment variable overrides env file
            clean_env["ADV4_PROXY_API_KEY"] = "env-override"
            with mock.patch.dict(os.environ, clean_env, clear=True):
                cfg2 = adv4_cli.load_cli_config(args)
            self.assertEqual(cfg2["proxy"]["api_key"], "env-override")

    def test_discover_profiles_filters_by_type_and_query(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "m.json").write_text(json.dumps(SAMPLE_MACHINE), encoding="utf-8")
            (root / "p.json").write_text(json.dumps(SAMPLE_PROCESS), encoding="utf-8")
            (root / "f.json").write_text(json.dumps(SAMPLE_FILAMENT), encoding="utf-8")
            (root / "invalid.json").write_text("{not json", encoding="utf-8")

            all_items = adv4_cli.discover_profiles([root])
            self.assertEqual(len(all_items), 3)

            pla_filaments = adv4_cli.discover_profiles(
                [root], profile_type="filament", query="adv4 pla"
            )
            self.assertEqual(len(pla_filaments), 1)
            self.assertEqual(pla_filaments[0]["name"], "FP5 Adv4 0.4mm PLA")

    def test_apply_overrides_and_safety_validation(self) -> None:
        profiles = {
            "machine": SAMPLE_MACHINE,
            "process": SAMPLE_PROCESS,
            "filament": SAMPLE_FILAMENT,
        }
        overrides = adv4_cli.parse_set_assignments(
            [
                "nozzle_temperature=205",
                "layer_height=0.16",
                "filament:filament_flow_ratio=0.96",
            ]
        )
        merged, applied = adv4_cli.apply_overrides(profiles, overrides)
        self.assertEqual(merged["filament"]["nozzle_temperature"], ["205"])
        self.assertEqual(merged["filament"]["filament_flow_ratio"], ["0.96"])
        self.assertEqual(merged["process"]["layer_height"], "0.16")
        self.assertIn("nozzle_temperature", applied["filament"])
        self.assertEqual(adv4_cli.validate_safety(merged), [])

        # Metadata range_high=265 should not trigger violation when print temp is 240
        abs_merged, _ = adv4_cli.apply_overrides(
            profiles,
            {
                "nozzle_temperature": "240",
                "nozzle_temperature_initial_layer": "240",
                "nozzle_temperature_range_high": "265",
            },
        )
        self.assertEqual(adv4_cli.validate_safety(abs_merged, max_nozzle_temp=240.0), [])

        unsafe_merged, _ = adv4_cli.apply_overrides(
            profiles, {"nozzle_temperature": "280", "filament_flow_ratio": "2.0"}
        )
        violations = adv4_cli.validate_safety(unsafe_merged, max_nozzle_temp=240.0)
        self.assertEqual(len(violations), 2)


class TestAdv4CliTestModelsAnd3mf(unittest.TestCase):
    def test_generate_all_test_stl_kinds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for kind in ("retraction", "cube", "overhang", "first-layer", "bed-level"):
                out = Path(tmp) / f"{kind}.stl"
                info = adv4_cli.generate_test_stl(kind, out)
                self.assertTrue(out.is_file())
                raw = out.read_bytes()
                tri_count = struct.unpack("<I", raw[80:84])[0]
                self.assertEqual(tri_count, info["triangles"])
                self.assertEqual(len(raw), 84 + tri_count * 50)

    def test_extract_gcode_from_3mf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "benchy.gcode.3mf"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("Metadata/plate_1.gcode", SAMPLE_GCODE)
            name, data = adv4_cli.extract_gcode_from_file(archive, plate_index=1)
            self.assertEqual(name, "benchy.gcode")
            self.assertIn(b"M104 S205", data)

    def test_inject_gcode_thumbnail_decodable_by_flashforge_client(self) -> None:
        from flashforge_client import _extract_thumbnail_bmp_pixels_from_text

        gcode = (
            "; HEADER_BLOCK_START\n"
            "; generated by OrcaSlicer\n"
            "; HEADER_BLOCK_END\n"
            "; EXECUTABLE_BLOCK_START\n"
            "M82\n"
            "G92 E0\n"
            ";Z:0.2\n"
            "G1 X-10 Y-10 Z0.2 F3000\n"
            "G1 X10 Y-10 E1.0\n"
            "G1 X10 Y10 E2.0\n"
            "G1 X-10 Y10 E3.0\n"
            "G1 X-10 Y-10 E4.0\n"
            ";Z:10.0\n"
            "G1 X-10 Y-10 Z10.0 F3000\n"
            "G1 X10 Y10 E5.0\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "plate_1.gcode"
            p.write_text(gcode, encoding="utf-8")
            injected = adv4_cli.inject_gcode_thumbnail(p, filament_color="#EF5350")
            self.assertTrue(injected)
            # Second call should be a no-op (already has thumbnail)
            self.assertFalse(adv4_cli.inject_gcode_thumbnail(p, filament_color="#EF5350"))

            updated = p.read_text(encoding="utf-8")
            self.assertIn("; thumbnail begin 80x60 ", updated)
            pixels = _extract_thumbnail_bmp_pixels_from_text(updated)
            self.assertIsNotNone(pixels)
            assert pixels is not None
            self.assertEqual(len(pixels), 80 * 60 * 3)


class TestAdv4CliSliceAndIteration(unittest.TestCase):
    def _write_profiles(self, root: Path) -> tuple[Path, Path, Path, Path]:
        m = root / "machine.json"
        p = root / "process.json"
        f = root / "filament.json"
        stl = root / "model.stl"
        m.write_text(json.dumps(SAMPLE_MACHINE), encoding="utf-8")
        p.write_text(json.dumps(SAMPLE_PROCESS), encoding="utf-8")
        f.write_text(json.dumps(SAMPLE_FILAMENT), encoding="utf-8")
        adv4_cli.generate_test_stl("cube", stl)
        return m, p, f, stl

    def test_slice_dry_run_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            m, p, f, stl = self._write_profiles(root)
            run_dir = root / "run1"
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = adv4_cli.main(
                    [
                        "--json",
                        "slice",
                        str(stl),
                        "--machine",
                        str(m),
                        "--process",
                        str(p),
                        "--filament",
                        str(f),
                        "--set",
                        "nozzle_temperature=210",
                        "--run-dir",
                        str(run_dir),
                        "--dry-run",
                    ]
                )
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["dry_run"])
            self.assertEqual(payload["overrides"]["nozzle_temperature"], "210")
            self.assertIn("--load-settings", payload["command"])
            self.assertIn("--slice", payload["command"])

    def test_slice_executes_inherits_from_run_and_exports_profile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            m, p, f, stl = self._write_profiles(root)
            run1 = root / "run1"
            run2 = root / "run2"
            export_dir = root / "exported"

            def fake_run(cmd: list[str], **_kwargs: object) -> mock.Mock:
                out_idx = cmd.index("--outputdir") + 1
                out_dir = Path(cmd[out_idx])
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / "plate_1.gcode").write_text(SAMPLE_GCODE, encoding="utf-8")
                return mock.Mock(returncode=0, stdout="ok", stderr="")

            with mock.patch("shutil.which", return_value="/usr/bin/orca-slicer"), mock.patch(
                "subprocess.run", side_effect=fake_run
            ):
                buf1 = io.StringIO()
                with mock.patch("sys.stdout", buf1):
                    rc1 = adv4_cli.main(
                        [
                            "--json",
                            "slice",
                            str(stl),
                            "--machine",
                            str(m),
                            "--process",
                            str(p),
                            "--filament",
                            str(f),
                            "--set",
                            "nozzle_temperature=210",
                            "--run-dir",
                            str(run1),
                        ]
                    )
                self.assertEqual(rc1, 0)
                res1 = json.loads(buf1.getvalue())
                self.assertEqual(res1["metadata"]["estimated_print_time_seconds"], 754)
                self.assertEqual(res1["metadata"]["nozzle_temp_c"], 205)

                # Second iteration inherits from run1 and overrides retraction
                buf2 = io.StringIO()
                with mock.patch("sys.stdout", buf2):
                    rc2 = adv4_cli.main(
                        [
                            "--json",
                            "slice",
                            "--from-run",
                            str(run1),
                            "--set",
                            "filament_retraction_length=6.0",
                            "--run-dir",
                            str(run2),
                        ]
                    )
                self.assertEqual(rc2, 0)
                res2 = json.loads(buf2.getvalue())
                self.assertEqual(res2["overrides"]["nozzle_temperature"], "210")
                self.assertEqual(res2["overrides"]["filament_retraction_length"], "6.0")

            # Export tuned profile from run2
            buf3 = io.StringIO()
            with mock.patch("sys.stdout", buf3):
                rc3 = adv4_cli.main(
                    [
                        "--json",
                        "export-profile",
                        "--from-run",
                        str(run2),
                        "--name",
                        "Adv4 PLA Tuned",
                        "--type",
                        "filament",
                        "--out-dir",
                        str(export_dir),
                    ]
                )
            self.assertEqual(rc3, 0)
            exported_path = export_dir / "Adv4 PLA Tuned.json"
            self.assertTrue(exported_path.is_file())
            exported_data = json.loads(exported_path.read_text(encoding="utf-8"))
            self.assertEqual(exported_data["nozzle_temperature"], ["210"])
            self.assertEqual(exported_data["filament_retraction_length"], ["6.0"])
            self.assertEqual(exported_data["from"], "User")

    def test_from_run_handles_corrupted_and_non_object_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_run = Path(tmp) / "bad_run"
            bad_run.mkdir()
            (bad_run / "manifest.json").write_text("{corrupt json", encoding="utf-8")
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = adv4_cli.main(["--json", "slice", "--from-run", str(bad_run), "--dry-run"])
            self.assertEqual(rc, 1)
            self.assertIn("Failed to parse parent run manifest", json.loads(buf.getvalue())["error"])

            (bad_run / "manifest.json").write_text("[1, 2, 3]", encoding="utf-8")
            buf2 = io.StringIO()
            with mock.patch("sys.stdout", buf2):
                rc2 = adv4_cli.main(["--json", "slice", "--from-run", str(bad_run), "--dry-run"])
            self.assertEqual(rc2, 1)
            self.assertIn("must be a JSON object", json.loads(buf2.getvalue())["error"])

    def test_export_profile_handles_malformed_and_mismatched_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_run = Path(tmp) / "bad_run"
            pdir = bad_run / "profiles"
            pdir.mkdir(parents=True)
            out_dir = Path(tmp) / "out"

            (pdir / "filament.json").write_text("{corrupt", encoding="utf-8")
            buf1 = io.StringIO()
            with mock.patch("sys.stdout", buf1):
                rc1 = adv4_cli.main(
                    [
                        "--json",
                        "export-profile",
                        "--from-run",
                        str(bad_run),
                        "--name",
                        "Test",
                        "--type",
                        "filament",
                        "--out-dir",
                        str(out_dir),
                    ]
                )
            self.assertEqual(rc1, 1)
            self.assertIn("Failed to parse filament profile", json.loads(buf1.getvalue())["error"])

            (pdir / "filament.json").write_text(json.dumps(["not-a-dict"]), encoding="utf-8")
            buf2 = io.StringIO()
            with mock.patch("sys.stdout", buf2):
                rc2 = adv4_cli.main(
                    [
                        "--json",
                        "export-profile",
                        "--from-run",
                        str(bad_run),
                        "--name",
                        "Test",
                        "--type",
                        "filament",
                        "--out-dir",
                        str(out_dir),
                    ]
                )
            self.assertEqual(rc2, 1)
            self.assertIn("must be a JSON object", json.loads(buf2.getvalue())["error"])

            (pdir / "filament.json").write_text(
                json.dumps({"type": "process", "name": "Wrong"}), encoding="utf-8"
            )
            buf3 = io.StringIO()
            with mock.patch("sys.stdout", buf3):
                rc3 = adv4_cli.main(
                    [
                        "--json",
                        "export-profile",
                        "--from-run",
                        str(bad_run),
                        "--name",
                        "Test",
                        "--type",
                        "filament",
                        "--out-dir",
                        str(out_dir),
                    ]
                )
            self.assertEqual(rc3, 1)
            self.assertIn("Profile type mismatch", json.loads(buf3.getvalue())["error"])

    def test_inspect_gcode_metadata_uses_bounded_head_tail_reads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "large.gcode"
            head = "; estimated printing time (normal mode) = 5m 0s\nM140 S100\nM104 S235\n"
            middle = "; middle noise\n" * 200
            tail = "; filament used [mm] = 500.0\n; layer_height = 0.2\n"
            raw = (head + middle + tail).encode("utf-8")
            p.write_bytes(raw)

            meta = adv4_cli.inspect_gcode_metadata(p, scan_bytes=256)
            self.assertEqual(meta["size_bytes"], len(raw))
            self.assertEqual(meta["estimated_print_time_seconds"], 300)
            self.assertEqual(meta["filament_used_mm"], 500)
            self.assertEqual(meta["nozzle_temp_c"], 235)
            self.assertEqual(meta["bed_temp_c"], 100)


class TestAdv4CliPrinterAndCamera(unittest.TestCase):
    def test_send_checks_busy_and_always_closes_client(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gcode_path = Path(tmp) / "part.gcode"
            gcode_path.write_text(SAMPLE_GCODE, encoding="utf-8")

            fake_client = mock.Mock()
            fake_client.get_full_status.return_value = {
                "machine_status": "READY",
                "move_mode": "READY",
                "progress": {"bytes_printed": 0, "bytes_total": 100, "percent": 0.0},
            }
            fake_client.send_file.return_value = "part.gx"

            buf = io.StringIO()
            with mock.patch("scripts.adv4_cli.build_client", return_value=fake_client), mock.patch(
                "sys.stdout", buf
            ):
                rc = adv4_cli.main(
                    ["--json", "send", str(gcode_path), "--start", "--no-progress"]
                )
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["remote_file"], "0:/user/part.gx")
            self.assertTrue(payload["started"])
            fake_client.send_file.assert_called_once()
            fake_client.close.assert_called_once()

            # Busy printer should fail safely and still close client
            fake_client.reset_mock()
            fake_client.get_full_status.return_value = {
                "machine_status": "BUILDING_FROM_SD",
                "move_mode": "MOVING",
                "progress": {"bytes_printed": 20, "bytes_total": 100, "percent": 20.0},
            }
            err_buf = io.StringIO()
            with mock.patch("scripts.adv4_cli.build_client", return_value=fake_client), mock.patch(
                "sys.stdout", err_buf
            ):
                rc_busy = adv4_cli.main(["--json", "send", str(gcode_path), "--start"])
            self.assertEqual(rc_busy, 1)
            self.assertIn("currently printing", json.loads(err_buf.getvalue())["error"])
            fake_client.send_file.assert_not_called()
            fake_client.close.assert_called_once()

    def test_snapshot_captures_single_jpeg_and_toggles_led(self) -> None:
        jpeg_frame = b"\xff\xd8\xff\xe0FAKEJPEG\xff\xd9"
        stream_bytes = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpeg_frame + b"\r\n"

        class FakeResp:
            def __init__(self, data: bytes) -> None:
                self._bio = io.BytesIO(data)

            def read(self, n: int = -1) -> bytes:
                return self._bio.read(n)

            def __enter__(self) -> FakeResp:
                return self

            def __exit__(self, *args: object) -> None:
                pass

        fake_client = mock.Mock()
        fake_client.get_status.return_value = {"led": False}
        with tempfile.TemporaryDirectory() as tmp:
            out_jpg = Path(tmp) / "snap.jpg"
            buf = io.StringIO()
            with mock.patch("scripts.adv4_cli.build_client", return_value=fake_client), mock.patch(
                "urllib.request.urlopen", return_value=FakeResp(stream_bytes)
            ), mock.patch("time.sleep"), mock.patch("sys.stdout", buf):
                rc = adv4_cli.main(
                    ["--json", "snapshot", "--led", "--out", str(out_jpg)]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(out_jpg.read_bytes(), jpeg_frame)
            self.assertEqual(
                fake_client.set_led.call_args_list,
                [mock.call(True), mock.call(False)],
            )
            fake_client.close.assert_called_once()

            # LED should still be restored to off if snapshot capture fails
            fake_client.reset_mock()
            fake_client.get_status.return_value = {"led": False}
            err_buf = io.StringIO()
            with mock.patch("scripts.adv4_cli.build_client", return_value=fake_client), mock.patch(
                "urllib.request.urlopen", side_effect=OSError("camera offline")
            ), mock.patch("time.sleep"), mock.patch("sys.stdout", err_buf):
                rc_fail = adv4_cli.main(
                    ["--json", "snapshot", "--led", "--out", str(out_jpg)]
                )
            self.assertEqual(rc_fail, 1)
            self.assertEqual(
                fake_client.set_led.call_args_list,
                [mock.call(True), mock.call(False)],
            )
            fake_client.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Linux/headless CLI for OrcaSlicer + Flashforge Adventurer 4 print tuning & sending.

Zero external dependencies (Python standard library + repository modules only).
Designed for both direct terminal use and AI-assisted iterative print tuning.
"""

from __future__ import annotations

import argparse
import base64
import copy
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
import zlib
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bridge_services import JPEG_EOI, JPEG_SOI  # noqa: E402
from flashforge_client import (  # noqa: E402
    DEFAULT_METADATA_SCAN_BYTES,
    FlashforgeClient,
    FlashforgeError,
    _decode_scan_window,
    _extract_xgcode_header_from_text,
)
from proxy_client import ProxyFlashforgeClient, normalize_proxy_url  # noqa: E402


def is_print_awaiting_confirmation(status: dict[str, Any]) -> bool:
    """Return True when ADV4 finished a job and awaits touchscreen confirmation."""
    st = status.get("status") if isinstance(status.get("status"), dict) else status
    machine = str(st.get("machine_status") or "").strip().upper()
    move = str(st.get("move_mode") or "").strip().upper()
    prog = status.get("progress") or {}
    percent = float(prog.get("percent") or 0.0)
    if machine == "BUILDING_COMPLETED":
        return True
    if machine == "BUILDING_FROM_SD" and move == "READY" and percent >= 100.0:
        return True
    return False


def is_actively_printing(status: dict[str, Any]) -> bool:
    """Return True when ADV4 is actively printing or paused mid-job."""
    if is_print_awaiting_confirmation(status):
        return False
    st = status.get("status") if isinstance(status.get("status"), dict) else status
    machine = str(st.get("machine_status") or "").strip().upper()
    move = str(st.get("move_mode") or "").strip().upper()
    if machine in {"BUILDING_FROM_SD", "PAUSED"}:
        return True
    return move in {"MOVING", "PAUSED", "HOMING"}

DEFAULT_MAX_3MF_BYTES = 256 * 1024 * 1024
DEFAULT_MAX_NOZZLE_TEMP = 240.0
DEFAULT_MAX_BED_TEMP = 110.0
_PLATE_GCODE_RE = re.compile(r"^Metadata/plate_\d+\.gcode$")

_FILAMENT_KEY_PREFIXES = (
    "filament_",
    "nozzle_temperature",
    "hot_plate_temp",
    "textured_plate_temp",
    "cool_plate_temp",
    "eng_plate_temp",
    "fan_",
    "overhang_fan_",
    "close_fan_",
    "full_fan_",
    "slow_down_",
    "temperature_vitrification",
)
_MACHINE_KEY_PREFIXES = (
    "machine_",
    "printer_",
    "printable_",
    "nozzle_diameter",
    "nozzle_type",
    "bed_exclude_area",
    "gcode_flavor",
    "thumbnails",
)
_NOZZLE_TEMP_KEYS = {
    "nozzle_temperature",
    "nozzle_temperature_initial_layer",
}
_BED_TEMP_KEYS = {
    "hot_plate_temp",
    "hot_plate_temp_initial_layer",
    "textured_plate_temp",
    "textured_plate_temp_initial_layer",
    "cool_plate_temp",
    "cool_plate_temp_initial_layer",
    "eng_plate_temp",
    "eng_plate_temp_initial_layer",
}


class CliError(RuntimeError):
    """Expected user/runtime CLI error."""


# ---------------------------------------------------------------------------
# Configuration helpers
# ---------------------------------------------------------------------------


def resolve_user_env_path() -> Path:
    """Return the XDG user env file path (~/.config/flashforge-adv4/env)."""
    xdg_raw = os.getenv("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg_raw).expanduser() if xdg_raw else (Path.home() / ".config")
    return base / "flashforge-adv4" / "env"


def load_env_file(path: Path | None = None) -> dict[str, str]:
    """Parse KEY=VALUE lines (supporting optional 'export ' and quotes) from a user env file."""
    target = path or resolve_user_env_path()
    try:
        if not target.is_file():
            return {}
        text = target.read_text(encoding="utf-8")
    except OSError:
        return {}

    parsed: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key:
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
            val = val[1:-1]
        parsed[key] = val
    return parsed


def load_cli_config(args: argparse.Namespace) -> dict[str, Any]:
    """Load config.json (or config-example.json) and apply user env file + env + CLI overrides."""
    config_path: Path | None = None
    if getattr(args, "config", None):
        config_path = Path(args.config).expanduser()
        if not config_path.is_file():
            raise CliError(f"Config file not found: {config_path}")
    else:
        for candidate in (REPO_ROOT / "config.json", REPO_ROOT / "config-example.json"):
            if candidate.is_file():
                config_path = candidate
                break

    raw: dict[str, Any] = {}
    if config_path is not None:
        try:
            loaded = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        except Exception as exc:
            raise CliError(f"Failed to parse config {config_path}: {exc}") from exc

    file_env = load_env_file()

    def _get_env(name: str) -> str | None:
        return os.getenv(name) or file_env.get(name) or None

    printer = dict(raw.get("printer") or {})
    proxy = dict(raw.get("proxy") or {})
    cli = dict(raw.get("cli") or {})
    safety = dict(cli.get("safety") or {})
    xgcode = dict(raw.get("xgcode") or {})

    ip = (
        getattr(args, "ip", None)
        or _get_env("ADV4_IP")
        or _get_env("PRINTER_IP")
        or printer.get("ip")
        or "192.168.1.100"
    )
    port_raw = (
        getattr(args, "port", None)
        or _get_env("ADV4_PORT")
        or _get_env("PRINTER_PORT")
        or printer.get("port")
        or 8899
    )
    timeout_raw = getattr(args, "timeout", None) or printer.get("timeout") or 5.0
    transfer_timeout_raw = (
        getattr(args, "transfer_timeout", None)
        or printer.get("transfer_timeout")
        or 30.0
    )
    camera_url = (
        getattr(args, "camera_url", None)
        or _get_env("ADV4_CAMERA_URL")
        or _get_env("CAMERA_URL")
        or printer.get("camera_url")
        or f"http://{ip}:8080/?action=stream"
    )
    direct_flag = bool(getattr(args, "direct", False))
    cli_proxy_url = getattr(args, "proxy_url", None)
    env_proxy_url = _get_env("ADV4_PROXY_URL") or _get_env("A4_PROXY_URL")
    cfg_proxy_url = str(proxy.get("url") or "").strip()
    if direct_flag:
        proxy_enabled = False
        proxy_url = ""
    elif cli_proxy_url:
        proxy_enabled = True
        try:
            proxy_url = normalize_proxy_url(cli_proxy_url)
        except ValueError as exc:
            raise CliError(f"Invalid --proxy-url: {exc}") from exc
    elif env_proxy_url:
        proxy_enabled = True
        try:
            proxy_url = normalize_proxy_url(env_proxy_url)
        except ValueError as exc:
            raise CliError(f"Invalid ADV4_PROXY_URL/A4_PROXY_URL: {exc}") from exc
    elif bool(proxy.get("enabled")) and cfg_proxy_url:
        proxy_enabled = True
        try:
            proxy_url = normalize_proxy_url(cfg_proxy_url)
        except ValueError as exc:
            raise CliError(f"Invalid proxy.url in config: {exc}") from exc
    else:
        proxy_enabled = False
        proxy_url = cfg_proxy_url

    proxy_api_key = (
        getattr(args, "proxy_api_key", None)
        or _get_env("ADV4_PROXY_API_KEY")
        or str(proxy.get("api_key") or "").strip()
        or None
    )
    orca_bin = (
        getattr(args, "orca_bin", None)
        or _get_env("ORCA_SLICER_BIN")
        or cli.get("orca_bin")
        or "orca-slicer"
    )

    return {
        "config_path": str(config_path) if config_path else None,
        "printer": {
            "ip": str(ip).strip(),
            "port": int(port_raw),
            "timeout": float(timeout_raw),
            "transfer_timeout": float(transfer_timeout_raw),
            "camera_url": str(camera_url).strip(),
        },
        "proxy": {
            "enabled": proxy_enabled,
            "url": proxy_url,
            "api_key": proxy_api_key,
        },
        "xgcode": {
            "metadata_scan_bytes": xgcode.get(
                "metadata_scan_bytes", DEFAULT_METADATA_SCAN_BYTES
            ),
        },
        "cli": {
            "orca_bin": str(orca_bin).strip(),
            "machine_profile": str(
                cli.get(
                    "machine_profile",
                    "profiles/machine/Flashforge Adventurer 4 0.4 nozzle.json",
                )
                or ""
            ).strip(),
            "process_profile": str(cli.get("process_profile") or "").strip(),
            "filament_profile": str(cli.get("filament_profile") or "").strip(),
            "runs_dir": str(cli.get("runs_dir") or "runs").strip(),
            "safety": {
                "max_nozzle_temp": float(
                    safety.get("max_nozzle_temp", DEFAULT_MAX_NOZZLE_TEMP)
                ),
                "max_bed_temp": float(safety.get("max_bed_temp", DEFAULT_MAX_BED_TEMP)),
            },
        },
    }


def resolve_repo_path(path_str: str) -> Path:
    """Resolve a relative path against CWD first, then REPO_ROOT."""
    p = Path(path_str).expanduser()
    if p.is_absolute() or p.exists():
        return p.resolve()
    repo_candidate = REPO_ROOT / p
    if repo_candidate.exists():
        return repo_candidate.resolve()
    return p


def build_client(cfg: dict[str, Any]) -> FlashforgeClient | ProxyFlashforgeClient:
    p = cfg["printer"]
    proxy = cfg.get("proxy") or {}
    if proxy.get("enabled") and proxy.get("url"):
        return ProxyFlashforgeClient(
            base_url=proxy["url"],
            api_key=proxy.get("api_key"),
            timeout=p["timeout"],
            transfer_timeout=max(float(p["transfer_timeout"]), 120.0),
            metadata_scan_bytes=cfg["xgcode"]["metadata_scan_bytes"],
        )
    return FlashforgeClient(
        host=p["ip"],
        port=p["port"],
        timeout=p["timeout"],
        transfer_timeout=p["transfer_timeout"],
        metadata_scan_bytes=cfg["xgcode"]["metadata_scan_bytes"],
    )


# ---------------------------------------------------------------------------
# Profile discovery, override merging, and safety validation
# ---------------------------------------------------------------------------


def default_profile_dirs() -> list[Path]:
    candidates = [
        REPO_ROOT / "profiles",
        REPO_ROOT / "dist" / "flashprint-adv4-orcaslicer",
        REPO_ROOT / "dist" / "orca-flashforge-filaments-adv4",
        REPO_ROOT / "dist" / "orca-flashforge-filaments",
    ]
    return [d for d in candidates if d.is_dir()]


def discover_profiles(
    search_dirs: list[Path] | None = None,
    profile_type: str | None = None,
    query: str | None = None,
) -> list[dict[str, Any]]:
    """Scan directories for OrcaSlicer machine/process/filament JSON profiles."""
    dirs = search_dirs if search_dirs is not None else default_profile_dirs()
    type_filter = (profile_type or "").strip().lower()
    query_tokens = [t.lower() for t in (query or "").split() if t.strip()]

    seen: set[Path] = set()
    results: list[dict[str, Any]] = []

    for base_dir in dirs:
        if not base_dir.is_dir():
            continue
        for path in sorted(base_dir.rglob("*.json")):
            resolved = path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            ptype = str(data.get("type") or "").strip().lower()
            if ptype not in {"machine", "process", "filament"}:
                continue
            if type_filter and ptype != type_filter:
                continue

            name = str(data.get("name") or path.stem)
            filament_type = data.get("filament_type")
            if isinstance(filament_type, list):
                filament_type_str = ",".join(str(x) for x in filament_type)
            else:
                filament_type_str = str(filament_type or "")

            haystack = f"{name} {path.name} {filament_type_str}".lower()
            if query_tokens and not all(tok in haystack for tok in query_tokens):
                continue

            entry: dict[str, Any] = {
                "type": ptype,
                "name": name,
                "path": str(resolved),
            }
            if filament_type_str:
                entry["filament_type"] = filament_type_str
            if "layer_height" in data:
                entry["layer_height"] = data["layer_height"]
            if "nozzle_diameter" in data:
                entry["nozzle_diameter"] = data["nozzle_diameter"]
            if "nozzle_temperature" in data:
                entry["nozzle_temperature"] = data["nozzle_temperature"]
            if "filament_max_volumetric_speed" in data:
                entry["filament_max_volumetric_speed"] = data[
                    "filament_max_volumetric_speed"
                ]
            results.append(entry)

    results.sort(key=lambda item: (item["type"], item["name"].lower(), item["path"]))
    return results


def parse_set_assignments(
    set_args: list[str] | None, override_json_path: str | None = None
) -> dict[str, Any]:
    """Parse --override-json and --set key=value items into a flat dict."""
    overrides: dict[str, Any] = {}
    if override_json_path:
        path = Path(override_json_path).expanduser()
        if not path.is_file():
            raise CliError(f"Override JSON file not found: {path}")
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise CliError(f"Failed to parse override JSON {path}: {exc}") from exc
        if not isinstance(loaded, dict):
            raise CliError("Override JSON must be a JSON object")
        overrides.update(loaded)

    for raw in set_args or []:
        if "=" not in raw:
            raise CliError(f"Invalid --set format (expected key=value): {raw}")
        key, val_str = raw.split("=", 1)
        key = key.strip()
        if not key:
            raise CliError(f"Empty key in --set: {raw}")
        overrides[key] = val_str.strip()
    return overrides


def _coerce_profile_value(existing: Any, raw_value: Any) -> Any:
    """Match OrcaSlicer JSON value shape (string vs list of strings)."""
    if isinstance(existing, list):
        if isinstance(raw_value, list):
            return [str(v) for v in raw_value]
        text = str(raw_value)
        if len(existing) > 1 and "," in text:
            return [part.strip() for part in text.split(",")]
        return [text]
    if isinstance(raw_value, list):
        return [str(v) for v in raw_value]
    return str(raw_value)


def _guess_profile_target(key: str, profiles: dict[str, dict[str, Any]]) -> str:
    for section in ("filament", "process", "machine"):
        if key in profiles[section]:
            return section
    if key.startswith(_FILAMENT_KEY_PREFIXES):
        return "filament"
    if key.startswith(_MACHINE_KEY_PREFIXES):
        return "machine"
    return "process"


def apply_overrides(
    profiles: dict[str, dict[str, Any]], overrides: dict[str, Any]
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Apply key=value overrides onto deep-copied profiles and return (merged, applied)."""
    merged = {k: copy.deepcopy(v) for k, v in profiles.items()}
    applied: dict[str, dict[str, Any]] = {"machine": {}, "process": {}, "filament": {}}

    for full_key, raw_value in overrides.items():
        if ":" in full_key:
            target, key = full_key.split(":", 1)
            target = target.strip().lower()
            key = key.strip()
            if target not in applied:
                raise CliError(
                    f"Unknown override target '{target}' in '{full_key}' "
                    "(expected machine, process, or filament)"
                )
        else:
            key = full_key.strip()
            target = _guess_profile_target(key, merged)

        existing = merged[target].get(key)
        coerced = _coerce_profile_value(existing, raw_value)
        # Filament settings in OrcaSlicer are usually single-element string arrays.
        if existing is None and target == "filament" and not isinstance(coerced, list):
            coerced = [coerced]
        merged[target][key] = coerced
        applied[target][key] = coerced

    return merged, applied


def _extract_numeric_values(value: Any) -> list[float]:
    items = value if isinstance(value, list) else [value]
    nums: list[float] = []
    for item in items:
        text = str(item).strip().rstrip("%")
        try:
            nums.append(float(text))
        except ValueError:
            continue
    return nums


def validate_safety(
    profiles: dict[str, dict[str, Any]],
    *,
    max_nozzle_temp: float = DEFAULT_MAX_NOZZLE_TEMP,
    max_bed_temp: float = DEFAULT_MAX_BED_TEMP,
) -> list[str]:
    """Validate hardware safety bounds across merged profiles. Returns violation messages."""
    violations: list[str] = []

    for section, data in profiles.items():
        for key in _NOZZLE_TEMP_KEYS:
            if key not in data:
                continue
            for temp in _extract_numeric_values(data[key]):
                if temp < 0 or temp > max_nozzle_temp:
                    violations.append(
                        f"{section}.{key}={temp:g}C exceeds safe nozzle limit (0..{max_nozzle_temp:g}C)"
                    )

        for key in _BED_TEMP_KEYS:
            if key not in data:
                continue
            for temp in _extract_numeric_values(data[key]):
                if temp < 0 or temp > max_bed_temp:
                    violations.append(
                        f"{section}.{key}={temp:g}C exceeds safe bed limit (0..{max_bed_temp:g}C)"
                    )

        if "filament_flow_ratio" in data:
            for ratio in _extract_numeric_values(data["filament_flow_ratio"]):
                if not (0.5 <= ratio <= 1.5):
                    violations.append(
                        f"{section}.filament_flow_ratio={ratio:g} outside safe range (0.5..1.5)"
                    )

        for retract_key in ("filament_retraction_length", "retraction_length"):
            if retract_key in data:
                for length in _extract_numeric_values(data[retract_key]):
                    if not (0.0 <= length <= 15.0):
                        violations.append(
                            f"{section}.{retract_key}={length:g}mm outside safe range (0..15mm)"
                        )

    return violations


# ---------------------------------------------------------------------------
# Pure-Python calibration STL generator
# ---------------------------------------------------------------------------


def _tri_normal(
    v1: tuple[float, float, float],
    v2: tuple[float, float, float],
    v3: tuple[float, float, float],
) -> tuple[float, float, float]:
    ux, uy, uz = v2[0] - v1[0], v2[1] - v1[1], v2[2] - v1[2]
    vx, vy, vz = v3[0] - v1[0], v3[1] - v1[1], v3[2] - v1[2]
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    mag = math.sqrt(nx * nx + ny * ny + nz * nz)
    if mag == 0.0:
        return (0.0, 0.0, 0.0)
    return (nx / mag, ny / mag, nz / mag)


def _add_box(
    tris: list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]],
    x0: float,
    y0: float,
    z0: float,
    x1: float,
    y1: float,
    z1: float,
) -> None:
    p000 = (x0, y0, z0)
    p100 = (x1, y0, z0)
    p110 = (x1, y1, z0)
    p010 = (x0, y1, z0)
    p001 = (x0, y0, z1)
    p101 = (x1, y0, z1)
    p111 = (x1, y1, z1)
    p011 = (x0, y1, z1)

    faces = [
        (p000, p010, p110, p100),  # bottom (-Z)
        (p001, p101, p111, p011),  # top (+Z)
        (p000, p100, p101, p001),  # front (-Y)
        (p010, p011, p111, p110),  # back (+Y)
        (p000, p001, p011, p010),  # left (-X)
        (p100, p110, p111, p101),  # right (+X)
    ]
    for a, b, c, d in faces:
        tris.append((a, b, c))
        tris.append((a, c, d))


def _write_binary_stl(
    out_path: Path,
    tris: list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]],
    header_text: str,
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    header = header_text.encode("ascii", errors="ignore")[:80].ljust(80, b"\x00")
    with out_path.open("wb") as fh:
        fh.write(header)
        fh.write(struct.pack("<I", len(tris)))
        for v1, v2, v3 in tris:
            n = _tri_normal(v1, v2, v3)
            fh.write(
                struct.pack(
                    "<12fH",
                    n[0], n[1], n[2],
                    v1[0], v1[1], v1[2],
                    v2[0], v2[1], v2[2],
                    v3[0], v3[1], v3[2],
                    0,
                )
            )


def generate_test_stl(kind: str, out_path: Path, first_layer_height: float = 0.2) -> dict[str, Any]:
    """Generate a compact binary STL calibration model."""
    tris: list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]] = []
    kind = kind.strip().lower()

    if kind == "cube":
        _add_box(tris, -10.0, -10.0, 0.0, 10.0, 10.0, 20.0)
        dims = [20.0, 20.0, 20.0]
        desc = "20x20x20mm calibration cube"
    elif kind == "retraction":
        # Base plate 40x12x2mm + two 6x6x28mm towers (24mm clear gap)
        _add_box(tris, -20.0, -6.0, 0.0, 20.0, 6.0, 2.0)
        _add_box(tris, -18.0, -3.0, 2.0, -12.0, 3.0, 30.0)
        _add_box(tris, 12.0, -3.0, 2.0, 18.0, 3.0, 30.0)
        dims = [40.0, 12.0, 30.0]
        desc = "Dual-tower retraction/stringing test (24mm gap)"
    elif kind == "overhang":
        # Base 36x14x2mm + two pillars + 20mm bridge + stepped overhang shelf
        _add_box(tris, -18.0, -7.0, 0.0, 18.0, 7.0, 2.0)
        _add_box(tris, -16.0, -5.0, 2.0, -10.0, 5.0, 16.0)
        _add_box(tris, 10.0, -5.0, 2.0, 16.0, 5.0, 16.0)
        _add_box(tris, -16.0, -5.0, 16.0, 16.0, 5.0, 18.4)
        # Stepped overhang tabs on right pillar
        _add_box(tris, 16.0, -4.0, 6.0, 19.0, 4.0, 8.0)
        _add_box(tris, 16.0, -4.0, 11.0, 21.0, 4.0, 13.0)
        dims = [39.0, 14.0, 18.4]
        desc = "20mm bridge and stepped overhang test"
    elif kind == "first-layer":
        h = max(0.1, float(first_layer_height))
        _add_box(tris, -30.0, -30.0, 0.0, 30.0, 30.0, h)
        dims = [60.0, 60.0, h]
        desc = f"60x60x{h:g}mm first-layer adhesion/flow patch"
    elif kind == "bed-level":
        h = max(0.1, float(first_layer_height))
        half = 12.5  # 25x25mm patch per point
        for cx in (-75.0, 0.0, 75.0):
            for cy in (-65.0, 0.0, 65.0):
                _add_box(tris, cx - half, cy - half, 0.0, cx + half, cy + half, h)
        dims = [175.0, 155.0, h]
        desc = f"9-point (3x3) bed leveling test grid (25x25x{h:g}mm patches, 175x155mm span)"
    else:
        raise CliError(
            f"Unknown test model kind '{kind}' (choose: retraction, cube, overhang, first-layer, bed-level)"
        )

    _write_binary_stl(out_path, tris, f"adv4_cli test-model: {kind}")
    return {
        "kind": kind,
        "path": str(out_path.resolve()),
        "description": desc,
        "dimensions_mm": dims,
        "triangles": len(tris),
    }


# ---------------------------------------------------------------------------
# G-code / 3MF helpers & metadata parsing
# ---------------------------------------------------------------------------


def extract_gcode_from_file(
    source_path: Path,
    plate_index: int = 1,
    max_bytes: int = DEFAULT_MAX_3MF_BYTES,
) -> tuple[str, bytes]:
    """Read .gcode/.gx directly or safely extract Metadata/plate_<N>.gcode from .3mf."""
    path = Path(source_path)
    if not path.is_file():
        raise CliError(f"File not found: {path}")

    if path.suffix.lower() == ".3mf":
        with zipfile.ZipFile(path, "r") as zf:
            target = f"Metadata/plate_{plate_index}.gcode"
            names = zf.namelist()
            if target not in names:
                matches = [n for n in names if _PLATE_GCODE_RE.match(n)]
                if len(matches) == 1:
                    target = matches[0]
                else:
                    raise CliError(
                        f"Plate {plate_index} G-code not found in 3MF archive: {path}"
                    )
            info = zf.getinfo(target)
            if info.file_size > max_bytes:
                raise CliError(
                    f"Extracted G-code exceeds limit ({info.file_size} > {max_bytes} bytes)"
                )
            chunks: list[bytes] = []
            total = 0
            with zf.open(info, "r") as stream:
                while True:
                    chunk = stream.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise CliError(
                            f"Extracted G-code exceeds limit ({total} > {max_bytes} bytes)"
                        )
                    chunks.append(chunk)
            data = b"".join(chunks)
        stem = path.stem[:-6] if path.stem.lower().endswith(".gcode") else path.stem
        return f"{stem}.gcode", data

    return path.name, path.read_bytes()


def inspect_gcode_metadata(
    gcode_path: Path, scan_bytes: int | None = DEFAULT_METADATA_SCAN_BYTES
) -> dict[str, Any]:
    """Extract estimated print time, filament usage, temps, layer height, and speed."""
    size_bytes = gcode_path.stat().st_size
    if scan_bytes is not None and scan_bytes > 0 and size_bytes > scan_bytes * 2:
        with gcode_path.open("rb") as fh:
            head = fh.read(scan_bytes).decode("utf-8", errors="ignore")
            fh.seek(size_bytes - scan_bytes)
            tail = fh.read(scan_bytes).decode("utf-8", errors="ignore")
        text = f"{head}\n{tail}"
    else:
        text = _decode_scan_window(gcode_path.read_bytes(), scan_bytes)
    header = _extract_xgcode_header_from_text(text)
    return {
        "file": str(gcode_path.resolve()),
        "size_bytes": size_bytes,
        "estimated_print_time_seconds": header.print_time,
        "filament_used_mm": header.filament_0_usage,
        "layer_height_mm": round(header.layer_height / 1000.0, 3)
        if header.layer_height
        else None,
        "print_speed_mm_s": header.print_speed or None,
        "nozzle_temp_c": header.extruder_0_temp or None,
        "bed_temp_c": header.hotbed_temp or None,
        "shell_count": header.perimeter_shells or None,
    }


# ---------------------------------------------------------------------------
# Pure-Python 80x60 isometric G-code thumbnail renderer & injector
# ---------------------------------------------------------------------------

_GCODE_MOVE_RE = re.compile(r"^(?:N\d+\s+)?G0?1\b(.*)$", re.IGNORECASE)
_GCODE_COORD_RE = re.compile(r"\b([XYZE])(-?\d+(?:\.\d+)?)\b", re.IGNORECASE)
_HEX_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")


def _parse_hex_rgb(color: str | None, default: tuple[int, int, int] = (38, 166, 154)) -> tuple[int, int, int]:
    if not color:
        return default
    m = _HEX_COLOR_RE.match(color.strip())
    if not m:
        return default
    val = m.group(1)
    return (int(val[0:2], 16), int(val[2:4], 16), int(val[4:6], 16))


def _encode_png_rgb(width: int, height: int, rgb: bytearray) -> bytes:
    """Encode a raw RGB bytearray (width * height * 3) as a standard 24-bit PNG."""
    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    raw_rows = bytearray()
    stride = width * 3
    for y in range(height):
        raw_rows.append(0)  # filter type 0 (None)
        start = y * stride
        raw_rows.extend(rgb[start : start + stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(raw_rows), level=6))
        + _chunk(b"IEND", b"")
    )


def render_gcode_thumbnail_png(
    gcode_text: str,
    *,
    width: int = 80,
    height: int = 60,
    filament_color: str | None = None,
    max_segments: int = 60000,
) -> bytes | None:
    """Render an isometric 80x60 PNG preview from G-code extrusion moves."""
    segments: list[tuple[float, float, float, float, float]] = []
    x = y = z = e = 0.0
    relative_e = False
    in_executable = False

    for line in gcode_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(";"):
            if stripped.startswith("; EXECUTABLE_BLOCK_START"):
                in_executable = True
            elif stripped.startswith(";Z:"):
                try:
                    z = float(stripped[3:].strip())
                except ValueError:
                    pass
            continue

        code_part = stripped.split(";", 1)[0].strip()
        if not code_part:
            continue
        upper = code_part.upper()
        if upper.startswith("M82"):
            relative_e = False
            continue
        if upper.startswith("M83"):
            relative_e = True
            continue
        if upper.startswith("G92"):
            for axis, val in _GCODE_COORD_RE.findall(code_part):
                if axis.upper() == "E":
                    e = float(val)
            continue

        m = _GCODE_MOVE_RE.match(code_part)
        if not m:
            continue
        nx, ny, nz, ne = x, y, z, e
        has_xy = False
        has_e = False
        for axis, val_s in _GCODE_COORD_RE.findall(m.group(1)):
            a = axis.upper()
            v = float(val_s)
            if a == "X":
                nx = v
                has_xy = True
            elif a == "Y":
                ny = v
                has_xy = True
            elif a == "Z":
                nz = v
            elif a == "E":
                ne = (e + v) if relative_e else v
                has_e = True

        if has_xy and has_e and ne > e + 1e-6 and (in_executable or nz > 0.0):
            segments.append((x, y, nx, ny, nz))
        x, y, z, e = nx, ny, nz, ne

    if not segments:
        return None

    # Downsample uniformly if huge to keep CLI fast
    if len(segments) > max_segments:
        step = max(1, len(segments) // max_segments)
        segments = segments[::step]

    xs = [s[0] for s in segments] + [s[2] for s in segments]
    ys = [s[1] for s in segments] + [s[3] for s in segments]
    zs = [s[4] for s in segments]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    min_z, max_z = min(zs), max(zs)
    cx = (min_x + max_x) * 0.5
    cy = (min_y + max_y) * 0.5
    cz = (min_z + max_z) * 0.5
    z_span = max(max_z - min_z, 1e-3)

    cos_a = math.cos(math.radians(40.0))
    sin_a = math.sin(math.radians(40.0))
    sin_e = math.sin(math.radians(32.0))
    cos_e = math.cos(math.radians(32.0))

    def _project(px: float, py: float, pz: float) -> tuple[float, float, float]:
        dx, dy, dz = px - cx, py - cy, pz - cz
        rx = dx * cos_a - dy * sin_a
        ry = dx * sin_a + dy * cos_a
        u = rx
        v = ry * sin_e + dz * cos_e
        depth = -ry * cos_e + dz * sin_e
        return u, v, depth

    # Compute projected 2D bounds (including base footprint)
    corners = [
        (bx, by, bz)
        for bx in (min_x, max_x)
        for by in (min_y, max_y)
        for bz in (min_z, max_z)
    ]
    proj_corners = [_project(*c) for c in corners]
    min_u = min(p[0] for p in proj_corners)
    max_u = max(p[0] for p in proj_corners)
    min_v = min(p[1] for p in proj_corners)
    max_v = max(p[1] for p in proj_corners)

    pad = 5.0
    span_u = max(max_u - min_u, 1e-3)
    span_v = max(max_v - min_v, 1e-3)
    scale = min((width - 2 * pad) / span_u, (height - 2 * pad) / span_v)
    mid_u = (min_u + max_u) * 0.5
    mid_v = (min_v + max_v) * 0.5

    bg = (32, 36, 42)
    rgb = bytearray(bg * (width * height))
    zbuf = [-1e18] * (width * height)

    def _draw_line(
        p0: tuple[float, float, float],
        p1: tuple[float, float, float],
        color: tuple[int, int, int],
    ) -> None:
        u0, v0, d0 = p0
        u1, v1, d1 = p1
        sx0 = (u0 - mid_u) * scale + width * 0.5
        sy0 = height * 0.5 - (v0 - mid_v) * scale
        sx1 = (u1 - mid_u) * scale + width * 0.5
        sy1 = height * 0.5 - (v1 - mid_v) * scale
        steps = max(1, int(max(abs(sx1 - sx0), abs(sy1 - sy0))))
        r, g, b = color
        for i in range(steps + 1):
            t = i / steps
            ix = int(round(sx0 + (sx1 - sx0) * t))
            iy = int(round(sy0 + (sy1 - sy0) * t))
            if 0 <= ix < width and 0 <= iy < height:
                d = d0 + (d1 - d0) * t
                idx = iy * width + ix
                if d >= zbuf[idx]:
                    zbuf[idx] = d
                    off = idx * 3
                    rgb[off] = r
                    rgb[off + 1] = g
                    rgb[off + 2] = b

    # Subtle base outline at min_z
    base_pts = [
        _project(min_x, min_y, min_z),
        _project(max_x, min_y, min_z),
        _project(max_x, max_y, min_z),
        _project(min_x, max_y, min_z),
    ]
    base_col = (64, 72, 84)
    for i in range(4):
        _draw_line(base_pts[i], base_pts[(i + 1) % 4], base_col)

    base_r, base_g, base_b = _parse_hex_rgb(filament_color)
    for x0, y0, x1, y1, pz in segments:
        h_ratio = (pz - min_z) / z_span
        dx, dy = x1 - x0, y1 - y0
        seg_len = math.hypot(dx, dy) or 1.0
        # Slight directional + height shading for 3D readability
        dir_shade = 0.88 + 0.16 * ((dx / seg_len) * 0.7 - (dy / seg_len) * 0.7)
        shade = (0.62 + 0.45 * h_ratio) * dir_shade
        col = (
            max(0, min(255, int(base_r * shade))),
            max(0, min(255, int(base_g * shade))),
            max(0, min(255, int(base_b * shade))),
        )
        _draw_line(_project(x0, y0, pz), _project(x1, y1, pz), col)

    return _encode_png_rgb(width, height, rgb)


def inject_gcode_thumbnail(
    gcode_path: Path,
    *,
    filament_color: str | None = None,
    width: int = 80,
    height: int = 60,
) -> bool:
    """Inject a '; thumbnail begin 80x60' PNG block into G-code if none exists."""
    text = gcode_path.read_text(encoding="utf-8", errors="ignore")
    if re.search(r";\s*thumbnail\s+begin\b", text, re.IGNORECASE):
        return False

    png_bytes = render_gcode_thumbnail_png(
        text, width=width, height=height, filament_color=filament_color
    )
    if not png_bytes:
        return False

    b64 = base64.b64encode(png_bytes).decode("ascii")
    wrapped = "\n".join(f"; {b64[i : i + 78]}" for i in range(0, len(b64), 78))
    block = (
        "\n; THUMBNAIL_BLOCK_START\n;\n"
        f"; thumbnail begin {width}x{height} {len(b64)}\n"
        f"{wrapped}\n"
        "; thumbnail end\n"
        "; THUMBNAIL_BLOCK_END\n"
    )

    marker = "; HEADER_BLOCK_END"
    idx = text.find(marker)
    if idx != -1:
        insert_at = idx + len(marker)
        if insert_at < len(text) and text[insert_at] == "\r":
            insert_at += 1
        if insert_at < len(text) and text[insert_at] == "\n":
            insert_at += 1
        new_text = text[:insert_at] + block + text[insert_at:]
    else:
        new_text = block.lstrip("\n") + text

    gcode_path.write_text(new_text, encoding="utf-8")
    return True


# ---------------------------------------------------------------------------
# Camera snapshot helper (stdlib-only MJPEG single-frame capture)
# ---------------------------------------------------------------------------


def capture_mjpeg_snapshot(
    camera_url: str,
    out_path: Path,
    timeout: float = 10.0,
    max_read_bytes: int = 8 * 1024 * 1024,
) -> dict[str, Any]:
    """Read a single JPEG frame from an MJPEG HTTP stream and write it to out_path."""
    if not camera_url.startswith(("http://", "https://")):
        raise CliError(f"Unsupported camera URL scheme: {camera_url}")

    req = urllib.request.Request(camera_url, headers={"User-Agent": "adv4-cli/0.1"})
    buf = bytearray()
    total_read = 0
    deadline = time.monotonic() + timeout
    frame: bytes | None = None

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            while time.monotonic() < deadline and total_read < max_read_bytes:
                chunk = resp.read(16384)
                if not chunk:
                    break
                total_read += len(chunk)
                buf.extend(chunk)
                soi = buf.find(JPEG_SOI)
                if soi == -1:
                    if len(buf) > 4:
                        del buf[:-2]
                    continue
                if soi > 0:
                    del buf[:soi]
                eoi = buf.find(JPEG_EOI, 2)
                if eoi != -1:
                    frame = bytes(buf[: eoi + 2])
                    break
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise CliError(f"Failed to capture camera snapshot from {camera_url}: {exc}") from exc

    if frame is None:
        raise CliError(
            f"Timed out waiting for a complete JPEG frame from {camera_url}"
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(frame)
    return {
        "path": str(out_path.resolve()),
        "bytes": len(frame),
        "camera_url": camera_url,
    }


# ---------------------------------------------------------------------------
# Printer operations
# ---------------------------------------------------------------------------


def _make_progress_printer(enabled: bool) -> Any:
    if not enabled:
        return None

    def _cb(sent: int, total: int) -> None:
        pct = (sent / total * 100.0) if total else 100.0
        sys.stderr.write(f"\rUploading: {pct:5.1f}% ({sent}/{total} bytes)")
        if sent >= total:
            sys.stderr.write("\n")
        sys.stderr.flush()

    return _cb


def send_file_to_printer(
    cfg: dict[str, Any],
    source_path: Path,
    *,
    start_print: bool = False,
    remote_name: str | None = None,
    plate: int = 1,
    force: bool = False,
    show_progress: bool = True,
    wait: bool = False,
    poll_interval: float = 5.0,
    snapshot_interval: float = 0.0,
    snapshot_dir: Path | None = None,
) -> dict[str, Any]:
    """Upload .gcode/.gx/.3mf to ADV4, optionally start printing and wait."""
    filename, data = extract_gcode_from_file(source_path, plate_index=plate)
    if remote_name:
        filename = remote_name

    client = build_client(cfg)
    try:
        if not force:
            status = client.get_full_status()
            if is_actively_printing(status):
                raise CliError(
                    "Printer is currently printing. Pass --force to override this safety check."
                )
            if is_print_awaiting_confirmation(status):
                raise CliError(
                    "Printer is awaiting completion confirmation on its touchscreen "
                    "(remove previous print first, or pass --force)."
                )

        remote_saved = client.send_file(
            filename=filename,
            data=data,
            start_print=start_print,
            progress_callback=_make_progress_printer(show_progress),
        )
        result: dict[str, Any] = {
            "source_file": str(source_path.resolve()),
            "remote_file": f"0:/user/{remote_saved}",
            "bytes": len(data),
            "started": bool(start_print),
        }

        if wait and start_print:
            result["wait"] = _wait_for_print_loop(
                client=client,
                cfg=cfg,
                poll_interval=poll_interval,
                snapshot_interval=snapshot_interval,
                snapshot_dir=snapshot_dir,
            )
        return result
    except FlashforgeError as exc:
        raise CliError(str(exc)) from exc
    finally:
        client.close()


def _wait_for_print_loop(
    *,
    client: FlashforgeClient | ProxyFlashforgeClient,
    cfg: dict[str, Any],
    poll_interval: float = 5.0,
    snapshot_interval: float = 0.0,
    snapshot_dir: Path | None = None,
    timeout: float = 0.0,
) -> dict[str, Any]:
    started_at = time.monotonic()
    last_snap_at = 0.0
    snapshots: list[str] = []
    seen_active = False

    while True:
        status = client.get_full_status()
        active = is_actively_printing(status)
        if active:
            seen_active = True

        now = time.monotonic()
        if (
            snapshot_interval > 0
            and snapshot_dir is not None
            and (now - last_snap_at) >= snapshot_interval
        ):
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            snap_path = snapshot_dir / f"snap_{stamp}.jpg"
            try:
                if isinstance(client, ProxyFlashforgeClient):
                    frame = client.get_snapshot(with_led=False)
                    snap_path.parent.mkdir(parents=True, exist_ok=True)
                    snap_path.write_bytes(frame)
                else:
                    capture_mjpeg_snapshot(cfg["printer"]["camera_url"], snap_path)
                snapshots.append(str(snap_path.resolve()))
                last_snap_at = now
            except (CliError, FlashforgeError):
                pass

        if not active and (seen_active or is_print_awaiting_confirmation(status)):
            return {
                "completed": True,
                "elapsed_seconds": round(now - started_at, 1),
                "final_status": status,
                "snapshots": snapshots,
            }

        if timeout > 0 and (now - started_at) >= timeout:
            return {
                "completed": False,
                "timed_out": True,
                "elapsed_seconds": round(now - started_at, 1),
                "final_status": status,
                "snapshots": snapshots,
            }

        time.sleep(max(0.5, poll_interval))


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------


def _emit(payload: Any, as_json: bool, human_lines: list[str] | None = None) -> int:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif human_lines is not None:
        for line in human_lines:
            print(line)
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_profiles(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    dirs = (
        [Path(d).expanduser().resolve() for d in args.profile_dir]
        if args.profile_dir
        else default_profile_dirs()
    )
    items = discover_profiles(
        search_dirs=dirs, profile_type=args.type, query=args.search
    )
    lines = [
        f"[{item['type']:8s}] {item['name']}  ({item['path']})" for item in items
    ] or ["No matching profiles found."]
    return _emit({"count": len(items), "profiles": items}, args.json, lines)


def cmd_test_model(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    out = Path(args.out).expanduser() if args.out else Path("out") / f"test_{args.kind}.stl"
    info = generate_test_stl(
        args.kind, out, first_layer_height=args.first_layer_height
    )
    lines = [
        f"Generated {info['kind']} test model: {info['path']}",
        f"  {info['description']} ({info['triangles']} triangles)",
    ]
    return _emit(info, args.json, lines)


def _load_json_profile(path: Path, expected_type: str) -> dict[str, Any]:
    if not path.is_file():
        raise CliError(f"{expected_type.capitalize()} profile not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise CliError(f"Failed to parse {expected_type} profile {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise CliError(f"{expected_type.capitalize()} profile must be a JSON object: {path}")
    return data


def _resolve_orca_command(
    orca_bin: str,
    model_path: Path,
    machine_json: Path,
    process_json: Path,
    filament_json: Path,
    output_dir: Path,
    *,
    plate: int = 0,
    arrange: bool = True,
    orient: bool = False,
    xvfb: bool = False,
    extra_args: list[str] | None = None,
) -> list[str]:
    cmd: list[str] = []
    if xvfb:
        xvfb_bin = shutil.which("xvfb-run")
        if not xvfb_bin:
            raise CliError("--xvfb requested, but 'xvfb-run' was not found in PATH")
        cmd.extend([xvfb_bin, "-a"])

    cmd.extend(
        [
            orca_bin,
            "--load-settings",
            f"{machine_json};{process_json}",
            "--load-filaments",
            str(filament_json),
            "--slice",
            str(plate),
            "--outputdir",
            str(output_dir),
        ]
    )
    if arrange:
        cmd.extend(["--arrange", "1"])
    if orient:
        cmd.extend(["--orient", "1"])
    if extra_args:
        cmd.extend(extra_args)
    cmd.append(str(model_path))
    return cmd


def cmd_slice(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    parent_manifest: dict[str, Any] = {}
    parent_run_dir: Path | None = None
    if args.from_run:
        parent_run_dir = Path(args.from_run).expanduser().resolve()
        manifest_path = parent_run_dir / "manifest.json"
        if not manifest_path.is_file():
            raise CliError(f"Parent run manifest not found: {manifest_path}")
        try:
            loaded_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CliError(f"Failed to parse parent run manifest {manifest_path}: {exc}") from exc
        if not isinstance(loaded_manifest, dict):
            raise CliError(f"Parent run manifest must be a JSON object: {manifest_path}")
        parent_manifest = loaded_manifest

    model_str = args.model or parent_manifest.get("model")
    if not model_str:
        raise CliError("Model path is required (or inherit it via --from-run)")
    model_path = resolve_repo_path(model_str)
    if not model_path.is_file() and not args.dry_run:
        raise CliError(f"Model file not found: {model_path}")

    machine_str = (
        args.machine
        or parent_manifest.get("base_profiles", {}).get("machine")
        or cfg["cli"]["machine_profile"]
    )
    process_str = (
        args.process
        or parent_manifest.get("base_profiles", {}).get("process")
        or cfg["cli"]["process_profile"]
    )
    filament_str = (
        args.filament
        or parent_manifest.get("base_profiles", {}).get("filament")
        or cfg["cli"]["filament_profile"]
    )

    if not machine_str or not process_str or not filament_str:
        raise CliError(
            "machine, process, and filament profiles are required "
            "(pass --machine/--process/--filament, --from-run, or set defaults in config.json)"
        )

    machine_path = resolve_repo_path(machine_str)
    process_path = resolve_repo_path(process_str)
    filament_path = resolve_repo_path(filament_str)

    base_profiles = {
        "machine": _load_json_profile(machine_path, "machine"),
        "process": _load_json_profile(process_path, "process"),
        "filament": _load_json_profile(filament_path, "filament"),
    }

    inherited_overrides = dict(parent_manifest.get("overrides") or {})
    new_overrides = parse_set_assignments(args.set, args.override_json)
    combined_overrides = {**inherited_overrides, **new_overrides}

    merged_profiles, applied_overrides = apply_overrides(
        base_profiles, combined_overrides
    )

    if not args.allow_unsafe:
        safety = cfg["cli"]["safety"]
        violations = validate_safety(
            merged_profiles,
            max_nozzle_temp=safety["max_nozzle_temp"],
            max_bed_temp=safety["max_bed_temp"],
        )
        if violations:
            raise CliError(
                "Safety validation failed:\n  - "
                + "\n  - ".join(violations)
                + "\nPass --allow-unsafe to override."
            )

    if args.run_dir:
        run_dir = Path(args.run_dir).expanduser().resolve()
    else:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        suffix = f"_{re.sub(r'[^A-Za-z0-9_-]+', '_', args.tag).strip('_')}" if args.tag else ""
        runs_root = Path(cfg["cli"]["runs_dir"]).expanduser()
        if not runs_root.is_absolute():
            runs_root = (REPO_ROOT / runs_root).resolve()
        run_dir = runs_root / f"{stamp}{suffix}"

    profiles_dir = run_dir / "profiles"
    output_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else run_dir / "output"

    machine_out = profiles_dir / "machine.json"
    process_out = profiles_dir / "process.json"
    filament_out = profiles_dir / "filament.json"

    orca_bin = cfg["cli"]["orca_bin"]
    orca_cmd = _resolve_orca_command(
        orca_bin=orca_bin,
        model_path=model_path,
        machine_json=machine_out,
        process_json=process_out,
        filament_json=filament_out,
        output_dir=output_dir,
        plate=args.plate,
        arrange=not args.no_arrange,
        orient=args.orient,
        xvfb=args.xvfb,
        extra_args=args.extra_arg,
    )

    manifest: dict[str, Any] = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "run_dir": str(run_dir),
        "parent_run": str(parent_run_dir) if parent_run_dir else None,
        "model": str(model_path),
        "base_profiles": {
            "machine": str(machine_path),
            "process": str(process_path),
            "filament": str(filament_path),
        },
        "overrides": combined_overrides,
        "applied_overrides": applied_overrides,
        "command": orca_cmd,
        "dry_run": bool(args.dry_run),
        "gcode_files": [],
        "metadata": None,
        "upload": None,
    }

    if args.dry_run:
        lines = [
            f"[dry-run] run_dir: {run_dir}",
            f"[dry-run] command: {' '.join(orca_cmd)}",
        ]
        if combined_overrides:
            lines.append(f"[dry-run] overrides: {json.dumps(combined_overrides, ensure_ascii=False)}")
        return _emit(manifest, args.json, lines)

    profiles_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    machine_out.write_text(
        json.dumps(merged_profiles["machine"], ensure_ascii=False, indent=4) + "\n",
        encoding="utf-8",
    )
    process_out.write_text(
        json.dumps(merged_profiles["process"], ensure_ascii=False, indent=4) + "\n",
        encoding="utf-8",
    )
    filament_out.write_text(
        json.dumps(merged_profiles["filament"], ensure_ascii=False, indent=4) + "\n",
        encoding="utf-8",
    )

    resolved_bin = shutil.which(orca_bin) or (orca_bin if Path(orca_bin).is_file() else None)
    if not resolved_bin:
        raise CliError(
            f"OrcaSlicer executable '{orca_bin}' not found. "
            "Install OrcaSlicer or pass --orca-bin / set ORCA_SLICER_BIN."
        )

    proc = subprocess.run(
        orca_cmd,
        capture_output=True,
        text=True,
        check=False,
    )
    manifest["returncode"] = proc.returncode
    if proc.returncode != 0:
        hint = ""
        if sys.platform.startswith("linux") and not os.getenv("DISPLAY") and not args.xvfb:
            hint = " (Hint: DISPLAY is unset; try passing --xvfb if OrcaSlicer requires a display)"
        stderr_tail = (proc.stderr or proc.stdout or "").strip()[-800:]
        (run_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        raise CliError(f"orca-slicer exited with code {proc.returncode}{hint}:\n{stderr_tail}")

    gcode_files = sorted(output_dir.rglob("*.gcode"))
    filament_color_raw = merged_profiles["filament"].get("default_filament_colour")
    filament_color = (
        filament_color_raw[0]
        if isinstance(filament_color_raw, list) and filament_color_raw
        else (str(filament_color_raw) if filament_color_raw else None)
    )
    thumbnails_injected = 0
    if not args.no_thumbnail:
        for gf in gcode_files:
            if inject_gcode_thumbnail(gf, filament_color=filament_color):
                thumbnails_injected += 1

    manifest["gcode_files"] = [str(p.resolve()) for p in gcode_files]
    manifest["thumbnails_injected"] = thumbnails_injected
    if gcode_files:
        manifest["metadata"] = inspect_gcode_metadata(
            gcode_files[0], scan_bytes=cfg["xgcode"]["metadata_scan_bytes"]
        )

    if args.send or args.start:
        if not gcode_files:
            raise CliError(f"No .gcode file generated in {output_dir}; cannot send to printer")
        manifest["upload"] = send_file_to_printer(
            cfg,
            gcode_files[0],
            start_print=bool(args.start),
            remote_name=args.remote_name,
            force=args.force,
            show_progress=not args.no_progress and not args.json and sys.stderr.isatty(),
            wait=bool(args.wait),
        )

    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    lines = [f"Slice completed: {run_dir}"]
    for gf in manifest["gcode_files"]:
        lines.append(f"  G-code: {gf}")
    if manifest["metadata"]:
        meta = manifest["metadata"]
        lines.append(
            f"  Est. time: {meta['estimated_print_time_seconds']}s | "
            f"Filament: {meta['filament_used_mm']}mm | "
            f"Nozzle: {meta['nozzle_temp_c']}C | Bed: {meta['bed_temp_c']}C"
        )
    if manifest["upload"]:
        up = manifest["upload"]
        lines.append(
            f"  Sent to ADV4: {up['remote_file']} (started={up['started']})"
        )
    return _emit(manifest, args.json, lines)


def cmd_export_profile(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    run_dir = Path(args.from_run).expanduser().resolve()
    profiles_dir = run_dir / "profiles"
    if not profiles_dir.is_dir():
        raise CliError(f"Run profiles directory not found: {profiles_dir}")

    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    exported: list[dict[str, str]] = []
    targets = [args.type] if args.type else ["filament", "process"]
    safe_base = re.sub(r'[\\/:*?"<>|]+', "_", args.name).strip()
    if not safe_base:
        raise CliError("Profile --name must not be empty")

    for kind in targets:
        src = profiles_dir / f"{kind}.json"
        if not src.is_file():
            continue
        data = _load_json_profile(src, kind)
        embedded_type = str(data.get("type") or "").strip().lower()
        if embedded_type and embedded_type != kind:
            raise CliError(
                f"Profile type mismatch in {src}: expected '{kind}', got '{embedded_type}'"
            )
        preset_name = safe_base if len(targets) == 1 else f"{safe_base} ({kind})"
        data["name"] = preset_name
        data["from"] = "User"
        data["inherits"] = ""
        if kind == "filament":
            data["filament_settings_id"] = [preset_name]
        elif kind == "process":
            data["print_settings_id"] = preset_name
        elif kind == "machine":
            data["printer_settings_id"] = preset_name

        dst = out_dir / f"{preset_name}.json"
        dst.write_text(json.dumps(data, ensure_ascii=False, indent=4) + "\n", encoding="utf-8")
        exported.append({"type": kind, "name": preset_name, "path": str(dst)})

    if not exported:
        raise CliError(f"No matching profile JSONs found in {profiles_dir}")

    lines = [f"Exported [{item['type']}] {item['name']} -> {item['path']}" for item in exported]
    return _emit({"exported": exported}, args.json, lines)


def cmd_send(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    source_path = resolve_repo_path(args.file)
    snap_dir = Path(args.snapshot_dir).expanduser().resolve() if args.snapshot_dir else None
    result = send_file_to_printer(
        cfg,
        source_path,
        start_print=bool(args.start),
        remote_name=args.remote_name,
        plate=args.plate,
        force=args.force,
        show_progress=not args.no_progress and not args.json and sys.stderr.isatty(),
        wait=bool(args.wait),
        poll_interval=args.poll_interval,
        snapshot_interval=args.snapshot_interval,
        snapshot_dir=snap_dir,
    )
    lines = [
        f"Uploaded {result['source_file']} -> {result['remote_file']} ({result['bytes']} bytes)",
        f"Print started: {result['started']}",
    ]
    return _emit(result, args.json, lines)


def cmd_snapshot(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = (
        Path(args.out).expanduser()
        if args.out
        else Path("snapshots") / f"cli_{stamp}.jpg"
    )
    proxy_cfg = cfg.get("proxy") or {}
    if proxy_cfg.get("enabled") and proxy_cfg.get("url"):
        client = build_client(cfg)
        try:
            frame = client.get_snapshot(  # type: ignore[union-attr]
                with_led=bool(args.led), timeout=args.camera_timeout
            )
        except FlashforgeError as exc:
            raise CliError(f"Failed to capture snapshot via HA proxy: {exc}") from exc
        finally:
            client.close()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(frame)
        info = {
            "path": str(out_path.resolve()),
            "bytes": len(frame),
            "camera_url": f"{proxy_cfg['url']}/api/v1/snapshot?with_led={'true' if args.led else 'false'}",
        }
        lines = [f"Saved snapshot: {info['path']} ({info['bytes']} bytes)"]
        return _emit(info, args.json, lines)

    client_direct: Any = None
    turned_led_on = False
    try:
        if args.led:
            client_direct = build_client(cfg)
            try:
                was_led_on = False
                try:
                    status = client_direct.get_status()
                    if isinstance(status, dict) and status.get("led") is True:
                        was_led_on = True
                except FlashforgeError:
                    was_led_on = False
                if not was_led_on:
                    client_direct.set_led(True)
                    turned_led_on = True
                    time.sleep(0.3)
            except FlashforgeError as exc:
                raise CliError(f"Failed to turn on LED: {exc}") from exc

        info = capture_mjpeg_snapshot(
            cfg["printer"]["camera_url"], out_path, timeout=args.camera_timeout
        )
    finally:
        if client_direct is not None:
            try:
                if turned_led_on:
                    try:
                        client_direct.set_led(False)
                    except FlashforgeError:
                        pass
            finally:
                client_direct.close()

    lines = [f"Saved snapshot: {info['path']} ({info['bytes']} bytes)"]
    return _emit(info, args.json, lines)


def cmd_status(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    client = build_client(cfg)
    try:
        status = client.get_full_status()
    except FlashforgeError as exc:
        raise CliError(str(exc)) from exc
    finally:
        client.close()

    temps = status.get("temperatures") or {}
    nozzle = temps.get("nozzle") or temps.get("T0") or {}
    bed = temps.get("bed") or temps.get("B") or {}
    prog = status.get("progress") or {}
    st = status.get("status") if isinstance(status.get("status"), dict) else status
    nozzle_cur = nozzle.get("actual", nozzle.get("current"))
    bed_cur = bed.get("actual", bed.get("current"))
    bytes_done = prog.get("bytes_printed", prog.get("sd_current", 0))
    bytes_total = prog.get("bytes_total", prog.get("sd_total", 0))
    lines = [
        f"State: {st.get('machine_status', 'UNKNOWN')} | Move: {st.get('move_mode', 'UNKNOWN')}",
        f"Nozzle: {nozzle_cur} / {nozzle.get('target')} C | Bed: {bed_cur} / {bed.get('target')} C",
        f"Progress: {prog.get('percent', 0)}% ({bytes_done}/{bytes_total})",
        f"File: {st.get('current_file') or '-'}",
    ]
    return _emit(status, args.json, lines)


def cmd_files(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    client = build_client(cfg)
    try:
        files = client.list_files()
    except FlashforgeError as exc:
        raise CliError(str(exc)) from exc
    finally:
        client.close()

    lines = [f"{item.get('path', item.get('name', ''))}" for item in files] or [
        "No files on printer storage."
    ]
    return _emit({"count": len(files), "files": files}, args.json, lines)


def cmd_control(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    action = args.action
    client = build_client(cfg)
    try:
        if action == "pause":
            resp = client.pause_print()
        elif action == "resume":
            resp = client.resume_print()
        elif action == "cancel":
            resp = client.cancel_print()
        elif action == "led":
            if not args.value or args.value.lower() not in {"on", "off"}:
                raise CliError("control led requires 'on' or 'off'")
            resp = client.set_led(args.value.lower() == "on")
        elif action == "start":
            if not args.value:
                raise CliError("control start requires a remote file path")
            resp = client.start_existing_print(args.value)
        else:
            raise CliError(f"Unsupported control action: {action}")
    except FlashforgeError as exc:
        raise CliError(str(exc)) from exc
    finally:
        client.close()

    payload = {"action": action, "value": args.value, "response": resp.strip()}
    return _emit(payload, args.json, [f"{action}: {payload['response']}"])


# ---------------------------------------------------------------------------
# Argument parser & entrypoint
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="adv4_cli.py",
        description="OrcaSlicer CLI + Flashforge Adventurer 4 print tuning and sending tool.",
    )
    parser.add_argument("--config", help="Path to config.json")
    parser.add_argument("--proxy-url", help="HA proxy base URL (e.g. http://homeassistant.local:8000)")
    parser.add_argument("--proxy-api-key", help="API key for HA proxy (X-Api-Key)")
    parser.add_argument(
        "--direct",
        action="store_true",
        help="Force direct TCP 8899 / camera :8080 connection even if proxy is configured",
    )
    parser.add_argument("--ip", help="Adventurer 4 IP address")
    parser.add_argument("--port", type=int, help="Adventurer 4 TCP port (default: 8899)")
    parser.add_argument("--timeout", type=float, help="Control socket timeout in seconds")
    parser.add_argument("--transfer-timeout", type=float, help="File transfer timeout in seconds")
    parser.add_argument("--camera-url", help="Adventurer 4 MJPEG camera URL")
    parser.add_argument("--orca-bin", help="Path or command name for orca-slicer")
    parser.add_argument("--json", action="store_true", help="Output structured JSON")

    sub = parser.add_subparsers(dest="command", required=True)

    # profiles
    p_prof = sub.add_parser("profiles", help="List/search available OrcaSlicer JSON profiles")
    p_prof.add_argument("--search", help="Keyword filter (space-separated AND match)")
    p_prof.add_argument("--type", choices=["machine", "process", "filament"])
    p_prof.add_argument("--profile-dir", action="append", help="Additional directory to scan")
    p_prof.set_defaults(func=cmd_profiles)

    # test-model
    p_test = sub.add_parser("test-model", help="Generate a compact calibration STL")
    p_test.add_argument(
        "--kind",
        default="retraction",
        choices=["retraction", "cube", "overhang", "first-layer", "bed-level"],
        help="Calibration shape (default: retraction)",
    )
    p_test.add_argument("--out", help="Output STL file path")
    p_test.add_argument(
        "--first-layer-height",
        type=float,
        default=0.2,
        help="Thickness in mm for first-layer patch (default: 0.2)",
    )
    p_test.set_defaults(func=cmd_test_model)

    # slice
    p_slice = sub.add_parser(
        "slice", help="Slice a model with OrcaSlicer CLI using profile overrides"
    )
    p_slice.add_argument("model", nargs="?", help="Input .stl/.3mf file (optional with --from-run)")
    p_slice.add_argument("--machine", help="Machine profile JSON path")
    p_slice.add_argument("--process", help="Process profile JSON path")
    p_slice.add_argument("--filament", help="Filament profile JSON path")
    p_slice.add_argument("--from-run", help="Inherit base profiles and overrides from a previous run dir")
    p_slice.add_argument(
        "--set",
        action="append",
        default=[],
        help="Override parameter as key=value or section:key=value (repeatable)",
    )
    p_slice.add_argument("--override-json", help="JSON file of key=value overrides")
    p_slice.add_argument("--run-dir", help="Explicit directory to store run artifacts")
    p_slice.add_argument("--tag", help="Short label suffix for auto-generated run directory")
    p_slice.add_argument("--output-dir", help="Explicit output directory for G-code")
    p_slice.add_argument("--plate", type=int, default=0, help="OrcaSlicer --slice plate index (0=all)")
    p_slice.add_argument("--no-arrange", action="store_true", help="Disable --arrange 1")
    p_slice.add_argument("--orient", action="store_true", help="Enable --orient 1")
    p_slice.add_argument("--xvfb", action="store_true", help="Wrap orca-slicer with xvfb-run -a")
    p_slice.add_argument("--extra-arg", action="append", default=[], help="Extra flag passed to orca-slicer")
    p_slice.add_argument("--allow-unsafe", action="store_true", help="Bypass hardware safety bounds")
    p_slice.add_argument("--dry-run", action="store_true", help="Print resolved command without slicing")
    p_slice.add_argument("--send", action="store_true", help="Upload generated G-code to ADV4")
    p_slice.add_argument("--start", action="store_true", help="Upload and start printing on ADV4")
    p_slice.add_argument("--wait", action="store_true", help="Wait for print completion after --start")
    p_slice.add_argument("--remote-name", help="Remote filename on ADV4")
    p_slice.add_argument("--force", action="store_true", help="Skip printer busy safety check")
    p_slice.add_argument("--no-progress", action="store_true", help="Suppress upload progress output")
    p_slice.add_argument(
        "--no-thumbnail",
        action="store_true",
        help="Skip automatic 80x60 isometric PNG thumbnail injection",
    )
    p_slice.set_defaults(func=cmd_slice)

    # export-profile
    p_exp = sub.add_parser(
        "export-profile", help="Export tuned settings from a run dir as OrcaSlicer user profile JSON"
    )
    p_exp.add_argument("--from-run", required=True, help="Source run directory")
    p_exp.add_argument("--name", required=True, help="Preset name for exported profile(s)")
    p_exp.add_argument("--type", choices=["machine", "process", "filament"], help="Export only one type")
    p_exp.add_argument("--out-dir", default="out/exported_profiles", help="Destination directory")
    p_exp.set_defaults(func=cmd_export_profile)

    # send
    p_send = sub.add_parser("send", help="Upload .gcode/.gx/.3mf to ADV4")
    p_send.add_argument("file", help="Path to .gcode, .gx, or .3mf file")
    p_send.add_argument("--start", action="store_true", help="Start printing immediately")
    p_send.add_argument("--remote-name", help="Remote filename on ADV4")
    p_send.add_argument("--plate", type=int, default=1, help="Plate index when sending .3mf (default: 1)")
    p_send.add_argument("--force", action="store_true", help="Skip printer busy safety check")
    p_send.add_argument("--no-progress", action="store_true", help="Suppress upload progress output")
    p_send.add_argument("--wait", action="store_true", help="Wait for print completion after --start")
    p_send.add_argument("--poll-interval", type=float, default=5.0, help="Status polling interval (s)")
    p_send.add_argument("--snapshot-interval", type=float, default=0.0, help="Auto-snapshot interval during --wait (s)")
    p_send.add_argument("--snapshot-dir", help="Directory for periodic snapshots during --wait")
    p_send.set_defaults(func=cmd_send)

    # snapshot
    p_snap = sub.add_parser("snapshot", help="Capture a single JPEG frame from ADV4 camera")
    p_snap.add_argument("--out", help="Output JPEG path")
    p_snap.add_argument("--led", action="store_true", help="Turn on printer LED before capturing")
    p_snap.add_argument("--camera-timeout", type=float, default=10.0, help="Camera HTTP timeout (s)")
    p_snap.set_defaults(func=cmd_snapshot)

    # status
    p_stat = sub.add_parser("status", help="Show current ADV4 temperatures, state, and progress")
    p_stat.set_defaults(func=cmd_status)

    # files
    p_files = sub.add_parser("files", help="List files on ADV4 internal storage")
    p_files.set_defaults(func=cmd_files)

    # control
    p_ctrl = sub.add_parser("control", help="Control ADV4 (pause/resume/cancel/start/led)")
    p_ctrl.add_argument("action", choices=["pause", "resume", "cancel", "start", "led"])
    p_ctrl.add_argument("value", nargs="?", help="Value for 'led' (on|off) or 'start' (<remote_path>)")
    p_ctrl.set_defaults(func=cmd_control)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        cfg = load_cli_config(args)
        return args.func(args, cfg)
    except CliError as exc:
        if getattr(args, "json", False):
            print(json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

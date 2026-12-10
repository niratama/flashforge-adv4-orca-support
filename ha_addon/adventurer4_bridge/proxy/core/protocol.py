"""Flashforge Adventurer 4 protocol parsers, binary packet builder, and .gx wrapper.

Self-contained (standard library only) so the HAOS local App can be deployed
standalone under ``/addons/adventurer4_bridge/``.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import logging
import math
import os
import re
import struct
import zlib
from typing import Any

logger = logging.getLogger("adventurer4.protocol")

TEMP_MIN_C = 0.0
TEMP_MAX_C = 350.0

HEADER_MAGIC = b"\x5a\x5a\xa5\xa5"
CHUNK_PAYLOAD_SIZE = 4096
DEFAULT_METADATA_SCAN_BYTES = 131072
_U16_MAX = 0xFFFF
_U32_MAX = 0xFFFFFFFF
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_BMP_BG_BYTE = 0x20
_THUMB_WIDTH = 80
_THUMB_HEIGHT = 60

_PRINT_TIME_LINE_RE = re.compile(
    r"^\s*;\s*estimated printing time(?:\s*\(([^)]*)\))?\s*=\s*(.+?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_TIME_TOKEN_RE = re.compile(r"(\d+)\s*([dhms])", re.IGNORECASE)
_FILAMENT_MM_RE = re.compile(
    r"^\s*;\s*(?:filament used \[mm\]|total filament length \[mm\])\s*[=:]\s*([0-9]+(?:\.[0-9]+)?)",
    re.IGNORECASE | re.MULTILINE,
)
_TEMP_CMD_RE = re.compile(r"^(?:N\d+\s+)?M(104|109|140|190)\b(.*)$", re.IGNORECASE)
_S_PARAM_RE = re.compile(r"\bS(\d+(?:\.\d+)?)\b", re.IGNORECASE)
_T_PARAM_RE = re.compile(r"\bT(\d+)\b", re.IGNORECASE)
_NOZZLE_COMMENT_RE = re.compile(
    r"^\s*;\s*(?:nozzle_temperature|first_layer_temperature)\s*=\s*([0-9]+(?:\.[0-9]+)?)",
    re.IGNORECASE | re.MULTILINE,
)
_BED_COMMENT_RE = re.compile(
    r"^\s*;\s*(?:hot_plate_temp|textured_plate_temp|cool_plate_temp|eng_plate_temp|bed_temperature|first_layer_bed_temperature)\s*=\s*([0-9]+(?:\.[0-9]+)?)",
    re.IGNORECASE | re.MULTILINE,
)
_LAYER_HEIGHT_RE = re.compile(
    r"^\s*;\s*layer_height\s*=\s*([0-9]+(?:\.[0-9]+)?)",
    re.IGNORECASE | re.MULTILINE,
)
_PRINT_SPEED_RE = re.compile(
    r"^\s*;\s*(default_print_speed|outer_wall_speed|inner_wall_speed)\s*=\s*([0-9]+(?:\.[0-9]+)?)",
    re.IGNORECASE | re.MULTILINE,
)
_RAFT_LAYERS_RE = re.compile(r"^\s*;\s*raft_layers\s*=\s*(\d+)", re.IGNORECASE | re.MULTILINE)
_ENABLE_SUPPORT_RE = re.compile(r"^\s*;\s*enable_support\s*=\s*(\d+)", re.IGNORECASE | re.MULTILINE)
_WALL_LOOPS_RE = re.compile(r"^\s*;\s*wall_loops\s*=\s*(\d+)", re.IGNORECASE | re.MULTILINE)
_FILAMENT_TYPE_RE = re.compile(
    r"^\s*;\s*(?:filament_type|right_extruder_material)\s*[=:]\s*(.+?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_FLASHFORGE_MATERIAL_IDS: dict[str, int] = {
    "ABS": 0x00,
    "PLA": 0x01,
    "PC": 0x05,
    "PETG": 0x07,
    "ASA": 0x09,
    "PETG-CF": 0x0E,
    "PETG-CF10": 0x0E,
    "PLA-CF": 0x0F,
    "PLA-CF10": 0x0F,
    "HS PLA": 0x16,
    "HS-PLA": 0x16,
    "PLA-HS": 0x16,
}
_THUMBNAIL_BLOCK_RE = re.compile(
    r";\s*thumbnail\s+begin\s+(\d+)x(\d+)\s+\d+\s*\r?\n(.*?);\s*thumbnail\s+end",
    re.IGNORECASE | re.DOTALL,
)
_FF_LAYER_LINE_RE = re.compile(rb"^;layer:\s*[0-9]+(?:\.[0-9]+)?\s*$", re.MULTILINE)
_FF_LAYER_COUNT_RE = re.compile(rb"^;layer_count:\s*\d+\s*$", re.MULTILINE)
_FF_LAYER_TOTAL_RE = re.compile(rb"^;layer_total_count:\s*\d+\s*$", re.MULTILINE)
_ORCA_TOTAL_LAYERS_RE = re.compile(
    rb"^;\s*(?:total layer number|LAYER_COUNT)\s*:\s*(\d+)\s*$",
    re.MULTILINE | re.IGNORECASE,
)
_ORCA_HEIGHT_LINE_RE = re.compile(rb"^;HEIGHT:\s*([0-9]+(?:\.[0-9]+)?)\s*$")


def sanitize_temperature(
    value: Any,
    *,
    min_c: float = TEMP_MIN_C,
    max_c: float = TEMP_MAX_C,
) -> float | None:
    """Return value as float if within [min_c, max_c], else None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num < min_c or num > max_c:
        return None
    return num


def parse_m105(raw: str) -> dict[str, dict[str, float | None]]:
    """Parse ~M105 temperature response, rejecting out-of-range readings."""
    nozzle_match = re.search(
        r"(?<!\w)T0:\s*([0-9]+(?:\.[0-9]+)?)\s*/\s*([0-9]+(?:\.[0-9]+)?)", raw
    )
    bed_match = re.search(
        r"(?<!\w)B:\s*([0-9]+(?:\.[0-9]+)?)\s*/\s*([0-9]+(?:\.[0-9]+)?)", raw
    )
    raw_nozzle_actual = nozzle_match.group(1) if nozzle_match else None
    raw_nozzle_target = nozzle_match.group(2) if nozzle_match else None
    raw_bed_actual = bed_match.group(1) if bed_match else None
    raw_bed_target = bed_match.group(2) if bed_match else None

    nozzle_actual = sanitize_temperature(raw_nozzle_actual)
    nozzle_target = sanitize_temperature(raw_nozzle_target)
    bed_actual = sanitize_temperature(raw_bed_actual)
    bed_target = sanitize_temperature(raw_bed_target)

    if any(
        raw_val is not None and parsed is None
        for raw_val, parsed in (
            (raw_nozzle_actual, nozzle_actual),
            (raw_nozzle_target, nozzle_target),
            (raw_bed_actual, bed_actual),
            (raw_bed_target, bed_target),
        )
    ):
        logger.warning(
            "Ignoring out-of-range temperature in ~M105 response: %r",
            raw.strip(),
        )
        # Treat the entire reading as untrusted if any field was corrupted
        # (e.g., printer boot-up returning T0:0/0 B:0/1675435).
        return {
            "nozzle": {"actual": None, "target": None},
            "bed": {"actual": None, "target": None},
        }

    return {
        "nozzle": {
            "actual": nozzle_actual,
            "target": nozzle_target,
        },
        "bed": {
            "actual": bed_actual,
            "target": bed_target,
        },
    }


def parse_m27(raw: str) -> dict[str, Any]:
    """Parse ~M27 SD printing progress and layer info."""
    byte_match = re.search(r"SD printing byte\s+(\d+)\s*/\s*(\d+)", raw)
    layer_match = re.search(r"Layer:\s*(\d+)\s*/\s*(\d+)", raw)
    layer_cur = int(layer_match.group(1)) if layer_match else None
    layer_tot = int(layer_match.group(2)) if layer_match else None

    if byte_match:
        printed = int(byte_match.group(1))
        total = int(byte_match.group(2))
        percent = round((printed / total) * 100.0, 1) if total > 0 else 0.0
        return {
            "is_printing": total > 0 and printed < total,
            "bytes_printed": printed,
            "bytes_total": total,
            "percent": percent,
            "layer_current": layer_cur,
            "layer_total": layer_tot,
        }

    pct_match = re.search(r"(\d+(?:\.\d+)?)%", raw)
    percent = round(float(pct_match.group(1)), 1) if pct_match else 0.0
    return {
        "is_printing": False,
        "bytes_printed": 0,
        "bytes_total": 0,
        "percent": percent,
        "layer_current": layer_cur,
        "layer_total": layer_tot,
    }


def parse_m119(raw: str) -> dict[str, Any]:
    """Parse ~M119 machine status, move mode, LED state, and current file."""
    machine_match = re.search(r"MachineStatus:\s*([^\r\n]+)", raw)
    move_match = re.search(r"MoveMode:\s*([^\r\n]+)", raw)
    led_match = re.search(r"LED:\s*(\d+)", raw)
    file_match = re.search(r"CurrentFile:\s*([^\r\n]*)", raw)

    current_file = file_match.group(1).strip() if file_match else None
    if current_file == "":
        current_file = None

    machine_status = machine_match.group(1).strip() if machine_match else "UNKNOWN"
    move_mode = move_match.group(1).strip() if move_match else "UNKNOWN"

    return {
        "machine_status": machine_status,
        "move_mode": move_mode,
        "led": bool(int(led_match.group(1))) if led_match else None,
        "current_file": current_file,
    }


def parse_m115(raw: str) -> dict[str, str]:
    """Parse ~M115 printer info."""
    info: dict[str, str] = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line or line == "ok" or line.startswith("CMD "):
            continue
        if ":" in line:
            key, val = line.split(":", 1)
            info[key.strip()] = val.strip()
    return info


def parse_m114(raw: str) -> dict[str, float | None]:
    """Parse ~M114 current axis coordinates."""
    def _axis(label: str) -> float | None:
        m = re.search(rf"\b{label}:\s*(-?[0-9]+(?:\.[0-9]+)?)", raw)
        return round(float(m.group(1)), 3) if m else None

    return {
        "x": _axis("X"),
        "y": _axis("Y"),
        "z": _axis("Z"),
        "a": _axis("A"),
        "b": _axis("B"),
    }


def map_simple_state(machine_status: str, move_mode: str = "") -> str:
    """Map Adventurer 4 MachineStatus to simplified state string for legacy consumers."""
    code = (machine_status or "").strip().upper()
    move = (move_mode or "").strip().upper()
    if code == "BUILDING_COMPLETED":
        return "completed"
    if code == "BUILDING_FROM_SD":
        return "completed" if move == "READY" else "printing"
    if code == "PAUSED" or move == "PAUSED":
        return "paused"
    if "ERROR" in code:
        return "error"
    return "idle"


def is_print_awaiting_confirmation(status: dict[str, Any]) -> bool:
    """Return True when Adv4 finished printing (100% & nozzle/bed targets == 0) awaiting OK."""
    if not status.get("connected"):
        return False
    machine_status = str(status.get("machine_status") or "").strip().upper()
    if machine_status != "BUILDING_FROM_SD":
        return False
    progress = status.get("progress") or {}
    pct = progress.get("percent")
    if pct is None:
        return False
    try:
        if float(pct) < 100.0:
            return False
    except (TypeError, ValueError):
        return False
    temps = status.get("temperatures") or {}
    nozzle_target = (temps.get("nozzle") or {}).get("target")
    bed_target = (temps.get("bed") or {}).get("target")
    if nozzle_target is None or bed_target is None:
        return False
    try:
        return float(nozzle_target) <= 0.0 and float(bed_target) <= 0.0
    except (TypeError, ValueError):
        return False


def is_actively_printing(status: dict[str, Any]) -> bool:
    """Return True when the printer is actively printing (excluding post-print confirmation wait)."""
    if not status.get("connected"):
        return False
    if is_print_awaiting_confirmation(status):
        return False
    machine_status = str(status.get("machine_status") or "").strip().upper()
    if machine_status == "BUILDING_FROM_SD":
        return True
    progress = status.get("progress") or {}
    return bool(progress.get("is_printing")) and machine_status not in {
        "READY",
        "BUILDING_COMPLETED",
        "PAUSED",
        "PAUSE",
    }


def sanitize_filename(filename: str) -> str:
    """Keep only safe basename for 0:/user/<filename>."""
    base = os.path.basename(filename.strip())
    sanitized = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    return sanitized or "print_job.gcode"


def normalize_storage_path(file_path: str) -> str:
    """Validate and normalize an Adventurer 4 internal storage path (/data/<name>)."""
    raw = file_path.strip()
    if not raw or "\r" in raw or "\n" in raw or "\x00" in raw:
        raise ValueError("Invalid storage file path")
    if raw.startswith("0:/user/"):
        raw = "/data/" + raw[len("0:/user/") :]
    elif not raw.startswith("/data/"):
        raw = "/data/" + raw.lstrip("/")
    name = raw[len("/data/") :]
    if not name or "/" in name or "\\" in name or name in {".", ".."} or ".." in name:
        raise ValueError(f"Unsafe storage file path: {file_path!r}")
    return f"/data/{name}"


def build_transfer_packet(
    seq: int, payload: bytes, crc_trailer: bool = False
) -> bytes:
    """Build a 4112-byte Flashforge packet (for optional packet/trailer transfer modes)."""
    data_length = len(payload)
    if data_length > CHUNK_PAYLOAD_SIZE:
        raise ValueError("Payload size exceeds chunk capacity")
    crc = zlib.crc32(payload) & 0xFFFFFFFF
    padded = payload.ljust(CHUNK_PAYLOAD_SIZE, b"\x00")
    if crc_trailer:
        header = struct.pack(">4sII", HEADER_MAGIC, seq, data_length)
        return header + padded + struct.pack(">I", crc)
    header = struct.pack(">4sIII", HEADER_MAGIC, seq, data_length, crc)
    return header + padded


# ---------------------------------------------------------------------------
# xgcode 1.0 (.gx) wrapper (80x60 24-bit BMP thumbnail + 58-byte header)
# ---------------------------------------------------------------------------


def _clamp_int(value: int, upper: int) -> int:
    return max(0, min(int(value), upper))


def _decode_scan_window(gcode_bytes: bytes, scan_bytes: int | None) -> str:
    if scan_bytes is None or scan_bytes <= 0 or len(gcode_bytes) <= scan_bytes * 2:
        return gcode_bytes.decode("utf-8", errors="ignore")
    head = gcode_bytes[:scan_bytes].decode("utf-8", errors="ignore")
    tail = gcode_bytes[-scan_bytes:].decode("utf-8", errors="ignore")
    return f"{head}\n{tail}"


@dataclass(frozen=True)
class XgcodeHeader:
    print_time: int = 0
    filament_0_usage: int = 0
    filament_1_usage: int = 0
    multi_extruder_type: int = 0
    layer_height: int = 0
    reserved0: int = 0
    perimeter_shells: int = 0
    print_speed: int = 0
    hotbed_temp: int = 0
    extruder_0_temp: int = 0
    extruder_1_temp: int = 0
    reserved1: int = 0xFFFF

    def to_bytes(self, bmp_offset: int, gcode_offset: int) -> bytes:
        return (
            b"xgcode 1.0\n\x00"
            + struct.pack("<IIII", 0, bmp_offset, gcode_offset, gcode_offset)
            + struct.pack(
                "<IIIHHHHHHHHH",
                _clamp_int(self.print_time, _U32_MAX),
                _clamp_int(self.filament_0_usage, _U32_MAX),
                _clamp_int(self.filament_1_usage, _U32_MAX),
                _clamp_int(self.multi_extruder_type, _U16_MAX),
                _clamp_int(self.layer_height, _U16_MAX),
                _clamp_int(self.reserved0, _U16_MAX),
                _clamp_int(self.perimeter_shells, _U16_MAX),
                _clamp_int(self.print_speed, _U16_MAX),
                _clamp_int(self.hotbed_temp, _U16_MAX),
                _clamp_int(self.extruder_0_temp, _U16_MAX),
                _clamp_int(self.extruder_1_temp, _U16_MAX),
                _clamp_int(self.reserved1, _U16_MAX),
            )
        )


def _paeth_predictor(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _decode_png_rgb(png_bytes: bytes) -> tuple[int, int, bytearray] | None:
    if not png_bytes.startswith(_PNG_SIGNATURE):
        return None
    pos = len(_PNG_SIGNATURE)
    width = height = bit_depth = color_type = 0
    palette: bytes | None = None
    trns: bytes | None = None
    idat_parts: list[bytes] = []
    while pos + 12 <= len(png_bytes):
        length = struct.unpack(">I", png_bytes[pos : pos + 4])[0]
        ctype = png_bytes[pos + 4 : pos + 8]
        data_start = pos + 8
        data_end = data_start + length
        if data_end + 4 > len(png_bytes):
            return None
        chunk = png_bytes[data_start:data_end]
        pos = data_end + 4
        if ctype == b"IHDR" and length == 13:
            width, height, bit_depth, color_type, comp, filt, interlace = struct.unpack(
                ">IIBBBBB", chunk
            )
            if comp != 0 or filt != 0 or interlace != 0 or bit_depth != 8:
                return None
            if width <= 0 or height <= 0 or width > 1024 or height > 1024:
                return None
        elif ctype == b"PLTE":
            palette = chunk
        elif ctype == b"tRNS":
            trns = chunk
        elif ctype == b"IDAT":
            idat_parts.append(chunk)
        elif ctype == b"IEND":
            break

    bpp_map = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
    bpp = bpp_map.get(color_type)
    if not width or not height or bpp is None or not idat_parts:
        return None
    stride = width * bpp
    expected = (stride + 1) * height
    try:
        decomp = zlib.decompressobj()
        raw = decomp.decompress(b"".join(idat_parts), expected + 1)
    except zlib.error:
        return None
    if len(raw) < expected:
        return None

    rows: list[bytearray] = []
    prev = bytearray(stride)
    offset = 0
    for _ in range(height):
        ftype = raw[offset]
        offset += 1
        cur = bytearray(raw[offset : offset + stride])
        offset += stride
        if ftype == 1:
            for i in range(bpp, stride):
                cur[i] = (cur[i] + cur[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                cur[i] = (cur[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (cur[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                up = prev[i]
                ul = prev[i - bpp] if i >= bpp else 0
                cur[i] = (cur[i] + _paeth_predictor(left, up, ul)) & 0xFF
        elif ftype != 0:
            return None
        rows.append(cur)
        prev = cur

    rgb = bytearray(width * height * 3)
    dst = 0
    for row in rows:
        if color_type == 2:
            rgb[dst : dst + width * 3] = row
            dst += width * 3
        elif color_type == 6:
            for x in range(width):
                s = x * 4
                a = row[s + 3]
                rgb[dst] = (row[s] * a + _BMP_BG_BYTE * (255 - a) + 127) // 255
                rgb[dst + 1] = (row[s + 1] * a + _BMP_BG_BYTE * (255 - a) + 127) // 255
                rgb[dst + 2] = (row[s + 2] * a + _BMP_BG_BYTE * (255 - a) + 127) // 255
                dst += 3
        elif color_type == 0:
            for x in range(width):
                v = row[x]
                rgb[dst] = rgb[dst + 1] = rgb[dst + 2] = v
                dst += 3
        elif color_type == 4:
            for x in range(width):
                v = row[x * 2]
                a = row[x * 2 + 1]
                blended = (v * a + _BMP_BG_BYTE * (255 - a) + 127) // 255
                rgb[dst] = rgb[dst + 1] = rgb[dst + 2] = blended
                dst += 3
        elif color_type == 3:
            if palette is None:
                return None
            for x in range(width):
                idx = row[x]
                p = idx * 3
                if p + 3 > len(palette):
                    return None
                a = trns[idx] if trns is not None and idx < len(trns) else 255
                rgb[dst] = (palette[p] * a + _BMP_BG_BYTE * (255 - a) + 127) // 255
                rgb[dst + 1] = (palette[p + 1] * a + _BMP_BG_BYTE * (255 - a) + 127) // 255
                rgb[dst + 2] = (palette[p + 2] * a + _BMP_BG_BYTE * (255 - a) + 127) // 255
                dst += 3
    return width, height, rgb


def _extract_bmp_pixels(text: str) -> bytes:
    fallback = bytes([_BMP_BG_BYTE]) * (_THUMB_WIDTH * _THUMB_HEIGHT * 3)
    best_png: bytes | None = None
    best_score = -1
    for w_s, h_s, body in _THUMBNAIL_BLOCK_RE.findall(text):
        w, h = int(w_s), int(h_s)
        b64_lines = [line.lstrip("; \t").strip() for line in body.splitlines()]
        try:
            raw = base64.b64decode("".join(b64_lines), validate=False)
        except Exception:
            continue
        if not raw.startswith(_PNG_SIGNATURE):
            continue
        score = w * h
        if score > best_score:
            best_score = score
            best_png = raw
    if not best_png:
        return fallback
    decoded = _decode_png_rgb(best_png)
    if decoded is None:
        return fallback
    src_w, src_h, rgb = decoded
    scale = min(_THUMB_WIDTH / src_w, _THUMB_HEIGHT / src_h)
    fit_w = max(1, min(_THUMB_WIDTH, round(src_w * scale)))
    fit_h = max(1, min(_THUMB_HEIGHT, round(src_h * scale)))
    pad_x = (_THUMB_WIDTH - fit_w) // 2
    pad_y = (_THUMB_HEIGHT - fit_h) // 2
    out = bytearray([_BMP_BG_BYTE] * (_THUMB_WIDTH * _THUMB_HEIGHT * 3))
    for dy in range(fit_h):
        sy = min(src_h - 1, int((dy + 0.5) * src_h / fit_h))
        bmp_row = (_THUMB_HEIGHT - 1 - (pad_y + dy)) * _THUMB_WIDTH * 3
        for dx in range(fit_w):
            sx = min(src_w - 1, int((dx + 0.5) * src_w / fit_w))
            s_idx = (sy * src_w + sx) * 3
            d_idx = bmp_row + (pad_x + dx) * 3
            out[d_idx] = rgb[s_idx + 2]
            out[d_idx + 1] = rgb[s_idx + 1]
            out[d_idx + 2] = rgb[s_idx]
    return bytes(out)


def _parse_material_flags(text: str) -> int:
    """Map filament type comment to xgcode 0x38..0x39 (right_material_id | 0xFF00).

    Returns 0xFFFF when missing or unrecognized so single-nozzle machines keep
    left_material_id=0xFF and unknown materials are not mislabeled as ABS (0x00).
    """
    m = _FILAMENT_TYPE_RE.search(text)
    if not m:
        return 0xFFFF
    raw = m.group(1).split(";")[0].split(",")[0].strip().strip('"').strip("'").upper()
    if not raw:
        return 0xFFFF
    if raw in _FLASHFORGE_MATERIAL_IDS:
        return 0xFF00 | _FLASHFORGE_MATERIAL_IDS[raw]
    if "PLA-CF" in raw:
        return 0xFF00 | 0x0F
    if "PETG-CF" in raw:
        return 0xFF00 | 0x0E
    if "HS PLA" in raw or "HS-PLA" in raw:
        return 0xFF00 | 0x16
    for prefix in ("PETG", "PLA", "ABS", "ASA", "PC"):
        if raw.startswith(prefix):
            return 0xFF00 | _FLASHFORGE_MATERIAL_IDS[prefix]
    return 0xFFFF


def _extract_xgcode_header(text: str) -> XgcodeHeader:
    # Print time
    print_time = 0
    matches = _PRINT_TIME_LINE_RE.findall(text)
    if matches:
        selected = matches[0][1]
        for mode, val in matches:
            if mode and mode.strip().lower() == "normal mode":
                selected = val
                break
        mult = {"d": 86400, "h": 3600, "m": 60, "s": 1}
        print_time = sum(int(n) * mult[u.lower()] for n, u in _TIME_TOKEN_RE.findall(selected))

    fil_m = _FILAMENT_MM_RE.search(text)
    fil_mm = round(float(fil_m.group(1))) if fil_m else 0

    nozzle = bed = 0
    for line in text.splitlines():
        code = line.split(";", 1)[0].strip()
        if not code:
            continue
        m = _TEMP_CMD_RE.match(code)
        if not m:
            continue
        s_m = _S_PARAM_RE.search(m.group(2))
        if not s_m:
            continue
        t_val = round(float(s_m.group(1)))
        if t_val <= 0:
            continue
        if m.group(1) in {"104", "109"} and nozzle == 0:
            t_m = _T_PARAM_RE.search(m.group(2))
            if t_m and int(t_m.group(1)) != 0:
                continue
            nozzle = t_val
        elif m.group(1) in {"140", "190"} and bed == 0:
            bed = t_val
        if nozzle and bed:
            break
    if nozzle == 0:
        m = _NOZZLE_COMMENT_RE.search(text)
        if m:
            nozzle = round(float(m.group(1)))
    if bed == 0:
        m = _BED_COMMENT_RE.search(text)
        if m:
            bed = round(float(m.group(1)))

    lh_m = _LAYER_HEIGHT_RE.search(text)
    layer_um = round(float(lh_m.group(1)) * 1000.0) if lh_m else 0

    speed_found: dict[str, int] = {}
    for k, v in _PRINT_SPEED_RE.findall(text):
        kl = k.lower()
        if kl not in speed_found:
            speed_found[kl] = round(float(v))
    speed = (
        speed_found.get("default_print_speed")
        or speed_found.get("outer_wall_speed")
        or speed_found.get("inner_wall_speed")
        or 0
    )

    raft_m = _RAFT_LAYERS_RE.search(text)
    sup_m = _ENABLE_SUPPORT_RE.search(text)
    multi = 0
    if raft_m or sup_m:
        multi = 0x01
        if raft_m and int(raft_m.group(1)) > 0:
            multi |= 0x04
        if sup_m and int(sup_m.group(1)) > 0:
            multi |= 0x08

    wall_m = _WALL_LOOPS_RE.search(text)
    shells = int(wall_m.group(1)) if wall_m else 0

    return XgcodeHeader(
        print_time=print_time,
        filament_0_usage=fil_mm,
        multi_extruder_type=multi,
        layer_height=layer_um,
        perimeter_shells=shells,
        print_speed=speed,
        hotbed_temp=bed,
        extruder_0_temp=nozzle,
        reserved1=_parse_material_flags(text),
    )


def inject_flashforge_layer_comments(
    gcode_bytes: bytes,
    default_layer_height_mm: float = 0.2,
) -> bytes:
    """Inject FlashPrint-style layer comments so Adventurer 4 reports ``Layer: X/Y`` in ``~M27``."""
    has_layer_markers = bool(_FF_LAYER_LINE_RE.search(gcode_bytes))
    has_layer_count = bool(_FF_LAYER_COUNT_RE.search(gcode_bytes))
    has_layer_total = bool(_FF_LAYER_TOTAL_RE.search(gcode_bytes))
    if has_layer_markers and has_layer_count and has_layer_total:
        return gcode_bytes

    newline = b"\r\n" if b"\r\n" in gcode_bytes[:4096] else b"\n"
    default_h = f"{default_layer_height_mm:.2f}".encode("ascii") if default_layer_height_mm > 0 else b"0.20"

    detected_layers = 0
    if not has_layer_markers:
        if b";LAYER_CHANGE" in gcode_bytes:
            lines = gcode_bytes.splitlines(keepends=True)
            out_lines: list[bytes] = []
            total_lines = len(lines)
            for idx, line in enumerate(lines):
                out_lines.append(line)
                if line.strip() == b";LAYER_CHANGE":
                    h_bytes = default_h
                    for lookahead in range(idx + 1, min(idx + 4, total_lines)):
                        m = _ORCA_HEIGHT_LINE_RE.match(lines[lookahead].strip())
                        if m:
                            h_bytes = f"{float(m.group(1).decode('ascii')):.2f}".encode("ascii")
                            break
                    out_lines.append(b";layer:" + h_bytes + newline)
                    detected_layers += 1
            if detected_layers > 0:
                gcode_bytes = b"".join(out_lines)
    else:
        detected_layers = len(_FF_LAYER_LINE_RE.findall(gcode_bytes))

    total_layers = detected_layers
    if total_layers <= 0:
        m_total = _ORCA_TOTAL_LAYERS_RE.search(gcode_bytes)
        if m_total:
            total_layers = int(m_total.group(1))

    prefix_lines: list[bytes] = []
    if total_layers > 0:
        if not has_layer_total:
            prefix_lines.append(f";layer_total_count: {total_layers}".encode("ascii") + newline)
        if not has_layer_count:
            prefix_lines.append(f";layer_count: {total_layers}".encode("ascii") + newline)

    if prefix_lines:
        gcode_bytes = b"".join(prefix_lines) + gcode_bytes
    return gcode_bytes


_G92_CMD_RE = re.compile(rb"^\s*G92\b", re.IGNORECASE)
_E_PARAM_RE = re.compile(rb"(?<=\s)E([-+]?(?:\d+\.?\d*|\.\d+))", re.IGNORECASE)
_MOVE_CMD_RE = re.compile(rb"^\s*G0?[0123]\b", re.IGNORECASE)
_M82_CMD_RE = re.compile(rb"^\s*M82\b", re.IGNORECASE)
_M83_CMD_RE = re.compile(rb"^\s*M83\b", re.IGNORECASE)


def fold_g92_extrusion_resets(gcode_bytes: bytes) -> bytes:
    """Fold ``G92 E<val>`` resets into cumulative absolute E values for Adventurer 4."""
    if b"G92" not in gcode_bytes and b"g92" not in gcode_bytes:
        return gcode_bytes

    lines = gcode_bytes.splitlines(keepends=True)
    out_lines: list[bytes] = []
    offset_e = 0.0
    cur_e = 0.0
    relative_e = False
    folded_count = 0

    for line in lines:
        if line.endswith(b"\r\n"):
            body, eol = line[:-2], b"\r\n"
        elif line.endswith(b"\n"):
            body, eol = line[:-1], b"\n"
        else:
            body, eol = line, b""

        semi = body.find(b";")
        if semi >= 0:
            code_part = body[:semi]
            comment_part = body[semi:]
        else:
            code_part = body
            comment_part = b""

        if not code_part or code_part.isspace():
            out_lines.append(line)
            continue

        if _M83_CMD_RE.match(code_part):
            relative_e = True
            out_lines.append(line)
            continue
        if _M82_CMD_RE.match(code_part):
            relative_e = False
            out_lines.append(line)
            continue

        if _G92_CMD_RE.match(code_part):
            m_e = _E_PARAM_RE.search(code_part)
            if m_e:
                val = float(m_e.group(1).decode("ascii"))
                offset_e = cur_e - val
                folded_count += 1
                stripped = _E_PARAM_RE.sub(b"", code_part, count=1).strip()
                if stripped.upper() == b"G92":
                    out_lines.append(b"; folded: " + body + eol)
                else:
                    out_lines.append(stripped + (b" " + comment_part if comment_part else b"") + eol)
                continue
            out_lines.append(line)
            continue

        if _MOVE_CMD_RE.match(code_part):
            m_e = _E_PARAM_RE.search(code_part)
            if m_e:
                val = float(m_e.group(1).decode("ascii"))
                if relative_e:
                    cur_e += val
                    out_lines.append(line)
                else:
                    new_e = offset_e + val
                    cur_e = new_e
                    if offset_e != 0.0:
                        new_code = _E_PARAM_RE.sub(
                            f"E{new_e:.5f}".encode("ascii"),
                            code_part,
                            count=1,
                        )
                        out_lines.append(new_code + comment_part + eol)
                    else:
                        out_lines.append(line)
                continue

        out_lines.append(line)

    if folded_count == 0:
        return gcode_bytes
    return b"".join(out_lines)


def wrap_gcode_as_gx(
    gcode_bytes: bytes,
    metadata_scan_bytes: int | None = DEFAULT_METADATA_SCAN_BYTES,
) -> bytes:
    """Wrap plain ASCII G-code in a Flashforge xgcode 1.0 (.gx) container."""
    if gcode_bytes.startswith(b"xgcode 1.0"):
        return gcode_bytes

    bmp_offset = 58
    text = _decode_scan_window(gcode_bytes, metadata_scan_bytes)
    pixels = _extract_bmp_pixels(text)
    pixel_size = len(pixels)
    bmp_header = struct.pack(
        "<2sIHHI", b"BM", 54 + pixel_size, 0, 0, 54
    ) + struct.pack(
        "<IiiHHIIiiII", 40, _THUMB_WIDTH, _THUMB_HEIGHT, 1, 24, 0, pixel_size, 0, 0, 0, 0
    )
    bmp_bytes = bmp_header + pixels
    gcode_offset = bmp_offset + len(bmp_bytes)
    header = _extract_xgcode_header(text)
    gcode_bytes = inject_flashforge_layer_comments(
        gcode_bytes,
        default_layer_height_mm=(header.layer_height / 1000.0 if header.layer_height > 0 else 0.2),
    )
    gcode_bytes = fold_g92_extrusion_resets(gcode_bytes)
    return header.to_bytes(bmp_offset=bmp_offset, gcode_offset=gcode_offset) + bmp_bytes + gcode_bytes


def _build_bmp_bytes(pixels: bytes) -> bytes:
    pixel_size = len(pixels)
    bmp_header = struct.pack(
        "<2sIHHI", b"BM", 54 + pixel_size, 0, 0, 54
    ) + struct.pack(
        "<IiiHHIIiiII", 40, _THUMB_WIDTH, _THUMB_HEIGHT, 1, 24, 0, pixel_size, 0, 0, 0, 0
    )
    return bmp_header + pixels


def extract_job_metadata(
    filename: str,
    data: bytes,
    scan_bytes: int | None = DEFAULT_METADATA_SCAN_BYTES,
) -> dict[str, Any]:
    """Extract xgcode header fields and BMP thumbnail Data URL from G-code or .gx bytes."""
    bmp_bytes: bytes | None = None
    if data.startswith(b"xgcode 1.0") and len(data) >= 58:
        bmp_offset, gcode_offset = struct.unpack("<II", data[16:24])
        fields = struct.unpack("<IIIHHHHHHHHH", data[28:58])
        header = XgcodeHeader(
            print_time=fields[0],
            filament_0_usage=fields[1],
            filament_1_usage=fields[2],
            multi_extruder_type=fields[3],
            layer_height=fields[4],
            reserved0=fields[5],
            perimeter_shells=fields[6],
            print_speed=fields[7],
            hotbed_temp=fields[8],
            extruder_0_temp=fields[9],
            extruder_1_temp=fields[10],
            reserved1=fields[11],
        )
        if (
            0x3A <= bmp_offset < gcode_offset <= len(data)
            and data[bmp_offset : bmp_offset + 2] == b"BM"
            and (gcode_offset - bmp_offset) <= 262144
        ):
            bmp_bytes = data[bmp_offset:gcode_offset]
    else:
        text = _decode_scan_window(data, scan_bytes)
        header = _extract_xgcode_header(text)
        bmp_bytes = _build_bmp_bytes(_extract_bmp_pixels(text))

    return {
        "filename": filename,
        "print_time": header.print_time,
        "filament_0_usage": header.filament_0_usage,
        "layer_height": header.layer_height,
        "print_speed": header.print_speed,
        "hotbed_temp": header.hotbed_temp,
        "extruder_0_temp": header.extruder_0_temp,
        "thumbnail_data_url": (
            f"data:image/bmp;base64,{base64.b64encode(bmp_bytes).decode('ascii')}"
            if bmp_bytes is not None
            else None
        ),
    }

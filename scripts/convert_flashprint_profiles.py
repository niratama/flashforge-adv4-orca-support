#!/usr/bin/env python3
"""Convert FlashPrint 5 profile.dat entries into OrcaSlicer 2.5+ user filament and process profiles."""

from __future__ import annotations

import argparse
import json
import pathlib
import struct
import zipfile
from typing import Any

# Base physical properties for materials (fields not stored in FlashPrint 5)
MATERIAL_META: dict[str, dict[str, Any]] = {
    "PLA": {
        "filament_type": "PLA",
        "density": "1.24",
        "cost": "20",
        "vitrification": "55",
        "temp_min": "190",
        "temp_max": "240",
        "colour": "#26A69A",
    },
    "HS PLA": {
        "filament_type": "PLA",
        "density": "1.24",
        "cost": "22",
        "vitrification": "55",
        "temp_min": "190",
        "temp_max": "240",
        "colour": "#29B6F6",
    },
    "PLA-CF10": {
        "filament_type": "PLA-CF",
        "density": "1.29",
        "cost": "35",
        "vitrification": "55",
        "temp_min": "200",
        "temp_max": "240",
        "colour": "#37474F",
    },
    "PETG": {
        "filament_type": "PETG",
        "density": "1.27",
        "cost": "22",
        "vitrification": "70",
        "temp_min": "220",
        "temp_max": "265",
        "colour": "#42A5F5",
    },
    "HS PETG": {
        "filament_type": "PETG",
        "density": "1.27",
        "cost": "25",
        "vitrification": "70",
        "temp_min": "220",
        "temp_max": "265",
        "colour": "#1E88E5",
    },
    "PETG-CF10": {
        "filament_type": "PETG-CF",
        "density": "1.30",
        "cost": "40",
        "vitrification": "70",
        "temp_min": "230",
        "temp_max": "265",
        "colour": "#455A64",
    },
    "ABS": {
        "filament_type": "ABS",
        "density": "1.04",
        "cost": "22",
        "vitrification": "100",
        "temp_min": "220",
        "temp_max": "265",
        "colour": "#EF5350",
    },
    "ASA": {
        "filament_type": "ASA",
        "density": "1.07",
        "cost": "28",
        "vitrification": "100",
        "temp_min": "220",
        "temp_max": "265",
        "colour": "#FFA726",
    },
    "PC": {
        "filament_type": "PC",
        "density": "1.20",
        "cost": "45",
        "vitrification": "110",
        "temp_min": "240",
        "temp_max": "265",
        "colour": "#90A4AE",
    },
}

FILL_PATTERN_MAP = {
    "0": "rectilinear",
    "1": "honeycomb",
    "2": "grid",
    "3": "triangles",
    "4": "gyroid",
}


def parse_profile_dat(path: pathlib.Path) -> dict[str, str]:
    raw = path.read_bytes()
    if not raw.startswith(b"fprofile"):
        raise ValueError(f"Unsupported profile.dat header in {path}")
    count = struct.unpack_from("<I", raw, 16)[0]
    pos = 20
    entries: dict[str, str] = {}
    for _ in range(count):
        name_len, content_len = struct.unpack_from("<II", raw, pos)
        pos += 8
        entry_name = raw[pos : pos + name_len].decode("utf-8", errors="replace")
        pos += name_len
        content = raw[pos : pos + content_len].decode("utf-8", errors="replace")
        pos += content_len
        entries[entry_name] = content
    return entries


def parse_ini_kv(content: str) -> dict[str, str]:
    kv: dict[str, str] = {}
    for line in content.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()
    return kv


def fmt_num(val: float) -> str:
    return f"{val:g}"


def build_filament_profile(
    preset_name: str,
    material: str,
    kv: dict[str, str],
) -> dict[str, Any]:
    meta = MATERIAL_META.get(
        material,
        {
            "filament_type": material,
            "density": "1.24",
            "cost": "20",
            "vitrification": "60",
            "temp_min": "190",
            "temp_max": "265",
            "colour": "#26A69A",
        },
    )

    nozzle_temp = int(round(float(kv.get("extruderTemp0", "210"))))
    bed_temp = int(round(float(kv.get("platformTemp", "50"))))
    temp_low = min(int(meta["temp_min"]), nozzle_temp)
    temp_high = max(int(meta["temp_max"]), nozzle_temp)

    lh = float(kv.get("layerHeight", "0.2"))
    pw = float(kv.get("pathWidth", "0.4"))
    er = float(kv.get("extrusionRatio", "1.0"))
    bs = float(kv.get("baseSpeed", "50"))
    sp_r = float(kv.get("fillSparseSpeedRatio", "1.0"))
    vol_speed = round(pw * lh * bs * max(sp_r, 1.0) * er, 2)

    fan_mode = kv.get("fanMode0", "0")
    fan_speed_raw = int(round(float(kv.get("fanSpeed0", "100"))))
    if fan_mode == "1":
        # Always off
        fan_speed = 0
        close_first_layers = 0
    elif fan_mode == "2":
        # On after initial layer / raft
        fan_speed = fan_speed_raw
        close_first_layers = 1
    else:
        # Always on
        fan_speed = fan_speed_raw
        close_first_layers = 0

    retract_len = fmt_num(float(kv.get("retractLen0", "5.0")))
    retract_in = fmt_num(float(kv.get("retractInSpeed0", "30")))
    retract_out = fmt_num(float(kv.get("retractOutSpeed0", "25")))

    zhop_mode = kv.get("zHopMode", "0")
    zhop_height = fmt_num(float(kv.get("zHopHeight", "0.2"))) if zhop_mode != "0" else "0"
    zhop_type = "Auto Lift" if zhop_mode == "2" else ("Normal Lift" if zhop_mode == "1" else "Auto Lift")

    bed_str = str(bed_temp)
    nozzle_str = str(nozzle_temp)

    profile: dict[str, Any] = {
        "type": "filament",
        "from": "User",
        "inherits": "",
        "is_custom_defined": "0",
        "name": preset_name,
        "filament_settings_id": [preset_name],
        "filament_vendor": ["Flashforge"],
        "filament_type": [meta["filament_type"]],
        "compatible_printers": [],
        "version": "2.2.0.0",
        "default_filament_colour": [meta["colour"]],
        "filament_diameter": ["1.75"],
        "filament_density": [meta["density"]],
        "filament_cost": [meta["cost"]],
        "filament_flow_ratio": [fmt_num(er)],
        "filament_max_volumetric_speed": [fmt_num(vol_speed)],
        "temperature_vitrification": [meta["vitrification"]],
        "nozzle_temperature": [nozzle_str],
        "nozzle_temperature_initial_layer": [nozzle_str],
        "nozzle_temperature_range_low": [str(temp_low)],
        "nozzle_temperature_range_high": [str(temp_high)],
        "cool_plate_temp": [bed_str],
        "cool_plate_temp_initial_layer": [bed_str],
        "eng_plate_temp": [bed_str],
        "eng_plate_temp_initial_layer": [bed_str],
        "hot_plate_temp": [bed_str],
        "hot_plate_temp_initial_layer": [bed_str],
        "textured_plate_temp": [bed_str],
        "textured_plate_temp_initial_layer": [bed_str],
        "fan_min_speed": [str(fan_speed)],
        "fan_max_speed": [str(fan_speed)],
        "overhang_fan_speed": [str(fan_speed)],
        "close_fan_the_first_x_layers": [str(close_first_layers)],
        "full_fan_speed_layer": [str(close_first_layers + 1 if close_first_layers > 0 else 0)],
        "slow_down_for_layer_cooling": ["1"],
        "slow_down_layer_time": ["6"],
        "slow_down_min_speed": [fmt_num(float(kv.get("minSpeed", "6")))],
        "filament_retraction_length": [retract_len],
        "filament_retraction_speed": [retract_in],
        "filament_deretraction_speed": [retract_out],
        "filament_z_hop": [zhop_height],
        "filament_z_hop_types": [zhop_type],
        "filament_start_gcode": [f"; filament start gcode\n;right_extruder_material: {meta['filament_type']}\n"],
        "filament_end_gcode": ["; filament end gcode\n"],
    }
    return dict(sorted(profile.items()))


def build_process_profile(
    preset_name: str,
    kv: dict[str, str],
    keep_raft: bool = False,
) -> dict[str, Any]:
    lh = float(kv.get("layerHeight", "0.2"))
    first_lh = float(kv.get("firstLayerHeight", str(lh)))
    pw = float(kv.get("pathWidth", "0.4"))
    pw_str = fmt_num(pw)

    bs = float(kv.get("baseSpeed", "50"))
    outer_speed = min(bs * float(kv.get("shellOuterSpeedRatio", "0.5")), float(kv.get("shellOuterMaxSpeed", "30")))
    inner_speed = min(
        bs * float(kv.get("shellVisibleInnerSpeedRatio", "0.7")),
        float(kv.get("shellVisibleInnerMaxSpeed", "80")),
    )
    solid_speed = bs * float(kv.get("fillSolidSpeedRatio", "0.5"))
    sparse_speed = bs * float(kv.get("fillSparseSpeedRatio", "1.0"))
    bridge_speed = bs * float(kv.get("bridgeSpeedRatio", "0.5"))
    support_speed = bs * float(kv.get("supportLineSpeedRatio", "0.7"))
    travel_speed = float(kv.get("travelSpeed", "100"))
    first_speed = float(kv.get("firstLayerMaxSpeed", "15"))

    infill_density_pct = int(round(float(kv.get("fillDensity", "0.15")) * 100))
    infill_overlap_pct = int(round(float(kv.get("fillOverlapShellRatio", "0.15")) * 100))
    infill_pattern = FILL_PATTERN_MAP.get(kv.get("fillPattern", "1"), "grid")

    brim_enabled = kv.get("brimEnable", "false").lower() == "true"
    brim_width = fmt_num(float(kv.get("brimMargin", "3")))
    raft_enabled = keep_raft and kv.get("raftEnable", "false").lower() == "true"

    profile: dict[str, Any] = {
        "type": "process",
        "from": "User",
        "inherits": "",
        "is_custom_defined": "0",
        "name": preset_name,
        "print_settings_id": preset_name,
        "compatible_printers": [],
        "version": "2.2.0.0",
        "layer_height": fmt_num(lh),
        "initial_layer_print_height": fmt_num(first_lh),
        "line_width": pw_str,
        "initial_layer_line_width": pw_str,
        "outer_wall_line_width": pw_str,
        "inner_wall_line_width": pw_str,
        "top_surface_line_width": pw_str,
        "sparse_infill_line_width": pw_str,
        "internal_solid_infill_line_width": pw_str,
        "support_line_width": pw_str,
        "wall_loops": kv.get("shellCnt", "2"),
        "top_shell_layers": kv.get("fillTopSolidCnt", "4"),
        "bottom_shell_layers": kv.get("fillBottomSolidCnt", "3"),
        "sparse_infill_density": f"{infill_density_pct}%",
        "sparse_infill_pattern": infill_pattern,
        "infill_direction": kv.get("fillStartAngle", "45"),
        "infill_wall_overlap": f"{infill_overlap_pct}%",
        "outer_wall_speed": fmt_num(round(outer_speed, 1)),
        "inner_wall_speed": fmt_num(round(inner_speed, 1)),
        "sparse_infill_speed": fmt_num(round(sparse_speed, 1)),
        "internal_solid_infill_speed": fmt_num(round(solid_speed, 1)),
        "top_surface_speed": fmt_num(round(solid_speed, 1)),
        "gap_infill_speed": fmt_num(round(inner_speed, 1)),
        "initial_layer_speed": fmt_num(round(first_speed, 1)),
        "initial_layer_infill_speed": fmt_num(round(first_speed, 1)),
        "bridge_speed": fmt_num(round(bridge_speed, 1)),
        "support_speed": fmt_num(round(support_speed, 1)),
        "travel_speed": fmt_num(round(travel_speed, 1)),
        "default_acceleration": kv.get("accelerationGeneral", "10000"),
        "outer_wall_acceleration": kv.get("accelerationOuterShell", "3000"),
        "inner_wall_acceleration": kv.get("accelerationInnerShell", "5000"),
        "internal_solid_infill_acceleration": kv.get("accelerationSolidInfill", "8000"),
        "sparse_infill_acceleration": kv.get("accelerationSparseInfill", "10000"),
        "travel_acceleration": kv.get("accelerationTravel", "8000"),
        "initial_layer_acceleration": kv.get("accelerationOuterShell", "3000"),
        "brim_type": "outer_only" if brim_enabled else "no_brim",
        "brim_width": brim_width if brim_enabled else "0",
        "raft_layers": "3" if raft_enabled else "0",
        "skirt_loops": "0",
        "enable_support": "0",
        "support_top_z_distance": kv.get("supportLineSpaceZ", "0.2"),
        "support_object_xy_distance": kv.get("supportLineSpaceXy", "0.5"),
        "spiral_mode": "1" if kv.get("vaseMode", "false").lower() == "true" else "0",
        "filename_format": "{input_filename_base}.gcode",
    }
    return dict(sorted(profile.items()))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile-dat",
        type=pathlib.Path,
        default=pathlib.Path("tmp/flashforge-apps/FlashPrint 5/profile.dat"),
        help="Path to FlashPrint 5 profile.dat",
    )
    parser.add_argument(
        "--machine-prefix",
        default="FlashForge Adventurer 4 Series-",
        help="Machine directory prefix inside profile.dat to convert",
    )
    parser.add_argument(
        "--label",
        default="FP5 Adv4",
        help="Short label prefix for generated preset names",
    )
    parser.add_argument(
        "--keep-raft",
        action="store_true",
        help="Preserve raftEnable=true as raft_layers=3 (default: disabled for OrcaSlicer usability)",
    )
    parser.add_argument(
        "--out-dir",
        type=pathlib.Path,
        default=pathlib.Path("dist/flashprint-adv4-orcaslicer"),
        help="Output directory for generated filament/ and process/ JSON files",
    )
    parser.add_argument(
        "--zip-path",
        type=pathlib.Path,
        default=pathlib.Path("dist/flashprint-adv4-orcaslicer.zip"),
        help="Output zip bundle path for OrcaSlicer Import Configs",
    )
    args = parser.parse_args()

    entries = parse_profile_dat(args.profile_dat)

    filaments: dict[str, tuple[str, dict[str, Any]]] = {}
    processes: dict[str, tuple[str, dict[str, Any]]] = {}

    for entry_name, content in sorted(entries.items()):
        if not entry_name.startswith(args.machine_prefix) or entry_name.endswith(".info"):
            continue
        parts = entry_name.split("/")
        if len(parts) < 3:
            continue
        nozzle = parts[0].removeprefix(args.machine_prefix).strip()
        material = parts[1].removesuffix("-1.75").strip()
        quality = parts[2].strip()
        kv = parse_ini_kv(content)

        # Filament preset (deduplicated per nozzle + material; Standard preferred if Fast also exists)
        fil_name = f"{args.label} {nozzle}mm {material}"
        if fil_name not in filaments or quality.lower() == "standard":
            filaments[fil_name] = (entry_name, build_filament_profile(fil_name, material, kv))

        # Process preset (one per nozzle + material + quality)
        lh = float(kv.get("layerHeight", "0.2"))
        proc_name = f"{lh:.2f}mm {args.label} {nozzle}mm {material} {quality}"
        processes[proc_name] = (entry_name, build_process_profile(proc_name, kv, keep_raft=args.keep_raft))

    fil_dir = args.out_dir / "filament"
    proc_dir = args.out_dir / "process"
    fil_dir.mkdir(parents=True, exist_ok=True)
    proc_dir.mkdir(parents=True, exist_ok=True)
    for old in list(fil_dir.glob("*.json")) + list(proc_dir.glob("*.json")):
        old.unlink()

    args.zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(args.zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, (_, data) in sorted(filaments.items()):
            text = json.dumps(data, indent=4, ensure_ascii=False) + "\n"
            (fil_dir / f"{name}.json").write_text(text, encoding="utf-8")
            zf.writestr(f"filament/{name}.json", text.encode("utf-8"))
        for name, (_, data) in sorted(processes.items()):
            text = json.dumps(data, indent=4, ensure_ascii=False) + "\n"
            (proc_dir / f"{name}.json").write_text(text, encoding="utf-8")
            zf.writestr(f"process/{name}.json", text.encode("utf-8"))

    # Verify all generated files
    for name in filaments:
        parsed = json.loads((fil_dir / f"{name}.json").read_text(encoding="utf-8"))
        assert parsed["type"] == "filament" and parsed["from"] == "User" and parsed["name"] == name
    for name in processes:
        parsed = json.loads((proc_dir / f"{name}.json").read_text(encoding="utf-8"))
        assert parsed["type"] == "process" and parsed["from"] == "User" and parsed["name"] == name

    print(f"Generated {len(filaments)} filament profiles and {len(processes)} process profiles.")
    print(f"Directory:  {args.out_dir}")
    print(f"Import zip: {args.zip_path}\n")

    print("=== Filament Profiles ===")
    for name, (src, data) in sorted(filaments.items()):
        t = data["nozzle_temperature"][0]
        b = data["hot_plate_temp"][0]
        fr = data["filament_flow_ratio"][0]
        mvs = data["filament_max_volumetric_speed"][0]
        ret = data["filament_retraction_length"][0]
        fan = data["fan_max_speed"][0]
        print(f"  {name:32s} | T={t:3s}C B={b:3s}C flow={fr:4s} MVS={mvs:5s} ret={ret}mm fan={fan}%")

    print("\n=== Process Profiles ===")
    for name, (src, data) in sorted(processes.items()):
        lh = data["layer_height"]
        lw = data["line_width"]
        ow = data["outer_wall_speed"]
        iw = data["inner_wall_speed"]
        sp = data["sparse_infill_speed"]
        tr = data["travel_speed"]
        pat = data["sparse_infill_pattern"]
        print(f"  {name:44s} | lh={lh:4s} lw={lw:3s} wall={ow}/{iw} infill={sp}({pat}) travel={tr}")


if __name__ == "__main__":
    main()

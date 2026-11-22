#!/usr/bin/env python3
"""Convert Flash Studio (Orca-Flashforge) Flashforge filament profiles to OrcaSlicer 2.5+ user profiles."""

from __future__ import annotations

import argparse
import collections
import json
import pathlib
import struct
import zipfile
from typing import Any

# Flash Studio proprietary or non-filament keys not used by mainline OrcaSlicer user filament presets
DROP_KEYS = {
    # Flash Studio proprietary keys
    "activate_air_filtration_during_print",
    "activate_air_filtration_on_completion",
    "additional_fan_full_speed_layer",
    "bed_type",
    "close_additional_fan_first_x_layers",
    "filament_change_length",
    "filament_extruder_variant",
    "filament_flush_temp",
    "filament_flush_volumetric_speed",
    "first_x_layer_fan_speed",
    "long_retractions_when_ec",
    "pellet_flow_coefficient",
    "retraction_distances_when_ec",
    # System-only metadata keys
    "compatible_printers_condition",
    "compatible_prints",
    "compatible_prints_condition",
    "filament_id",
    "instantiation",
    "setting_id",
}

# Known typo / duplicate filament base names to skip
SKIP_BASE_NAMES = {
    "Flashforge PLA Buint Ti",  # Typo duplicate of "Flashforge HS PLA Burnt Ti" (0.8mm nozzle only)
}

# Canonical casing overrides for case-insensitive duplicates
CANONICAL_NAMES = {
    "flashforge pc": "Flashforge PC",
    "flashforge pps": "Flashforge PPS",
    "flashforge pps-cf": "Flashforge PPS-CF",
    "flashforge pla lite": "Flashforge PLA Lite",
}

PREFERRED_SUFFIX_ORDER = [
    "FF AD5M",
    "FF AD5X",
    "FF Adventurer A5",
    "FF C5",
    "FF G4",
    "G3U",
    "FF C5P",
    "FF G4P",
]


def load_all_profiles(dirs: list[pathlib.Path]) -> dict[str, tuple[pathlib.Path, dict[str, Any]]]:
    profiles: dict[str, tuple[pathlib.Path, dict[str, Any]]] = {}
    for base in dirs:
        if not base.exists():
            continue
        for path in sorted(base.rglob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            # Skip misfiled machine profiles in the filament directory
            if data.get("type") == "machine" or "printer_settings_id" in data:
                continue
            name = data.get("name", path.stem)
            profiles[name] = (path, data)
    return profiles


def resolve_inheritance(
    name: str,
    all_profiles: dict[str, tuple[pathlib.Path, dict[str, Any]]],
    seen: set[str] | None = None,
) -> dict[str, Any]:
    if seen is None:
        seen = set()
    if name in seen or name not in all_profiles:
        return {}
    seen.add(name)
    _, data = all_profiles[name]
    merged: dict[str, Any] = {}
    parent = data.get("inherits")
    if parent:
        merged.update(resolve_inheritance(parent, all_profiles, seen))
    merged.update(data)
    return merged


def normalize_base_name(raw_name: str) -> str:
    base = raw_name.split("@")[0].strip()
    if base.startswith("FlashForge "):
        base = "Flashforge " + base[len("FlashForge "):]
    return CANONICAL_NAMES.get(base.lower(), base)


def variant_rank(name: str) -> tuple[int, str]:
    if "@" not in name:
        return (0, name)
    suffix = name.split("@", 1)[1].strip()
    for idx, preferred in enumerate(PREFERRED_SUFFIX_ORDER):
        if suffix == preferred:
            return (1 + idx, name)
    if "0.6 nozzle" in suffix and "HF" not in suffix:
        return (20, name)
    if "0.6" in suffix:
        return (25, name)
    return (50, name)


def fix_temp_ranges(profile: dict[str, Any]) -> list[str]:
    """Ensure nozzle_temperature_range_low <= nozzle_temperature <= nozzle_temperature_range_high."""
    fixes: list[str] = []
    try:
        temps = [
            int(float(profile[k][0]))
            for k in ("nozzle_temperature", "nozzle_temperature_initial_layer")
            if k in profile and profile[k]
        ]
        if not temps:
            return fixes
        max_t = max(temps)
        min_t = min(temps)
        if "nozzle_temperature_range_high" in profile and profile["nozzle_temperature_range_high"]:
            r_high = int(float(profile["nozzle_temperature_range_high"][0]))
            if max_t > r_high:
                profile["nozzle_temperature_range_high"] = [str(max_t)]
                fixes.append(f"range_high {r_high}->{max_t}")
        if "nozzle_temperature_range_low" in profile and profile["nozzle_temperature_range_low"]:
            r_low = int(float(profile["nozzle_temperature_range_low"][0]))
            if min_t < r_low:
                profile["nozzle_temperature_range_low"] = [str(min_t)]
                fixes.append(f"range_low {r_low}->{min_t}")
    except (ValueError, TypeError, IndexError):
        pass
    return fixes


def parse_flashprint_adv4_caps(profile_dat: pathlib.Path) -> dict[str, float]:
    """Derive Adventurer 4 Series max volumetric speeds (mm^3/s) from FlashPrint 5 profile.dat."""
    raw = profile_dat.read_bytes()
    if not raw.startswith(b"fprofile"):
        raise ValueError(f"Unsupported profile.dat header in {profile_dat}")
    count = struct.unpack_from("<I", raw, 16)[0]
    pos = 20
    max_q_by_material: dict[str, float] = {}

    for _ in range(count):
        name_len, content_len = struct.unpack_from("<II", raw, pos)
        pos += 8
        entry_name = raw[pos : pos + name_len].decode("utf-8", errors="replace")
        pos += name_len
        content = raw[pos : pos + content_len].decode("utf-8", errors="replace")
        pos += content_len

        if not entry_name.startswith("FlashForge Adventurer 4 Series-") or entry_name.endswith(".info"):
            continue
        parts = entry_name.split("/")
        if len(parts) < 3:
            continue
        material = parts[1].removesuffix("-1.75").strip().upper()
        kv = dict(line.split("=", 1) for line in content.splitlines() if "=" in line)
        try:
            lh = float(kv.get("layerHeight", "0.2"))
            pw = float(kv.get("pathWidth", "0.4"))
            er = float(kv.get("extrusionRatio", "1.0"))
            bs = float(kv.get("baseSpeed", "50"))
            sp_r = float(kv.get("fillSparseSpeedRatio", "1.0"))
            q = round(pw * lh * bs * max(sp_r, 1.0) * er, 1)
        except ValueError:
            continue
        if q > max_q_by_material.get(material, 0.0):
            max_q_by_material[material] = q

    # Normalize into material-family caps (using FlashPrint 5 Adv4 Series empirical max flow)
    caps = {
        "HS_PLA": max_q_by_material.get("HS PLA", 12.2),
        "PLA": max_q_by_material.get("PLA", 8.6),
        "PLA_CF": max_q_by_material.get("PLA-CF10", 4.6),
        "PETG": max_q_by_material.get("PETG", 7.5),
        "PETG_CF": max_q_by_material.get("PETG-CF10", 4.0),
        "ABS": max_q_by_material.get("ABS", 7.2),
        "ASA": max(max_q_by_material.get("ASA", 2.8), 5.0),  # 0.4mm only (2.8 at 40mm/s); 5.0 balances speed & safety
        "PC": max_q_by_material.get("PC", 5.8),
        "DEFAULT": 6.0,
    }
    return caps


def select_adv4_cap(canonical_name: str, filament_type: str, caps: dict[str, float]) -> float:
    upper_name = canonical_name.upper()
    upper_type = filament_type.upper()

    if "PLA-CF" in upper_name or upper_type == "PLA-CF":
        return caps["PLA_CF"]
    if "HS PLA" in upper_name:
        return caps["HS_PLA"]
    if upper_type == "PLA" or "PLA" in upper_name:
        return caps["PLA"]
    if "PETG-CF" in upper_name or upper_type == "PETG-CF":
        return caps["PETG_CF"]
    if upper_type == "PETG" or "PETG" in upper_name:
        return caps["PETG"]
    if upper_type.startswith("ABS") or "ABS" in upper_name:
        return caps["ABS"]
    if upper_type.startswith("ASA") or "ASA" in upper_name:
        return caps["ASA"]
    if upper_type == "PC" or upper_name.endswith(" PC"):
        return caps["PC"]
    return caps["DEFAULT"]


def build_user_profile(
    canonical_name: str,
    resolved: dict[str, Any],
    adv4_caps: dict[str, float] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    out = {k: v for k, v in resolved.items() if k not in DROP_KEYS}

    # Normalize OrcaSlicer 2.5+ user preset metadata
    out["type"] = "filament"
    out["from"] = "User"
    out["inherits"] = ""
    out["is_custom_defined"] = "0"
    out["name"] = canonical_name
    out["filament_settings_id"] = [canonical_name]
    out["filament_vendor"] = ["Flashforge"]
    out["compatible_printers"] = []
    out["version"] = "2.2.0.0"

    fixes = fix_temp_ranges(out)

    if adv4_caps is not None:
        ft = out.get("filament_type", [""])[0]
        cap = select_adv4_cap(canonical_name, ft, adv4_caps)
        if "filament_max_volumetric_speed" in out and out["filament_max_volumetric_speed"]:
            try:
                orig_mvs = float(out["filament_max_volumetric_speed"][0])
                if orig_mvs > cap:
                    cap_str = f"{cap:g}"
                    out["filament_max_volumetric_speed"] = [cap_str]
                    fixes.append(f"mvs {orig_mvs:g}->{cap_str}")
            except ValueError:
                pass

    return dict(sorted(out.items())), fixes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--system-dir",
        type=pathlib.Path,
        default=pathlib.Path("tmp/flashforge-apps/AppData/Orca-Flashforge/system"),
        help="Path to Flash Studio system profiles directory",
    )
    parser.add_argument(
        "--out-dir",
        type=pathlib.Path,
        default=pathlib.Path("dist/orca-flashforge-filaments"),
        help="Directory to write converted user filament JSON files",
    )
    parser.add_argument(
        "--zip-path",
        type=pathlib.Path,
        default=pathlib.Path("dist/flashforge-filaments-orcaslicer.zip"),
        help="Path to write OrcaSlicer-importable zip bundle",
    )
    parser.add_argument(
        "--adv4-profile-dat",
        type=pathlib.Path,
        default=None,
        help="Optional path to FlashPrint 5 profile.dat to cap max volumetric speeds for Adventurer 4 Series",
    )
    args = parser.parse_args()

    adv4_caps: dict[str, float] | None = None
    if args.adv4_profile_dat is not None:
        adv4_caps = parse_flashprint_adv4_caps(args.adv4_profile_dat)
        print("Loaded Adventurer 4 Series caps from FlashPrint 5 profile.dat:", adv4_caps)

    ff_dir = args.system_dir / "Flashforge" / "filament"
    lib_dir = args.system_dir / "OrcaFilamentLibrary" / "filament"
    all_profiles = load_all_profiles([ff_dir, lib_dir])

    groups: dict[str, list[tuple[str, dict[str, Any]]]] = collections.defaultdict(list)
    for path in sorted(ff_dir.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("type") == "machine" or "printer_settings_id" in data:
            continue
        if str(data.get("instantiation")) != "true":
            continue
        raw_name = data.get("name", path.stem)
        resolved = resolve_inheritance(raw_name, all_profiles)
        vendor = resolved.get("filament_vendor")
        if not (isinstance(vendor, list) and any(v.lower() == "flashforge" for v in vendor)):
            continue
        base_name = normalize_base_name(raw_name)
        if base_name in SKIP_BASE_NAMES:
            continue
        groups[base_name].append((raw_name, resolved))

    # Clean output directory
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for old in args.out_dir.glob("*.json"):
        old.unlink()

    args.zip_path.parent.mkdir(parents=True, exist_ok=True)
    written: list[tuple[str, str, dict[str, Any], list[str]]] = []

    with zipfile.ZipFile(args.zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for canonical_name in sorted(groups, key=str.lower):
            variants = groups[canonical_name]
            rep_name, rep_resolved = sorted(variants, key=lambda item: variant_rank(item[0]))[0]
            converted, fixes = build_user_profile(canonical_name, rep_resolved, adv4_caps=adv4_caps)

            filename = f"{canonical_name}.json"
            out_path = args.out_dir / filename
            content = json.dumps(converted, indent=4, ensure_ascii=False) + "\n"
            out_path.write_text(content, encoding="utf-8")
            zf.writestr(filename, content.encode("utf-8"))
            written.append((canonical_name, rep_name, converted, fixes))

    # Verification
    lower_names = [name.lower() for name, _, _, _ in written]
    assert len(lower_names) == len(set(lower_names)), "Case-insensitive filename collision detected!"
    for name, _, _, _ in written:
        parsed = json.loads((args.out_dir / f"{name}.json").read_text(encoding="utf-8"))
        assert parsed["from"] == "User"
        assert parsed["type"] == "filament"
        assert parsed["inherits"] == ""
        assert parsed["compatible_printers"] == []
        assert parsed["name"] == name
        assert parsed["filament_settings_id"] == [name]

    print(f"Converted {len(written)} Flashforge filament profiles.")
    print(f"JSON directory: {args.out_dir}")
    print(f"Import zip:     {args.zip_path}\n")
    for name, rep_name, conv, fixes in written:
        ft = conv.get("filament_type", ["?"])[0]
        nt = conv.get("nozzle_temperature", ["?"])[0]
        bt = conv.get("hot_plate_temp", ["?"])[0]
        mvs = conv.get("filament_max_volumetric_speed", ["?"])[0]
        fix_str = f" [fixed: {', '.join(fixes)}]" if fixes else ""
        print(f"  {name:28s} <- {rep_name:40s} | {ft:8s} T={nt:3s}C B={bt:3s}C MVS={mvs:4s}{fix_str}")


if __name__ == "__main__":
    main()

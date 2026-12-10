---
name: adv4-print-tuning
description: >-
  Iterative 3D print tuning workflow for Flashforge Adventurer 4 using
  OrcaSlicer CLI and scripts/adv4_cli.py. Use when the user asks to tune
  slicing settings for a new filament, generate calibration test prints,
  analyze print result photos to adjust G-code parameters, or send sliced
  jobs to Adventurer 4 from the CLI.
---

# Adventurer 4 AI Print Tuning Skill

Use `scripts/adv4_cli.py` together with `orca-slicer` CLI to run an iterative
**select base profile → generate test model → slice → print → inspect photo → adjust → export** loop for Flashforge Adventurer 4.

## Connection Mode (HA Proxy vs Direct)

- When the Home Assistant hybrid proxy (`ha_addon/adventurer4_bridge/`) is running, configure `ADV4_PROXY_URL` (e.g. `http://192.168.1.50:8000`) and optionally `ADV4_PROXY_API_KEY`:
  - Recommended: store them in `~/.config/flashforge-adv4/env` (respects `$XDG_CONFIG_HOME`, `chmod 600`), which `scripts/adv4_cli.py` loads automatically across all worktrees.
  - Precedence: CLI flags (`--proxy-url` / `--proxy-api-key` / `--direct`) > process env vars > `~/.config/flashforge-adv4/env` > `config.json`.
- `snapshot --led` automatically delegates atomic LED toggle + frame capture to the HA proxy when proxy mode is active.
- Pass `--direct` to bypass proxy settings and connect directly to the printer (`:8899` / `:8080`).

## Standard Workflow

1. **Discover base profiles** matching the user's filament and nozzle size:
   ```bash
   python3 scripts/adv4_cli.py --json profiles --search "PLA"
   ```
   - Machine default: `profiles/machine/Flashforge Adventurer 4 0.4 nozzle.json`
   - Prefer Adv4-capped profiles in `dist/flashprint-adv4-orcaslicer/` or `dist/orca-flashforge-filaments-adv4/` when available.

2. **Generate a compact calibration STL** (if the user did not supply a model):
   ```bash
   python3 scripts/adv4_cli.py --json test-model --kind retraction --out out/test_retraction.stl
   ```
   Available kinds:
   - `retraction`: Dual-tower stringing/oozing test (default first test for a new filament)
   - `cube`: 20×20×20 mm walls, seams, ringing, and dimensional accuracy test
   - `overhang`: 20 mm bridge + stepped overhang cooling test
   - `first-layer`: 60×60×0.2 mm first-layer adhesion, squish, and flow test
   - `bed-level`: 9-point (3×3) bed leveling grid (25×25×0.2 mm patches across 175×155 mm)

3. **Run initial slice** (creates an isolated `runs/<timestamp>_<tag>/` record):
   ```bash
   python3 scripts/adv4_cli.py --json slice out/test_retraction.stl \
     --machine "profiles/machine/Flashforge Adventurer 4 0.4 nozzle.json" \
     --process "<process.json>" \
     --filament "<filament.json>" \
     --tag init
   ```
   - Add `--xvfb` on headless Linux if `DISPLAY` is unset and `orca-slicer` needs a display.
   - Add `--send` (upload only) or `--start` (upload + print immediately) **only when the user asks to send/print**, after confirming the build plate is clear.

4. **Inspect print result photo**:
   - Use the photo provided by the user, or capture one from the built-in camera when requested:
     ```bash
     python3 scripts/adv4_cli.py --json snapshot --led --out runs/<run_dir>/result.jpg
     ```
   - Diagnose visible defects and pick **1–2 targeted parameter changes** per iteration so cause and effect stay clear.

5. **Iterate from the previous run** using `--from-run` + `--set`:
   ```bash
   python3 scripts/adv4_cli.py --json slice \
     --from-run runs/<prev_run> \
     --set nozzle_temperature=205 \
     --set filament_retraction_length=6.0 \
     --tag iter2
   ```
   - Use `section:key=value` (e.g., `filament:fan_max_speed=80`, `process:outer_wall_speed=25`) if a key is ambiguous.
   - Never bypass hardware safety guards (`--allow-unsafe`) unless the user explicitly confirms they have a high-temp nozzle (e.g., 265°C nozzle) and approves the value.

6. **Export finalized profile** once print quality is satisfactory:
   ```bash
   python3 scripts/adv4_cli.py --json export-profile \
     --from-run runs/<best_run> \
     --name "Adv4 0.4mm <Filament> Tuned" \
     --out-dir out/exported_profiles
   ```

## Adventurer 4 Tuning Heuristics

- **Hardware limits**:
  - Standard nozzle max: **240°C** (265°C only with the optional high-temp nozzle assembly).
  - Heated bed max: **110°C**.
  - Bowden extruder: typical retraction length is **4.5–6.5 mm** at **25–35 mm/s** (avoid excessive retraction > 8 mm to prevent heat-creep clogs).
  - Conservative volumetric flow ceiling on 0.4 mm nozzle: ~8–12 mm³/s for PLA/HS PLA, ~6–7.5 mm³/s for PETG/ABS.
- **Symptom → Parameter guide** (change 1–2 parameters at a time):
  - **Stringing / oozing**: Lower `nozzle_temperature` by 5°C, increase `filament_retraction_length` by +0.5 mm (up to ~6.5 mm), or increase `travel_speed`.
  - **Rough / blobby outer walls**: Lower `filament_flow_ratio` by 0.02–0.03, reduce `outer_wall_speed` (20–30 mm/s), or lower `nozzle_temperature` by 5°C.
  - **Under-extrusion / gaps between lines**: Raise `filament_flow_ratio` by +0.02–0.04, raise `nozzle_temperature` by +5°C, or lower `filament_max_volumetric_speed`.
  - **Sagging overhangs / bridges**: Increase `fan_max_speed` / `overhang_fan_speed` (for PLA), lower `bridge_speed` / `outer_wall_speed`, or lower `nozzle_temperature` by 5°C.
  - **Poor first-layer adhesion / warping**: Raise `hot_plate_temp_initial_layer` / `textured_plate_temp_initial_layer` by +5°C, slow `initial_layer_speed` (15 mm/s), or add `brim_type=outer_only` + `brim_width=5`.
- **Physical safety**:
  - Never start a print automatically without confirming the bed has been cleared of the previous test piece.

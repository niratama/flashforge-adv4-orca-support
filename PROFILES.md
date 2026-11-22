# FlashForge 公式プロファイル変換ガイド（OrcaSlicer 2.5+ 向け）

Flash Studio Desktop（旧 Orca-Flashforge）および FlashPrint 5 に含まれる FlashForge 公式プロファイルを、OrcaSlicer 2.5 系でそのままインポート可能なユーザープロファイル（`.json` / `.zip`）へ変換するスクリプトの使い方と変換仕様をまとめています。

---

## 1. 2 つの変換スクリプトの使い分け

| スクリプト | 変換元 | 生成されるもの | おすすめ用途 |
| :--- | :--- | :--- | :--- |
| `scripts/convert_flashstudio_filaments.py` | Flash Studio (`system/`) | FlashForge 製フィラメント **49 銘柄**（`filament` のみ） | 最新の FlashForge 製フィラメント（PLA Matte / Silk / HS PLA / PETG Pro / CF 系など）を幅広く使いたい場合。`--adv4-profile-dat` で Adv4 用に体積速度キャップも可能 |
| `scripts/convert_flashprint_profiles.py` | FlashPrint 5 (`profile.dat`) | Adv4 Series 公式の **フィラメント（14 件）＋プロセス（15 件）** | FlashPrint 5 で実績のある Adventurer 4 向けの温度・フロー率・リトラクション・速度・加速度をそのまま再現したい場合 |

---

## 2. 事前準備（入力ファイルの配置）

各アプリのファイルを以下のように配置するか、実行時に CLI オプションでパスを指定してください（`tmp/` は `.gitignore` 対象です）。

* **Flash Studio（旧 Orca-Flashforge）**:
  * `%APPDATA%\Orca-Flashforge\system\`（またはインストール先の `resources\profiles\`）
  * 既定パス: `tmp/flashforge-apps/AppData/Orca-Flashforge/system`
* **FlashPrint 5**:
  * インストール先の `profile.dat`
  * 既定パス: `tmp/flashforge-apps/FlashPrint 5/profile.dat`

---

## 3. Flash Studio フィラメント変換（`scripts/convert_flashstudio_filaments.py`）

### 基本の使い方

```bash
# 1) 元の値のまま 49 銘柄を変換（汎用版）
python3 scripts/convert_flashstudio_filaments.py

# 2) FlashPrint 5 の Adventurer 4 Series 公式値で最大体積速度をキャップして変換（Adv4 推奨）
python3 scripts/convert_flashstudio_filaments.py \
  --adv4-profile-dat "tmp/flashforge-apps/FlashPrint 5/profile.dat" \
  --out-dir dist/orca-flashforge-filaments-adv4 \
  --zip-path dist/flashforge-filaments-orcaslicer-adv4.zip
```

### 主なオプション

| オプション | 既定値 | 説明 |
| :--- | :--- | :--- |
| `--system-dir` | `tmp/flashforge-apps/AppData/Orca-Flashforge/system` | Flash Studio の `system` ディレクトリ（配下に `Flashforge/filament` と `OrcaFilamentLibrary/filament` が必要） |
| `--out-dir` | `dist/orca-flashforge-filaments` | 変換後の個別 `.json` 出力先 |
| `--zip-path` | `dist/flashforge-filaments-orcaslicer.zip` | OrcaSlicer 一括インポート用 ZIP 出力先 |
| `--adv4-profile-dat` | 未指定 | 指定すると FlashPrint 5 の `profile.dat` から Adventurer 4 Series の最大体積速度上限を読み取り、超過分を自動キャップ |

### 変換内容の詳細

1. **継承チェーン（`inherits`）の完全フラット化**
   * `Flashforge/filament/` と `OrcaFilamentLibrary/filament/` を読み込み、親テンプレートからの継承をすべて解決した単体 JSON に展開します（`inherits: ""`）。
2. **銘柄ごとの集約と正規化（約 500 件 → 49 銘柄）**
   * `@` より前の銘柄名でグルーピングし、`@` なしの汎用ベースを最優先、無い場合は 0.4mm 標準ノズル（`AD5M` → `AD5X` → `Adventurer A5` → `C5` → `G4` …）を代表バリアントとして選出します。
   * `filament/` フォルダに誤混入していたマシンプロファイル 2 件（`Flashforge Creator 5 [Pro] 0.8 nozzle.json`）と、タイポ重複 1 件（`Flashforge PLA Buint Ti`）を除外しています。
   * Windows / macOS のファイルシステムで衝突する大文字小文字表記揺れ（`FlashForge PPS` / `Flashforge PLA LITE` 等）を統一しています。
3. **OrcaSlicer 2.5 ユーザープロファイル化と独自キー除去**
   * `from: "User"`, `type: "filament"`, `compatible_printers: []`, `version: "2.2.0.0"` を設定し、Adventurer 4 を含む全プリンターで選択可能にしています。
   * Flash Studio 独自の非標準キー（`additional_fan_full_speed_layer`, `close_additional_fan_first_x_layers`, `first_x_layer_fan_speed`, `filament_extruder_variant`, `long_retractions_when_ec`, `retraction_distances_when_ec` 等）およびシステム用メタデータ（`setting_id`, `filament_id`, `instantiation` 等）を除去しています。
4. **温度レンジ不整合の自動補正**
   * `nozzle_temperature` が `nozzle_temperature_range_high` を超えている不整合（例: `Flashforge PETG Pro` の 265℃ vs 上限 260℃）を自動補正します。
5. **`--adv4-profile-dat` 指定時の最大体積速度キャップ**
   * `profile.dat` 内の `FlashForge Adventurer 4 Series-*` から `pathWidth × layerHeight × baseSpeed × max(fillSparseSpeedRatio, 1.0) × extrusionRatio` を算出し、素材系統ごとの上限キャップを適用します（元の値が上限以下の素材（TPU 等）はそのまま維持）。
   * 適用上限（Adv4 Series）:
     * **HS PLA 系**: `12.2 mm³/s`（0.4mm HS PLA 由来）
     * **通常 PLA 系**: `8.6 mm³/s`（0.6mm PLA 由来）
     * **PLA-CF**: `4.6 mm³/s`（0.4mm PLA-CF10 由来）
     * **PETG / HS PETG 系**: `7.5 mm³/s`（0.6mm PETG 由来）
     * **PETG-CF**: `4.0 mm³/s`（0.4mm PETG-CF10 由来）
     * **ABS 系**: `7.2 mm³/s`（0.6mm ABS 由来）
     * **ASA 系**: `5.0 mm³/s`（0.4mm ASA の `2.8` は極端に低速なため実用上限 `5.0` に調整）
     * **PC**: `5.8 mm³/s`（0.6mm PC 由来）
     * **その他（PA / HIPS 等）**: `6.0 mm³/s`（Adv4 汎用上限）

---

## 4. FlashPrint 5 直接変換（`scripts/convert_flashprint_profiles.py`）

### 基本の使い方

```bash
# Adventurer 4 Series（0.3 / 0.4 / 0.6mm）のフィラメント＋プロセスを一括生成
python3 scripts/convert_flashprint_profiles.py

# ラフト設定（raftEnable=true）もそのまま残したい場合
python3 scripts/convert_flashprint_profiles.py --keep-raft

# Adventurer 4 Pro 向けに生成したい場合の例
python3 scripts/convert_flashprint_profiles.py \
  --machine-prefix "FlashForge Adventurer 4 Pro-" \
  --label "FP5 Adv4Pro" \
  --out-dir dist/flashprint-adv4pro-orcaslicer \
  --zip-path dist/flashprint-adv4pro-orcaslicer.zip
```

### 主なオプション

| オプション | 既定値 | 説明 |
| :--- | :--- | :--- |
| `--profile-dat` | `tmp/flashforge-apps/FlashPrint 5/profile.dat` | FlashPrint 5 の `profile.dat` パス |
| `--machine-prefix` | `FlashForge Adventurer 4 Series-` | `profile.dat` 内で抽出対象とする機種プレフィックス |
| `--label` | `FP5 Adv4` | 生成されるプリセット名の先頭ラベル |
| `--keep-raft` | `false` | 指定すると `raftEnable=true` を `raft_layers: "3"` として維持（既定では OrcaSlicer の使い勝手を優先し `"0"`） |
| `--out-dir` | `dist/flashprint-adv4-orcaslicer` | 個別 JSON 出力先（`filament/` と `process/` を作成） |
| `--zip-path` | `dist/flashprint-adv4-orcaslicer.zip` | 一括インポート用 ZIP 出力先 |

### `profile.dat` フォーマットと変換マッピング

`profile.dat` は先頭 16 バイトのマジックヘッダ（`fprofile\0...`）＋ uint32 LE のエントリ数に続き、`[name_len (uint32)][content_len (uint32)][name][INIテキスト]` が並ぶ非圧縮アーカイブです。1 エントリにフィラメント設定と印刷設定が混在しているため、スクリプトで以下に分離・変換します。

#### フィラメント設定（`type: "filament"` / 14 件）
* **命名規則**: `<label> <ノズル径>mm <素材>`（例: `FP5 Adv4 0.4mm PLA`）
* **直接マッピング**:
  * `extruderTemp0` → `nozzle_temperature`, `nozzle_temperature_initial_layer`
  * `platformTemp` → `cool_plate_temp` / `eng_plate_temp` / `hot_plate_temp` / `textured_plate_temp`（各 `_initial_layer` 含む）
  * `extrusionRatio` → `filament_flow_ratio`
  * `retractLen0` / `retractInSpeed0` / `retractOutSpeed0` → `filament_retraction_length` / `filament_retraction_speed` / `filament_deretraction_speed`
  * `fanMode0` / `fanSpeed0` → `fan_min_speed`, `fan_max_speed`, `overhang_fan_speed`, `close_fan_the_first_x_layers`（`0`=常時 ON, `1`=常時 OFF, `2`=初層後 ON）
  * `zHopMode` / `zHopHeight` → `filament_z_hop`, `filament_z_hop_types`
  * `minSpeed` → `slow_down_min_speed`
  * `pathWidth × layerHeight × baseSpeed × max(fillSparseSpeedRatio, 1.0) × extrusionRatio` → `filament_max_volumetric_speed`（算出値そのまま）
* **標準値補完**: FlashPrint 5 に存在しない `filament_density`, `filament_cost`, `temperature_vitrification`, `nozzle_temperature_range_low/high`, `default_filament_colour` のみ素材標準値で補完しています。

#### プロセス設定（`type: "process"` / 15 件）
* **命名規則**: `<層高>mm <label> <ノズル径>mm <素材> <Standard/Fast>`（例: `0.20mm FP5 Adv4 0.4mm HS PLA Fast`）
* **直接マッピング**:
  * `layerHeight` / `firstLayerHeight` → `layer_height` / `initial_layer_print_height`
  * `pathWidth` → `line_width` および各部位の `*_line_width`
  * `shellCnt` / `fillTopSolidCnt` / `fillBottomSolidCnt` → `wall_loops` / `top_shell_layers` / `bottom_shell_layers`
  * `fillDensity` / `fillPattern` / `fillStartAngle` / `fillOverlapShellRatio` → `sparse_infill_density` / `sparse_infill_pattern`（`1`→`honeycomb`, `2`→`grid`） / `infill_direction` / `infill_wall_overlap`
  * `baseSpeed` と各 `*SpeedRatio` / `*MaxSpeed` → `outer_wall_speed`, `inner_wall_speed`, `sparse_infill_speed`, `internal_solid_infill_speed`, `top_surface_speed`, `gap_infill_speed`, `initial_layer_speed`, `bridge_speed`, `support_speed`, `travel_speed`
  * `acceleration*` → `default_acceleration`, `outer_wall_acceleration`, `inner_wall_acceleration`, `internal_solid_infill_acceleration`, `sparse_infill_acceleration`, `travel_acceleration`
  * `brimEnable` / `brimMargin` → `brim_type` / `brim_width`
  * `supportLineSpaceZ` / `supportLineSpaceXy` → `support_top_z_distance` / `support_object_xy_distance`
  * `vaseMode` → `spiral_mode`

---

## 5. OrcaSlicer 2.5 系へのインポート手順

### 方法 A: ZIP から一括インポート（推奨）

1. OrcaSlicer を起動し、上部メニューの **`ファイル` ＞ `インポート` ＞ `設定をインポート...`** を開きます。
2. 生成された ZIP ファイルをそのまま選択します（解凍不要です）。
   * Flash Studio 由来（Adv4 体積速度キャップ版）: `dist/flashforge-filaments-orcaslicer-adv4.zip`
   * Flash Studio 由来（キャップなし汎用版）: `dist/flashforge-filaments-orcaslicer.zip`
   * FlashPrint 5 由来（Adv4 フィラメント＋プロセス）: `dist/flashprint-adv4-orcaslicer.zip`
3. インポート完了メッセージが出たら、各ドロップダウンの **「ユーザープリセット」** に追加されていることを確認します（反映されない場合は OrcaSlicer を再起動してください）。

### 方法 B: 設定フォルダへ手動コピー

1. OrcaSlicer の **`ヘルプ` ＞ `設定フォルダを開く`** から設定フォルダを開きます。
2. 以下のフォルダへ `.json` ファイルをコピーして OrcaSlicer を再起動します。
   * フィラメント: `user/default/filament/`
   * プロセス: `user/default/process/`

---

## 6. Adventurer 4 での運用上の注意点

* **ノズル上限温度**: Adventurer 4 の標準ノズルは **240℃**、高温ノズルは **265℃** が上限です。Flash Studio 由来プロファイルに含まれる 270℃ 以上の高耐熱素材（PC / PA-CF / PAHT-CF / PPS 等）はそのままでは使用できません。標準 240℃ ノズルで PETG / ABS / ASA を印刷する場合は、ノズル温度を 240℃ 以下に調整するか 265℃ 高温ノズルを使用してください。
* **最大体積速度の実機微調整**: 実機のノズル状態やフィラメントロットに合わせて上限を詰めたい場合は、OrcaSlicer 上部メニューの **`キャリブレーション` ＞ `その他` ＞ `最大流量（Max Flowrate）`**（Adv4 の PLA なら開始 `4` / 終了 `14` / ステップ `0.5` 程度）を実行し、荒れ始めた値の 80〜85% を `filament_max_volumetric_speed` に設定してください。

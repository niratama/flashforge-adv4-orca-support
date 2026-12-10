# Adventurer 4 Linux CLI + PLA プリント調整ログ

Linux 版 OrcaSlicer CLI（`orca-slicer`）と `scripts/adv4_cli.py`（HA プロキシ経由）を用いた Flashforge 純正 PLA フィラメントの品質最優先チューニング記録です。

---

## 1. 検証環境

- **プリンター**: FlashForge Adventurer 4（HA プロキシ経由）
  - **装着ノズル**: `0.4-265`（高温 0.4 mm ノズル）
  - **ビルドプレート**: テクスチャ PEI プレート
- **フィラメント**: Flashforge 純正 PLA（赤）
- **OrcaSlicer CLI**: OrcaSlicer 2.5.3 AppImage（`/opt/orca-slicer/bin/orca-slicer`）
- **ベースプロファイル**:
  - Machine: `profiles/machine/Flashforge Adventurer 4 0.4 nozzle.json`
  - Process: `dist/flashprint-adv4-orcaslicer/process/0.20mm FP5 Adv4 0.4mm PLA Standard.json`
  - Filament: `dist/flashprint-adv4-orcaslicer/filament/FP5 Adv4 0.4mm PLA.json`

---

## 2. PLA 調整イテレーション履歴

| 試行 | モデル | ランディレクトリ | 主な設定（ベースからの差分） | 結果・観察メモ |
| :--- | :--- | :--- | :--- | :--- |
| **first_layer1** | `first-layer` | `runs/20261208_135106_pla_first_layer` | ベースそのまま<br>・ノズル: `220℃` / ベッド: `55℃`<br>・フロー率: `0.94` / ファン: `25%`<br>・1層目: 高さ `0.30 mm` / 幅 `0.40 mm` | **1層目で剥離・団子になり失敗**<br>・外周ラインが丸いまま押し潰されず角から浮き、ノズルに巻き込まれた。 |
| **first_layer2** | `first-layer` | `runs/20261208_142444_pla_first_layer2` | ・`initial_layer_print_height`: `0.20`<br>・`initial_layer_line_width`: `0.48`<br>・1層目ベッド温度: `60℃` | **定着成功・ただしライン間に隙間**<br>・プレート上では全面定着したが、裏面はライン間の結合が弱く剥がす際に中央が裂けた（`filament_flow_ratio=0.94` 不足）。 |
| **first_layer3** | `first-layer` | `runs/20261208_144617_pla_first_layer3` | `first_layer2` に以下を追加：<br>・`filament_flow_ratio`: `1.00` | **造形完了・合格**<br>・隙間が大幅に減り、1 枚のシートとして綺麗に剥離。上面も均一で滑らか。 |
| **retraction1** | `retraction` | `runs/20261208_154339_pla_retraction1` | `first_layer3` と同一条件 | **造形完了・良好（約 25 分 31 秒）**<br>・**糸引きゼロ**、底面 PEI シボ均一、土台上面も非常に滑らか。<br>・印刷開始点に小さな垂れループ、タワー頂面縁に軽度のダレ（`220℃`・ファン `25%` の影響）。 |
| **overhang1** | `overhang` | `runs/20261208_162240_pla_overhang1` | `retraction1` に以下を追加：<br>・`nozzle_temperature`: `210`（1層目 `215`）<br>・`fan_min/max/overhang`: `60 / 80 / 100` | **最終層約 70% で剥離・ノズルに宙吊り**<br>・階段オーバーハング 2 段・ブリッジとも通過し底面/上面は綺麗だったが、ブリムなしで最終層塗り中に外れてノズルに付着。 |
| **overhang2** | `overhang` | `runs/20261208_171049_pla_overhang2` | `overhang1` から変更：<br>・2層目以降ベッド: `60℃`<br>・`close_fan_the_first_x_layers`: `2` / `full_fan`: `4`<br>・`fan_min/max/overhang`: `40 / 60 / 80` | **階段オーバーハング 1 段目で剥離・宙吊り**<br>・冷却を弱めたことでオーバーハング端が早期にカールし、Z-hop `0.2 mm` を超えてノズルと衝突。真因が「冷却不足＋ブリムなし」と判明。 |
| **overhang3** | `overhang` | `runs/20261208_174634_pla_overhang3` | `overhang2` から変更：<br>・`nozzle_temperature`: `205`（1層目 `215`）<br>・2層目以降ベッド: `55℃`<br>・`fan_min/max/overhang`: `70 / 100 / 100`<br>・`filament_z_hop`: `0.4`<br>・`brim_type`: `outer_only` / `brim_width`: `4` | **最後まで剥がれず完走（約 26 分 24 秒）**<br>・底面・上面・20 mm ブリッジ上面は良好。<br>・`filament_z_hop=0.4` による垂直リフト起因で、柱の間に水平の糸引きが急増。 |
| **overhang4** | `overhang` | `runs/20261208_182239_pla_overhang4` | `overhang3` から変更：<br>・`filament_z_hop`: `0.2`<br>・`filament_retraction_length`: `6.0`<br>・`filament_retraction_speed`: `35` | **造形完了・大幅改善（約 25 分 57 秒）**<br>・**糸引きが 8〜9 割激減**し、底面シボ・上面の滑らかさ・20 mm ブリッジ水平度・階段オーバーハングとも良好。 |
| **cube1** | `cube` (20mm) | `runs/20261208_191358_pla_cube1` | `overhang4` と同一条件 | **1層目で剥離し手動キャンセル**<br>・連続印刷による PEI 中央の皮脂付着＋小面積モデルでのブリム出だし巻き込み。 |
| **cube2** | `cube` (20mm) | `runs/20261208_200031_pla_cube2` | `cube1` に以下を変更（プレート洗浄後）：<br>・`initial_layer_line_width`: `0.50` | **造形完了・非常に良好（約 26 分 36 秒）**<br>・外壁が非常に滑らかで角がシャープ、リンギングなし。<br>・天面・底面とも隙間ゼロ・反りゼロ。<br>・**ノギス実測: X / Y / Z 全方向 `20.0 mm` ジャストで確定。** |
| **benchy1** | `3DBenchy.stl` | `runs/20261208_204115_pla_benchy` | `Adv4 0.4mm PLA Tuned` そのまま | **1層目右側で定着失敗し手動停止**<br>・左側（船尾）は定着したが右側（船首）ほど Z ギャップが広く巻き込み。<br>・別モデル印刷時のスカート 2 周空打ちと合わせ、**開始 G-code のパージ不足（`E8` vs FlashPrint 公式 `E18.8`）**＋ベッド右下がり傾向が原因と判明。 |

---

## 3. 追加で実施したマシン・CLI 改善

- **開始 G-code のパージライン強化**（`profiles/machine/Flashforge Adventurer 4 0.4 nozzle.json`）:
  - FlashPrint 5 公式（0.3 / 0.4 / 0.6 mm ノズル共通で `pre-extrude` 約 `E18.8 mm`）に合わせ、従来の 80 mm 単線パージ（`E8`）から **120 mm 往復パージ（`E12` → `E22`、合計 22 mm）** へ変更。
  - 終了時 `E-3`＋予熱中の垂れによる空洞を確実に埋め、1 層目（スカート／ブリム最外周）の出だし抜けを防止。
- **9 点ベッドレベリングテストモデルの追加**（`scripts/adv4_cli.py test-model --kind bed-level`）:
  - 220×200 mm ベッド内の 3×3 グリッド（25×25×0.2 mm × 9 点、全体 175×155 mm）を生成可能に。
- **`G92 E<val>` の累積絶対 E 値への自動正規化**（`flashforge_client.py` / `ha_addon/adventurer4_bridge/proxy/core/protocol.py`）:
  - 9 点テストの実機検証で、Adventurer 4 ファームウェアが印刷途中の `G92 E0` を期待通り処理できず、次パッチ移動時に約 41 mm の異常逆回転（異音＋前半空打ち）が発生する現象を特定。
  - `wrap_gcode_as_gx()` 内で `G92 E<val>` を FlashPrint 5 互換の累積絶対 E 値へ自動畳み込み（`fold_g92_extrusion_resets()`）するよう修正し、生の OrcaSlicer G-code で 9 点すべて正常造形できることを実機確認。

---

## 4. 書き出し済みプロファイル（`cube2` ベース）

`runs/20261208_200031_pla_cube2` から OrcaSlicer GUI でそのままインポート可能なユーザープロファイル JSON を書き出し済みです：

- `profiles/tuned/Adv4 0.4mm PLA Tuned (filament).json`
- `profiles/tuned/Adv4 0.4mm PLA Tuned (process).json`

### 確定パラメータ要約（ベースからの変更点）
- **フィラメント**:
  - `filament_flow_ratio`: `1.00`（ベース `0.94`）
  - `nozzle_temperature`: `205`（1層目 `nozzle_temperature_initial_layer`: `215`、ベース `220`）
  - 1層目ベッド温度: `60`（2層目以降 `55` 維持）
  - `close_fan_the_first_x_layers`: `2` / `full_fan_speed_layer`: `4`
  - `fan_min_speed`: `70` / `fan_max_speed`: `100` / `overhang_fan_speed`: `100`（ベース `25`）
  - `filament_retraction_length`: `6.0` / `filament_retraction_speed`: `35`（ベース `5.5` / `25`）
  - `filament_z_hop`: `0.2`（`0.4` では糸引き悪化を確認）
- **プロセス**:
  - `initial_layer_print_height`: `0.20` / `initial_layer_line_width`: `0.50`（ベース `0.30` / `0.40`）
  - `brim_type`: `outer_only` / `brim_width`: `4`（底面積が大きいモデルでは GUI 側で OFF にして運用可）

---

## 5. 次回（速度アップ向けプロファイル）に向けたメモ

- 現在の品質優先プロファイルは `filament_max_volumetric_speed: 3.76 mm³/s`、外壁 `25 mm/s` / 内壁 `35 mm/s` / インフィル `50 mm/s` と非常に保守的な速度設定。
- 高速版を別途作成する場合は、この確定プロファイルをベースに以下を段階的にテストするとよい：
  1. `filament_max_volumetric_speed`: `3.76` → `6.0〜8.0 mm³/s`
  2. `outer_wall_speed`: `25 → 40 mm/s`、`inner_wall_speed`: `35 → 60 mm/s`、`sparse_infill_speed`: `50 → 80 mm/s`
  3. 速度上昇に伴い押し出し不足や艶ムラが出た場合のみ `nozzle_temperature` を `+5℃`（`210℃`）へ調整

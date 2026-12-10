# Adventurer 4 Linux CLI + ABS プリント調整ログ

Linux 版 OrcaSlicer CLI（`orca-slicer`）と `scripts/adv4_cli.py` を用いた実機検証および ABS フィラメント調整の記録です。

---

## 1. 検証環境

- **作業ブランチ / Worktree**: `feat/adv4-cli`（`feat-adv4-cli/`）
- **プリンター**: FlashForge Adventurer 4（`192.168.1.25:8899`）
  - **装着ノズル**: `0.4-265`（高温 0.4 mm ノズル）
  - **ビルドプレート**: テクスチャ PEI プレート
- **フィラメント**: ABS（黒）
- **OrcaSlicer CLI**: OrcaSlicer 2.5.3 AppImage（`/opt/orca-slicer/bin/orca-slicer`、`DISPLAY` 未設定・`xvfb` なしでヘッドレス動作を確認）
- **ベースプロファイル**:
  - Machine: `profiles/machine/Flashforge Adventurer 4 0.4 nozzle.json`
  - Process: `../main/dist/flashprint-adv4-orcaslicer/process/0.20mm FP5 Adv4 0.4mm ABS Standard.json`
  - Filament: `../main/dist/flashprint-adv4-orcaslicer/filament/FP5 Adv4 0.4mm ABS.json`

---

## 2. CLI 実機検証で判明した知見と実装済み修正

| コミット | 内容 |
| :--- | :--- |
| `9c5c3e3` | Linux 向けゼロ依存 CLI（`scripts/adv4_cli.py`）、Adv4 マシンプロファイル、AI 調整スキル（`.agents/skills/adv4-print-tuning/SKILL.md`）、ユニットテスト追加 |
| `dd5477a` | 実機接続で発覚した `FlashforgeClient(host=...)` 引数名、`get_full_status()` レスポンス構造、ABS プロファイルの `nozzle_temperature_range_high=265` 誤検知を修正 |
| `d2d2ea0` | 開始 G-code を公式 OrcaSlicer `Flashforge Adventurer 4 Series 0.4 Nozzle` プリセット（`M140`/`M104`/`M7`/`M6`）に一致させ、実機エラー「モデルサイズ情報が見つかりません」を解消 |
| `5e5b2ef` | OrcaSlicer CLI が省略するサムネイルを補完するため、G-code の押出パスから 80×60 アイソメトリック PNG を純 Python で描画・埋め込みする機能を追加（**実機タッチパネルでの表示を確認済み**） |

---

## 3. ABS 調整イテレーション履歴

| 試行 | モデル | ランディレクトリ | 主な設定（ベースからの差分） | 結果・観察メモ |
| :--- | :--- | :--- | :--- | :--- |
| **iter1** | `retraction` | `runs/20261205_143906_abs_official` | ベースそのまま<br>・ノズル: `240℃` / ベッド: `105℃`<br>・フロー率: `0.96` / リトラクション: `6 mm @ 30 mm/s`<br>・1層目: 高さ `0.30 mm` / 幅 `0.40 mm` / ブリムなし | **造形完了（約 28 分 36 秒）**<br>・糸引きゼロ・反りゼロ・側面良好。<br>・土台上面およびタワー頂面に軽度の押し出し過多、左タワー根元に飛び出し 1 箇所。 |
| **iter2** | `retraction` | `runs/20261205_155754_abs_iter2` | ・`filament_flow_ratio`: `0.93`<br>・`nozzle_temperature`: `235`（1層目 `240℃`） | **途中で剥離して失敗**<br>・1層目ライン間に隙間があり押し潰し不足。<br>・土台上面自体は `iter1` より滑らかに改善。 |
| **iter3** | `retraction` | `runs/20261206_143704_abs_iter3` | ・`filament_flow_ratio`: `0.94`<br>・`nozzle_temperature`: `235`（1層目 `240℃`）<br>・`initial_layer_print_height`: `0.24` / `initial_layer_line_width`: `0.48`<br>・`brim_type`: `outer_only` / `brim_width`: `4` | **造形完了・非常に良好（約 29 分 37 秒）**<br>・1層目底面に PEI シボが均一転写され密着完璧。<br>・タワー根元の飛び出し完全解消、糸引きゼロ、上面も滑らか。<br>・**実機タッチパネルで自動生成サムネイルの表示を確認。** |
| **overhang1** | `overhang` | `runs/20261206_153113_abs_overhang` | `iter3` と同一条件 | **造形完了（約 29 分 54 秒）**<br>・上面・20 mm ブリッジは概ね良好。<br>・右端の角に ABS 特有の反り・浮きが発生（2層目からファン ON の影響）。 |
| **overhang2** | `overhang` | `runs/20261206_161836_abs_overhang2` | `iter3` に以下を追加：<br>・`close_fan_the_first_x_layers`: `4` / `full_fan_speed_layer`: `5`<br>・`overhang_fan_speed`: `35`<br>・`brim_width`: `6` | **造形完了・大幅改善（約 31 分 12 秒）**<br>・**角の反り・浮きが完全に解消**し底面が端までフラットに密着。<br>・20 mm ブリッジ裏面も前回より引き締まり改善。<br>・ブリム最外周 1〜2 周がパージ不足で浮く傾向あり（本体には無影響）。 |
| **cube1** | `cube` (20mm) | `runs/20261206_170526_abs_cube` | `overhang2` に `skirt_loops=1`, `brim_width=4` を追加 | **1層目で剥離して失敗**<br>・`skirt_loops=1` の未定着糸が角に巻き込まれ、ノズルが引っ掛けて引き剥がし。 |
| **cube2** | `cube` (20mm) | `runs/20261206_171829_abs_cube2` | `overhang2` と完全同一（`skirt_loops=0`, `brim_width=6`） | **1層目で剥離して失敗（もじゃもじゃ）**<br>・G-code 構造は `overhang2` と同一。連続 ABS 出力による PEI 中央の油膜・被膜と、外周ブリム浮きが小面積（20×20 mm）の本体ごと巻き込んだと判断。 |
| **cube3** | `cube` (20mm) | `runs/20261210_120218_abs_cube3` | `Adv4 0.4mm ABS Tuned` ＋ **新マシン開始 G-code（120 mm 往復パージ `E22`）** | **造形完了・極めて良好（約 33 分 15 秒）**<br>・**パージ往路の最初の約 90 mm（約 `E9` 分）が空打ち**で、残り 30 mm〜復路 120 mm（`E12 → E22`）で安定吐出（旧 `E8` パージでは完全に不足していたことが実測で裏付けられた）。<br>・ブリム最外周の 1 周目から浮き・欠けゼロで完璧に密着、キューブ外壁・天面・角とも反りゼロで非常に美しい仕上がり。<br>・**ノギス実測: X `20.0 mm` / Y（奥行き）`19.9 mm` / Z `20.0 mm`（ABS 収縮を含めて極めて高精度）。** |

---

## 4. 書き出し済みプロファイル（`overhang2` ベース）

`runs/20261206_161836_abs_overhang2` から OrcaSlicer GUI でもそのままインポート可能なユーザープロファイル JSON を書き出し済みです：

- `profiles/tuned/Adv4 0.4mm ABS Tuned (filament).json`
- `profiles/tuned/Adv4 0.4mm ABS Tuned (process).json`

### 確定パラメータ要約（ベースからの変更点）
- **フィラメント**:
  - `filament_flow_ratio`: `0.94`
  - `nozzle_temperature`: `235`（1層目 `nozzle_temperature_initial_layer`: `240`）
  - `close_fan_the_first_x_layers`: `4` / `full_fan_speed_layer`: `5`
  - `overhang_fan_speed`: `35`（通常層 `12` 維持）
- **プロセス**:
  - `initial_layer_print_height`: `0.24` / `initial_layer_line_width`: `0.48`
  - `brim_type`: `outer_only` / `brim_width`: `6`（`skirt_loops`: `0`）

---

## 5. 次回さらに詰める場合のメモ

- **小面積パーツ（20×20 mm `cube` 等）で1層目が浮く場合**:
  1. PEI シートを食器用中性洗剤＋ぬるま湯で丸洗いして ABS 被膜・皮脂をリセット
  2. `initial_layer_print_height=0.20` / `initial_layer_line_width=0.50` / `brim_width=4` で1層目の押し潰し余裕を増やす
- **240℃ 超の高温印刷を試す場合**:
  - 装着ノズルは `0.4-265` なので、`config.json` の `cli.safety.max_nozzle_temp` を `265` に引き上げ可能

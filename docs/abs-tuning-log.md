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
- **テストモデル**: `out/test_retraction_abs.stl`（40×12×30 mm 2本タワー・リトラクションテスト）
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
| `5e5b2ef` | OrcaSlicer CLI が省略するサムネイルを補完するため、G-code の押出パスから 80×60 アイソメトリック PNG を純 Python で描画・埋め込みする機能を追加 |

---

## 3. ABS 調整イテレーション履歴

| 試行 | ランディレクトリ | 主な設定（ベースからの差分） | 結果・観察メモ |
| :--- | :--- | :--- | :--- |
| **iter1** | `runs/20261205_143906_abs_official` | ベースそのまま<br>・ノズル: `240℃`（1層目 `240℃`）<br>・ベッド: `105℃`<br>・フロー率: `0.96`<br>・リトラクション: `6 mm @ 30 mm/s`<br>・1層目: 高さ `0.30 mm` / 幅 `0.40 mm` / ブリムなし | **造形完了（約 28 分 36 秒）**<br>・糸引きゼロ、反りゼロ、側面積層も非常に良好。<br>・土台上面およびタワー頂面に軽度の押し出し過多（斜めラインの盛り上がり）。<br>・左タワー根元（Z ≈ 3〜4 mm）に小さな飛び出しが 1 箇所（土台上面の余剰溜まりが擦り付いた可能性）。 |
| **iter2** | `runs/20261205_155754_abs_iter2` | `iter1` から以下を変更（サムネイル自動埋め込み有効）<br>・`filament_flow_ratio`: `0.96` → **`0.93`**<br>・`nozzle_temperature`: `240` → **`235`**（1層目は `240℃` 維持） | **途中でプレートから剥離して失敗**<br>・底面の観察で1層目ライン間にわずかな隙間があり、押し潰し不足だったことを確認（`0.30 mm` 高さ × `0.40 mm` 幅 + フロー減）。<br>・一方で土台上面の滑らかさは `iter1` より明確に改善。 |

---

## 4. 再開時の次アクション（`iter3` 案）

### 事前確認
1. ノズル先端の糸クズを除去し、ビルドプレートがクリアであることを確認
2. 必要なら `status` / `snapshot --led` で実機が `READY` であることを確認

### `iter3` の調整方針
`iter2` で確認できた上面の改善を維持しつつ、1層目の PEI への食いつきを強化する：

- `filament_flow_ratio`: `0.94`（`iter1` の `0.96` と `iter2` の `0.93` の中間）
- `nozzle_temperature`: `235`（1層目は `240℃` 維持）
- `initial_layer_print_height`: `0.30` → **`0.24`**
- `initial_layer_line_width`: `0.40` → **`0.48`**
- `brim_type`: `outer_only` / `brim_width`: `4`（ブリムなしで1層目設定単体の効果を見たい場合は省略可）

### 再開コマンド例

```bash
cd /home/developer/projects/flashforge-adv4-orca-support/feat-adv4-cli

# 状態確認
python3 scripts/adv4_cli.py --config ../main/config.json status

# iter3 をスライスしてそのまま印刷開始（サムネイル自動埋め込み付き）
python3 scripts/adv4_cli.py --config ../main/config.json --orca-bin /opt/orca-slicer/bin/orca-slicer \
  slice --from-run runs/20261205_143906_abs_official \
  --set filament_flow_ratio=0.94 \
  --set nozzle_temperature=235 \
  --set initial_layer_print_height=0.24 \
  --set initial_layer_line_width=0.48 \
  --set brim_type=outer_only \
  --set brim_width=4 \
  --tag abs_iter3 --remote-name abs_retraction_iter3.gcode --start
```

### `iter3` 良好時のゴール
- 必要に応じて `overhang` / `cube` テストモデルで追加確認
- 問題なければ `export-profile` で OrcaSlicer GUI 用ユーザープロファイル JSON を書き出し：
  ```bash
  python3 scripts/adv4_cli.py export-profile \
    --from-run runs/<best_run> \
    --name "Adv4 0.4mm ABS Tuned"
  ```
- 高温ノズル（`0.4-265`）で 240℃ 超を使いたい場合は、`config.json` の `cli.safety.max_nozzle_temp` を `265` に引き上げる。

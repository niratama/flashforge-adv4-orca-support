# Flashforge Adventurer 4 - HAOS Bridge & OrcaSlicer Support

Flashforge Adventurer 4 を **Home Assistant OS（HAOS）** および **OrcaSlicer 2.5.0+** から快適に制御・監視するための統合ツールセットです。

Adventurer 4 本体の **単一 TCP セッション（`:8899`）** および **単一カメラストリーム（`:8080`）** 制約を吸収しつつ、ネイティブ統合プラグイン・高機能 Web UI・Linux CLI による自動調整ワークフローを提供します。

## おすすめの構成

| 構成 | 向いている環境 | 使うコンポーネント |
|---|---|---|
| **構成 A（推奨）: HAOS 集約構成** | Home Assistant と OrcaSlicer / CLI を競合なく同時利用したい | HAOS ローカルカスタム App（`ha_addon/adventurer4_bridge/`）＋ OrcaSlicer プラグイン（HA プロキシモード）＋ HA Web UI（Ingress） |
| **構成 B: OrcaSlicer プラグイン単体** | Home Assistant は使わず、Windows 版 OrcaSlicer から直接使いたい | OrcaSlicer プラグイン（実機直結モード） |
| **構成 C: CLI / スタンドアロンサーバー** | プラグイン無しの OrcaSlicer や Linux ターミナル／AI エージェントから使いたい | `scripts/adv4_cli.py` またはローカルブリッジ（`app.py` / `orca_plugin/server.py`） |

## 主な機能

- **HAOS ハイブリッドプロキシ（`ha_addon/adventurer4_bridge/`）**: 実機への単一 TCP（`:8899`）・カメラ（`:8080`）接続を HAOS 側へ 1 本集約し、HA インテグレーション・HA Web UI（Ingress）・OrcaSlicer プラグイン・`adv4_cli.py` を同時利用可能
- **OrcaSlicer 2.5.0+ ゼロ依存プラグイン（`orca_plugin/`）**: Python 標準ライブラリのみで動作。`PrinterAgent`（ネイティブ `Device` タブ＆直接プリント送信）、`Adventurer 4` 専用タブ（`Pages`）、GUI 設定フォーム、印刷完了通知（OS トースト / OrcaSlicer アプリ内通知）を提供
- **`.gx` 自動ラップ & レイヤー進捗対応**: スライス後の `.gcode` からメタデータ（推定造形時間・フィラメント長・積層ピッチ・造形速度・設定温度・シェル数・ラフト有無）と PNG サムネイル（80×60 24bit BMP 変換）を抽出し、FlashPrint 互換レイヤーコメントを注入して `.gx`（`xgcode 1.0`）へ変換・転送
- **同期された Web UI（HA Web UI / Orca `Adventurer 4` タブ）**:
  - ライブカメラ中継（視聴数・フレーム経過秒数表示、カメラ ON/OFF 永続化、API Key 設定時の Fetch MJPEG ストリーム、エラー時の静止画ポーリングフォールバック＆自動／手動ストリーム復帰）
  - 静止画の定期保存＆履歴ギャラリー（スライダー・サムネイル帯）、「撮影」「LED撮影（消灯中のみ一時点灯→撮影→消灯復元）」
  - 温度推移グラフ（直近 30 分〜4 時間、表示範囲を `localStorage` に保存、ホバーツールチップ付き）
  - 本体制御＆日本語ステータス（`待機中` / `印刷中` / `印刷完了（確認待ち）` / `印刷完了` / `一時停止中` / `未接続`、レイヤー進捗 `Layer X/Y`、現在座標 `~M114`、ジョブメタデータ表示）
  - ライブチューニング（ヘッド目標温度 `0〜265°C`・ベッド目標温度 `0〜110°C`・プリント速度 `10〜200%`）、待機中（`READY`）限定の安全ガード付きモーター制御・再印刷（`~M661` / `~M662` / `~M23`）、緊急停止（`~M112`）
- **Linux CLI（`scripts/adv4_cli.py`）**: `orca-slicer` CLI と連携したテスト造形・撮影・差分調整・プロファイル書き出し

---

## 1. Home Assistant OS（HAOS）プロキシ集約構成（推奨）

Home Assistant と OrcaSlicer プラグイン・`adv4_cli.py` を同時稼働させると、Adventurer 4 の単一セッション制約（`:8899`）および単一カメラ接続制約（`:8080`）により競合が発生します。`ha_addon/adventurer4_bridge/` を HAOS のローカルカスタム App（旧称 Local Add-on）として常駐させると、実機接続を 1 本に集約しつつ以下を共存できます。

- **HA Web UI（Ingress / HTTP `:8000`）**: サイドバーから 1 クリックで開けるダッシュボード（ライブカメラ・温度グラフ・静止画履歴・ファイル送信・軸移動・本体ストレージ再印刷）
- **Home Assistant Core**: TCP `:8899` 透過プロキシ ＋ HTTP `:8080` カメラプロキシ（`joseffallman/hass_flashforge` のカメラエンティティにそのまま対応）＋ HTTP `:8000` `/api/v1/stream`・`/api/v1/snapshot`
- **OrcaSlicer プラグイン / `adv4_cli.py`**: 共通ゼロ依存クライアント（`proxy_client.py`）経由で HTTP `:8000` REST API へ接続
- **プラグイン無しの標準 OrcaSlicer**: OctoPrint 互換 API（`/api/version`, `/api/files/local`）経由でそのままアップロード・印刷開始可能

HAOS への配置・インストール・設定・アップデート手順の詳細は **[ha_addon/adventurer4_bridge/README.md](ha_addon/adventurer4_bridge/README.md)** を参照してください。

---

## 2. Windows 版 OrcaSlicer 2.5.0+ プラグインとして使う

外部ライブラリ不要（Python 標準ライブラリのみ）で動作するプラグインバンドルを生成できます。

```bash
python3 scripts/build_orca_plugin.py
```

生成された `dist/flashforge_adv4_bridge/` フォルダを Windows 側の OrcaSlicer プラグインディレクトリへコピーしてください：

```text
%APPDATA%\OrcaSlicer\orca_plugins\flashforge_adv4_bridge\
```

OrcaSlicer を起動するとプラグインが自動読み込みされ、専用タブ **`Adventurer 4`**（`Pages`）とバックグラウンド機能が起動します（初回のみネットワーク通信・ファイルアクセス等の権限確認ダイアログが表示されます）。

### ネイティブ統合（`PrinterAgent` + `Pages`）を有効にする手順

OrcaSlicer 2.5.0+ のネイティブ **`Device` タブ** と **`Print plate` 直接送信** を使う場合は、以下を設定します：

1. `環境設定 (Preferences)` → `開発者 (Developer)` → `Experimental Features` で **「Use printer agents instead of print hosts」** を ON にする
2. 準備タブ左上のプリンター横にある **編集アイコン（Printer settings）** を開き、上部の **詳細設定 (Advanced)** を ON にする
3. **基本情報 (Basic information)** タブ下部の **Printer Agent** で **「Flashforge Adventurer 4」** を選択してプリセットを保存する
4. （任意）プラグインの **「設定」** タブで **「ローカル HTTP ブリッジを有効にする (`server.enabled`)」を OFF** にすると、ポート `5000` の OctoPrint 互換サーバーを停止し、HA プロキシまたはカメラ中継専用の動的空きポート（`127.0.0.1:0`）のみで **`Device` タブ**（造形開始・カメラ・温度・Lamp・速度・ファン・待機中 XY/Z 移動）と **`Adventurer 4` タブ**（温度推移グラフ・静止画履歴・ライブチューニング・カメラ ON/OFF）を併用できます

### プラグインの設定変更（GUI フォーム）とデータ保存先

OrcaSlicer の **プラグイン** 画面にある **「設定」** タブから、`proxy`（HA プロキシ有効化・URL・API Key）・`printer`（直結時の IP・ポート・カメラ URL 等）・`server`（`enabled` / ホスト / ポート / デバッグ）・`camera`・`history`・`notifications`（印刷完了時の OS トースト / OrcaSlicer アプリ内通知）の各項目をフォーム形式で編集できます。

- **HA プロキシ構成を使う場合**: 「HA プロキシ（HTTP REST API）経由で接続する」を ON にし、HAOS の IP アドレス（例: `http://192.168.1.50:8000`、mDNS ホスト名より IP 指定を推奨）と必要に応じて API Key を入力して保存します。OFF にすると実機直結モードに切り替わります。
- **設定の保存先と優先順位**: フォームで「保存」を押すと OrcaSlicer 本体のプラグイン設定（`%APPDATA%\OrcaSlicer\orca_plugins\config.json`）に保存され、プラグイン読み込み時にフォルダ内の `config.json` / `config-example.json` の値へ上書きマージされて適用されます。
- **スナップショットの保存先**: `camera.snapshot_dir` が相対パス（既定: `snapshots`）のときは OrcaSlicer の公式データ領域 **`%APPDATA%\OrcaSlicer\orca_plugins\plugin_data\flashforge-adv4-bridge\snapshots\`** に保存されるため、プラグイン本体フォルダを上書き更新しても履歴が消えません（Config UI 上で実際の保存先パスをリアルタイム確認でき、絶対パス指定も可能です）。
- **反映方法**: 設定を変更して「保存」した後は、プラグイン画面右上の **「再読込」**（または OrcaSlicer の再起動）を行うと変更が反映されます。

---

## 3. ダッシュボードの使い方（HA Web UI / Orca `Adventurer 4` タブ）

HA Web UI（`http://<HAOS_IP>:8000` または HA サイドバー Ingress）および OrcaSlicer の **`Adventurer 4` タブ** から共通のダッシュボードを利用できます（HA Web UI にはこれに加えてドラッグ＆ドロップによるファイル送信・軸移動・冷却ファン ON/OFF ボタンもあります）。

- **ライブカメラ**
  - ヘッダーのステータスバッジでカメラの接続状態を確認できます（`受信中 (視聴:N)` / `応答待ち` / `静止画更新中 (1fps)` / `切断 / 再接続待ち` / `待機中`）。マウスを乗せると最終フレームからの経過秒数やエラー詳細が表示されます。
  - **カメラ ON / OFF** ボタンでライブ映像の表示を一時停止／再開できます（状態は `localStorage` に保存されます）。
  - **撮影** ボタンで現在の映像を、**LED撮影** ボタンで LED が消灯中の場合のみ一時的に点灯して静止画を履歴へ保存します。
  - **静止画ポーリングフォールバック & ストリーム復帰**: ストリームが切断された場合は自動で 1fps の静止画ポーリング表示へ切り替わり、`ストリーム復帰` ボタンが表示されます。バックオフ付きで自動的にストリームへ復帰を試行するほか、**ストリーム復帰** または **再接続** ボタンで即座にストリームへ戻せます。API Key 設定時は `X-Api-Key` ヘッダ付きの Fetch MJPEG ストリームで表示されます。
  - 実機直結モードで FlashPrint など別アプリが直接 `:8080` を開いていると 1 接続枠が埋まるため、併用する場合は HAOS 集約構成をご利用ください。
- **ステータス & 操作**
  - ヘッド / プラットフォームの現在温度・目標温度、印刷進捗（%・レイヤー `Layer X/Y`・バイト数）、印刷中のファイル名、現在座標（`X / Y / Z` mm、`~M114`）、日本語化された本体状態（`待機中` / `印刷中` / `印刷完了（確認待ち）` / `印刷完了` / `一時停止中` / `未接続`）を表示します（3 秒間隔でポーリング、オフライン時は 5 秒間隔）。
  - 本ブリッジ／HA アドオン経由で送信したジョブを印刷中の場合は、80×60 サムネイルと推定造形時間・フィラメント使用量・積層ピッチ・造形速度・設定温度もあわせて表示します。
  - **一時停止** / **再開** / **印刷中止** / **LED: ON/OFF** のほか、印刷中に **ヘッド目標温度（0〜265°C）**・**プラットフォーム目標温度（0〜110°C）**・**プリント速度（10〜200%）** を変更できます。
  - 下部の安全・メンテナンス行から、待機中（`READY`）限定の **モーター解除 (`~M18`)** / **モーター励磁 (`~M17`)** および確認ダイアログ付きの **緊急停止 (`~M112`)** を実行できます。
- **温度推移グラフ**
  - ヘッド・プラットフォームの実測値（実線）と目標値（破線）の推移を表示します。
  - 右上のプルダウンで表示範囲（直近 `30分` / `1時間` / `2時間` / `4時間`）を切り替えられ、選択した範囲は `localStorage` に保存されます。グラフ上にカーソルを合わせるとその時刻の温度を確認できます。
- **静止画履歴**
  - 自動保存または手動撮影（`撮影` / `LED撮影`）された静止画を、スライダー・前後（`◀` / `▶`）ボタン・下部サムネイル一覧から切り替えて確認できます（自動でも 15 秒ごとに更新）。
- **本体ストレージ（再印刷）**
  - プリンター本体内部ストレージ内のファイル一覧（`~M661`）をキーワードで絞り込み、選択したファイルの 80×60 サムネイル（`~M662`）を確認できます。
  - 待機中（`READY`）のとき、確認ダイアログ付きで **「このファイルを造形開始」**（`~M23`）からそのまま再印刷できます。

---

## 4. Linux CLI でのスライス・送信・AI プリント調整（`scripts/adv4_cli.py`）

OrcaSlicer の標準 CLI（`orca-slicer`）と `flashforge_client.py` / `proxy_client.py` を組み合わせ、GUI やプラグインを使わずに Linux ターミナルや AI エージェント（Antigravity 等）から **テスト造形 → 写真確認 → 差分調整 → 再スライス → ADV4 送信** を回せるゼロ依存 CLI を同梱しています。

### 接続設定（HA プロキシ推奨）

HAOS プロキシの URL・API Key は、XDG 設定ファイル **`~/.config/flashforge-adv4/env`**（`$XDG_CONFIG_HOME` 対応）に置いておくと全ブランチ／worktree から自動で読み込まれます：

```bash
mkdir -p ~/.config/flashforge-adv4 && chmod 700 ~/.config/flashforge-adv4
cat <<'EOF' > ~/.config/flashforge-adv4/env
ADV4_PROXY_URL=http://<HAOS_IP>:8000
ADV4_PROXY_API_KEY=<設定したAPIキー>
EOF
chmod 600 ~/.config/flashforge-adv4/env
```

設定の優先順位は **CLI 引数（`--proxy-url` / `--proxy-api-key` / `--direct`） > プロセス環境変数 > `~/.config/flashforge-adv4/env` > `config.json`** です。

### 基本的な使い方

GitHub Releases から Linux 版 OrcaSlicer（AppImage 等）を取得し、`orca-slicer` として実行できるようにするか、`ORCA_SLICER_BIN`／`--orca-bin` でパスを指定します（ヘッドレス環境では `--xvfb` を付与）。

```bash
# 1. 利用可能なベースプロファイルを検索
python3 scripts/adv4_cli.py profiles --search PLA

# 2. 調整用テストモデル（糸引きタワー / 20mmキューブ / オーバーハング / 1層目パッチ）を生成
python3 scripts/adv4_cli.py test-model --kind retraction --out out/test_retraction.stl

# 3. 初期設定でスライス（--dry-run でコマンド確認、--send / --start でそのまま ADV4 へ送信可）
python3 scripts/adv4_cli.py slice out/test_retraction.stl \
  --machine "profiles/machine/Flashforge Adventurer 4 0.4 nozzle.json" \
  --process "dist/flashprint-adv4-orcaslicer/process/0.20mm FP5 Adv4 0.4mm PLA Standard.json" \
  --filament "dist/flashprint-adv4-orcaslicer/filament/FP5 Adv4 0.4mm PLA.json" \
  --tag init

# 4. 印刷結果の写真を見て前回設定を引き継ぎながら差分調整
python3 scripts/adv4_cli.py slice \
  --from-run runs/20261129_003500_init \
  --set nozzle_temperature=205 \
  --set filament_retraction_length=6.0 \
  --tag iter2

# 5. 調整が完了したら OrcaSlicer GUI でも使えるユーザープロファイルとして書き出し
python3 scripts/adv4_cli.py export-profile \
  --from-run runs/20261129_004500_iter2 \
  --name "Adv4 0.4mm PLA Tuned"

# その他: 単体送信・内蔵カメラ撮影・状態確認・制御（全コマンド --json 対応）
python3 scripts/adv4_cli.py send runs/.../output/plate_1.gcode --start
python3 scripts/adv4_cli.py snapshot --led --out snapshots/check.jpg
python3 scripts/adv4_cli.py --json status
python3 scripts/adv4_cli.py control led on
python3 scripts/adv4_cli.py --direct --json status  # 一時的に実機直結へ切替
```

- **安全ガード**: 既定でノズル `240℃`・ベッド `110℃` の上限チェックおよび送信前の印刷中チェックを行います（高温ノズル利用時などは `config.json` の `cli.safety` で上限変更可能）。
- **AI 連携スキル**: `.agents/skills/adv4-print-tuning/SKILL.md` を同梱しており、対応エージェントにフィラメント名と印刷写真を渡すだけで上記フローを実行できます。

---

## 5. スタンドアロンローカルブリッジサーバーとして使う（任意）

HAOS も OrcaSlicer プラグインも使わずに PC 上で直接 OctoPrint 互換サーバー（`:5000`）を立てたい場合は、ゼロ依存版（`orca_plugin/server.py`）または Flask 版（`app.py`）を単体起動できます。

```bash
cp config-example.json config.json
# config.json の printer.ip / printer.camera_url（または proxy.*）を編集

# ゼロ依存版で起動（追加パッケージ不要）
python3 orca_plugin/server.py

# または Flask 版で起動（uv 環境）
uv sync
uv run python app.py
```

- 主な設定項目（`config-example.json` 参照）:
  - `proxy.*`: HAOS プロキシ経由で接続する場合に `enabled: true` / `url` / `api_key` を指定
  - `server.host` / `server.port`: デフォルト `127.0.0.1:5000`
  - `server.api_key`（任意）: LAN 公開時など POST 認証を有効化する場合に設定（未設定時は `127.0.0.1` 待受＋同一オリジン検証でキー不要）
  - `camera.*` / `history.*` / `notifications.print_complete_mode` / `xgcode.metadata_scan_bytes`
- 環境変数（`PRINTER_IP`, `PRINTER_PORT`, `CAMERA_URL`, `ADV4_PROXY_URL`, `ADV4_PROXY_API_KEY`, `SERVER_HOST`, `SERVER_PORT`, `BRIDGE_API_KEY`）でも上書きできます。
- OrcaSlicer（プラグインなし）から接続する場合は、プリンター接続設定で **Host Type: `OctoPrint`**、URL に **`http://localhost:5000`** を指定してください。

---

## 6. 開発・解析ツール / プロファイル変換 / テスト

### テスト実行

```bash
# メイン・Orcaプラグイン・CLI テスト
uv run python -m unittest discover -s tests -v

# HAOS アドオンテスト
cd ha_addon/adventurer4_bridge
python3 -m unittest discover -s tests -v
```

### 開発・解析用 TCP プロキシ（`scripts/tcp_proxy.py`）

FlashPrint とプリンター間の TCP `8899` 通信をキャプチャしてプロトコルを確認するためのツールです（仕様メモは [PROTOCOL.md](PROTOCOL.md) を参照）。

```bash
python3 -B scripts/tcp_proxy.py --target-host 192.168.1.25 | tee tmp/proxy.log
```

> Adventurer 4 の制御セッション（`~M601 S1`）は 1 接続限定のため、実行前に HA アドオンやブリッジを停止してください。

### Flash Studio / FlashPrint 5 プロファイル変換スクリプト

Flash Studio Desktop（旧 Orca-Flashforge）の FlashForge 製フィラメント 49 銘柄、および FlashPrint 5（`profile.dat`）の Adventurer 4 Series 公式プロファイルを OrcaSlicer 2.5 系へ変換するスクリプトを同梱しています。詳細は [PROFILES.md](PROFILES.md) を参照してください。

### AI エージェント用開発スキル（`.agents/skills/`）

- `.agents/skills/orca-plugin-dev/SKILL.md`: OrcaSlicer 2.5.0+ プラグイン開発ルール・リファレンス
- `.agents/skills/adv4-print-tuning/SKILL.md`: `adv4_cli.py` を使った AI プリント調整ワークフロー

---

## ディレクトリ構成

```text
flashforge-adv4-orca-support/
├── ha_addon/
│   └── adventurer4_bridge/ # HAOS ローカルカスタム App（TCP 8899 + HTTP 8080 + HTTP 8000 REST/Web UI）
├── orca_plugin/            # OrcaSlicer 2.5.0+ 用ゼロ依存プラグイン（Script / Pages / PrinterAgent / Config UI）
├── templates/
│   └── index.html          # Orca Adventurer 4 タブ / ローカルブリッジ用ダッシュボード UI
├── bridge_controller.py    # Web/Plugin 共通コントローラー & 設定・セキュリティ検証
├── bridge_services.py      # カメラ中継・静止画保存・温度履歴・印刷完了通知（標準ライブラリのみ）
├── flashforge_client.py    # Flashforge TCP (8899) クライアント & .gx ラッパー
├── proxy_client.py         # HA プロキシ向けゼロ依存 HTTP クライアント（プラグイン / CLI 共有）
├── app.py                  # Flask スタンドアロンブリッジサーバー
├── scripts/
│   ├── adv4_cli.py                     # Linux CLI 向けスライス・送信・AI調整ツール
│   ├── build_orca_plugin.py            # dist/flashforge_adv4_bridge/ 生成スクリプト
│   ├── convert_flashprint_profiles.py  # FlashPrint 5 profile.dat → OrcaSlicer 変換
│   ├── convert_flashstudio_filaments.py # Flash Studio フィラメント → OrcaSlicer 変換
│   └── tcp_proxy.py                    # TCP 8899 通信解析用プロキシ
├── profiles/               # CLI 向けベースプロファイル（Adventurer 4 マシン定義等）
├── tests/                  # 単体・結合テスト
├── config-example.json     # 設定テンプレート
├── PROFILES.md             # プロファイル変換ガイド
├── PROTOCOL.md             # Adventurer 4 TCP 通信仕様メモ
└── TODO.md                 # 開発タスク・ロードマップ
```

## ライセンス

[MIT License](LICENSE)

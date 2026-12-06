# Flashforge Adventurer 4 - OrcaSlicer ローカルブリッジサーバー

Flashforge Adventurer 4 を OrcaSlicer から制御・監視するための軽量ローカルブリッジサーバー（Web UI + OctoPrint 互換 API）です。

## 主な機能

- **OrcaSlicer 連携（OctoPrint 互換 API）**: スライス後の `.gcode` からメタデータ（推定造形時間・フィラメント長・積層ピッチ・造形速度・設定温度・シェル数・ラフト有無）と PNG サムネイル（標準ライブラリのみで 80×60 24bit BMP へ変換）を自動抽出し、Adventurer 4 向け `.gx`（`xgcode 1.0`）へ変換して転送・印刷開始
- **ライブカメラ中継（`/api/camera/stream`）**: Adventurer 4 のカメラ（`:8080`）の同時接続数 1 本制限に対応するため、サーバー側で 1 本だけ接続して複数画面へ配信
- **静止画の定期保存 & 履歴表示**: 印刷中（または常時）に一定間隔で JPEG を自動保存し、スライダー・サムネイルで履歴を確認可能（「撮影」ボタンで手動保存も可）
- **温度推移グラフ**: ヘッド・プラットフォームの実測値 / 目標値の推移をサーバー側で直近 4 時間分（設定変更可）保持してリアルタイム描画
- **本体制御 & 日本語ステータス**: 一時停止 / 再開 / 中止 / LED 切替、印刷中のヘッド目標温度・プラットフォーム目標温度・プリント速度 (%) の調整、現在座標表示（`~M114`）、ステッパーモーター解除／励磁（`~M18` / `~M17`）、緊急停止（`~M112`）、`BUILDING_FROM_SD` などの状態コードの日本語表示
- **本体ストレージ（再印刷）**: Adventurer 4 内部ストレージのファイル一覧取得（`~M661`）・検索・80×60 BMP サムネイル表示（`~M662`）・既存ファイルの再印刷（`~M23`）
- **Home Assistant OS（HAOS）ハイブリッドプロキシ（`ha_addon/adventurer4_bridge/`）**: 実機への単一 TCP（`:8899`）・カメラ（`:8080`）接続を HAOS ローカルカスタム App に集約し、Home Assistant・OrcaSlicer プラグイン・`adv4_cli.py` を競合なく同時利用可能（実機直結モードとの切替対応）

## ディレクトリ構成

```text
flashforge-adv4-orca-support/
├── .agents/
│   └── skills/
│       ├── adv4-print-tuning/ # OrcaSlicer CLI + ADV4 AI プリント調整用スキル
│       └── orca-plugin-dev/   # OrcaSlicer プラグイン開発用 AI エージェントスキル
├── app.py                  # Flask Web サーバー & OctoPrint 互換 API
├── bridge_controller.py    # Web/Plugin 共通コントローラー & 設定・セキュリティ検証
├── bridge_services.py      # カメラ中継・静止画保存・温度履歴（標準ライブラリのみ）
├── config-example.json     # プリンター・HAプロキシ・カメラ・履歴・サーバー・CLI 設定テンプレート
├── flashforge_client.py    # Flashforge TCP (8899) クライアント
├── ha_addon/
│   └── adventurer4_bridge/ # HAOS ローカルカスタム App（TCP 8899 + HTTP 8080 カメラプロキシ + HTTP 8000 REST/OctoPrint API）
├── orca_plugin/            # OrcaSlicer 2.5.0+ 用ゼロ依存プラグイン
│   ├── orca-plugin.json
│   ├── plugin.py           # エントリポイント（Script / Pages / PrinterAgent / Config UI）
│   ├── printer_agent.py    # OrcaSlicer PrinterAgentBase ネイティブ実装
│   └── server.py           # 標準ライブラリ HTTP ブリッジ & 動的ポート CameraRelayServer
├── profiles/               # CLI 向けベースプロファイル（Adventurer 4 マシン定義等）
├── PROFILES.md             # Flash Studio / FlashPrint 5 プロファイル変換ガイド
├── PROTOCOL.md             # Adventurer 4 TCP 通信仕様メモ
├── proxy_client.py         # HA プロキシ向けゼロ依存 HTTP クライアント（プラグイン / CLI 共有）
├── pyproject.toml          # プロジェクト定義 & 依存パッケージ (uv)
├── uv.lock                 # ロックファイル
├── scripts/
│   ├── adv4_cli.py                     # Linux CLI 向けスライス・送信・AI調整ツール
│   ├── build_orca_plugin.py            # dist/flashforge_adv4_bridge/ 生成スクリプト
│   ├── convert_flashprint_profiles.py  # FlashPrint 5 profile.dat → OrcaSlicer 変換
│   ├── convert_flashstudio_filaments.py # Flash Studio フィラメント → OrcaSlicer 変換
│   └── tcp_proxy.py                    # TCP 8899 通信解析用プロキシ
├── templates/
│   └── index.html          # Device (Web) / Adventurer 4 タブ用ダッシュボード UI
└── tests/
    ├── test_adv4_cli.py
    ├── test_app.py
    ├── test_bridge_controller.py
    ├── test_bridge_services.py
    ├── test_flashforge_client.py
    ├── test_plugin_pages.py
    ├── test_plugin_server.py
    ├── test_printer_agent.py
    └── test_proxy_client.py
```

## 1. セットアップと起動

Python 3.10 以上と [uv](https://docs.astral.sh/uv/) を推奨します。

```bash
uv sync
```

（`uv` を使わない場合は仮想環境を作成して `pip install -r requirements.txt` でも導入できます。）

### `config.json` の作成・編集

`config-example.json` を `config.json` にコピーし、`printer.ip` と `printer.camera_url` をご自身の環境に合わせて変更してください（`config.json` は `.gitignore` 対象です）。

```bash
cp config-example.json config.json
```

```json
{
  "printer": {
    "ip": "192.168.1.100",
    "port": 8899,
    "timeout": 5.0,
    "transfer_timeout": 30.0,
    "camera_url": "http://192.168.1.100:8080/?action=stream"
  },
  "server": {
    "host": "127.0.0.1",
    "port": 5000,
    "debug": false
  },
  "camera": {
    "snapshot_enabled": true,
    "snapshot_only_while_printing": true,
    "snapshot_interval_seconds": 60,
    "snapshot_max_count": 200,
    "snapshot_dir": "snapshots"
  },
  "history": {
    "temperature_hours": 4.0,
    "sample_interval_seconds": 5.0
  }
}
```

- `server.host` / `server.port`: 待受アドレス・ポート（デフォルトは安全のため `127.0.0.1:5000`。別 PC から接続する場合のみ `0.0.0.0` 等に変更してください）
- `server.api_key`（任意）: 設定した場合、制御・ファイルアップロード等の `POST` リクエストで `X-Api-Key`（または `Authorization: Bearer ...`）ヘッダによる認証を要求します。
  - **未設定の場合（通常のローカル利用）**: キー入力は一切不要です（デフォルトの `127.0.0.1` 待受＋同一オリジン検証により、ローカル PC 内での利用やプラグイン利用はキー無しで安全に動作します）。
  - **設定した場合（LAN 公開時など）**: OrcaSlicer の OctoPrint 接続設定および Web UI / Device タブ右上の **API Key** ボタンに初回のみ入力・保存してください（`localStorage` に記憶されるため次回以降は入力不要です）。
  - キーは以下のコマンド等で生成できます：
    ```bash
    python3 -c "import secrets; print(secrets.token_urlsafe(32))"
    # または: openssl rand -hex 32
    ```
- `server.max_upload_bytes`（任意）: `POST /api/files/local` の最大アップロードサイズ（バイト単位、デフォルト `104857600` = 100 MiB）
- `camera.snapshot_only_while_printing`: `true` で印刷中のみ自動保存、`false` で常時保存
- `camera.snapshot_interval_seconds` / `snapshot_max_count`: 保存間隔（秒）と最大保持枚数（超過分は古い順に削除）
- `history.temperature_hours` / `sample_interval_seconds`: 温度グラフの保持時間（時間）とサンプリング間隔（秒）
- `xgcode.metadata_scan_bytes`（任意）: `.gx` ラップ時に G-code の先頭・末尾それぞれからメタデータ／サムネイルを走査するバイト数（デフォルト `131072` = 128 KiB、`0` または `null` でファイル全体を走査）

環境変数（`PRINTER_IP`, `PRINTER_PORT`, `CAMERA_URL`, `ADV4_PROXY_URL`, `ADV4_PROXY_API_KEY`, `SERVER_HOST`, `SERVER_PORT`, `BRIDGE_API_KEY`）でも上書きできます。

> **セキュリティ仕様**: `POST` リクエストにはブラウザからの CSRF 対策として `Origin` / `Referer` の同一オリジン検証が適用されます（OrcaSlicer や `curl` 等の非ブラウザクライアントはそのまま利用可能です）。また、`printer.camera_url` は `http://` / `https://` のみ許可されます。

### サーバー起動

```bash
uv run python app.py
```

TCP 通信やファイル転送の詳細ログを出したい場合は `LOG_LEVEL=DEBUG` を指定して起動します。

```bash
LOG_LEVEL=DEBUG uv run python app.py
```

ブラウザで `http://localhost:5000` を開くとダッシュボードが表示されます。

### テスト実行

```bash
uv run python -m unittest discover -s tests -v
```

## 2. OrcaSlicer の設定手順

1. OrcaSlicer 左上のプリンター設定横にある **Wi-Fi / 接続アイコン** をクリックします。
2. **Host Type（ホストタイプ）** で **`OctoPrint`** を選択します。
3. **Hostname, IP or URL** に **`http://localhost:5000`**（別 PC で動かす場合はその IP とポート）を入力します。
4. **API Key** は、`server.api_key`（または環境変数 `BRIDGE_API_KEY`）を**未設定**の場合は空欄（OrcaSlicer が必須入力を要求する場合は `dummy` など任意の文字列）で構いません。**設定している場合**は、設定した API Key を入力し、**Test** を押して接続成功を確認します。
5. **Device UI（デバイス画面）** を利用する場合も同じく `http://localhost:5000` が OrcaSlicer 内の **Device タブ** に表示されます。
6. スライス後、**Print plate**（または Upload and Print）を実行すると `POST /api/files/local` 経由で Adventurer 4 へ Gコードが転送され、印刷が開始されます。

## 3. ダッシュボードの使い方

ブラウザ（`http://localhost:5000`）または OrcaSlicer の **Device タブ** から以下の機能を利用できます。

- **ライブカメラ**
  - ヘッダーのステータスバッジでカメラの接続状態を確認できます（`受信中 (視聴:N)` / `応答待ち` / `切断 / 再接続待ち` / `待機中`）。マウスを乗せると最終フレームからの経過秒数やエラー詳細が表示されます。
  - **カメラ ON / OFF** ボタンでライブ映像の表示を一時停止／再開できます（状態はブラウザ／WebView に保存されます）。
  - **撮影** ボタンで現在の映像を静止画として即座に保存できます。
  - **再接続** ボタンでサーバーからプリンタ側カメラへの接続を張り直します（切断時も 3 秒後に自動で再試行します）。
  - FlashPrint など別アプリが直接 `:8080` を開いていると 1 接続枠が埋まり接続できないため、併用時はご注意ください。
- **ステータス & 操作**
  - ヘッド / プラットフォームの現在温度・目標温度、印刷進捗（%・バイト数）、印刷中のファイル名、現在座標（`X / Y / Z` mm、`~M114`）、日本語化された本体状態（`待機中` / `印刷中` / `印刷完了` / `一時停止中` / `未接続`）を表示します。
  - 本ブリッジ／プラグイン経由で送信したジョブを印刷中の場合は、80×60 サムネイルと推定造形時間・フィラメント使用量・積層ピッチ・造形速度・設定温度もあわせて表示します。
  - **一時停止** / **再開** / **印刷中止** / **LED: ON/OFF** ボタンで本体を操作できるほか、印刷中に **ヘッド目標温度**・**プラットフォーム目標温度**・**プリント速度 (%)** を変更できます。
  - 下部の安全・メンテナンス行から、待機中（`READY`）限定の **モーター解除 (`~M18`)** / **モーター励磁 (`~M17`)** および確認ダイアログ付きの **緊急停止 (`~M112`)** を実行できます。
- **温度推移グラフ**
  - ヘッド・プラットフォームの実測値（実線）と目標値（破線）の推移を表示します。
  - 右上のプルダウンで表示範囲（直近 `30分` / `1時間` / `2時間` / `4時間`）を切り替えられ、グラフ上にカーソルを合わせるとその時刻の温度を確認できます。
- **静止画履歴**
  - 自動保存または手動撮影された静止画を、スライダー・前後（`◀` / `▶`）ボタン・下部サムネイル一覧から切り替えて確認できます。
  - 最新の履歴を取り込みたい場合は **更新** ボタン（自動でも 15 秒ごとに更新）を使用してください。
- **本体ストレージ（再印刷）**
  - プリンター本体内部ストレージ内のファイル一覧（`~M661`）をキーワードで絞り込み、選択したファイルの 80×60 サムネイル（`~M662`）を確認できます。
  - 待機中（`READY`）のとき、確認ダイアログ付きで **「このファイルを造形開始」**（`~M23`）からそのまま再印刷できます。

## 4. Windows 版 OrcaSlicer 2.5.0+ プラグインとして使う（パターン A / パターン B ネイティブ統合）

外部ライブラリ不要（Python 標準ライブラリのみ）で動作するプラグインバンドルを生成できます。

```bash
uv run python scripts/build_orca_plugin.py
```

生成された `dist/flashforge_adv4_bridge/` フォルダを Windows 側の OrcaSlicer プラグインディレクトリへコピーしてください：

```text
%APPDATA%\OrcaSlicer\orca_plugins\flashforge_adv4_bridge\
```

OrcaSlicer を起動するとプラグインが自動読み込みされ、専用タブ **`Adventurer 4`**（`Pages`）とバックグラウンド機能が起動します（初回のみネットワーク通信・ファイルアクセス等の権限確認ダイアログが表示されます）。

### パターン B（ネイティブ統合: `PrinterAgent` + `Pages`）を有効にする手順

OrcaSlicer 2.5.0+ のネイティブ **`Device` タブ** と **`Print plate` 直接送信** を使う場合は、以下を設定します：

1. `環境設定 (Preferences)` → `開発者 (Developer)` → `Experimental Features` で **「Use printer agents instead of print hosts」** を ON にする
2. 準備タブ左上のプリンター横にある **編集アイコン（Printer settings）** を開き、上部の **詳細設定 (Advanced)** を ON にする
3. **基本情報 (Basic information)** タブ下部の **Printer Agent** で **「Flashforge Adventurer 4」** を選択してプリセットを保存する
4. （任意）プラグインの **「設定」** タブで **「ローカル HTTP ブリッジを有効にする (`server.enabled`)」を OFF** にすると、ポート `5000` の OctoPrint 互換サーバーを停止し、カメラ中継専用の動的空きポート（`127.0.0.1:0`）のみで **`Device` タブ**（造形開始・カメラ・温度・Lamp・速度・ファン・待機中 XY/Z 移動）と **`Adventurer 4` タブ**（温度推移グラフ・静止画履歴・ライブチューニング・カメラ ON/OFF）を併用できます

### プラグインの設定変更（GUI フォーム）とデータ保存先

OrcaSlicer の **プラグイン** 画面にある **「設定」** タブから、`proxy`（HA プロキシ有効化・URL・API Key）・`printer`（直結時の IP・ポート・カメラ URL 等）・`server`（`enabled` / ホスト / ポート / デバッグ）・`camera`・`history` の各項目をフォーム形式で編集できます。

- **HA プロキシ構成を使う場合**: 「HA プロキシ（HTTP REST API）経由で接続する」を ON にし、HAOS の IP アドレス（例: `http://192.168.1.50:8000`、mDNS ホスト名より IP 指定を推奨）と必要に応じて API Key を入力して保存します。OFF にすると従来の実機直結モードに切り替わります。
- **設定の保存先と優先順位**: フォームで「保存」を押すと OrcaSlicer 本体のプラグイン設定（`%APPDATA%\OrcaSlicer\orca_plugins\config.json`）に保存され、プラグイン読み込み時にフォルダ内の `config.json` / `config-example.json` の値へ上書きマージされて適用されます。
- **スナップショットの保存先**: プラグインとして配置した場合、`camera.snapshot_dir` が相対パス（既定: `snapshots`）のときは OrcaSlicer の公式データ領域 **`%APPDATA%\OrcaSlicer\orca_plugins\plugin_data\flashforge-adv4-bridge\snapshots\`** に保存されるため、プラグイン本体フォルダを上書き更新しても履歴が消えません（Config UI 上で実際の保存先パスをリアルタイム確認でき、絶対パス指定も可能です）。
- **反映方法**: 設定を変更して「保存」した後は、プラグイン画面右上の **「再読込」**（または OrcaSlicer の再起動）を行うと変更が反映されます。

## 4.5 Home Assistant OS（HAOS）プロキシ集約構成（`ha_addon/adventurer4_bridge/`）

Home Assistant と OrcaSlicer プラグイン・`adv4_cli.py` を同時稼働させると、Adventurer 4 の単一セッション制約（`:8899`）および単一カメラ接続制約（`:8080`）により競合が発生します。`ha_addon/adventurer4_bridge/` を HAOS のローカルカスタム App（旧称 Local Add-on）として常駐させると、実機接続を HAOS 側へ 1 本に集約しつつ以下を共存できます。

- **Home Assistant Core**: TCP `:8899` 透過プロキシ ＋ HTTP `:8080` カメラプロキシ（`joseffallman/hass_flashforge` のカメラエンティティにそのまま対応）＋ HTTP `:8000` `/api/v1/stream`・`/api/v1/snapshot`（Generic Camera 用）
- **OrcaSlicer プラグイン / `adv4_cli.py`**: 共通ゼロ依存クライアント（`proxy_client.py`）経由で HTTP `:8000` REST API へ接続
- **プラグイン無しの標準 OrcaSlicer**: OctoPrint 互換 API（`/api/version`, `/api/files/local`）経由でそのままアップロード・印刷開始可能

HAOS への配置・インストール・設定手順の詳細は [ha_addon/adventurer4_bridge/README.md](ha_addon/adventurer4_bridge/README.md) を参照してください。

## 5. 開発・解析用 TCP プロキシ（`scripts/tcp_proxy.py`）

FlashPrint とプリンター間の TCP `8899` 通信をキャプチャしてプロトコルを確認するためのツールです。

```bash
uv run python -B scripts/tcp_proxy.py --target-host 192.168.1.25 | tee tmp/proxy.log
```

- `--target-host`: 接続先プリンターの IP（デフォルト: `192.168.1.25`）
- `--target-port`: 接続先ポート（デフォルト: `8899`）
- `--listen-host` / `--listen-port`: プロキシの待受アドレス・ポート（デフォルト: `127.0.0.1:8899`。別端末や Windows 側から WSL 上のプロキシへ接続する場合は `--listen-host 0.0.0.0` を指定してください）
- `--verbose-all`: 大きなファイル転送チャンクも含め全パケットを出力

**キャプチャ手順の注意点:**
1. Adventurer 4 の制御セッション（`~M601 S1`）は 1 接続限定のため、実行前に `app.py` を停止してください。
2. FlashPrint の接続先 IP に `127.0.0.1`（Windows から WSL の `127.0.0.1:8899` に繋がらない場合は `ip addr` で確認した WSL の IP）を指定して操作します。

## 6. Flash Studio / FlashPrint 5 プロファイル変換スクリプト

Flash Studio Desktop（旧 Orca-Flashforge）の FlashForge 製フィラメント 49 銘柄、および FlashPrint 5（`profile.dat`）の Adventurer 4 Series 公式プロファイル（フィラメント＋プロセス）を OrcaSlicer 2.5 系へ変換するスクリプトを同梱しています。

使い方・変換仕様・OrcaSlicer へのインポート手順は [PROFILES.md](PROFILES.md) を参照してください。

## 7. Linux CLI でのスライス・送信・AIプリント調整（`scripts/adv4_cli.py`）

OrcaSlicer の標準 CLI（`orca-slicer`）と既存の `flashforge_client.py` を組み合わせ、GUI やプラグインを使わずに Linux ターミナルや AI エージェント（Antigravity 等）から **テスト造形 → 写真確認 → 差分調整 → 再スライス → ADV4 送信** を回せるゼロ依存 CLI を同梱しています。

### 前提（Linux 側への OrcaSlicer 導入）

GitHub Releases から Linux 版 OrcaSlicer（AppImage 等）を取得し、`orca-slicer` として実行できるようにするか、`ORCA_SLICER_BIN` 環境変数／`--orca-bin` オプションでパスを指定してください。GUI のないヘッドレス環境でディスプレイが必要な場合は `xvfb` を導入して `--xvfb` を付与します。

### 基本的な使い方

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

# HAOS プロキシ経由で実行する場合（環境変数または --proxy-url を指定、直結へ戻すときは --direct）
export ADV4_PROXY_URL="http://192.168.1.50:8000"
export ADV4_PROXY_API_KEY="..." # HA 側で api_key を設定した場合のみ
python3 scripts/adv4_cli.py --json status
python3 scripts/adv4_cli.py --json snapshot --led --out snapshots/check.jpg
python3 scripts/adv4_cli.py --direct --json status
```

- **安全ガード**: 既定でノズル `240℃`・ベッド `110℃` の上限チェックおよび送信前の印刷中チェックを行います（高温ノズル利用時などは `config.json` の `cli.safety` で上限変更可能）。
- **AI 連携スキル**: `.agents/skills/adv4-print-tuning/SKILL.md` を同梱しており、対応エージェントにフィラメント名と印刷写真を渡すだけで上記フローを実行できます。

## 8. AI エージェント用開発スキル（`.agents/skills/`）

OrcaSlicer 2.5.0+ プラグイン開発の公式仕様と、本リポジトリ固有の実装パターンをまとめた AI エージェント向けスキルを同梱しています。対応エージェント（Antigravity 等）で `orca_plugin/` や `scripts/build_orca_plugin.py` の編集を行う際、必要に応じて自動的に参照されます。

- `.agents/skills/orca-plugin-dev/SKILL.md`
  - 開発ルール（ゼロ依存の標準ライブラリ実装、`import orca` フォールバック、`lib/` バンドル構成、UI スレッド非ブロッキング、`request_permissions()` 事前宣言）およびビルド・検証手順
- `.agents/skills/orca-plugin-dev/references/orca_plugin_system.md`
  - OrcaSlicer プラグイン基盤（`@orca.plugin` / `orca.base`、Capability 種別、`ExecutionResult` / `PluginResult`、Audit Hook と権限モデル、`orca.host.ui`、ライフサイクルフック）のリファレンス
- `.agents/skills/orca-plugin-dev/references/repo_patterns.md`
  - 本リポジトリにおける `sys.path` 解決・シングルトン管理・テスト方針・検証コマンドのまとめ

## ライセンス

[MIT License](LICENSE)

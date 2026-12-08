# Flashforge Adventurer 4 Bridge（HAOS ローカルカスタム App）

Home Assistant OS（HAOS）上で常駐し、Flashforge Adventurer 4 実機への単一 TCP セッション（`:8899`）および単一 MJPEG カメラストリーム（`:8080`）を集約するハイブリッドゲートウェイです。

> Home Assistant 2026.2 以降では旧称「アドオン（Add-on）」は **App** と呼ばれます。

## 提供するエンドポイント

- **TCP `:8899`**: Home Assistant の Flashforge インテグレーション（`hass_flashforge` 等）向け透過プロキシ（`~M601 S1` / `~M602` 仮想化・単一ロック排他）
- **HTTP `:8080` カメラプロキシ（`enable_camera_proxy: true` 時）**: `mjpg-streamer` 互換のカメラ中継エンドポイント。`joseffallman/hass_flashforge` など `:8080` 固定のクライアントから単一ストリームをそのまま共有可能（認証不要）
  - `GET /?action=stream`（および `/`・`/stream`）: MJPEG ストリーム
  - `GET /?action=snapshot`（および `/snapshot`）: 最新フレームの JPEG スナップショット
- **HTTP `:8000` Web UI & REST API（`/`・`/api/v1/*`）**: ブラウザ／HA Ingress ダッシュボード、OrcaSlicer プラグイン、`adv4_cli.py`、Generic Camera 向け
  - `GET /`: ダッシュボード Web UI（ライブカメラ・Fetch MJPEG／静止画フォールバック＆ストリーム復帰・温度推移グラフ・静止画履歴・ジョブメタデータ・`印刷完了（確認待ち）` 表示・造形制御・ファイル送信・軸移動・本体ファイル一覧。HA の **Open Web UI** / サイドバー表示（Ingress）にも対応）
  - `GET /api/v1/status` / `GET /api/v1/info`
  - `GET /api/v1/snapshot?with_led=false|true` / `GET /api/v1/stream` / `POST /api/v1/camera/reconnect`
  - `GET /api/v1/history/temperature`（温度履歴取得）
  - `GET /api/v1/snapshots` / `POST /api/v1/snapshots?with_led=false|true` / `GET /api/v1/snapshots/{filename}`（静止画履歴の一覧・手動保存・取得）
  - `POST /api/v1/print`（`.gcode` の自動 `.gx` ラップ + レイヤーコメント注入 + 実機検証済み `raw` 転送 + 造形開始）
  - `POST /api/v1/control/{action}`（`pause`, `resume`, `cancel`, `led_on`, `led_off`, `fan_on`, `fan_off`, `steppers_enable`, `steppers_disable`, `emergency_stop`, `nozzle_temp` [0..265], `bed_temp` [0..110], `print_speed` [10..200], `home`, `move`）
    - ※ `move` / `home` / `steppers_enable` / `steppers_disable` および `POST /api/v1/files/start` は安全ガードにより **`MachineStatus == READY` のときのみ許可**（それ以外は `409 Conflict`）
  - `GET /api/v1/files` / `GET /api/v1/files/thumbnail` / `POST /api/v1/files/start` / `POST /api/v1/raw`
- **HTTP `:8000` OctoPrint 互換 API（`enable_octoprint_compat: true` 時）**: プラグインなしの標準 OrcaSlicer からそのまま送信可能
  - `GET /api/version` / `GET /api/settings` / `POST /api/files/local`

## HAOS への導入手順

1. HAOS に Samba または Terminal & SSH で接続し、`/addons/adventurer4_bridge/` にこのディレクトリ一式（`config.yaml`, `Dockerfile`, `run.sh`, `pyproject.toml`, `proxy/`）を配置します。
2. HA Web UI で **Settings → Apps** を開き、右下の **Install app**（日本語 UI:「アプリをインストール」等）をクリックします。
3. 右上のメニュー（**⋮**）から **Check for updates**（アップデートを確認）を実行し、必要に応じてページを再読み込みします。
4. 一覧に表示される **Local apps** カテゴリから **Flashforge Adventurer 4 Bridge** を選択してインストールします（`/addons/` に有効な `config.yaml` が配置されるまでは **Local apps** セクション自体は表示されません）。
5. **Configuration** タブで以下を設定して保存します：
   ```yaml
   printer_ip: "192.168.1.50"
   printer_tcp_port: 8899
   printer_cam_url: "http://192.168.1.50:8080/?action=stream"
   session_idle_timeout: 10.0
   status_cache_ttl: 2.5
   api_key: "" # LAN 保護する場合は任意のランダム文字列を設定
   transfer_mode: "raw"
   enable_octoprint_compat: true
   enable_camera_proxy: true # false にすると :8080 カメラプロキシを無効化
   debug_logging: false # true にすると GET /api/v1/status 200 を含む全アクセスログと DEBUG ログを出力
   history_temperature_hours: 4.0
   history_sample_interval_seconds: 5.0
   snapshot_enabled: true
   snapshot_only_while_printing: true
   snapshot_interval_seconds: 60
   snapshot_max_count: 200
   snapshot_dir: "/data/snapshots"
   ```
6. **Start on boot**・**Watchdog**・**Show in sidebar（サイドバーに表示）** を有効化して起動します（**Show in sidebar** を ON にすると、HA の左サイドバーに **Adventurer 4** が追加され、クリックひとつで Web UI を開けます）。

## 更新手順（バージョンアップ時）

ローカルカスタム App のファイルを `/addons/adventurer4_bridge/` に上書き更新した場合、App 画面の **再構築（Rebuild）** を押しただけでは `config.yaml`（バージョン番号・ポート定義・設定スキーマ）が Supervisor に再読み込みされず、旧バージョンのまま再ビルドされます。以下の手順でストア再読み込み後に **Update** を実行してください。

### Web UI から更新する場合

1. `/addons/adventurer4_bridge/` へ最新ファイル一式を上書きコピーします（`config.yaml` を含む）。
2. HA Web UI で **Settings → Apps → Install app**（右下のボタン）を開き、右上の **⋮** メニューから **Check for updates（アップデートを確認）** を実行します。
3. ページを再読み込みして **Flashforge Adventurer 4 Bridge** の画面に戻り、表示された **Update（アップデート）** ボタンを実行します。

### Terminal & SSH から更新する場合

```bash
# HAOS 上の config.yaml が新しいバージョンになっているか確認
grep version /addons/adventurer4_bridge/config.yaml

# ストアを再読み込みして新バージョンを検知させ、アップデート
ha store reload
ha apps update local_adventurer4_bridge
# （旧 HA CLI の場合は `ha addons update local_adventurer4_bridge`）
```

> バージョン番号を変更せずにコード（`proxy/` 等）だけを差し替えた場合のみ、App 画面の **Rebuild（再構築）** でイメージを再ビルドできます。

## Home Assistant 側の連携設定

- **Flashforge インテグレーション（`joseffallman/hass_flashforge` 等）**:
  - Host: `127.0.0.1`（または `local-adventurer4-bridge`）、Port: `8899`
  - インテグレーション付属のカメラエンティティも自動的に同一ホストの `:8080`（`/?action=stream`）へ接続され、プロキシ集約済みストリームを表示できます（Generic Camera の別途追加は不要です）。
  - ※ `:8080` を LAN へ公開したくない場合は、HA App の **Network** 設定で `8080/tcp` のホストポート割当を空にし、インテグレーション側の Host に `local-adventurer4-bridge` を指定してください。
- **Generic Camera（任意・`:8000` 経由で認証付き利用したい場合）**:
  - Still Image URL: `http://127.0.0.1:8000/api/v1/snapshot`（`api_key` 設定時は `?api_key=...` を付与）
  - Stream Source URL: `http://127.0.0.1:8000/api/v1/stream`（`api_key` 設定時は `?api_key=...` を付与）

## OrcaSlicer / CLI からの利用

- **OrcaSlicer プラグイン**: プラグイン設定タブで接続モードを **HA プロキシ（HTTP REST API）経由で接続する** ON にし、`http://<HAOS_IP>:8000`（IP アドレス指定推奨、および設定した場合は API Key）を入力。
- **プラグイン無し OrcaSlicer**: Host Type `OctoPrint`、URL `http://<HAOS_IP>:8000`、API Key（設定時）。
- **Linux CLI (`scripts/adv4_cli.py`)**:
  `~/.config/flashforge-adv4/env`（`chmod 600`）に以下を置いておくと自動で読み込まれます（環境変数や `--proxy-url` での上書きも可能）：
  ```bash
  ADV4_PROXY_URL=http://<HAOS_IP>:8000
  ADV4_PROXY_API_KEY=<設定したAPIキー>
  ```
  ```bash
  python3 scripts/adv4_cli.py --json status
  python3 scripts/adv4_cli.py --json snapshot --led --out snapshots/check.jpg
  ```

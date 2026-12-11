# 海日和 / OpenWeather

Open-Meteo の公開気象・海象データを利用する洋上向け日本語サイト。APIキー不要。相模湾沖など8海域の有義波高・波周期・波向・海面水温、時間別の波予報、洋上気象の24時間／7日間予報に対応。外部フォント・ライブラリ不要。

## 起動

```sh
cd /workspace/OpenWeather
# .envにCOLLECTOR_ADMIN_USERとCOLLECTOR_ADMIN_HASH（Caddy bcrypt）を設定してから起動
docker compose up -d --build
```

ローカルの3000番ポートで、Webと共通収集APIを同時起動します。収集コンテナは外部データを取得しSQLiteへ保存します。初回取得の完了まではAPIが503を返すため、少し待って更新してください。Pythonの静的HTTPサーバー単独ではAPIがないため予報を表示できません。

API仕様・各システムからの接続方法は [collector/README.md](collector/README.md) を参照してください。

## 検証

```sh
node --test tests/*.test.mjs
python3 -m unittest discover -s collector/tests -v
```

ブラウザでは海域変更、更新、通信失敗時の再試行を確認してください。収集コンテナから `api.open-meteo.com` と `marine-api.open-meteo.com` へのHTTPSアクセスが必要です。ブラウザは同一オリジンの共通APIだけに接続します。

## データ

[Open-Meteo](https://open-meteo.com/) / [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。現在値は気象モデルによる推定で、現地観測値とは異なります。時刻は日本時間。非商用の無料APIを使用しており、商用利用前に提供元の利用条件を確認してください。航海・防災判断には使用せず、気象庁の海上警報や海上保安庁の航行情報を確認してください。潮汐・潮流・警報は提供していません。海域は代表座標であり、航路全域の状況を表しません。

## この環境での検証状況

Web・GIS・時間窓・ブラウザ設定のテスト12件・収集APIのテスト12件と、模擬API応答によるブラウザ操作（海象値、予報、海域変更、選択保存、モバイル幅、通信失敗・再試行）を検証。相模湾沖の実API（気象・海象）の取得も確認済み。実VMでのHTTPS配信確認は別途必要です。

## Oracle Cloudへの自動反映

配信設定は [oracle-cloud-deploy](https://github.com/UeEmon/oracle-cloud-deploy) で管理します。VMの既存更新タイマーが5分ごとにmainを取得し、`weather.<CHUCK_DOMAIN>` に配信します。海日和の閲覧には認証不要です。`/collector/` の収集設定画面だけ、既存のCHUCK管理サイトの認証を使います。

## GIS・3Dと追加データ

CesiumJSで矩形海域を選択し、名前付きでこのブラウザへ保存できます。2D/3D切替、日本の国土地理院DEM提供域での陸上地形表示に対応。予報は海域中心点の代表値です。海底地形は未接続です。GISの背景・標高タイルは表示時にブラウザが直接取得し、定期一括収集しません。

追加データ：気象庁の海上図・台風電文索引、NOAA OISST v2.1 Final。NOAAは約2週間遅れの確定解析で、現在の水温とは別に表示します。取得元の権利・再配布条件は [条件確認台帳](collector/LEGAL_REVIEW.md)、周期・予定時刻は [取得スケジュール](collector/SCHEDULES.md) に記録します。

時間表示：実況相当の「過去12時間〜現在のモデル値」、24時間予報、36時間予報を切替できます。観測実況とは区別し、欠測は埋めません。共通APIもwindowパラメーターで同じ期間を提供します。

## 公開閲覧とブラウザ設定

閲覧ページとデータ参照APIは認証不要です。海域名・矩形範囲・選択海域・時間窓・地形切替・カメラ位置はlocalStorageに保存されます。ブラウザを変えると共有されません。サイトデータ削除で消えるため、重要な設定は別途控えてください。

カスタム海域の読み込み時は中心座標だけを0.01度に丸め、サーバーの一時地点キャッシュへ登録します。名前・範囲・表示設定は送信しません。一時地点は12時間未使用で削除され、最大32地点です。初回収集や混雑時にはデータが表示されるまで待機が必要です。

`/collector/` と `/api/v1/admin/*` は管理者認証が必要です。管理者は条件確認済みソースの収集周期・時刻・有効／無効を設定できます。個人の海域を管理する画面ではありません。内部Composeネットワークは信頼境界で、コンテナの8080番を直接公開しないでください。

ローカル開発用 `.env` の例（Gitには入れません）:

```text
COLLECTOR_ADMIN_USER=admin
COLLECTOR_ADMIN_HASH='<Caddyで生成したbcryptハッシュ>'
```

ハッシュは `docker run --rm -it caddy:2.8.4 caddy hash-password` で入力して生成できます。公開閲覧にも設定認証にもTLSを使う本番では、Oracle配信設定の既存認証を再利用します。

海底地形：GEBCO 2026を共通コンテナから取得し、「海底地形」チェックで3D表示します。深度による色分け、垂直強調×1／×3／×5に対応。全球は2度・地点周辺は30秒角の表示用格子です。平均海面基準を表示上近似使用し、航海・海上安全には使用できません。

## AIブリーフィング動画

`/briefing/`（管理者認証）で、出発地・到着地・経由地点・飛行予定の海域を選ぶと、METAR・TAF・国際SIGMET・海象をもとにナレーション付きMP4を作ります。原稿はClaude・ChatGPT・Geminiから工程ごとに選び、別のAIが事実確認します。音声はGemini・ChatGPTの音声APIから選べます（地図はSVGの2Dスライド、ffmpegでMP4化。ブラウザ不要）。APIキーは画面の「AIのAPIキー設定」で設定できます（`.env` の `ANTHROPIC_API_KEY`・`OPENAI_API_KEY`・`GEMINI_API_KEY` でも可。画面の値が優先）。詳細は [briefing/README.md](briefing/README.md)。NOTAMと航行警報は未接続で、動画内でもその旨を伝えます。

# AIブリーフィング動画サービス

選んだ便（出発地・到着地・経由地点・飛行予定の海域）について、収集済みデータからナレーション付きのMP4動画を作るコンテナです。画面は `/briefing/`（管理者認証）です。

## 流れ

1. **データ収集**：共通収集APIからMETAR・TAF・国際SIGMET・海域の海象/気象を取得します。SIGMETは経路を20km刻みで分割し、範囲内なら「経路にかかる」、範囲の約150km以内なら「経路付近」として採用します。欠測・未取得はそのまま「欠測」として扱い、補完しません。NOTAMと航行警報は未接続として明示します。
   - **TAFの時刻判定**（`taf_judge.py`）：出発地は出発予定（`etd`）、到着地は到着予定（`eta`）の時刻で判定します。予定時刻は推定しません。入力がないとき、TAFの有効期間外のとき、TAFを読み取れないときは「判定していない」と表示します。
     - BECMGとFMは、TAF内の全てを判定に反映し、全て表示します。BECMGの移行中は、変化前と変化後のどちらもあり得るものとして両方を判定します。
     - TEMPOとPROBは、予定時刻にかかるものと、その直前・直後のものを対象にします。直前・直後は、予定時刻から何時間離れていても対象です。書かれていない要素は、そのときの卓越状態の値を使います。
     - 予定時刻の状態、予定時刻の最悪、前後の変化を含む最悪、一時的な変化、BECMG・FMによる変化（悪化・好転）を、計算規則だけで出します。AIはこの結果を説明するだけです。
     - VFR・MVFR・IFR・LIFRは米国FAAの表示区分（シーリングと視程）です。日本のVMC・最低気象条件・運航可否の判定ではありません。視程かシーリングが分からないときは、VFRとせず「区分不明」とします。
2. **原稿作成（AI）**：Claude・ChatGPT・Geminiのうち選んだAIが、場面ごとの読み上げ原稿をJSONで書きます。参照できるデータIDと地図の注目先は、収集したデータから作った選択肢（enum）に限定します。存在しない空港コードや、NOTAMの場面がない原稿は受け付けません。
3. **事実確認（AI）**：原稿とは別のAIが、収集データと原稿を照合します。指摘があれば原稿AIが1回だけ修正し、それでも指摘が残る場合は動画を作りません。
4. **音声**：Gemini音声、ChatGPT音声、または音声なし（字幕のみ）から選びます（クラウドの音声APIを使い、VM上に音声エンジンは置きません）。
5. **動画描画**：場面ごとに1枚のスライドをコードでSVGに描きます。左に2D地図（Webメルカトル。国土地理院の淡色地図タイルを背景にし、取得できないときは海色の背景と経緯線だけ）、経路・経由地点・空港・SIGMET範囲・海域、右に原文パネル、下に字幕・注意書き・クレジットを置きます。ffmpeg（librsvg）でPNGにし、音声と合わせてH.264/AACのMP4（既定5fps）にします。ブラウザもGPUも使いません。

一度に1件ずつ処理し、待ちは3件までです。動画は新しい30件を残し、古いものから削除します。サービス再起動で中断した作成は「失敗」として残ります。

## AIの使い分け

| 工程 | 既定 | 選べるもの |
|---|---|---|
| 原稿 | Claude（キーがあれば） | Claude / ChatGPT / Gemini / 定型文（AIなし） |
| 事実確認 | 原稿と別のAI（キーがあるもの） | Claude / ChatGPT / Gemini / なし |
| 音声 | Gemini（キーがあれば）→ ChatGPT → なし | Gemini / ChatGPT / なし |

APIキーは `/briefing/` の「AIのAPIキー設定」で入力・置き換え・削除できます。保存したキーは `/data/settings/keys.json`（`BRIEFING_KEYS_FILE`、権限600、動画と同じボリューム。日次バックアップの対象外）に置き、環境変数より優先します。画面とAPI（`GET /api/v1/briefings/keys`）は、設定の有無・どこで設定されたか・末尾4文字だけを返し、キーそのものは返しません。画面で消すと環境変数のキー（あれば）に戻ります。

APIキーが設定されたAIだけが画面の選択肢に出ます。キーが1つもない場合は定型文と音声なし（字幕のみ）で動きます。Geminiの無料枠のキーでも原稿・事実確認・音声に使えます（無料枠の回数制限に注意）。工程ごとの既定は `BRIEFING_WRITER`・`BRIEFING_CHECKER`・`BRIEFING_TTS` で変えられます。

## 設定（`.env`、Gitには入れない）

```text
ANTHROPIC_API_KEY=...      # Claude
OPENAI_API_KEY=...         # ChatGPT
GEMINI_API_KEY=...         # Gemini
# 任意：モデルの変更（提供元が改名・廃止した場合）
CLAUDE_MODEL=claude-opus-5-5
OPENAI_MODEL=gpt-5.5
GEMINI_MODEL=gemini-3.8-flash
OPENAI_TTS_MODEL=gpt-4o-mini-tts
GEMINI_TTS_MODEL=gemini-3.8-flash-tts
OPENAI_TTS_VOICE=onyx
GEMINI_TTS_VOICE=Charon
BRIEFING_FPS=5
BRIEFING_GSI_TILES=1       # 0で地図タイルを使わず、海色の背景と経緯線だけにする
```

Claudeは拒否時に別モデルへ自動で切り替えるサーバー側フォールバック（`fallbacks: "default"`）を有効にしています。

## API（内部・Caddyの管理者認証の内側）

- `GET /api/v1/briefings/options`：使えるAIと既定値
- `POST /api/v1/briefings`：`{"departure":"RJTT","arrival":"RJFF","waypoints":[{"name":"KEC","lat":34.5,"lon":135.5}],"sea_area":"tokyo","etd":"2026-12-10T22:00+09:00","eta":"2026-12-10T23:50+09:00","ai":{"writer":"claude","checker":"gemini","tts":"gemini"}}`
- `GET /api/v1/briefings/keys`：AIごとのキーの有無・設定元（`screen`／`env`）・末尾4文字。`POST /api/v1/briefings/keys`：`{"claude":"sk-ant-..."}` で保存、`{"claude":""}` で画面のキーを削除（同一オリジンのみ）
- `GET /api/v1/briefings`：一覧、`GET /api/v1/briefings/{id}`：状態・原稿・事実確認結果、`GET /api/v1/briefings/{id}/video.mp4`：動画（Range対応）

## 表記と権利

- 動画の下部に「参考情報・意思決定の補助」「正式な航空気象情報・NOTAM・航行警報で確認」と、原稿がAI生成か定型文かを常に表示します。
- クレジット：原稿・事実確認に使ったAIとモデル、音声（ChatGPT/GeminiによるAI合成音声である旨）、気象データ提供元、地図（国土地理院 淡色地図、使ったときだけ）。
- 運用者の決定により非商用でのみ運用します。

## 処理時間の目安

模擬データ・音声なし・地図タイルなしで、約85秒の動画が約17秒で完成しました（この開発環境のCPU）。処理は1件ずつで、ffmpegのスレッドを絞っています。

## Oracle Cloudでの運用（chuck-1）

- CHUCKの宇宙天気ブリーフィングと同じ作り（SVGスライド＋ffmpeg＋クラウド音声）で、既存の chuck-1（1 OCPU・6GB）に相乗りします。配信設定は oracle-cloud-deploy で管理します。
- コンテナは `python:3.12-slim` ＋ ffmpeg ＋ Noto CJKフォント。ルートは読み取り専用で、書き込みは `/data/briefings`（ボリューム）と `/tmp`（tmpfs）だけです。Compose上の上限はメモリ768MB・0.75 CPUです。
- VMから外向きHTTPSで、使うAIのAPI（`api.anthropic.com`・`api.openai.com`・`generativelanguage.googleapis.com`）と `cyberjapandata.gsi.go.jp`（地図タイル）に接続します。
- APIキーは画面で保存したもの（ボリューム内のファイル）かVM上の環境ファイルにだけ置き、リポジトリには入れません。

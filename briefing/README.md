# AIブリーフィング動画サービス

選んだ便（出発地・到着地・経由地点・飛行予定の海域）について、収集済みデータからナレーション付きのMP4動画を作るコンテナです。画面は `/briefing/`（管理者認証）です。

## 流れ

1. **データ収集**：共通収集APIからMETAR・TAF・国際SIGMET・海域の海象/気象を取得します。SIGMETは経路を20km刻みで分割し、範囲内なら「経路にかかる」、範囲の約150km以内なら「経路付近」として採用します。欠測・未取得はそのまま「欠測」として扱い、補完しません。NOTAMと航行警報は未接続として明示します。
2. **原稿作成（AI）**：Claude・ChatGPT・Geminiのうち選んだAIが、場面ごとの読み上げ原稿をJSONで書きます。参照できるデータIDと地図の注目先は、収集したデータから作った選択肢（enum）に限定します。存在しない空港コードや、NOTAMの場面がない原稿は受け付けません。
3. **事実確認（AI）**：原稿とは別のAIが、収集データと原稿を照合します。指摘があれば原稿AIが1回だけ修正し、それでも指摘が残る場合は動画を作りません。
4. **音声**：VOICEVOX（同じCompose内のエンジン）、ChatGPT音声、Gemini音声、または音声なし（字幕のみ）から選びます。
5. **動画描画**：ヘッドレスChromiumでCesiumの地図（経路・空港・SIGMET範囲・海域）、場面の原文パネル、字幕、注意書きを1フレームずつ描き、ffmpegでH.264/AACのMP4にします。同じ画面が続く間は前のフレームを再利用します。

一度に1件ずつ処理し、待ちは3件までです。動画は新しい30件を残し、古いものから削除します。サービス再起動で中断した作成は「失敗」として残ります。

## AIの使い分け

| 工程 | 既定 | 選べるもの |
|---|---|---|
| 原稿 | Claude（キーがあれば） | Claude / ChatGPT / Gemini / 定型文（AIなし） |
| 事実確認 | 原稿と別のAI（キーがあるもの） | Claude / ChatGPT / Gemini / なし |
| 音声 | VOICEVOX | VOICEVOX / ChatGPT / Gemini / なし |

APIキーが設定されたAIだけが画面の選択肢に出ます。キーが1つもない場合は定型文と音声なし（またはVOICEVOX）で動きます。工程ごとの既定は `BRIEFING_WRITER`・`BRIEFING_CHECKER`・`BRIEFING_TTS` で変えられます。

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
VOICEVOX_SPEAKER=13        # 話者ID（既定 青山龍星）
BRIEFING_FPS=10
BRIEFING_GSI_TILES=1       # 0で国土地理院タイルを使わずNatural Earthのみ
```

Claudeは拒否時に別モデルへ自動で切り替えるサーバー側フォールバック（`fallbacks: "default"`）を有効にしています。

## API（内部・Caddyの管理者認証の内側）

- `GET /api/v1/briefings/options`：使えるAIと既定値
- `POST /api/v1/briefings`：`{"departure":"RJTT","arrival":"RJFF","waypoints":[{"name":"KEC","lat":34.5,"lon":135.5}],"sea_area":"tokyo","etd":"2026-12-10T22:00+09:00","ai":{"writer":"claude","checker":"gemini","tts":"voicevox"}}`
- `GET /api/v1/briefings`：一覧、`GET /api/v1/briefings/{id}`：状態・原稿・事実確認結果、`GET /api/v1/briefings/{id}/video.mp4`：動画（Range対応）

`/render/` はコンテナ内のヘッドレスブラウザ専用で、Caddyからは公開しません。

## 表記と権利

- 動画の下部に「参考情報・意思決定の補助」「正式な航空気象情報・NOTAM・航行警報で確認」と、原稿がAI生成か定型文かを常に表示します。
- クレジット：原稿・事実確認に使ったAIとモデル、音声（VOICEVOXは `VOICEVOX:話者名`、ChatGPT/GeminiはAI合成音声である旨）、気象データ提供元、地図（国土地理院・Natural Earth）。
- VOICEVOXは話者ごとの利用規約に従ってください（クレジット表記が必要）。運用者の決定により非商用でのみ運用します。

## 処理時間の目安

模擬データ・音声なし・10fpsで、約80秒の動画の描画に約2分半（この開発環境のCPU描画）。実VMではCPU性能とタイル取得時間により変わります。

## Oracle Cloudでの運用

- 既存の海日和と同じVM・同じ `compose.yaml` で動きます（`briefing` と `voicevox` の2コンテナを追加）。外部にポートは開けず、Caddyの管理者認証の内側からだけ使います。
- イメージは amd64・arm64 の両方があるもの（Playwright公式Pythonイメージ、VOICEVOX `cpu-0.26.0`）を使っているため、Ampere A1（arm64）でもそのまま動きます。
- 目安のメモリ：VOICEVOX 約1〜2GB、動画描画中のChromium 約1GB。Always FreeのA1（最大4 OCPU・24GB）なら足ります。1 OCPU・6GB程度のシェイプでは、`BRIEFING_FPS=8` などで負荷を下げてください。
- VMから外向きHTTPSで `api.anthropic.com`・`api.openai.com`・`generativelanguage.googleapis.com`（使うAIだけ）と `cyberjapandata.gsi.go.jp`（地図タイル）に接続します。VCNのエグレスルールで止めている場合は許可してください。
- APIキーはVM上の `.env` にだけ置きます。配信設定リポジトリ（oracle-cloud-deploy）側でComposeやCaddyfileを別管理している場合は、このリポジトリの `compose.yaml` と `collector/Caddyfile.dev` の追加分を反映してください。

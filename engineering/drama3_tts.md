# Drama-3-Japanese TTS（層化 imatrix GGUF）

AoiTalk の Drama 3 日本語音声で使用するモデル、キャラクター設定、共有 service の
入出力形式、ライセンスを記載します。モデル本体と voice cache はこのリポジトリへ
同梱しません。

## モデル

一次配布元は Hugging Face の
[StudioYebisu-ship-it/Drama-3-Japanese-speech-cpp-gguf](https://huggingface.co/StudioYebisu-ship-it/Drama-3-Japanese-speech-cpp-gguf)
です。これは [Aratako/Drama-3-Japanese](https://huggingface.co/Aratako/Drama-3-Japanese)
（Fish Audio Drama 3 の日本語 fine-tune）を `speech.cpp` / `audio.cpp` 用に変換した、
stratified Japanese `imatrix`-calibrated GGUF 配布です。

| AoiTalk の model ID | 配布元ファイル | サイズ | 実行上の要点 |
| --- | --- | ---: | --- |
| `drama3-small` | `Drama-35B-A3B-Japanese-v3-small-IQ3_XXS.gguf` | 9.09 GiB | `speech.cpp` v0.11.2 + small 用 patch。目安 VRAM 11.48 GiB。 |
| `drama3-q4_k` | `Drama-35B-A3B-Japanese-v3-Q4_K.gguf` | 20.82 GiB | Vulkan/CPU。目安 VRAM 23.21 GiB。通常の CUDA 経路は使わない。 |
| `drama3-q5_k` | `Drama-35B-A3B-Japanese-v3-Q5_K.gguf` | 24.57 GiB | Vulkan/CPU。目安 VRAM 26.96 GiB。通常の CUDA 経路は使わない。 |
| `drama3-v2-q4_k` | `Drama-35B-A3B-Japanese-v2-Q4_K.gguf` | 20.82 GiB | v2 別常駐サービス（既定 `18768`）。無改造 `speech.cpp` v0.20.3 公式 Vulkan 版。目安 VRAM 約 21.6〜23.5 GiB。 |

Full Q4/Q5（v2 を含む）は対応する `.gguf.json` sidecar を GGUF と同じディレクトリで使用します。
small には `audio.cpp` 用の別レイアウトもありますが、同じ alias に両方を取得せず、
共有 runtime が選んだ一方だけを使用します。元の Safetensors checkpoint を GGUFの
代わりに取得したり、clientごとにモデルを複製したりしません。

## キャラクター設定

キャラクターの `voice_engine` は `drama3_tts`、Drama 3 固有値は
`voice_parameters` の namespaced key に保存します。

~~~json
{
  "voice_engine": "drama3_tts",
  "voice_parameters": {
    "drama3_model": "drama3-small",
    "drama3_voice": "none",
    "drama3_emotion": "[明るく]",
    "drama3_seed": 42,
    "drama3_temperature": 1.0,
    "drama3_top_k": 30,
    "drama3_top_p": 0.9,
    "drama3_reference_assets": []
  }
}
~~~

| canonical key | 内容 |
| --- | --- |
| `drama3_model` | `drama3-small` / `drama3-q4_k` / `drama3-q5_k` / `drama3-v2-q4_k`。 |
| `drama3_voice` | `none` または service 管理下の絶対 `.voice.gguf` path。WAVや相対 path は保存しない。 |
| `drama3_emotion` | 本文の先頭へ付ける Drama 3 の inline emotion/tag 指示。 |
| `drama3_seed` | `0`〜`2^53-1` の整数。 |
| `drama3_temperature` | 有限の正数（`> 0`、上限なし）。既定は旧版 1.0、v2 は 0.7。 |
| `drama3_top_k` | `1`〜`4097` の整数。既定30。 |
| `drama3_top_p` | 有限値 `0 < top_p <= 1`。既定は旧版 0.9、v2 は 0.7。 |
| `drama3_reference_assets` | service 管理の参照 asset 配列。各参照は path と正確な transcript を持つ。 |

参照音声を使うとき、`drama3_reference_assets` は共有 Drama 3 service の voice-cache
workflow へ渡され、runtime request の `reference_wavs` へ解決されます。参照ごとに
正確な transcript が必要で、自動 ASR による補完はしません。service の受け付け上限は
32件ですが、日本語 fine-tune の学習・評価範囲は同じ話者の最大3クリップです。

`voice` と非空の `reference_wavs` は同時指定できません。参照から cache を生成する
場合は `voice: "none"` とし、固定 cache を使う場合だけ `.voice.gguf` path を指定します。
voice file は録音そのものではなく、codec のコードと transcript から作られます。

## 接続と API

既定の base URL は `http://127.0.0.1:18767` です。URL、launcher、model root は
アプリ設定または環境設定から解決し、端末固有の絶対 path を source に保存しません。
共有 runtime が既に管理しているモデル・cacheを使用し、別量子化や Safetensors を
リクエスト時に追加取得しません。

### モデル確認

- `GET /health` — service の準備状態を確認します（AoiTalk API `/api/tts/drama3/health` は v1/v2 のどちらかが応答すれば正常、両方不可ならエラーを返します）。
- `GET /v1/models` — v1 service は `drama3-small`、`drama3-q4_k`、`drama3-q5_k` を、v2 service は `drama3-v2-q4_k` を返します（AoiTalk API `/api/tts/drama3/models` は到達可能な両方のモデル一覧を統合して返します）。

### `POST /v1/audio/speech`

~~~json
{
  "model": "drama3-small",
  "input": "こんにちは。今日はいい天気ですね。",
  "voice": "none",
  "reference_wavs": [],
  "seed": 42,
  "temperature": 1.0,
  "top_k": 30,
  "top_p": 0.9,
  "response_format": "wav"
}
~~~

| field | 条件 |
| --- | --- |
| `model` | 上記の model ID のいずれか。HFファイル名や任意 path は指定しません。 |
| `input` | 空でない UTF-8 text。inline tag を含められます。 |
| `voice` | `none` または既存の絶対 `.voice.gguf` path。相対 path、URL、WAV、他モデル用 voice file は不可。非空 `reference_wavs` とは排他。 |
| `reference_wavs` | `{path, transcript}` の配列。path は既存の絶対 `.wav`、transcript は非空の正確な原文。最大32件。 |
| `seed` | 整数 `0`〜`2^53-1`。 |
| `temperature` | 有限の正数（`> 0`、上限なし）。 |
| `top_k` | 整数 `1`〜`4097`。 |
| `top_p` | 有限値 `0 < top_p <= 1`。 |
| `response_format` | `wav` または `pcm`。 |

レスポンスは音声バイト列です。

- `wav`: `Content-Type: audio/wav`、44,100 Hz、mono、16-bit PCM WAV。
- `pcm`: `Content-Type: audio/pcm`、mono、16-bit little-endian raw PCM。
  サンプルレートは `X-Sample-Rate` の値を使用します。
- `X-Sample-Rate` は両形式で返します。PCM再生側は固定レートを仮定せずヘッダーを読みます。
- MP3/Opus/AAC/FLACへの暗黙変換はありません。

### `POST /v1/drama3/unload`

共有 runtime のモデルを明示的に解放する endpoint です。body は空の JSON object
`{}`（または service が許す `null`）だけを指定し、model path や selector は渡しません。
合成中の共有利用者がいないときに操作します。通常の request 完了や cancel では呼び出しませんが、
v2 サービスは既定15分の無通信で自らモデルを下ろし、AoiTalk は v1/v2 切替時にもう片方が
未使用（`queue_depth == 0`）なら事前に呼び出します。

## ライセンス

> **Built with Fish Audio.**

GGUF 配布物の `LICENSE` は [Fish Audio Community License Agreement 1.0](https://huggingface.co/StudioYebisu-ship-it/Drama-3-Japanese-speech-cpp-gguf/raw/main/LICENSE)
（FACL v1.0）です。[`NOTICE`](https://huggingface.co/StudioYebisu-ship-it/Drama-3-Japanese-speech-cpp-gguf/raw/main/NOTICE)
には Fish Audio Drama 3／codec、Aratako の日本語 fine-tune、GGUF変換・層化 imatrix
量子化、runtime patch の帰属と変更が記録されています。

- 研究・非商用利用は FACL の範囲で許されます。商用利用は、本人と関連会社を合わせた
  直近12か月の売上が USD 500,000 未満の間に限り community commercial license が
  適用されます。閾値到達後は30日以内の通知と90日間の移行期間があり、その後は
  Fish Audio との別の書面契約が必要です。
- 第三者が自分の text/audio/voice sample から音声を生成できる Hosted Service
 （API、SDK、model-hosting、Webサイト、アプリ等）には、売上規模や目的を問わず
  FACL の許諾がなく、Fish Audio との別契約が必要です。自社製品が作成・管理する
  コンテンツや assistant reply を製品内で音声化する明示例外があります。
- 配布時は LICENSE と NOTICE を保持し、関連する UI、ドキュメント、about page 等へ
  `Built with Fish Audio` を表示します。
- 識別可能な人物の声を本人の事前同意なしに模倣すること、欺瞞・詐欺・嫌がらせのための
  impersonation、未成年者の性的内容、watermark／provenance signal の意図的除去は禁止です。
  モデルまたは出力を別の基盤生成AI・音声生成モデルの作成、学習、蒸留、改善に使うことも
  禁止されています。
- 層化 imatrix の calibration provenance は配布元 NOTICE によれば JSUT と JVNV です。
  統計量だけを使用し corpus 音声は再配布していません。JVNV の表記は `CC BY-SA 4.0` です。

## 参照資料

1. [GGUF配布元 README](https://huggingface.co/StudioYebisu-ship-it/Drama-3-Japanese-speech-cpp-gguf/blob/main/README.md)
   — 層化 imatrix、ファイル名・サイズ、sidecar、44.1 kHzサンプル、runtime と GPU 注意。
2. [GGUF配布元 LICENSE](https://huggingface.co/StudioYebisu-ship-it/Drama-3-Japanese-speech-cpp-gguf/raw/main/LICENSE)
   と [NOTICE](https://huggingface.co/StudioYebisu-ship-it/Drama-3-Japanese-speech-cpp-gguf/raw/main/NOTICE)
   — FACL v1.0、派生物・量子化・patchの帰属、calibration provenance。
3. [Aratako/Drama-3-Japanese model card](https://huggingface.co/Aratako/Drama-3-Japanese)
   — 日本語 fine-tune、参照最大3件、transcript、制限、FACL継承。
4. [`speech.cpp` Drama 3 docs](https://github.com/nyosegawa/speech.cpp/blob/main/docs/models/drama3.md)
   — `voice none`、voice file、transcript必須、WAV直接指定不可、44.1 kHz resampling、
   sampler既定値、VRAM／CUDA注意。
5. [`speech.cpp` server docs](https://github.com/nyosegawa/speech.cpp/blob/main/docs/server.md)
   — `/health`、`/v1/models`、`/v1/audio/speech`、WAV／raw PCM、mono、
   `X-Sample-Rate` の上流契約。
6. [`speech.cpp` model catalog](https://github.com/nyosegawa/speech.cpp/blob/main/docs/models.md)
   — GGUFの取得・cache・sidecar・voice file の上流運用。

## Drama-3-Japanese-v2（`drama3-v2-q4_k`）

### 配布元・ファイル・置き場所の決め方

- 一次配布元: [StudioYebisu-ship-it/Drama-3-Japanese-v2-speech-cpp-gguf](https://huggingface.co/StudioYebisu-ship-it/Drama-3-Japanese-v2-speech-cpp-gguf)（ベース: [Aratako/Drama-3-Japanese-v2](https://huggingface.co/Aratako/Drama-3-Japanese-v2)）
- 対象ファイル: `Drama-35B-A3B-Japanese-v2-Q4_K.gguf` および同一ディレクトリの `.gguf.json` sidecar
- ランタイム: 無改造の `speech.cpp` v0.20.3 公式 Vulkan 版（worker protocol 4）
- 置き場所: リポジトリ内や OS キャッシュには置かず、[ローカル LLM ストレージ運用規約](local_llm_storage_policy.md) に従う大容量モデルルート配下（例: `<MODEL_ROOT>/Drama-3-Japanese-v2`）とランタイム専用ルート配下（例: `<RUNTIME_ROOT>`）に配置します。端末固有の絶対パスはソースへ記述しません。

### 薄い起動口と自動アンロード

v2 は旧版（既定 `http://127.0.0.1:18767`）とは別の常駐サービス（既定 `http://127.0.0.1:18768`）で動作します。サービス本体は複製せず、AoiTalk の `scripts/drama3_v2_service.py` が導入済みの旧サービス `tools/drama3/service.py` を `--service-root`（または環境変数 `AOITALK_DRAMA3_SERVICE_ROOT`）から動的 import し、モデル ID・ファイル名・別名・`WORKER_VERSION`（`--worker-version` または `AOITALK_DRAMA3_V2_WORKER_VERSION`、既定 `0.20.3`）だけを差し替えて同一 HTTP 契約で起動します。想定するシンボルが無い場合は明確なエラーで停止します。

22 GiB 前後の VRAM を占有し続けないよう、v2 起動口は既定 15 分（`--idle-unload-seconds 900`）の無通信でモデルを GPU から下ろします（HTTP サービス自体は維持し、合成中・待ち行列がある間は下ろしません）。また、AoiTalk クライアント（`Drama3TTSEngine`）は v1/v2 の片方を合成する直前に、もう片方の `/health` を短いタイムアウトで確認し、モデルが載ったまま暇（`queue_depth == 0`）な場合のみ `/v1/drama3/unload` で解放してから合成します。

### 設定（`tts_settings.drama3_tts.v2`）

```yaml
tts_settings:
  drama3_tts:
    base_url: http://127.0.0.1:18767
    model: drama3-small
    # ...（旧版の設定はそのまま維持）
    v2:
      base_url: http://127.0.0.1:18768
      launcher: ""
      auto_start: false
      startup_timeout: 30.0
      temperature: 0.7
      top_p: 0.7
      top_k: 30
```

- 環境変数上書き: `AOITALK_DRAMA3_V2_BASE_URL` / `AOITALK_DRAMA3_V2_LAUNCHER` / `AOITALK_DRAMA3_V2_AUTO_START` / `AOITALK_DRAMA3_V2_STARTUP_TIMEOUT` / `AOITALK_DRAMA3_V2_TEMPERATURE` / `AOITALK_DRAMA3_V2_TOP_P` / `AOITALK_DRAMA3_V2_TOP_K`
- DB に保存済みの旧設定（`v2` キー無し・旧既定の `temperature: 1.0` / `top_p: 0.9`）はそのまま読み込まれ、v2 モデル選択時に旧既定値は流用しません。キャラクター個別指定があればそれを優先し、未指定時は v2 の推奨値（`temperature: 0.7` / `top_p: 0.7` / `top_k: 30`）を使います。
- `POST /api/tts/drama3/unload` は v1/v2 の両サービスへ送ります。

### 書き方の違い（v1 と v2）

v2 では旧版の日本語インラインタグ（`[明るく]` など）は効きません。代わりに以下を使います。

- 文頭キャプション: `[voice: 声の説明][style: 話し方の説明]` の順で指定可能（両方省略可、内部に角括弧や改行は入れない）。参照音声（`reference_wavs` または `.voice.gguf`）を使う場合は `[voice: ...]` を書かず `[style: ...]` のみにします。
- 英語の自由タグ: `[cheerful]`, `[soft sigh]`, `[soft breathy giggle]` など。
- 範囲タグ（閉じタグ必須）: `<soft>`, `<whisper>`, `<slow>`, `<fast>`, `<forceful>`, `<emphasis>`, `<stress>`（例: `<whisper>ここだけの秘密にしておいてね。</whisper>`）。`UtteranceSegmenter` はこれらのタグおよび範囲タグの途中で文を分割しません。

### 端末側 `start-service.ps1` の例（プレースホルダー）

```powershell
[CmdletBinding()]
param(
    [string]$RuntimeRoot = "<RUNTIME_ROOT>",
    [string]$ServiceRoot = "<EXISTING_DRAMA3_SERVICE_ROOT>",
    [string]$ModelRoot = "<MODEL_ROOT>",
    [string]$PythonPath = "<PYTHON_EXE>",
    [string]$LauncherScript = "<AOITALK_ROOT>\scripts\drama3_v2_service.py",
    [string]$WorkerVersion = "0.20.3",
    [int]$Port = 18768,
    [double]$IdleUnloadSeconds = 900
)

$ErrorActionPreference = "Stop"
$manifest = Join-Path $RuntimeRoot "runtime.json"
$dataRoot = Join-Path $RuntimeRoot ".runtime\service"
New-Item -ItemType Directory -Force -Path (Join-Path $dataRoot "logs"), (Join-Path $dataRoot "tmp"), (Join-Path $dataRoot "voices") | Out-Null

$arguments = @(
    "`"$LauncherScript`"",
    "--service-root", "`"$ServiceRoot`"",
    "--runtime-manifest", "`"$manifest`"",
    "--model-root", "`"$ModelRoot`"",
    "--data-root", "`"$dataRoot`"",
    "--port", "$Port",
    "--worker-version", "`"$WorkerVersion`"",
    "--idle-unload-seconds", "$IdleUnloadSeconds"
) -join " "

Start-Process -FilePath $PythonPath -ArgumentList $arguments `
    -RedirectStandardOutput (Join-Path $dataRoot "logs\service.stdout.log") `
    -RedirectStandardError (Join-Path $dataRoot "logs\service.stderr.log") `
    -WindowStyle Hidden
```

### v2 ライセンス

> **Built with Fish Audio.**

`Drama-3-Japanese-v2` の GGUF 配布物も [Fish Audio Community License Agreement 1.0](https://huggingface.co/StudioYebisu-ship-it/Drama-3-Japanese-v2-speech-cpp-gguf/raw/main/LICENSE)（FACL v1.0）に従います。条件（直近12か月売上 USD 500,000 未満の商用範囲、Hosted Service の制限、`Built with Fish Audio` 表示、同意なき声模倣・再学習の禁止等）は上節のライセンスと同一です。同梱される `speech.cpp` 実行ファイルは MIT License です。

## ローカル実行時の待機時間

大容量 GGUF の初回ロード・ウォームアップは数分かかることがあります。AoiTalk の Drama3 接続待ちの既定は900秒、Mobile の試聴は905秒です。共有サービスの起動待ちとモデル読み込みの待ち時間は別です。モデル未ロード時に短いHTTPタイムアウトで失敗しないようにしています。会話・通話・部屋の読み上げはサーバー600秒、クライアント670秒です。

v2（約22 GB）は SSD に置きます。RTX 5090 と SSD での実測は、初回の読み込みと合成が約68〜215秒、読み込み後は約5秒です。別のモデルが GPU に載っていると、読み込み後でも20秒以上かかります。

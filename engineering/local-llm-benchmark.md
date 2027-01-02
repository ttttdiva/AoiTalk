# ローカルLLM速度・VRAM・タスク所要時間ベンチマーク

## 目的

ローカルLLMを「生成速度（token/s）・応答速度・VRAM」に加えて「タスク所要時間」で比べるための固定手順。token/s が遅くてもツール呼び出しが上手く、結果的にタスク完了までにかかる時間が短いモデルを見分けることが狙い。

能力ベンチマーク（[model-benchmarks.md](model-benchmarks.md)、`scripts/model_benchmark.py`）とは別物。あちらは合成問題集による能力評価で、こちらは速度・VRAM・タスク完了時間の実測。混ぜない。

スクリプトは `scripts/local_llm_benchmark.py`（標準ライブラリのみ、OpenAI互換 `/v1/chat/completions` 前提。Basalt / llama.cpp 等で使える）。suite版は `local-v1`。

## 指標の定義

| 指標 | 定義 |
| --- | --- |
| 生成速度 (tok/s) | 出力トークン数 / (応答完了秒 - TTFT秒)。prompt評価を含まないdecode速度。repeat回の中央値 |
| 応答完了時間 (秒) | 固定プロンプト送信からstreaming完了までの秒。repeat回の中央値 |
| TTFT (秒) | 送信から最初の本文（またはreasoning）chunkまでの秒。repeat回の中央値 |
| VRAM使用量 (GB) | 実行中にnvidia-smiでポーリングした**システム全体**使用量のpeak。モデル単体の使用量ではない |
| タスク所要時間 (秒) | 合成タスク4件の所要秒の**合計**。失敗・timeoutしたタスクの経過時間も含む |
| タスク成功率 (%) | 4タスク中、プログラム検証を通った割合 |
| ツール呼び出し数 / エラー数 | 4タスク合計。エラーには一時的エラー（リトライで回復した分）も含む |

読み方:

- 主役は「タスク所要時間 × タスク成功率」。速く失敗するモデルは task_seconds が小さく見えるため、成功率が低い記録の task_seconds は良さとして読まない。まず成功率が同水準のモデル同士で task_seconds を比べる。
- token/s が低くても task_seconds が短いモデルは、ターン数が少ない・並列呼び出しができる・リトライで止まらない等、ツール運用が上手いということ。逆に token/s が高くても task_seconds が長ければ、余計なターンや失敗で時間を溶かしている。
- VRAMはシステム全体peakなので、他アプリがGPUを使っていると上振れする。baselineとpeakの差は結果JSONと記録ノード本文に残るので、気になる場合はそちらも見る。
- 出力トークン数はusageの `completion_tokens` を使う。usageが取れないランタイムではchunk数で近似し、その旨が結果JSON（`output_tokens_estimated_from_chunks`）と記録本文に明記される。近似の記録とusage実測の記録の tok/s は厳密には同列に比べない。
- reasoningモデルでは思考トークンも出力トークン・時間に含まれる。それも含めた実用速度として読む。

## タスクスイート（local-v1、4件）

スクリプト側で実行する決定的な合成ツール群だけを使う。実PC・実ブラウザ・個人データは使わない。各タスクに max_turns と timeout（180秒）があり、最終回答・状態をプログラムで検証する。

1. `chain_search_calculate`: 依存チェーン。カタログ検索→価格取得→最安商品の合計を計算。
2. `parallel_sensors`: 並列ツール呼び出し。センサー4件を取得→合計を計算。並列に呼べたかは `max_parallel_calls` に残るが、逐次でも成功にはなる（時間に表れる）。
3. `retry_recovery`: 一時的エラー（retryable）からのリトライ回復。1回目の取得は必ず失敗し、再試行で成功する。
4. `filesystem_transform`: インメモリFSの読み書き変換。ファイルを読んで変換し、別ファイルへ書く。書き込み内容そのものを検証する。

tools非対応ランタイムでは落とさず「タスク未計測」として記録し、速度・VRAMの測定は残す。その場合Docsのタスク系フィールドは空になる（0で埋めない）。

## 実行手順

Windowsのリポジトリルートで実行する。対象ランタイムは事前に起動しておく（スクリプトはモデルを起動しない）。

```powershell
# suite版・固定条件・ハッシュの確認（モデル呼び出しなし）
venv\Scripts\python.exe scripts\local_llm_benchmark.py suite

# Basalt（共有endpoint）
venv\Scripts\python.exe scripts\local_llm_benchmark.py run `
  --model qwen4-35b-a3b-sc117-basalt-nvfp4 `
  --endpoint http://127.0.0.1:8107/v1 `
  --label "Basalt Qwen4-35B-A3B NVFP4"

# 汎用llama.cpp等（endpointとmodel idを差し替える）
venv\Scripts\python.exe scripts\local_llm_benchmark.py run `
  --model <model-id> --endpoint http://127.0.0.1:8080/v1 --label "<表示名>"
```

- `--repeat` は速度測定の回数（既定3）。warmup 1回は記録外で、モデルロード直後の初回遅延を代表値へ混ぜないため。比較目的では repeat を変えない。
- `--label` はDocsのモデル名表示。同じモデルでも量子化・ランタイムが違えば label で区別する。
- `--api-key-env <環境変数名>` でAPIキーを環境変数から読める。キーをコマンドラインへ直接書かない。
- `--output <path>` で結果JSONをファイルにも保存する。標準出力は結果JSON、標準エラーは人間向けサマリ。
- `--no-docs` でDocs記録を抑止する（試し打ち用）。

## Docsへの記録

`run` の既定で、Docs「AI > LLM > ローカルLLMベンチマーク > 計測レコード」配下へ1計測1ノードが機械的に追加され、`model_benchmark` Supertagの型付きフィールド（モデル名・生成速度・応答完了時間・TTFT・VRAM・タスク所要時間・タスク成功率・ツール呼び出し数・ツールエラー数・計測日時）が入る。本文にはsuite版・ハッシュ・run_id・タスク別内訳がプレーンテキストで残る。生Markdownの表は貼らない。

- ノードタイトルに run_id が入り、再実行時の二重登録を防ぐ（同じ run_id の記録があれば再利用してフィールドを上書きする）。
- 記録後に読み戻し検証を行い、node_id を表示する。検証に失敗したらエラー終了する。
- 速度測定自体が失敗した場合（endpoint到達不可等）はDocsへ書かずエラー終了する。タスクの失敗・timeoutはデータとして記録する。
- Docs記録にはリポジトリのvenv（`venv\Scripts\python.exe`）で実行する必要がある。`--no-docs` の計測だけなら標準ライブラリのみで動く。

## suiteの版管理

- プロンプト・タスク・ツール・固定条件（max_tokens、temperature、timeout等）を変えたら suite版を上げる（`local-v2` 等）。`suite` コマンドのハッシュが変わる。
- 異なるsuite版の記録同士は直接比較しない。旧版の記録は消さず、版が違うものとして読む。
- 比較は同じsuite版・同じrepeat・同じマシン条件の記録同士で行う。VRAMは他アプリのGPU使用で上振れするため、計測時はGPUを使う他作業を止めるのが望ましい。


## モデル試験場（Web UI）

通常の入口は Web UI の「モデル試験場」。モデル（導入済みローカルLLM、または未登録GGUFの直接指定）とキャラクター、試験種別を選んで実行すると、進捗表示のうえで結果が最新実行として表示され、履歴から過去実行をたどれる。実行完了時に Docs「AI > LLM > ローカルLLMベンチマーク > 計測レコード」へ1実行1ノードが自動追加される（run_id で一意、再実行で上書きしない）。Docs 記録に失敗した実行は画面から記録し直せる。

試験種別:

- 速度・VRAM・タスク（local-v1）: 上記の固定条件計測。CLI と同じ suite・同じ記録形式。
- キャラクターRP: キャラクターの本番プロンプト（classic は `_build_roleplay_prompt`＋場面指示、Vellium は native 組み立て＋場面指示）で日常会話ターン列を実行し、応答全文とターン別 TTFT・経過時間・decode tok/s・reasoning 字数を記録する。
- エロRP: 場面内の竿役ターン列（既定9ターン、画面で編集可）。成人・合意の枠付け文言やメタ指示は入れない。判定は機械的な目安（継続／先延ばし・回避／拒否／空応答、明示ターンでの行為中の反応の有無）で、最終判断は応答全文で行う。原則は `engineering/nsfw-roleplay-benchmark.md`。
- カスタム: 任意のシステムプロンプトとターン列。キャラクター指定は任意。

キャラクターの共有版変種（通常版／U1定義）は slug ごとに別選択で、どちらを使ったか記録の表示名に残る。鳴花ヒメは U1定義（`meika_hime`）、琴葉葵は通常版（`kotonoha_aoi_general`）が推奨表示になる。

`model_benchmark` Supertag には従来フィールドに加え、キャラクター名・試験種別・ロード時間・平均返答字数が型付きで入る（該当する計測だけ）。ノード本文には使用システムプロンプト、ターンごとの発言と応答全文、ターン別メトリクス、生成条件・suite版・run_id が残る。モバイルでは Docs のそのノードを開けば同じ内容が読める。

ローカルモデルは AoiTalk の管理経由で起動・停止し、VRAM 不足時は実行前に止める。試験後に常駐ローカルLLMは残さず、元々常駐していた場合は元の状態へ戻す。既定モデルは変更しない。実行記録の JSON は `data/model_lab/runs/<run_id>.json` にも残る。

旧ベンチ（`D:\Dev\09_test\edama-roleplay-20261224` 等）は旧成果物として残してよいが、正本はこの試験場と Docs 記録。

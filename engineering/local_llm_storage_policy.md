# ローカルLLMストレージ運用規約

この文書は、AoiTalk が管理する llama.cpp / GGUF モデルの保存先と移設手順の正本です。
モデル本体、mmproj、MTP、分割GGUF、download stagingを、ソースcheckoutや容量を温存する
ドライブへ誤配置しないことを目的とします。

## 現行Windows開発端末の保存先

| 用途 | 正式な物理パス | 運用 |
| --- | --- | --- |
| llama.cppモデルroot | `<configured-model-root>` | 通常は必ずここを使う |
| 音声認識モデル（TinyASR） | `F:\AI\models\Cold_F\audio\TinyASR` | `AOITALK_TINYASR_DIR` で指定。リポジトリ・Cドライブ・既定キャッシュへ置かない |
| 代替model root | `E:\AI\models\Cold_E\llm` | Fを使えない理由と空き容量を確認し、利用者が明示した場合だけ使う |
| D SSDの主LLM | `<configured-local-path>` | 主ローカルLLMのBasalt pack |
| AoiTalk checkout内 | `<repository>/.aoitalk-local-llm/models` | GGUF等の重みを置かない |
| 検証済みruntime cache | `<repository>/cache/local-llm-runtime` | Strata等の固定revision runtime専用。モデルを置かない |

驕主悉縺ｮ繝峨Λ繧､繝門挨alias繧・unction path縺ｯ縲∬ｨｭ螳壽ｸ医∩縺ｮphysical model root縺ｸ隗｣豎ｺ縺励※縺九ｉ菴ｿ逕ｨ縺励∪縺吶Ａnmodel root縺ｫ縺ｯalias邨檎罰縺ｮpath縺ｧ縺ｯ縺ｪ縺上∬ｨｭ螳壽ｸ医∩縺ｮphysical root繧呈欠螳壹＠縺ｾ縺吶Ａn迚ｩ逅・・鄂ｮ蜈医→遨ｺ縺榊ｮｹ驥上′譖匁乂縺ｫ縺ｪ繧九％縺ｨ縺ｫ蜉縺医、oiTalk縺ｮpath resolver縺ｯ
symlink/junction繧貞性繧root繧貞ｮ牙・荳頑拠蜷ｦ縺励∪縺・

llama-server等のmanaged runtime binaryはモデルとは別領域です。既定の
`<repository>/.aoitalk-local-llm/runtime`を使えます。検証済みの固定revision runtimeを
復元する場合に限り、専用の`<repository>/cache/local-llm-runtime`とそのruntime配下を使えます。
`cache`直下の他の場所やruntime cache内へモデルを置かず、モデルrootへ混在させません。
runtimeも外部化するときは、保存先を別途決めて
`AOITALK_LOCAL_LLM_RUNTIME_ROOT`で指定します。

## 必須設定

この端末の追跡しない`.env`には次を保持します。

```dotenv
LLAMA_CPP_MODEL_ROOT=<configured-model-root>
AOITALK_REQUIRE_EXTERNAL_LLM_MODEL_ROOT=true
```

Settingsの`model_root`も同じ物理パスへ保存します。環境変数はDB設定より優先されるため、
実効値の確認では入力欄だけでなく、`GET /api/llm/llama-cpp/model-root`が返す
`model_root`と`model_root_source`を確認します。

`AOITALK_REQUIRE_EXTERNAL_LLM_MODEL_ROOT=true`の端末では、環境変数・DB設定・明示overrideの
いずれから解決しても、repository配下のmodel rootを拒否します。model rootが空に戻った
場合もrepository-local defaultへfallbackせず、ダウンロード前にエラーで停止します。
このエラーを回避するためにguardを無効化せず、外部rootを復旧します。

## D SSDのモデル別設定

| 設定 | この端末で指定するディレクトリ |
| --- | --- |
| `llama_cpp.profile_runtime` の `muse-glimmer-1.5-30b-hermes-lora` の `model_root` | `<configured-local-path>` |

上記キーは `openai_compatible_local` 配下です。生成した起動設定と実行用tokenizerは managed runtime root に置きます。
Qwen4のSC117 Strata/GGUFとUnbound v1.3の重みは2026-12-13に廃止・削除し、Basaltへ移行しました。
`LLAMA_CPP_MODEL_ROOT` とSettingsの通常rootはFのままです。

## ダウンロード前の確認

managed prepare、`hf download`、手動コピーの前に次を確認します。

1. 実効model rootが上記Fの物理パス、または対象モデルに指定した物理パスである。
2. 保存先ドライブに、完成artifactと`.partial` stagingの両方を置ける空き容量がある。
3. 同名モデルの既存GGUFが別rootにないか確認し、重複downloadを避ける。
4. `<repository>/.aoitalk-local-llm/models`にGGUFが増えていない。
5. runtime rootとmodel rootを同じdirectoryにしない。

サイズが不明なモデルは先に配布元metadataを確認します。「一時的だから」という理由で
`D:\Dev`、repository直下、`.local`、`temp`へ重みや全量コピーを作りません。

## 安全な移設手順

異なるvolume間では直接moveせず、次の順序を守ります。

1. destinationと同じvolume上の一時directoryへコピーする。
2. source/destinationのfile count、byte size、SHA-256を照合する。
3. 照合済みdirectoryをdestinationの最終名へ切り替える。
4. 共通rootの移設では `.env`とDBのmodel rootをdestinationへ更新する。個別モデルの移設では
   対象profileの設定を更新する。登録profileのDBに絶対`model_path`が
   残る場合はdestinationへ更新する。コード側も、外部root設定後はrepository-local旧root上の
   登録profile pathを引き継がず、新root内から再解決する。
5. 利用中の`llama-server`を停止し、新rootから同じprofileを起動する。
6. process command line、`/v1/models`、実リクエストで新rootとserved aliasを確認する。
7. ここまで成功してからsourceを削除する。

起動中GGUFを先に削除しません。コピー失敗、hash不一致、起動失敗のいずれかがあれば、
sourceを残したまま切り替えを中断します。Dark Scarlettのように既にdestinationに同一artifactが
ある場合も、ファイル名やサイズだけで重複と判断せずSHA-256一致を確認します。

## 変更時の記録

ドライブ構成や正式rootを変更した場合は、この文書、`.env.sample`の説明、対象端末の`.env`、
SettingsのDB値を同じ作業で更新します。実体のGGUF、hash manifest、個人環境の`.env`はGitへ
追加しません。

## Torchcast Decision 4B

Decision レイヤー専用の CUDA/PyTorch ランタイムで、チャット用 LLM や llama.cpp とは別物です。
モデルの BF16 重み（約 10.35 GB）、公式 serving package、転送途中の断片は共通の外部モデル root の
`torchcast-decision-4b-v1.3.1/` に置きます。この端末では
`<configured-model-root>\torchcast-decision-4b-v1.3.1` です。
v1.3.1 の固定 revision `492bfb19662f3c6e601cc9c4bd2911ac95609ed4` を取得し、全重みの SHA-256 と
serving package の Git blob ID を検証します。Hub の通常取得が停滞した場合は
`scripts/prepare_torchcast_decision.py --model-dir <external-path> --range-download` で分割取得できます。

48（EventMonitor）が借りる時に専用の認証付き loopback サーバーを起動します。
返却・期限切れ・AoiTalk 終了時に子プロセスを停止します。
Jev API の鍵や課金枠を使用せず、Choice/Score/Noul を処理します。
既存のブラウザ専用 Jev 設定は変更しません。
GPU が利用可能な PyTorch、Transformers 5.17 系、Accelerate、Safetensors、huggingface-hub が必要です。
Windows x64・Python 3.12・PyTorch 2.10.0+cu128・Transformers 5.17.0 では専用 overlay の
Triton 3.6.0.post26 / FLA 0.4.2 を使用できます。共有 venv の依存を更新せず、次で復元します。

```powershell
venv\Scripts\python.exe -m pip install --no-deps --only-binary=:all: --require-hashes --index-url https://pypi.org/simple --target cache/local-llm-runtime/torchcast-kernels/py312-torch210-cu128/site -r scripts/requirements-torchcast-kernels-win-py312.txt
```

公式 FLA の Triton Gated Delta Rule と short causal convolution の両方を、Torchcast の
キャッシュなし forward にだけ使用します。配布元の重み・serving package・共有 Transformers は変更しません。
旧 fast-path 判定フラグに依存する上流との互換は専用プロセス内で解決し、起動時に PyTorch 参照実装と
同じ質問の確率・選択結果を比較して最大確率差 0.035 以下を確認します。
初回は Triton JIT コンパイルが必要です。cache は同じ専用 runtime root の triton-cache-cu128-tcc に置きます。overlay 内の TinyCC・CUDA 12.8 を明示して共有 venv やシステム CUDA の探索結果に依存させません。
overlay がない／互換バージョンでないときは公式 PyTorch 経路を使用し、起動失敗時も参照経路へ戻します
（失敗した高速経路のログと fallback ログは分離）。CUDA graphs は無効のままです。
2026-12-11 RTX 5090 実測（同一モデル・各5回のウォーム推論の中央値、3問一括）:
公式例 151.58→104.38 ms、英語例 164.50→107.03 ms、日本語例 157.32→121.55 ms。
3例とも選択と真偽判定は一致、最大確率差は 0.002558。冷間 JIT の所要時間は別であり、
この少数例は日本語全般の精度評価や任意の長さ・バッチサイズの性能保証ではありません。
公式モデルの評価対象は英語であり、日本語性能や公開ベンチマークの速度は保証しません。
準備ログは `logs/torchcast-decision-prepare.log`、起動ログは `logs/torchcast-decision-server.log` です。
公式: https://huggingface.co/torchcast-ai/torchcast-decision-4b/tree/v1.3.1


### EventMonitor (48) との共有

48 が `event_detection.decision_provider: torchcast` を明示選択したときだけ、41の既存Torchcast
worker を `/api/local-decision/torchcast/{acquire,heartbeat,evaluate,release}` から借りる。
41自身の判断は Torchcast を使わない。別のモデル重み、別のGPU workerは起動しない。
このネイティブ専用APIは IPv4 loopback・数値Host・専用Bearerを要求し、ブラウザ・プロキシ経由を拒否する。
同一Windowsユーザーの `%LOCALAPPDATA%/AoiTalk/torchcast-share.key` を専用認証に使う。
未導入環境では41のルートから `venv\Scripts\python.exe scripts/prepare_torchcast_share_key.py` を実行する（既存鍵は上書きしない）。
既存Jev/API/管理者のcredentialは共有しない。leaseは120秒、48は30秒間隔で更新する。
41の明示起動と48のleaseは独立して扱い、最後の利用者が離れた時だけ停止する。
共有利用中はモデルroot変更を拒否する。41の本体終了時は全lease・workerを終了する。
48の既定はJevのままであり、利用しない間は共有モデルは起動しない。

## Basalt (Windows x64 / Blackwell)

Basalt is an independent OpenAI-compatible local endpoint, not a llama.cpp
or Strata model. The pinned runtime is Basalt v0.10.0 (`src/llm/basalt_profile.py`);
native runtime files are stored in `<effective runtime root>/basalt/v0.10.0/`. Its
server packages come from the release's `uv.lock` (`uv sync --locked`), and
`basalt doctor` must report no problems.

Packs are listed in `BASALT_PACKS`; each has its own model id, port and directory
`<model root>/basalt/<subdir>/`. Select one with `--pack` (default `qwen4`):

| pack | model id | port | model root | file |
| --- | --- | --- | --- | --- |
| `qwen4` | `qwen4-35b-a3b-sc117-basalt-nvfp4` | 8107 | `<configured-local-path>` | `SC117-Qwen4-35B-A3B/` (34 GB) |
| `glimmer15` | `muse-glimmer-1.5-30b-openuncensored-basalt-nvfp4` | 8108 | `<configured-local-path>` | `Muse-Glimmer-1.5-30B-Uncensored-mehultex/` (19.3 GB) |

Use `venv\Scripts\python.exe scripts/prepare_basalt_runtime.py prepare --pack <pack>`
to explicitly download and verify the pinned artifacts (SHA-256 and size are pinned).
`smoke` performs owned-process text and GPU Vision checks and logs measured
end-to-end token throughput, then stops that test process. `serve` starts the
endpoint on the pack's loopback port.
AoiTalk は一覧取得時に検証マーカー、サイズ、更新日時、実行環境を確認する。
起動時や設定復元時にはロードしない。明示選択時は共有ランタイムで非同期に起動し、
送信時は対象モデルの準備完了を待つ。手動で起動した外部プロセスはモデル一致を確認して
再利用できる。AoiTalk が停止するのは管理下で利用中のリースがないプロセスに限る。

The Qwen4 PLE table uses RAM and Vision uses Basalt's dynamic GPU mode. The
DeepSeek pack reads its experts that do not fit in VRAM or RAM from the pack file;
on this machine F: is a rotational disk and RAM is 128 GiB, so decode is far slower
than the published 92 tok/s (measured with two GPUs and 121 GiB RAM).
Strata source support is retained; Hy4 and Qwen3.8-Flash-Next weights and old Strata runtime caches are retired. Melody1437 and Omega-Arsenal remain as optional archived models. The retired SC117 Strata/GGUF and Unbound weights are not downloaded again. The shared endpoint for 41/73/86 is `http://127.0.0.1:8107/v1`, model `qwen4-35b-a3b-sc117-basalt-nvfp4`.

## TinyASR（音声認識モデル・ランタイム）

Telegram 公式の軽量音声認識 AI「TinyASR」（モデル・VAD: `huggingface.co/TelegramMessenger/TinyASR`、ソース・WASM: `github.com/dkaraush/tinyasr`）は、GPL-3.0-or-later のためリポジトリおよびアプリ配布物には同梱しません。モデル・WASM・共有ライブラリ（Windows では `tinyasr.dll`、Linux では `libtinyasr.so`、`tinyasr.wasm`、`ja.tzf.gz`、`silero_vad.onnx.gz`、計約 43 MB）は、リポジトリ外・C ドライブ外・ユーザー既定キャッシュ外の外部ディレクトリに配置します。

- 現行 Windows 開発端末の配置先: `F:\AI\models\Cold_F\audio\TinyASR`
- 必須環境変数（追跡しない `.env`）: `AOITALK_TINYASR_DIR=F:\AI\models\Cold_F\audio\TinyASR`
- 取得・検証・ビルド: `venv\Scripts\python.exe scripts/prepare_tinyasr.py`（SHA-256 固定で検証し、リポジトリ内パスは拒否します）
- 表示制御: 必要ファイルが揃っている環境でのみ `GET /api/mobile-voice/capabilities` の `recognition_engines` に `tinyasr` を含め、設定画面の選択肢に表示します。


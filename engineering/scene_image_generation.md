# ロールプレイのシーン画像生成（73 連携・NovelAI V5）

キャラクターチャットの返信に、会話の状況に合わせた画像を後から差し込む機能。
41 は状況からプロンプトを組み立てるだけで、画像の生成は 73_ComfyUI-Workbench
（Generation Studio）が NovelAI V5 Full で行う。41 は画像モデルも NovelAI のトークンも持たない。

## 流れ

`auto_image_gen` のキャラクターには、返信の指示文に「画像生成指示」（`[SCENE_DESCRIPTION: ...]` を
付ける条件は `image_gen_trigger`）と現在の `scene_state` を足す（`prompts.scene_image_instruction`）。
キャラクター会話（character engine）の返信はエンジンの返答後処理を通らないので、
`session_llm_generation` が `schedule_speaker_reply_scene_image` を呼ぶ。
グループ会話と委任結果への反応には画像を付けない。
タグを付けるかはモデル次第で、付かなかった返信には画像が出ない。

1. 返信の `[SCENE_DESCRIPTION: ...]` / `[SCENE_STATE: ...]` を取り除き、本文を先に返す。
2. 会話の `scene_state` を更新し、セッションごとのキューへ投入する（実行中 1 件＋待機 1 件）。
3. 仕様データと状態からプロンプトを合成する（`src/services/scene_image/composer.py`）。
4. 73 へ依頼し、完成画像を受け取る（`src/services/scene_image/studio_client.py`）。
5. 生成メディアとして保存し、返信へ `[GENERATED_IMAGE:<id>]` を追記して Web へ通知する。

73 が停止・失敗・時間切れのときは、本文はそのままで `failed` 通知だけを出す。

## 設定

キャラクター側は「自動画像生成」（`auto_image_gen`）を ON にする。`image_gen_engine` と
`comfyui_config` は自動生成では使わない（`comfyui_config` は手動の ComfyUI 生成ツール用）。

| 環境変数 | 内容 |
| --- | --- |
| `AOITALK_SCENE_IMAGE_STUDIO_ORIGIN` | 73 の origin（例 `http://127.0.0.1:8000`）。未設定なら `AOITALK_GENERATION_STUDIO_ASSET_ORIGIN` |
| `AOITALK_GENERATION_STUDIO_BOOTSTRAP_TOKEN` | 73 の bootstrap token。短命のアクセストークンに交換して使う |
| `AOITALK_GENERATION_STUDIO_BEARER_TOKEN` | 固定トークンを使う場合のみ |
| `AOITALK_SCENE_IMAGE_STUDIO_PROJECT_ID` | 73 の特定プロジェクトに保存する場合のみ |
| `AOITALK_SCENE_IMAGE_SPEC_DIRS` | 仕様データの追加ディレクトリ（`os.pathsep` 区切り） |
| `AOITALK_SCENE_IMAGE_STUDIO_LAUNCHER` | 停止中の 73 を起動する `run.bat`。未設定なら隣接の `73_ComfyUI-Workbench`、`off` で自動起動しない |

73 側は `NOVELAI_PERSISTENT_API_TOKEN` を持つ。origin と token の両方がそろわない場合、
および Enterprise プロファイルでは、シーン画像を生成しない。

## 73 の受け口

既存の公開 API を使う（このために追加した受け口はない）。

| 呼び出し | 内容 |
| --- | --- |
| `POST /api/v1/auth/session` | bootstrap token を 15 分のアクセストークンに交換 |
| `POST /api/v1/image-generations` | `{prompt, negative_prompt, image_model_selection_id, size_preset_id: "normal_portrait", seed, idempotency_key}` → 202 `{run_id, status, ...}` |
| `GET /api/v1/jobs/{run_id}` | `status` が `succeeded` になると `output_asset_ids` が入る。`failed` / `cancelled` / `quarantined` は失敗 |
| `POST /api/v1/jobs/{run_id}/cancel` | 41 が打ち切った場合の取消 |
| `GET /api/v1/assets/{asset_id}/content` | 画像本体 |

`image_model_selection_id` は NovelAI V5 Full に固定（`ims_5b0e8aabe8517f8c29c370c1980b57d8`）。
`idempotency_key` は `aoitalk-scene:<生成メディア ID>`。

送信は `OutboundPrivacyGateway` を通る。73 が loopback でも NovelAI への外部送信として扱うため、
プライバシーモードが `local_only` の会話では何も送らない。

## 停止中の起動と混雑時の再送

- 73 に接続できず、origin が loopback の Windows では、73 の `run.bat -NonInteractive -NoBrowser`
  を非表示で起動し、受け口が開くまで最大 15 分待ってから同じ依頼を送り直す。起動したプロセスは
  backend の Job Object と親子関係の外に置くため、41 の再起動では止まらない。41 の秘密値は渡さない。
  launcher の出力は `logs/scene_image_studio/launcher.log`。
- NovelAI は同じアカウントの同時生成を 1 件しか受けない。73 が `error_code: provider_rate_limited`
  を返した場合は、`idempotency_key` に `:retry<n>` を付けた別の依頼として 5〜15 秒間隔で
  最長 10 分再送する。ほかの失敗は再送しない。

## 仕様データ

置き場所は `config/scene_image_specs/`（サブディレクトリも再帰的に読む）。`*.yaml` / `*.yml` / `*.json`。
追加・変更は再起動なしで次の生成から反映する。壊れたファイルはそのファイルだけ警告して飛ばす。

```yaml
schema_version: 1
name: everyday            # 任意
rating: general           # general か adult（必須）
slot_order: [prop]        # 任意。独自スロットの位置。指定が無ければ quality の直前
slot_skip_keywords:       # SCENE_DESCRIPTION にこれらがあれば、そのスロットは足さない
  camera: [close-up, full body]
rules:
  - id: drinking          # 全ファイルで一意。同じ id は後から読んだものが置き換える
    priority: 20          # スロットごとに、当てはまるルールのうち最大の priority の候補を使う
    when:                 # 省略すると常に適用。書いた条件はすべて満たす必要がある
      keywords: [飲む, drinking]        # どれか 1 語（場面描写・利用者の発言・返信本文。否定文は除く）
      outfit_stage: [underwear]         # clothed / disheveled / partially_undressed / underwear / undressed
      conditions_any: [wet, torn clothes]  # scene_state の condition_tags のどれか
      character_type: [roleplay]
    slots:
      action:
        - drinking from glass
        - {id: straw, tags: "drinking through straw", negative: "spilling", weight: 0.5}
      negative:           # negative は選択せず、当てはまったルールの全候補を足す
        - "bad hands"
```

スロットは `viewpoint`（先頭に置く）、`action`、`pose`、`expression`、`camera`、`composition`、
`background`、`effect`、`quality`、`negative` と、任意の独自名。

### 組み合わせの選び方

- seed は会話 ID と返信 ID から決める（同じ返信なら再現できる）。
- 直近 3 回で使った候補は避け、直近 8 回と全スロットが同じ組み合わせは選び直す。
- 選んだ候補の id は生成メディアの `prompt_meta.selection` に残る。`id` を省くと `tags` が id になる。

### 状態が優先

`scene_state` に `pose` / `expression` / `location` があるときは、仕様側の `pose` / `expression` /
`background` を足さない。衣装段階と競合する固定の衣装タグは外す（`resolve_appearance_and_state_tags`）。

### 年齢に関する制限

外見タグ・キャラクター設定（説明・性格・シナリオ）・会話に未成年を示す語や 18 歳未満の年齢があると、
`rating: adult` のルールは使わない。さらに衣装段階や会話が性的な内容なら、画像そのものを生成しない。
回想の「14歳の頃」のような記述でも安全側に倒れる。

## 成人向けの仕様を足す手順

1. `config/scene_image_specs/private/` に `rating: adult` の YAML を置く。このディレクトリは
   公開版（`Publish.bat`）と Enterprise 版の配布から除外している。リポジトリに含めず使う場合は、
   任意の場所に置いて `AOITALK_SCENE_IMAGE_SPEC_DIRS` で指定する。
2. ルールは `when` で場面を絞り、全年齢向けの土台より高い `priority` を付ける。
   体位などの組み合わせは独自スロットを作り、候補を複数並べる。
3. 検査する:
   `venv\Scripts\python.exe -m pytest tests/test_scene_image_composer.py -q`
   （出荷分のファイルは全件を読み込み検査する。読み込めないファイルは実行時のログに理由が出る）。
4. 対象キャラクターで会話し、`prompt_meta` の `prompt` / `selection` を確認して調整する。

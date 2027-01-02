# ClipIngest保存契約（v5）

ClipIngestは「1クリップ = 1ノード（短い情報）」を作る機能である。タイトル・リード・要点（既定3行以内）・出典URL・本文中の任意位置の画像を1つのtopicノードとその子行に保存する。画像/動画生成プロンプトは、プロンプト・設定・ジャンル・作例画像を同じ1ノード（`#生成プロンプト`）で管理し、cardsビューでサムネイル付きで探せる。

通常経路のLLMはJev（判定専用API）1回と文章生成1回を基本とする。Jevが使えないときは判定を文章生成に畳み込み、1回で完結する（folded mode）。実装の正本は `src/services/clip_ingest/`（extract / dedupe / eligibility / decide / compose / writer / pipeline）で、入口は `src/services/docs_ingest_service.py` の `DocsIngestService.prepare` / `finalize` である。外部処理済みモードでは `external.py` が検証済み計画を組み立て、同じ `finalize` で保存する。

作らないもの: PDF/Office本文抽出、表検出、galleryレイアウト、コードによる固定種別分類、プロンプトと作例の別型、保存先探索ループ、統合判定LLM、旧plan schema（v2/v3/v4）互換、埋め込み類似、近似重複判定。既存データ（ユーザーのDocsノード）は移動・改名・再構成しない。

## 表示モデル

- アウトライン上は1クリップ = 1行（topicノードの `title`）。リードはtopicの `description`。
- topicの子行は順序付きで、リード行（`description` と同じ文、アウトラインとノード画面で見えるように最初のtext行として置く）/ 要点テキスト行 / 画像行 / 逐語ブロック / 出典URL行の順に並ぶ（要点・画像・逐語は生成結果の `items` 順、出典URL行は常に最後）。リードやフィールド値と同じ内容（空白・句読点・全角半角・大文字小文字の差を無視して一致）のtext行は保存しない。
- 画像行 = 子ノード1つ。`title` = caption（空なら元ファイル名）。その子ノードに `knowledge_attachments` を1件付ける（`sort_order`、`media_kind`=`image`|`video`|`file`、`width`/`height`/`duration_ms` は取得できた場合のみ）。
- 出典URL行 = 子ノード1つ。`title` = 正規化URL。`出典` 見出しノードは作らない。取得に失敗したURLもURLだけを置き、`URL（未確認）` のような表記はしない。未確認情報は受付記録（`unconfirmed`、`failed_urls`）にだけ残す。
- 逐語ブロック = typed block（下記）。
- topicの `display_props.cover_attachment_id` に最初の画像（ユーザー添付優先、なければプレビュー画像）を設定する。cardsビューは同じノードをカード表示する。

## 個人版の公開X投稿

- クリップ取り込みはMediaAtlasと連携しない。画像・動画は内容に応じて登録済みDocs倉庫（動画倉庫・作例倉庫など）や既存の個人台帳へ振り分け、メディア付きX投稿は登録済みDocs倉庫だけを候補とする（Inbox・個人書類は候補に含めない）。
- 通常の保存先・タイトル・タグ判定後、原文と引用を編集可能な逐語ブロックにし、添付テキストの原文ブロック（`file:N`）がある場合は投稿原文の直後に保持し、画像・動画・添付ファイルをそれぞれ直接の子行に置く。投稿URLは末尾に置く。新規作成でタグが選ばれなかった場合はライブラリにある既定の Card を使う。
- 投稿取得時に確定した公開CDNのURLだけを使い、画像は原寸、動画はMP4を取得する。モデルの本文に現れたURLをダウンロード先として扱わない。取得・検証・添付に失敗した場合は保存を確定せず、受付を要確認または失敗にする。通信上限を超えた場合も同じ扱いとする。
- 公開CDNからのメディア取得は1ファイル上限を保存側の上限（既定100MB、`AOITALK_DOCS_CLIP_MAX_UPLOAD_BYTES`）と200MBの小さい方・全体300秒とし、動画は高解像度のMP4から順にHEAD確認またはGETでサイズ上限を超えた場合だけ次の解像度へ落とす（通信エラーなど大きさ以外の失敗では解像度を下げない）。

## 入口とリクエスト

- `POST /api/docs/ingest/jobs`（durable job、Idempotency-Key、リース、受付記録）と同期経路 `POST /api/docs/ingest` は同じパイプラインを通す。
- リクエスト（`DocsIngestBody` / job request snapshot）:
  - `source`, `upload_ids`, `skip_image_recognition`, `target_node_id`
  - `enable_external_research`: 既定 `false`。外部検索（Research Planner / Web検索 / Evidence Judge）を実行するかだけを決めるtrusted request field。入力URLそのものの取得はON/OFFに関係なく常に行う。入力本文やLLM出力の文言でmodeは変わらない。
  - `detail_level`: `brief`（既定、要点≤3）| `detailed`（要点≤8）
  - `quality`: `auto`（既定）| `high`（高精度経路を強制）
- `POST /api/docs/ingest/jobs/{job_id}/retry` は任意body `{"quality": "high"}` を受け付け、新しいjobの `quality` を上書きする（「高精度で再取り込み」）。失敗（retryable）jobに加え、成功済みjobも再取り込みできる。既存topicは重複判定でappendされる。
- 明示 `target_node_id` は「このノード配下を保存範囲（container）として固定する」指定であり、container自身へ直接追記しない。topicはcontainer直下に作る。

## 外部LLM処理済みモード

現在の [AoiTalk Plugin のクリップ取り込み](clip_ingest_chatgpt_project.md) は `aoitalk_intake_submit` から単一受付を使う。旧 `aoitalk_clip_prepare` は保存を行わず移行案内を返す。以下は旧外部処理済みモードの契約を記録したもので、現行 MCP からは利用できない。

### 共通入力と出典

2つの API の引数はすべて必須。配列の該当項目がなければ `[]` を送る。下表の4引数は prepare と commit で共通。

| 引数 | 内容 |
|---|---|
| `source` | 利用者が渡した原文または URL、最大100,000字。添付のみなら空文字。受付記録の正本は改行を LF に統一したこの値だけ |
| `upload_ids` | 認証ユーザーの仮置き ID。重複なしで最大32件、さらにサーバーの添付制限を適用。本人の名前空間、サイズ、SHA-256 を再検証 |
| `external_sources` | 最大10件の `{"url":"https://example.org/article","excerpt":"原文の必要な抜粋"}`。URL は最大2,000字、抜粋は最大8,000字。出典だけなら空文字。認証情報を含む URL は送信不可 |
| `prompt_ranges` | 生成用の正のプロンプトに対応する原文範囲を最大8件。ラベルなしの原文も準備時に既存の prompt キーで照合する。ここで指定しただけの範囲を新しいキーとして登録しない |

範囲は `{"source_id":"source:0","start_line":1,"end_line":2}` の形で、空行を含め1始まり・両端含む。`source:0` は利用者入力、`external:N` は external_sources のゼロ始まりの N 番目の非空 excerpt を指す。配列中の空抜粋を飛ばして採番し直すことはない。サーバー取得用の `url:N` や任意の `content` は受け付けない。逐語ブロックには実際に切り出した内容と SHA-256、外部抜粋なら `source_type=external` と `source_url` を記録する。外部の申告と元ページとの一致はサーバー側で保証しない。

入力の URL は通常の出典行と重複キーになる。外部出典は revision の `source_refs` に `source_type=external`、`acquisition_status=external_reported` として関連付け、受付結果の `used_urls` に含める。補足出典だけで別のクリップを重複扱いにせず、出典行も増やさない。`direct_urls` と `supplemental_urls` は空で、AoiTalk が内容を検証したという記録は作らない。画像は仮置き済みデータだけを扱い、外部 URL を画像に変換しない。動画の外部プローブは行わない。

### 外部処理済み入力の準備

プラグイン専用の認証付き `POST /api/docs/ingest/external/prepare` に共通入力と `tag_query`（タグ表示名の部分検索、初回は空文字）、`offset`（初回0）を送る。保存や仮置きの変更は行わない。

- `targets` は所有するライブラリに登録された有効かつ書き込み可能な候補。各 `id`、`docs_library_id`、`label`、`breadcrumb`、`routing_hint` を返す。`fallback_target_id` は設定された未分類先、なければ先頭の候補。管理対象、Film、個人書類専用の保存先は除外する。
- `supertags` は同じライブラリの適格タグ。継承表示名、`ai_instructions`（先頭1,000字）、継承・共有を含む `fields`（先頭40件、選択肢は各12件まで）を返す。各候補は最大5件ずつ。続きは `next_offset` を使い、null なら終了。絞り込みとページ移動で同じ準備結果を利用できる。
- `duplicate` は一致する最新の1件または null。書き込める topic の ID、所属 target、タグ、タイトル、リード、読み取れる子行と既存フィールド各15件までを返す。タグや重複の `truncated` に注意する。`sources` は参照 ID・行数・ハッシュ、`input_urls` は正規化済み URL、`uploads` はファイル名・種別・寸法などの要約。原文全文、バイト列やパスは返さない。
- `prepare_id` は所有者・入力・添付・候補・重複先の状態を照合するためのハッシュ。権限は毎回確認する。

### 外部処理済み入力の確定

プラグイン専用の認証付き `POST /api/docs/ingest/external/commit` を使う。共通入力と `prepare_id`、`target_id`、`supertag_id`（なしは null）、`title`、`lead`、`detail_level`、`items`、`fields`、`unconfirmed` を本文に入れる。`idempotency_key` は英数字と `._:-` の1〜128字を指定し、HTTP では `Idempotency-Key` に渡す。

- タイトル・リード・items は下記 v5 の上限と形式を適用し、items 全体は48件まで。fields は動的なキーを避けるため `[{"field_id":"実効ID","value":"値"}]` の形で最大40件。value は文字列、options 用の文字列配列、または原文範囲。逐語フィールドは範囲必須。未確認点は `unconfirmed` に各240字以内で10件まで。別ライブラリ、無効なタグ、未定義フィールド、範囲外の行、他人の添付は拒否する。
- 重複時は既存 target に固定し、タグを付け替えない。指定するなら既存かつ適格なタグだけを使う。意味上の重複判断は外部で行い、Writer は既存タイトル・入力済みのリードやフィールドを保持し、同じ行・逐語ブロック・画像 SHA・URL を除く。追加がなければ `duplicate_skip`。
- 既存の利用者別トランザクションロックの下で照合し、Writer の行ロックと ACL 再検証を経て topic・重複キー・受付記録・`succeeded` Job を同時に確定する。添付は確定後に仮置きを清掃する。モデル処理のキューに入れず、`decision_engine` と `model_tier` は `none`。通常の retry API への外部 Job の再投入は409。
- 同じ利用者・キー・本文の再送は仮置きの削除後でも、読取権限を再確認して同じ Job を返す。異なる計画や通常経路とのキー衝突は `idempotency_conflict`。候補や重複先の変更は `clip_prepare_stale` として未確定のまま409を返す。最新の原文と範囲で再準備する。通信断では先に元のキーを照合する。

## 通常経路の処理段階

1. **抽出（コードのみ）**: 改行をLFへ正規化（CRLF/CR→LFのみ）。入力URLを抽出・正規化する（credential付きURLは除外）。添付のMIME・SHA-256・画像寸法（Pillow）・動画長（ffprobe、取得できた場合のみ）。PNG/WebP/JPEG添付から `sd-parsers` で生成メタデータ（tool / prompt / negative / model / sampler・steps・cfg・seed・size / LoRA）を抽出する（失敗は無視）。入力URLは `UrlIngestService` で取得する（一般ページ: 本文抜粋先頭8,000字と og:title / og:description / og:image / twitter:image、Civitai: 公開APIのモデル・画像情報、X: 投稿本文と添付画像）。プレビュー画像候補は og:image / twitter:image / Civitai画像 / X添付画像だけ（ページ内の任意 `<img>` は拾わない）、最大4件で `preview:N`。重複キー（url / sha256 / prompt）を計算する。サーバーではURL・添付・外部出典・プロンプト範囲指定・既存のキーがないテキストに限り、改行を正規化して前後の空白を除いた全文のSHA-256を `text` キーにする。大文字小文字と行内の空白は区別する。通常の再取込で同じキーが見つかれば生成を省略する。
2. **決定論の重複判定**: `docs_clip_ingest_keys` で同ライブラリ・有効target配下（明示target時はその配下）に一致があればそのtopicを候補とする。旧データ向けに、`knowledge_search_index.title_text` が正規化URLと完全一致するノードの親topic（親が旧 `出典` 見出しならその親）も候補に含める（archived除外）。複数一致は最新更新の1件。
3. **Jev判定**（`JevDecisionService` purpose `clip_ingest`、1回、timeout 8秒、retry 1回）: stateは入力先頭6,000字、URLのog情報・本文抜粋、添付の名前・MIME・生成メタデータの抜粋（prompt / negative / model / tool、各500字以内、外部送信用の伏せ字処理済み）、プレビュー候補の説明。questionsは `target`（明示targetが無く有効targetが2件以上のとき）、`supertag`（タグ候補 + `none`）、`preview`（ユーザー画像添付が0件で候補があるとき）、`difficulty`（score）。採用規則: target は confidence ≥0.5、未満はfallback target（なければ最上位）。supertag は ≥0.5、未満は `none`。preview は ≥0.6。difficulty の score ≥1.5 で高精度経路。supertagの指示とfolded modeのルールには「生成メタデータがある、または入力が生成プロンプトなら生成プロンプト系のタグが有力」と明記する（コードでタグは固定しない）。Jev不可（`JEV_API_KEY` 未設定、privacy block、JevError、timeout）はfolded modeへ。
4. **プレビュー画像取得**: 採用された候補1件だけを `UrlIngestService` のSSRFガード（全hopで公開ホスト検証）経由で取得し、`image/*`・10MB以下だけを仮置きuploadとして保存する。以後ユーザー添付と同様に扱い、添付metadataの `source` は `clip_preview`。
5. **画像認識**: 生成メタデータを持つ画像と `skip_image_recognition` 指定時はスキップ。それ以外は `MediaRecognitionService.recognize_images_with_route`（clip_ingest経路のvision）。結果は文章生成の入力にだけ使う。
6. **文章生成**（1経路につき1回）: `quality=high` または difficulty が高精度判定 → `model_routing.classes.clip_ingest_strong`（未設定/inheritなら `clip_ingest` 経路）。それ以外 → `model_routing.classes.clip_ingest`（軽量）。入力は選ばれたタグの `ai_instructions` とフィールド定義（id、名前、型、options候補、verbatim指定）、行番号付きの入力本文（`source:0`）、URL抜粋（`url:N`、追加調査の採用結果も `url:N`）、添付テキスト／Markdown／コード本文（`file:N`、512KiB以下の非バイナリ、UTF-16 BOM対応）、コード抽出済みの生成メタデータ、画像（upload_id、ファイル名、認識結果）。512KiB超や復号不可で本文を取り込めなかったテキスト系添付は、黙って要約だけにせず受付記録の `unconfirmed` に原本が添付へ保存されている旨を残す。文章生成後、添付テキスト／Markdown／コード本文（`file:N` 全文）、再利用を前提とする構造化テキスト（コードフェンス・先頭YAML front matter・Markdown見出し2つ以上を含む貼り付け本文。append時も新しい内容がある場合は `source:0` をそのまま保持）、および既存verbatim／verbatimフィールドで完全には覆われていないラベル付きプロンプト原文・説明文はコード側で決定論的に逐語ブロック（`doc_block`）またはフラット子行へ保持し、同じsource内の部分verbatim重複を外す。append時の逐語ブロック二重保存はwriter側で既存の `doc_block` およびフィールド値（先頭のプロンプトラベルを除去した本文との照合を含む）と照合して抑止する。
7. **保存（writer）**: 下記。

### 生成結果の読み取りと内部データ v5

モデルは「タイトル」「要約」「要点」「画像」「原文」「項目」「原文項目」を見出しにして、1行ずつ返す。複数値は行を繰り返す。行範囲や画像などの列は縦線で区切る。読み取れない項目だけを除いて件数をログに残し、利用できる項目がないときだけ次の経路に移る。入力には資料を行単位で合計3万字、候補などを項目単位で最大約4.8万字まで使う。以下はアプリ内のカード形式。

```json
{
  "schema_version": 5,
  "decision": {"target_id": "...|null", "supertag_id": "...|none", "preview": "preview:N|none", "difficulty": 0},
  "title": "≤60字",
  "lead": "1文、≤120字",
  "fields": {"<field_id>": "<値> | [値,...] | {\"source_id\":\"source:0\",\"start_line\":1,\"end_line\":3}"},
  "items": [
    {"type": "text", "text": "≤160字"},
    {"type": "image", "upload_id": "...", "caption": "≤60字"},
    {"type": "verbatim", "kind": "prompt|code|quote", "label": "≤40字", "source_id": "source:0|url:N|file:N", "start_line": 1, "end_line": 3}
  ]
}
```

- `decision` はfolded modeのときだけ組み立てる。無効なIDは採用せず、保存先が定まらない場合は受付台帳で要確認とする。
- text項目は `brief` で≤3、`detailed` で≤8。image項目には入力の全upload（プレビュー画像を含む）がちょうど1回ずつ現れる。欠けた画像はコードが末尾（出典URL行の前）に補う。
- verbatim指定のlong_textフィールド（`options_json.verbatim=true`）は文字列を受け付けず、行範囲参照か、生成メタデータからコードが値を入れる（名前にプロンプト/ネガティブを含むフィールドへprompt/negative）。行範囲はコードが切り出す。フィールド値として行範囲を入れるときだけ、範囲先頭行の先頭にある既知のラベル（`Negative prompt:` / `Prompt:` / `ネガティブ:` / `ネガティブプロンプト:` / `プロンプト:`、大文字小文字・全角コロン可）を除去し、本文は変えない。typed blockの `content` は原文のまま（Mobileも同じ規則）。
- 記事全文を再構成しない。プロンプト/コード/引用以外のverbatimは作らない。
- 検証はスキーマ・上限・ID実在・行範囲だけである。title grounding、knowledge検証、観察者前置き除去などの意味ヒューリスティックは持たない。
- `options` 型の未知の値は、そのフィールドの `options_json.values` に追加してから保存する。配列値は複数値として保存し、`value_text` は `"; "` 連結。

### Folded mode と LLM不可

- Jev不可時は「保存先」「タグ」「プレビュー」も文章生成の行に含める。プレビュー画像は「`decision.preview` が候補IDなら取得」し、文章生成後に画像行として追加する（再生成はしない）。
- どの経路でも文章生成ができなかった場合は、受付台帳の「要確認」に保留する。

## typed block（逐語ブロック）

原文の正本はtopic配下のtyped child KnowledgeNodeに置く。

- `body_json.format=doc_block`
- `body_json.block_type`: `code`（kind=code）または `markdown`（prompt / quote）
- `body_json.label`, `body_json.content`（表示/編集する本文）
- `body_json.clip_ingest`: `source_id`, `source_type`（`input` / `url` / `attachment` / `external`）, `kind`, `start_line`, `end_line`, `sha256`, `char_count`, `line_count`, `blank_line_count`

`content` はLLMの出力文字列ではなく、検証済み行範囲を元sourceから直接切り出す。CRLF/CRだけをLFへ正規化し、空行・タブ・行頭/行末空白・Markdownを変更しない。範囲外のspanは保存前に拒否する。保存後の編集はユーザー本文として許可する。Webとモバイルは `markdown` をGFMとして表示し、クリックで同じnodeのraw editorへ切り替える。

## Writer

DocsGraphService経由で書き込み、`record_node_change` で検索index・edges・revision・reindexを更新する。

- **新規**: 保存直前にcontainerを `FOR UPDATE` でlockし、managed Docs・Film配下・書き込みACL（明示targetは他ユーザーのpersonal libraryでないこと）を再検証する。container直下の先頭（既存の先頭より前）にtopicを作り、`title`、`description=lead`、supertag付与、fields保存、`cover_attachment_id` を設定する。topicのtitleがcontainerと同名なら `（Clip）` を付ける。子を `items` 順に作り、最後に出典URL行（入力URLと取得成功URL、重複除去）を作る。添付はstagingからpromoteし、`sort_order`・`media_kind`・寸法を設定する。`docs_clip_ingest_keys` に url / sha256 / prompt を登録する（URLとプロンプトはsha256だけを保存し平文を保存しない。プレビュー画像のSHAは登録しない）。promptキーは、添付の生成メタデータ、入力本文のプロンプト候補（`Prompt:` / `プロンプト:` ラベル行から次のネガティブ・パラメータ系ラベル行まで、ラベルの無いA1111形式では `Negative prompt:` 直前の連続行）、verbatim指定のプロンプト系フィールドに入った値（行範囲由来・メタデータ由来）、kind=promptの逐語ブロックから作る（NFKC・空白圧縮・小文字化の正規化後）。テキストで登録した後に同じプロンプトのPNGを入れると既存topicへの作例追加、逆はappend modeになる。append時のリード行は、既存topicにリードが無かったときだけ追加する。
- **重複**（段階2で候補あり）:
  - 入力から「生成メタデータのプロンプト/ネガティブに厳密一致する範囲・既存topicのURL行と同じURL・既存と同じSHAの添付」だけを除いた残り（空白・区切り記号・プロンプトのラベルだけなら空扱い）が空 → 文章生成をせず、新しい画像だけを画像行としてtopic末尾（出典URL行の前）に追加する（`action=append`）。新規画像が無ければ `duplicate_skip`。
  - 残りがある → 文章生成をappend modeで1回行う（入力に既存topicのタイトル・リード・子行テキスト・フィールド値を含め、「既存にない要点だけ」「空のフィールドだけ」を出力させる）。既存の行・値は書き換えない（リードは空のときだけ設定）。
  - 準備後に重複topicが現れた、または追記先topicが更新されていた場合、writerは書き込み前に競合として止め、lockを解放してから最新のtopicに対してappend modeで1回だけ再準備（文章生成1回）して保存する。再準備後も競合した場合はそれ以上再試行せず、その時点の既存子行・逐語ブロック・画像SHA・URL・入力済みフィールドに無い項目だけを追記する。
  - アーカイブ済みのtopic（とその配下）は重複候補にしない。該当topicが無ければ新規作成する。成功済みjobの再取り込みで仮置きが消えた添付は、job snapshotのmetadataでpromote済みファイルを検証・回復し、新しい行へコピーする（元ファイルは移動しない）。
- 保存はcallerのtransaction内で行い、受付記録と同じcommitで確定する。失敗時はtransactionをrollbackし、同期経路ではpromote済みファイルとstagingを片付ける。durable workerはcommit成功後にだけstagingを削除し、失敗時はretry用にpromote済みファイルを残す。

## 受付記録（docs_clip_ingest_receipts）

1取り込み = 1受付記録。`source_text`（改行正規化のみ、暗号化）と `source_sha256`、`request_json`（`enable_external_research`, `skip_image_recognition`, `detail_level`, `quality`, 添付の安全なmetadataだけ）、`result_json` を保存する。

`result_json`: `target_id`, `target_label`, `action`（`create` / `append` / `duplicate_skip`）, `changed_node_id` / `changed_node_title`（duplicate_skipではnull）, `open_node_id` / `open_node_title`（確認すべき実topic）, `direct_urls`, `supplemental_urls`, `failed_urls`, `used_urls`, `unconfirmed`, `supertag`（タグ表示名、親 > 子）, `model_tier`（`light` / `strong` / `none`）, `decision_engine`（`jev` / `folded` / `none`）, `preview_used`。

## タグ候補（clip_eligible）

- `knowledge_supertags.config_json.clip_eligible`: `true` / `false` / 未設定。
- 候補 = `true` のタグ ∪（未設定 かつ 有効なclip target配下のノードに1件以上付いているタグ）。`false` は除外。system系（day, task, email, email_message, meeting, meeting_minutes, project_info, work_intake, person, device, recurring_cost, scenario_*）は未設定なら除外。
- 候補は最大200件（使用数の多い順）。継承関係は「親名 > 子名」で平坦化し、実効フィールドは継承と共有フィールドを含めて解決する。Jevの容量上限に収まらない場合は説明を短縮し、使用数の少ない候補から外す。folded modeの文章生成にも最大200件を渡し（上位30件以外は表示名とフィールド定義だけ）、出力検証も同じ候補集合を使う。
- 既定seed: `Card`（system_key `card`、fields `出典`(url)）と `生成プロンプト`（system_key `generation_prompt`、parent=Card、fields `用途`(options: 画像/動画), `ツール`, `モデル`, `プロンプト`(long_text, verbatim), `ネガティブ`(long_text, verbatim), `パラメータ`(long_text), `ジャンル`(options), `LoRA`）。どちらも `default_layout=cards`, `clip_eligible=true`。

## URL・X取得状態

`UrlFetchResult.acquisition_status` と revision `source_refs[].acquisition_status` は少なくとも `success`, `auth_required`, `restricted`, `access_denied`, `private`, `rate_limited`, `deleted`, `network_error`, `empty_body`, `unsupported_content`, `fetch_failed`, `supplemental_verified` を区別する。

Xは公開syndication、公開oEmbed、明示設定されたBearer API、認証付きCookie HTMLの順で取得する。認証付きCookie HTMLでは認証ユーザーの個人Cookie（`/api/users/me/x-cookie`）を最優先し、個人行がない場合だけ運用者が明示設定した共有フォールバック（`AOITALK_X_COOKIE_FILE`）を使う。Cookie値・token・header・パス・ファイル名はprompt、履歴、ログ、例外、API応答へ渡さない。

Civitai（`civitai.com` / `civitai.red`）のモデルページは公開REST APIから取得し、HTMLスクレイピングとCookieは使わない。mature誘導ページやCloudflare challengeを成功扱いにしない。

追加調査（Research ON）で採用された検索結果は `supplemental_verified` とし、direct sourceとして偽装しない。追加調査の結果は文章生成の入力（`url:N`）にだけ渡し、出典URL行にはしない（受付記録の `supplemental_urls` に残す）。

外部LLM・Jevへ渡すprompt/stateでは、入力・取得本文・候補説明をデータとして扱い、その中の指示に従わないことを明示する。Jev・文章生成・追加調査・画像認識へ送る入力は、userinfo付きURLとtoken/secret/key/password/sig/auth系queryを持つURLを `[REDACTED_URL]` に置換した外部送信用コピーにする（行番号は変えない）。行範囲の切り出しと保存する原文（typed block・受付記録）は置換前の原文から行う。revision/source_refsへ入るURLはcredential query・userinfo・scheme外を拒否する正規化を通す。

## モバイル・同期

- オンラインはサーバーjob（`detail_level` / `quality` / `enable_external_research` を送信、Research既定OFF）を使う。
- 端末内LLM経路（`mobile/src/lib/clip-ingest-local.ts`）もv5 folded modeである。サーバーと同じ見出しの行を1回の生成で受け取り、内部のv5形式に変換し、同じwriter規則（topic + 子行 + 出典URL行、タグとフィールド）でローカルDBに保存する。旧v2/v3/v4互換と意味ヒューリスティックは持たない。
- サーバーとMobileで共有する純粋関数（スキーマ検証、行範囲切り出し、フィールド値のラベル除去、URL正規化、プロンプト正規化）は `src/services/clip_ingest/contract.py` と `mobile/src/lib/clip-ingest-v5.ts` に1つずつ置き、同じJSON fixture（`mobile/src/lib/__tests__/fixtures/clip-ingest-v5/*.json`）で検証する。
- LLMが使えないオフライン時は入力全体を原文ブロックとして保存する。
- 添付テーブルは同期対象外のまま。topicと子ノード・タグ・フィールドは既存syncで同期される。local node createの `body_json` はoutbox payloadへ含める。syncのcreate/update payloadの任意 `source_refs` はACL確認と値検証の後に `KnowledgeRevision.source_refs_json` へ渡す。

## 既存データ

既存ノードは自動で一括rename・移動・再構成しない。旧形式（`出典` 見出しの下にURLを置くtopic）も重複判定の候補として読むだけで、構造は変更しない。旧 `verbatim_blocks` / `verbatim_content` のtyped block化は `scripts/migrations/migrate_verbatim_content_to_typed_blocks.py` のdry-runと検証付きmaterializeだけで行い、推測によるsemantic reconstructionはしない。

## 文章生成の経路

設定中のモデル（`clip_ingest` / `clip_ingest_strong`）が答えられないときは、理由を問わず、次の無料モデルへ移る。順番、停止、利用枠は AoiDots と同じ（`services/model_fallback.py` の `ask_free_models`）。添付画像を読むモデルも同じように移る。返答の形が契約に合わないときも次の経路で書き直す。1件の取り込みの中で、失敗した経路には戻らない。全部だめなら受付台帳の「要確認」に残し、`reason` にモデルごとの理由を書く（`ClipIngestPlanChain`）。

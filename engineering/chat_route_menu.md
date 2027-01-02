# Chat のキャラクター・モデル選択（統合ボタンとメニュー）

`apps/web/src/features/chat/` の入力欄にある1つのボタン（個人版は「キャラクターと応答モデルを選択」、Enterprise は「応答モデルを選択」）と、その統合メニュー（キャラクター / プロバイダー / 応答モデル / 推論の強さ）の仕様と保守手順。UI規約は [UI規約](ui-standard.md)、見た目の方針は [DESIGN.md](../DESIGN.md)。

## 表示

- 新規会話は前回チャットで選んだモデルから始める。選択履歴がない場合は送信前にモデルを選ぶ。固定環境では `/api/llm/models` の `deployment.fixed` と `effective_provider`、`effective_model` を使う。
- 会話の作成時に `main_route` を渡し、既存会話の参照と変更には `/api/llm/session-settings` を使う。未選択の会話では `effective_main` は null。選択済みはモデル名と推論の強さを表示する。
- 会話で選んだモデルだけが応答する。応答できない場合は理由と復帰予定を会話内に表示し、同じ会話でモデルを変更できる。
- 狭いチャット幅ではボタンが1行を使う。メニューはスマホ幅でも適用・キャンセルが画面内に残る（スクロールしても下端に固定）。

## 顔画像（キャラクター）

- 画像は `/api/characters` の `avatar_url`。解決順は所有者ごとの picker icon → 所有者の rig 画像（`src/services/character_picker_icons.py`）。表示側は同一オリジンの `/api/` 画像だけを読む。
- picker icon は 384×384 の PNG（白背景・顔と肩の構図）。所有者単位の隔離が仕様で、他のアカウントへ複製しない。
- 登録の実体: ファイルを `<data root>/character_picker_icons/<owner>/<sha256>.png`（2MiB 以下の PNG、ファイル名は内容の SHA-256）に置き、`app_config_settings` の `character_picker_icons:<owner>` に `{character_id: sha256}` を足す。更新前に当該行を退避し、`value::jsonb || '{...}'` で追記する。サーバーは毎回DBを読むので再起動は不要。
- 絵の用意: rig のある所有者は、最新の ready build の `preview.png` から正方形に切り出す。原画が無いキャラは Codex CLI の画像生成（GPT Image2.5 Sunburst 限定、ChatGPT ログインの契約内）で、設定に沿った顔アップを作る。Codex は画像モデル名をイベントに出さないため、生成物は経路だけを記録する。
- 顔画像が無いキャラ（登録前）は名前の頭文字の丸表示になる。新しいキャラを追加したら、同じ手順で picker icon を登録する。

## キャラクターページの顔アイコンと全身画像

- キャラクター設定（`apps/web/src/features/characters/`）の一覧は、各行に `/api/characters/manage` の `avatar_url`（上記の顔画像と同じ解決順）を丸く表示する。URLが無い・`/api/characters/` 以外・読み込み失敗の行は文字だけの従来表示に戻る。
- 詳細（`/api/characters/manage/{id}`）は `avatar_url` と全身画像の `portrait_url` を返す。顔アイコンは名前の横、全身画像は「会話設定」タブの左列（狭い幅では上）に全体が収まる形で出す。全身画像が無い・読めないときは列ごと出さない。
- 全身画像は picker icon と同じ所有者別の方式で、種類だけが別: `<data root>/character_portraits/<owner>/<sha256>.png`（8MiB 以下の PNG）と `app_config_settings` の `character_portraits:<owner>`（`{character_id: sha256}`）。配信は `/api/characters/portraits/<sha256>.png`（認証必須・`private, no-store`・本人の行に載った版だけ・内容のSHA-256を照合）。個人版のみ。`avatar_image_path`（カード書き出し用の旧列）や原本のパスはAPI・UIに出さない。
- 参照ライブラリからの登録は `scripts/register_character_portraits.py`（照合は `src/services/character_portrait_import.py`）。既定は確認のみで、対応表（一致・複数候補・不一致・画像なし・キャラのいないフォルダ）をJSONで出す。`--apply` で画像を長辺に合わせて 1024×1536 以内のPNGへ正規化して保存し、行へ追記する（同じキャラの旧値は置き換え、他の値は残す。出力の `previous` が退避値）。キャラクターの作成・変更はしない。照合は名前→識別名→別名の順の完全一致（NFKC・`_U1` の変種接尾辞と区切りを無視）。画像は `全身_01.png` → `00_全身立ち絵` → `全身` → `公式衣装*FULL_BODY` → `*FULL_BODY` → 名前に「全身」→ `01_公式配布イラスト` の順。`_管理`・`.runtime` は対象外、`魔法少女ノ魔女裁判`・`病能探偵` は作品フォルダとして配下のキャラフォルダを見る。サーバーは毎回DBを読むので再起動は不要。

## プロバイダーのロゴ

- 対応表は `RouteIdentity.tsx` の `brands`、図形は `providerLogoPaths.ts`（`@lobehub/icons-static-svg` の単色ロゴ、MIT。OVHcloud は Simple Icons CC0、HiAPI・BlockRun は各公式サイトのアイコン）。色を持つロゴだけは画像（`provider-logos/`：SGLang の公式エンブレム、AoiTalk の自社ロゴ）。
- チャットのカタログにプロバイダーを足したら、`brands` に ID を追加し、公式ロゴを取り込む。未登録の ID は中立のリング（`data-provider-brand="unknown"`）で、ブランドを示すものではない。`RouteIdentity.test.tsx` のカタログ一覧にも ID を足す。
- path は取得した SVG から機械的に抽出する（手で書き写さない）。

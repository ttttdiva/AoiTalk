# MediaOps と Agent・Generation Studio の境界

MediaOps は Persona、調査、企画、制作、QA/権利、投稿の記録を自分で持つ領域で、Agent の汎用の表へ置き換えない。

## 用語と正本

- **Persona（公開人格）** は公開される発信者。Agent ではない。Persona と ECC Character を Agent と結び付けても、Media や Project の権限は増えない。
- **PersonaRevision** と既存の方針・素材の行が、制作に使う設定を版として固定する。
- 調査（routine / run / finding / evidence / candidate）、編集計画と企画、投稿文の版、QA/Rights、CreativeRecipe / GenerationPlan、GenerationRunIntent / GenerationRun、予定、ExternalAction の承認・試行・受領記録が正本である。

## 動かし方

調査・制作・投稿は、本人が画面で、またはAoiDots が仕事のチャットで道具を使って始める。時刻や周期で始まる調査・制作・投稿は無い。担当の道具（`src/tools/operations_direct.py`）は提案と記録までで、承認・投稿の実行・認証情報の変更はできない。

### 制作

`GenerationRunIntent` が外部への二重送信を防ぐ。応答を失った、または時間切れの依頼は、同じ intent / run を照合してから扱い、送り直さない。Generation Studio が使えない時は失敗として記録し、偽の出力や受領記録を作らない。

41_AoiTalk は何を・なぜ作るか、調査・計画・確認、記録のつながりを持つ。生成の方法（Preset と版、Workflow、Queue / Worker、出力の版と保管）は `73_ComfyUI-Workbench` が正本である。`HttpGenerationStudioAdapter` だけが両者の境界で、Preset・ワークフロー・モデルのパス・認証情報を AoiTalk に写さない。

### 投稿

投稿は ExternalAction として提案し、人が承認し、信頼した実行境界が Attempt と Receipt を残す。payload か固定した版が変わると承認は無効になる。結果が不明な時は照合し、再送しない。手動でのコピーとダウンロードはいつでも使える。

## 権限と認証情報

Project に属する Persona は、その Project の権限で守る。モデルの出力、Persona の文、依頼の JSON は作業を説明するだけで、投稿・承認・認証情報・ファイルの権限を与えない。

SNSアカウントと認証の行は Persona や Agent とは別に持つ。認証情報は暗号化した保管先と安全な DTO だけを使い、行・イベント・道具の結果には不透明な ID と状態だけを出す。成果物と証拠は、元の版と内容の hash、出典 URL、QA/権利の判定を変えずに持つ。

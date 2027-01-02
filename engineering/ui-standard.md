# AoiTalk UI規約

[DESIGN.md](../DESIGN.md) が製品固有のデザイン方針。00_Tool_Template の UI規約を AoiTalk の構造・技術・既存QAへ適応したもの。テンプレートの packages/ui や Mira preset への移行は行わない。

## UI作業の入口

Web・Native MobileのUI新設・修正・設計レビューでは aoitalk-ui-design を読む。必要なSkillだけを選び、AoiTalkの現行仕様を優先する。全Skillの一律読込は不要。Codex/Claude Code以外も同じローカル資料を直接参照する。

| Skill | 対象 |
| --- | --- |
| impeccable | 既存画面の批評・情報階層・構成・仕上げ。必要な reference を選ぶ |
| frontend-design | 新規画面・大規模刷新の設計 |
| shadcn | 移行元の Web コンポーネントとテーマの参照 |
| emil-design-eng | 操作感・細部・モーション |
| web-design-guidelines | Webアクセシビリティ・UX・性能監査 |
| animation-performance | Webの描画・モーション性能の問題 |
| animate-expo | 移行元のタッチ操作・モーションの参照 |
| web-artifacts-builder | 独立した試作が必要な場合の設計手法 |

原典は tools/vendor/ui-skills/ の固定コピー、各ハーネスにある SKILL.md は同一の軽量adapter。バージョン・原典commit・ハッシュは skills-lock.json。更新時は出典・ライセンス・付属スクリプト・依存を確認し、固定コピーとlockを同時に更新する。原典のsetup、外部コマンド、自動フック、グローバルインストール、未固定最新版の実行は自動適用しない。Impeccableのreferenceは直接利用でき、実UIは既存QAで確認する。mobile-nativeはスマホWeb/PWA専用のため導入しない。

## Web UI

- `apps/web/src` の SolidJS 2・TypeScript を使う。共通の配置・遷移・入力保護は `shell/`、色や文字・余白は `styles/`、機能別の見た目は各画面の CSS Modules を参照する。画面ごとの遅延読込、一覧の差分更新、明暗テーマ、動きを減らす設定を保つ。
- 画面単位の固定色や独自radius、重複primitiveの増殖を避ける。必要なコンポーネントのみ追加し、shadcn init・add --all・依存やpresetの置換をしない。
- Dialog、Popover、Menu、Tabs、Tooltip等は既存primitiveを優先。focus管理、Escape、キーボード操作、適切なlabelとaccessible nameを保つ。`select:not([multiple],[size])::picker-icon` は `styles/base.css` で山形アイコンに統一し、`ComboBox` / `Choice` と矢印の見た目を揃える。
- 画面移動時の確認ポップアップ（`window.confirm` / `beforeunload`）は原則出さない。入力途中の保持は `shell/draft.tsx` の `createDraft` + `DraftNotice` を使い、戻った時に復元する。
- [マイクロインタラクション](ui-microinteractions.md) は実際の状態変化を伝える必要がある場合に選択する。非同期操作は成功・失敗・保留を区別し、処理を偽装しない。
- 明暗両テーマで本文・補助文字・入力・選択・hover・focus・エラーの視認性を確認する。通常文字4.5:1、操作境界とfocus3:1を目安とする。既存のlight/dark/system設定・永続化を維持する。

### Webの共通シェルと選択操作の回帰防止

- 常設ナビと全経路の登録を分離する。追加先はまず関連メニュー・設定・ヘルプを検討し、権限判定、直リンク、検索、既存キーの割り当てを維持する。項目数に合わせて高さを等分しない。主要アイコンは22〜24pxを目安にし、低い画面では行を潰さずスクロールで到達可能にする。
- プロジェクト等の多候補の選択には `apps/web/src/shell/ComboBox.tsx` を使用する。所属と参照専用の別を表示し、認可済みの候補を呼び出し元で絞る。通常の範囲と参照用クエリを混ぜない。固定少数の選択には共通スタイルのselectを使える。
- 明暗共通の意味トークンで背景・境界・アイコン・選択マークを表現する。入力と親の二重枠や一律のoutline解除を避ける。Tab、矢印、Enter、Esc、IME、外側クリック、フォーカス復帰、動きを減らす設定を確認する。
- 重要変更では実ブラウザの同条件で変更前後を比較する。展開・折り畳み・狭幅、明暗、長い同名候補、検索結果なし、開いたメニューとキーボードフォーカスを含める。静止画だけで操作や権限の回帰を判定せず、対象テストと独立した実操作確認を組み合わせる。

### 一覧と属性の操作

一覧では同じ行の文字と空き領域で主操作を統一し、行内のボタン・選択・ドラッグとは分ける。値を直接変更できる場合、別の編集画面を残す前にその画面でしか保存できない項目、権限、対象の版を照合する。タグの割当解除と定義削除のように影響範囲が違う操作を区別する。頻繁に使う単一選択には共通の選択メニューを使い、色に加えて意味のある表示名と選択印を添える。現在値とキーボードの移動先は別の状態として扱う。

### 動き

Web の動きは単一の共通系で統一する。時間・緩急・移動量の具体的な値は [base.css](../apps/web/src/styles/base.css) を正本とし、JS 側からは同じ定義を持つ [motion.ts](../apps/web/src/shell/motion.ts) を参照する。文書や画面 CSS に数値を二重定義しない。

- **3つの時間と使い分け**: `--motion-quick`（閉じる動き、hover・focus・選択・押下、開閉の矢印など即時の状態変化）、`--motion-enter`（オーバーレイ・通知の出現、コンテンツの切替表示）、`--motion-slide`（画面端から出るパネル、進捗バーや計測バーの変化）。連続回転は `--motion-turn`、読み込み中スケルトンの明滅は `--motion-pulse` を使う。
- **緩急と移動量**: 出現・状態変化には `--ease-enter`、閉じる動きには `--ease-exit` を使う。オーバーレイや通知の移動量は `--motion-rise` を共通に使い、メニューはアンカーから下へ、ダイアログと通知は下から上へ動く。
- **`data-motion` の使い方**: 出現時に少し浮き上がらせる通知・バナー・差し込み領域には `data-motion=\"enter\"`、タブや詳細・ページの切替など配置を動かさずフェードで入れ替える領域には `data-motion=\"reveal\"`、処理中の回転表示には `data-motion=\"spin\"`、読み込み中スケルトンの明滅には `data-motion=\"pulse\"` を使う。
- **`layers.css` が受け持つ部品**: [layers.css](../apps/web/src/styles/layers.css) が `[data-layer=menu]`、`:popover-open`、`details` のドロップダウンと折りたたみ展開、`dialog[data-layer=modal]` と `::backdrop`、`select::picker(select)`、`[role=alert]`、`[data-motion=...]` の動きをまとめて受け持つ。JS で退出アニメーションを制御する時は `motion.ts` の `menuExit` / `riseExit` を使う。
- **動きを減らす設定**: CSS の遷移・アニメーションは `@media (prefers-reduced-motion: no-preference)` 内に置き、JS 側も `reducedMotion()` を確認する。動きを止めても状態と操作が成立するようにする。
- **画面ごとの独自定義を禁止**: 各画面の CSS Modules に独自の時間や `@keyframes` を書かない。足りない決まりは `base.css` / `layers.css` に共通として追加する。

### 設定画面の共通構成

- **ページ構成と色・サイドバー**: `apps/web/src/features/settings` は `styles/blue.module.css` の `.accentBlue` とタスク画面と同寸の左サイドバーを使う。左サイドバー1項目＝1ページ（1〜2セクション）とし、選択中ページのみマウントする。専用サブページ（履歴・モデル管理等）は親項目を選択中に保ち、上部の戻るボタンで親ページへ戻す。
- **見出し**: ページ見出し（`h2`）はアイコンと題名に揃える。1セクションおよび専用サブページでは保存状態と「…」メニューを同じ見出し行の右端に置く。小見出し（`h3`）はページ題名と重複させず中身が分かる名前にする。
- **行・折りたたみ・区切り・共通部品・幅**: すべての設定行は `Section.tsx` の `Row`（`[ラベル | 操作 | 状態]` の3列）と `Disclosure`（`[題名 | 今の値の要約 | 山形]`、全幅で内側の `Row` と操作列の開始位置を一致させ、末尾に来た場合も下に余白帯を残さない）を使う。カード上端・区分・行・折りたたみ・`Empty` の間隔は `page.module.css` に統一し、折りたたみ下端と直後の行の線を二重にしない。状態バッジ（`StatusBadge`）でエラーを示す行には赤文字や右端の `!` を重ねず、設定項目がない未設定サービスの空折りたたみは出さない。操作列の標準コントロール（`input` / `select` / `ComboBox` / `Choice`）は幅 `min(24rem, 100%)`・高さ `34px`・枠・山形アイコンを揃え、隣にボタンが並んでも幅を縮めずボタンを折り返す。操作列の状態表示は `--text-support` に揃える。空表示は `Empty`、接続・稼働状態と再確認ボタンは `ServiceState`、取得元は `Source`（失敗時も前回値を残し対象名入りで1行エラー＋再試行）を使う。管理入口の各行は既存APIから出せる直近の要約を示し、取得できない時も空欄にせず短く示す。
- **長文を読む・直す項目**: AoiDots の「学んだスキル」は共通枠 `Body` の `reader` を使い、中央を細い索引、残りの幅を本文にする。左の項目の幅は他の項目と同じに保つ。編集・保存・取消は本文と一緒に流れない見出し行に置き、スクロールは外側の1つだけにする。
- **検索と即保存**: 項目名を追加・変更した時は `searchIndex.ts` の索引（`section`, `label`, `terms`, `sub?`/`setting?`）も合わせて更新する。保存は `autosave.ts` を使い、選択・トグルは即時・文字入力は250msデバウンスで自動保存し、ページ離脱時は確認を出さずに即送信・裏再試行する（409競合時は行内の「最新を読み込む」で再取得する）。
- **離れても届く保存**: 書く前に最新を読み直す保存は `readBeforeWrite` を使い、書き込みは `keepalive: true` にして画面の寿命の `AbortSignal` に結び付けない。離れた後の失敗は `createLeaveNotice` で下部に知らせ、移動は止めない。保存ボタンが要る欄は、入力をタブ内に残して続きから再開できるようにする（`settings/assignees/kept.tsx`）。`select` の選択肢は値を変えるたびに作り直さない（表示が先頭へ戻る）。

## Native Mobile UI

- `apps/mobile` の Kotlin・Jetpack Compose・Material 3 と既存の `AppShell` を使う。タッチ操作や戻る動作、読み上げ、キーボード入力、アプリ復帰、設定済みサーバーとアカウントの切替を実際の端末のライフサイクルに合わせる。
- Safe Area、Android back、キーボード、長い一覧、文字拡大、オフライン・同期・失敗・再試行を実フローで確認する。Web画面の縮小コピーにしない。
- 配布・実UI QAは既存の [Mobile Product Contract](mobile_product_contract.md)、[Android QA](android_emulator_qa.md)、[自動更新](mobile-auto-update-standard.md) に従う。OSのreduce motionを尊重する。

## 試作と検証

独立プロトタイプは必要な場合だけ、repo内 temp/<task-id>/ で架空データを用いる。実データ・認証情報を外部ツールへ渡さない。web-artifacts-builderの上流Vite/Tailwind/Radix等で本番設定を上書きしない。採用部分だけを既存実装へ移植し、不要な試作を回収する。動作確認と既存のリリースゲートは省略しない。未確認の見た目や操作をPASSと報告しない。

## UI品質の実行ゲート（変更の規模に応じる）

- 軽微：局所的な表示や操作の修正。既存primitiveと設計規約を確認し、変更箇所の通常状態と関連する回帰を確認する。大規模な設計書・全画面監査は要求しない。
- 重要：新しい画面、情報階層・ナビゲーション・データ比較・複数領域の刷新。実装前に対象利用者・主操作・情報の優先順位・レイアウト・維持条件・必要なSkill/referenceを決める。既存画面は可能な限り同条件のスクリーンショットで現状を批評する。実装後は機能QAと独立した視覚レビューを行い、指摘に対して修正か理由付き保留を記録する。
- Skill選択の実績をファイル整合性のテストと混同しない。選んだreference、そこから採用した具体的判断、採用しなかった規則と理由、レビューの観測結果を短く残す。外部Skillの上流コマンドは実行条件ではない。ハーネスがadapterを自動認識しないときは、AGENTS.mdに記載したrepo-relative pathから直接読む。
- 表・設定・チャット・監視など、画面の役割をもとに余白、文字、色、radiusを選択する。DESIGN.mdの範囲を用い、全体themeの置換を避ける。ボタン、チェック、スイッチ、メニュー、検索、ポップオーバー、ダイアログは既存primitiveのアクセス可能な操作を維持する。ロード・空・エラー・保存は利用者が区別できる状態にする。
- 視覚回帰は安定したfixtureと局所スクリーンショットを優先し、時刻、実行中の数値、会話、アニメーションをマスク・固定できるものだけ自動比較する。変動する本番画面のpixel差分を合否条件にしない。

# UI マイクロインタラクション

元資料: [東大Codex研究所の投稿](https://x.com/ut_codex/status/2126870023927111892) / [Vibecode: Micro Motions](https://www.vibecodeapp.com/templates/app-motions)。
デモの16種類を、実際のツール開発で使う発動条件と終了条件に整理したもの。
SwiftUIのデモ、固定色、ループ用タイムラインを移植するのではなく、既存のUI基盤に合う必要な動きだけを採用する。

## 選定表（エージェントへの指示にも使える）

| 動きの名称 | 発動条件と挙動 | 実装先・注意 |
| --- | --- | --- |
| Button press / ボタンプレス | 有効なボタンを押している間だけ1px沈み、離すと復帰 | 共通 Button（既定）。メニュー起動ボタンは除外 |
| Toggle switch / トグル | 真のON/OFF状態の変更でthumbが移動 | 共通 Switch（既定）。保存失敗なら状態を戻す |
| Like / favorite | ユーザーが新たにお気に入り登録した場合に一度だけ小さく拡大 | Toggle/pressed状態とアイコンを優先。粒子は用途に合うときのみ |
| Progress ring | 実測の進捗値が変化したら円弧を更新 | 共通 ProgressRing / Progress。値不明ならindeterminate |
| Check animation | 未完了から完了、または未チェックからチェックへ変わった時 | 共通 Checkbox（既定）。処理の成功表示は実際の成功後 |
| Swipe to confirm | 明示的な確認ジェスチャーを完了した時のみ確定 | Nativeの既存ジェスチャーを使い、キーボード/タップで等価な確認手段を残す |
| Send animation | 実際に送信が受理された時に短くアイコンを変える | 送信中はpending、失敗時は再試行。飛行演出は任意、入力欄を動かさない |
| Skeleton screen | 初回データ取得中に予定の寸法を保つ骨組みを表示 | 共通 Skeleton（既定）。コンテナ側でaria-busy等を設定 |
| Toast | 保存/コピー等の結果が確定したら短く通知 | 既存の通知コンポーネント。重大なエラーはその場にも残す |
| Ripple | タッチ操作の押下位置から短い視覚反応 | Android標準のripple優先。Webでは既定のButton反応で十分な場合は不要 |
| Loading complete | pendingから成功に遷移した時にチェックへ置換 | アプリの状態に連動。100%だけで成功と判定しない |
| Shake | submitなどの明示操作で検証に失敗した瞬間だけ短く揺れる | エラー文とaria-invalidを必須にし、入力中や毎レンダーでは発動しない |
| Notification badge | 未読件数が実際に増減した時に更新 | 共通 Badge。色だけに頼らず件数/状態を明示。常時点滅しない |
| Pull to refresh | 一覧の先頭で引いて閾値を超えた場合に再取得 | Native RefreshControl等を優先。通常の更新操作も残す |
| Bottom sheet | 明示操作で選択肢・補助操作を下から開閉 | Native既存のナビゲーション/Modal、Webでは既存dialog系を優先。back/Escape・focus復帰を維持 |
| Floating label | focus中または値が存在する時だけラベルを移動 | 既存FieldLabelが適する場合は固定ラベルを優先。placeholderで代用しない |

## 実装の共通条件

- 指示は「名称 / 発動条件 / 表示対象 / 成功・失敗・キャンセル / motion低減」をセットにする。
- 状態変化を実際のイベントから導出し、デモ用タイマー・全画面の常時アニメーション・擬似進捗を導入しない。非同期処理やナビゲーションを演出終了まで待たせない。
- 押下は75ms程度、通常の状態遷移は150ms程度、overlayは既存primitiveの短いdurationを優先する。必要に応じて調整し、頻繁な操作に長い演出を加えない。
- Webはtransform/opacityを優先し、transition-allと常時will-changeを避ける。円弧/バー等の実進捗の可視化では必要なプロパティだけ指定する。
- prefers-reduced-motion / Nativeのreduce motion設定では動きを省いても同じ状態・操作が成立する。スピナーが停止しても「処理中」のテキスト等を表示する。
- MobileはDOM/CSSを共有せず、Expo/RNの既存コンポーネントと 公式Expo/RNの規約に従う。
- 実ブラウザ/実機で押下、キーボード、disabled、初期表示、実際の成功/失敗、reduced motion、狭い画面とdark themeを確認する。

## AoiTalkへの適用

Webは frontend/src/components/ui/ と対象機能の既存コンポーネントを確認する。Native Mobileは既存RNコンポーネントを使う。未実装の共通部品がある場合は必要な用途に限定して追加し、テンプレートのimportや依存関係はコピーしない。

# Web画面の規則

画面を触る前に必ず読む。AoiTalk の Web は Solid で実装し、KohakuTerrarium（KT）の Vue 画面を配置、見た目、動きの見本にする。参照元は `D:\tool\harness-audit\KohakuTerrarium\src\kohakuterrarium-frontend\src`。以下のパスはその `features/` からの相対パス。

1. ホームや一覧に変更ファイル、差分、取り消し操作を並べない。作業の会話に変更を1行でまとめ、選ぶと横に開き、対象の版を戻す、やり直す操作を置く。`chat/tools/ToolCallBatch.vue`、`chat/tools/change/ChangeBody.vue`、`UndoButton.vue`、`session/side/FileSide.vue` を参照する。
2. ホームの「見てほしい」「動いている」は名前と結果または進み具合を1件1行で示す。行から該当の会話を直接開く。作業中のものを結果に重ねない。確認済みボタンは置かない。`shell/tabs/kinds/home/LabPage.vue` と `session/status/JobsTable.vue` を参照する。
3. 設定の「モデル」は用途別に実際の選択を一覧にする。新しい会話には実効値を使い、候補順、継承、取得できない状態を区別する。`settings/models/use/ModelsInUse.vue`、`list/ModelMenu.vue`、`list/ModelRow.vue`、`ModelList.vue` を参照する。
4. 他の画面も同じ役目のKT画面に合わせる。対応する画面がなければ上の行、選択欄、横パネルを使う。独自の形を増やさない。
5. 色はAoiTalkの水色と青緑（`apps/web/src/styles/base.css` の変数）を使う。KTの茶色と紫の配色は写さない。

操作しても結果がないボタン、選択肢が1件だけのメニュー、再読み込みボタンは置かない。唯一の操作は直接実行できるようにする。失敗時の再試行と未保存の入力は守る。作業の会話の外にファイル名や実装側の用語（Codex CLI、契約内など）を出さない。「完了しました」「受領」だけで終えず、使えるようになったものを示す。機能、原文、保存済みのデータは維持する。

Webのサイドバーは英単語（Today、Chat、Task、Files、Settings、Search、Alerts）で表示する。名称をそろえる時も日本語に戻さない。呼び名や表示を変える前に、その行の `git log` を見て、本人の依頼で入ったものは戻さない。

同じ操作は画面をまたいで呼び名と部品をそろえ、値はその場で編集して自動保存する。空欄には入力する内容を示し、利用できない候補を初期選択しない。

今回の移行では上の順に各段階を main に取り込み、`venv\Scripts\python.exe scripts/deploy_web.py deploy` で配信する。サーバーを変更した時は直ちに `venv\Scripts\python.exe scripts/restart_aoitalk.py --update` で反映する。操作検証はデータを複製した別の AoiTalk で行う。本番画面では削除や送信を押さない。

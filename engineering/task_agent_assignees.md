# Task の人間担当とエージェント担当

Task詳細の既存「担当者」行は、折りたたみ時には有効なエージェントの表示名だけを表示する。開くと「人間の担当」「エージェントの担当」を別々に編集できる。WebとNative Mobileで同じ正本を使う。

- 人間担当は既存の `TaskAssignee.user_id` / `assignee_ids` を維持する。
- 登録Agentは既存 `AgentTaskAssignment` を正本とする。owner / executor / reviewer / observerと有効期間を読み取り、表示する。既存の登録担当をmetadataの未設定と誤認しない。
- 登録Agentの変更は既存の管理者APIを使う。追加はowner関係を一つ作成し、解除は選んだassignment IDだけを失効する。他の役割や将来/過去の有効期間を一括解除しない。作成・失効と同一transactionでTask.updated_atを更新し、Taskの差分同期の更新対象にする。
- 外部のdot/Codex/Claude補助は `Task.metadata.agent_assignees` に `{source,id,display_name}` を保存する。実行環境で一意な会話/セッションを含むIDを使い、短い補助名や表示名を識別子にしない。
- 外部参照に `source: "aoitalk"` は指定できない。User/登録Agentの自動作成、認可、実行開始は行わない。表示・保存は作業開始や完了の証明ではない。

## 読取と保存

GET `/api/tasks/{task_id}/agent-assignees` はTaskのProject read ACLを確認し、canonical assignmentとAgentの表示名を返す。最大500件、超過時はtruncatedを表示してcanonical編集を禁止する。UIの管理可能性はサーバー側で決め、autonomous_agent_runtime が有効で認証済み管理者の場合だけ true とする。機能が無効でも Task の read 権限に基づく GET は利用でき、can_manage は false を返す。これは UI の編集可否を示すもので、既存の管理者 POST API を一律に禁止するものではない。既存の管理者認可を満たす POST は引き続き許可される。読取失敗を「未設定」と表示しない。担当取得後にもTaskのProject・削除状態を確認し、読取途中のProject移動や削除を検知した場合は結果を返さない。

外部参照はFastAPI/AoiTalk Pluginで `task_metadata: {"agent_assignees": [...]}`、Web Next APIで `metadata: {"agent_assignees": [...]}` を更新する。このキーだけの専用patchのみが外部担当を変更する。古い全metadata編集はこの予約キーを上書き・削除できない。Pythonの更新ではTask行ロック後にmetadata列だけを再取得し、ORMの先読み値をマージ元にしない。他のキーの既存更新契約は保つ。人間担当を変更しない操作ではassignee_idsを送らず、外部担当を変更しない操作ではその予約キーを送らない。空配列はその種類の担当だけを解除する。

外部参照は最大20件。識別元は小文字英数字・`_`・`.`・`-`の64文字以内、IDは512 Unicode code point以内、表示名は160以内。空文字・制御文字を拒否し、同一source/idの再入力は表示名更新として一件にする。

Mobileの外部参照は通常のTask outboxへ保存する。登録Agentの関係は利用者・接続先・Task別の検証済み読取cacheを表示できるが、オフラインでは変更しない。canonical変更後は再読取し、結果不明でも自動再送しない。読取失敗時は再検証まで変更を禁止する。不正cache、別Task/別利用者のcache、遅延した旧応答で現表示や権限を置き換えない。同じキーのcache保存は直列化する。未確定書込みは担当スコープごとに保持し、別Taskの操作を塞がず、元のTaskへ戻る・再mountする場合の重複送信を防ぐ。

Mobile製品契約は `tasks.agent_responsibility.read` と `tasks.agent_responsibility.manage` で、表示cacheと管理者のオンライン操作を分ける。wire型は生成OpenAPI型を参照し、表示用の正規化モデルへ検証して変換する。

Webの閉じた欄は複数の担当名も1行に省略表示し、開いた欄は画面の利用可能高さの範囲内で独立スクロールする。Task詳細モーダルが背景のスクロールを止めていても先頭と末尾の操作へ到達できる。

## 受入

閉じたAgent名表示、既存四役割と期間、human/canonical/externalの独立変更、保存再読込、解除、失敗、連打、Task/利用者/接続先切替、Mobileオフラインを確認する。旧metadataエディタの保存が外部担当を消さないこと、canonical変更がTask差分同期に現れること、ACLと管理者制限が保たれることを検証する。

# CrowdWorks案件自動化

案件巡回と契約確認は自動化の直接実行（`AutomationRun`）、受注後の制作は仕事のチャットで進める。Web制作・アプリ開発案件は専門Agent（Web制作担当 / アプリ開発担当）が応募前評価と受注後の開発を担う。時期の判断は `CrowdWorksSchedule`（`src/services/marketplace/crowdworks_schedule.py`、30秒ごと）が行う。

## フロー

1. ExternalConnection.provider_key=crowdworks と、ログイン済みEdgeを持つ選択PC Bridgeを用意する。
2. 設定 › 応募条件 の「応募条件の作成」（`POST /api/marketplace/crowdworks/setup`）で、接続ごとに1つの AgentActionPolicy（engagement.submit_application）を停止状態で作る。「巡回と応募」をオンにすると巡回が始まる。
3. `CrowdWorksSchedule` が接続ごとに「CrowdWorks 案件巡回」の AutomationRun を起票する。周期は応募条件の巡回間隔（30〜1440分、初期値180分）、契約の確認は2分ごと（`MONITOR_INTERVAL_MINUTES`）。
4. 検索ページをEdgeで開き、1ページにつき1回のDOM観測から案件リンク・カード文脈・報酬をまとめて抽出する。
5. EngagementOpportunity をsource snapshot/hash付きで保存し、複数案件を10件単位でAgent の `plan` 役割の route（下記「モデルルーティング」）へ送り採算評価する。
6. OpportunityEvaluation を保存し、期待利益・利益/時間・confidence・worker kindはOpportunity metadataに保存する。
   検索 run で見た案件と採否は `crowdworks_scan_items` に run 単位で保存する（後述「検索 run の評価記録」）。
7. 閾値を満たす上位案件から ApplicationDraft を作り、engagement.submit_application の ExternalAction を提案する。応募は必ず人が承認する。案件の画面で期待利益・利益/時間・評価要約・リスクを見せ、「この案件を進める」を最終ゲートにする。
8. 人間が進行を承認したActionだけ、既存の ExternalActionWorkSource -> ExternalActionExecutionAdapter durable laneを通る。provider呼出し前にAttemptを永続化し、結果不明時は再送せず uncertain にする。
9. 応募成功後は案件ページを読み取り、契約/仮払い/作業開始状態を確認する。受注済みになったら worker kind に応じた受注後laneへ進む。
10. 受注後は文章系・開発系とも同じ固定の手順（開始前確認 → 制作 → 独立QA → 修正 → 再QA → 採用判定 → 返却）を1つのチャットで進める（後述「受注後フロー」）。
11. Web制作・アプリ開発案件は、専門Agentが顧客案件ごとの独立ワークスペースで実際に開発し、独立QAが build/test を実行して証拠を残す。
12. 採用判定が「採用」の仕事だけ、成果物を ArtifactVersion に登録して Opportunity を ready_for_review / READY_FOR_REVIEW にして停止する。最終納品は自動化しない。

受注後の成果物作成は、CrowdWorksページで仮払い完了を確認できた場合だけ
開始する。「契約成立」「契約中」だけでは `escrow_pending` で停止し、
「作業中」「業務開始」も同じページで仮払い済みの証拠を確認できない限り
開始しない。判定不能・仮払い待ちは人間確認へ回す。

## 専門Agent

「応募条件の作成」（`CrowdWorksBootstrapService.setup`）は、不足する Agent を既存の AgentIdentityService で作り、選んだ接続の応募条件が無ければ1つ作る。既にある Agent の最新revision、停止状態、組織・会社上限、応募条件は変更しない。独自のエージェント基盤は持たない。

| Agent | slug | 実行 route（model_overrides） | 主な担当 |
| --- | --- | --- | --- |
| CrowdWorks担当 | `crowdworks-marketplace` | Agent / `manual` | 案件探索、採算評価、応募、契約監視、文章等の受注後作業 |
| Web制作担当 | `crowdworks-web-developer` | `app_development` / `manual` | LP・コーポレートサイト・HTML/CSS/JS・React/Next.js・WordPress・既存サイト修正・レスポンシブ・フォーム |
| アプリ開発担当 | `crowdworks-app-developer` | `app_development` / `manual` | Webアプリ・業務ツール・API・バックエンド・DB・デスクトップ/モバイル・自動化ツール |
| CrowdWorks品質確認担当 | `crowdworks-qa-reviewer` | 明示の `model_overrides`（chat / code / research / review）。CrowdWorks担当の経路を引き継ぎ、有料 OpenRouter を含む場合は `openai/gpt-5.6-sol` | 受注成果の独立QA。ツール権限なし |

受注後の独立QA担当は、制作担当と別の active Agent を `crowdworks-qa-reviewer` → `crowdworks-marketplace` → 専門担当の順に選ぶ。制作担当と別の Agent がいない場合は仕事のチャットを作らず、Opportunity metadata `fulfillment_blocked_reason=independent_reviewer_unavailable` を残す。

QA担当の `model_overrides` が空だと実行経路がグローバルの model_roles に落ち、有料 OpenRouter が先頭になり得るため、bootstrap は QA担当の作成時に明示経路を付ける。model_overrides が空の bootstrap 作成 Revision が最新なら、再実行で明示経路の新 Revision（既存 Revision は変更しない）を追加する。利用者が作成した Revision が最新の場合は触らない。

専門担当のツール権限と実行経路は AgentRevision で管理する。Web と App にまたがる案件は `app_development` を主担当にする。

モデル・実行方法は、Agent API で新しい revision の role 別 route（`model_overrides`）を保存すると変わる。応募前評価は現在の専門Agentのrevisionを使う。受注後の仕事は開始時に pin した AgentRevision の `code_worker` route snapshot だけを使い、途中の Settings 変更で provider/model が変わらない。

- route の provider は `executor_id_for_provider`（`src/jobs/executors/registry.py`）で executor に対応づける。`claude-cli` → `claude_code`、`codex-cli` → `codex`、`antigravity-cli` → `antigravity`、`grok-cli` → `grok`、`muse-remote` / `muse-chat` → `muse`、`routing-profile` / `pool` → `pool`、`openai_compatible_local` / `ollama` などのローカル provider → `local_llm`、それ以外 → `api_llm`。
- route の model / effort は受注した仕事に記録され、executor が別の CLI や provider へ暗黙に置き換えることはない。

## Worker kind

`writing / research / data_entry / web_development / app_development / general`。以前の `code` は `app_development` として読み替える（`normalize_worker_kind`）。DB schema変更は無い（worker kind は Opportunity metadata）。

## 応募前の専門評価

採算評価で上位候補になった Web制作・アプリ開発案件は、応募文を作る前に担当予定の専門Agentの観点で実現性を評価する（`crowdworks_specialist_assessment.py`）。

- 評価には AoiTalkホストの実際の開発環境probe（node/npm/python/git/php/docker/Xcode/Android SDK/ヘッドレスブラウザ/コードエージェントCLI等の有無）を事実として渡し、iOS実機・顧客サーバー・WordPress管理画面・API仕様・ストアアカウント等を「ある」と仮定させない。
- 結果は既存 OpportunityEvaluation の新しい version（fit=feasible/conditional/infeasible）として保存し、Opportunity metadata `specialist_assessment` にUI用投影を置く。保存項目: 作るもの、推奨担当、想定工数、技術スタック候補、必要な顧客提供物、未確定要件、開発/検証環境、実現可能性と理由、リスク、人間作業、人間作業時間、想定コスト、期待利益、利益/時、確度。
- 評価が無い・担当Agentが不在・実現困難・環境を用意できない・専門見積りで採算閾値未達の案件は応募を提案しない（screening_status: `specialist_review_pending` / `specialist_unavailable` / `specialist_declined` / `below_*`）。
- 応募文生成には専門評価を渡し、未確定要件と顧客提供物を応募文で確認させる。

## 検索 run の評価記録

検索 run は自動化の1回の実行（`AutomationRun`）である。run の中で見た案件は `crowdworks_scan_items`（`automation_run_id` × `opportunity_id` で一意）に保存する。

- `crowdworks_list_jobs` は一覧で見た案件を `listed`、`crowdworks_candidates` は返した候補を `candidate`、`crowdworks_read_job` は詳細本文を実際に取得できた案件だけを `detail_read` として記録する（取得できなかった案件は `detail_body_captured=false` を返し、`detail_read` にしない）。`crowdworks_list_jobs` の `fetched` は一覧ページで見た全件（既知の案件を含む）で、run の `listed` と同じ数え方。`created` は新規保存した件数で上限 `limit` を持つ。候補条件で除外した案件（応募期限切れ、除外語・最低報酬未満）は `rejected`（`assessed_by=filter`）で残す。
- Agent は `crowdworks_record_assessment` で、提案しない案件も含めて採否（`adopted` / `rejected` / `pending`）・理由・AI利用可否・必要な素材・本人情報の要否を保存する。`adopted` は応募提案（draft / action）がある案件だけ受け付ける。
- 保留（`pending`）は「条件が揃えば採用し得る」案件で、理由コード `hold_reason_code` が必須。現在の理由は `applicant_profile_missing`（本人プロフィールが未入力で適合を確認できない）だけで、応募者プロフィールが実際に未入力のときだけ受け付ける（入力済みなら `hold_reason_not_applicable`）。AI 利用禁止の本文は保留にせず `rejected`・`ai_use_forbidden` にする。保留は評価（OpportunityEvaluation の fit=`保留`）を残し、`crowdworks_scan_items.decision=pending`・`reason_code=<理由コード>` に保存する。run の件数には `pending` を数える。`crowdworks_submit_proposal` が提案を作った案件は自動で `adopted` を保存する。
- 期限と報酬は保存処理が案件データ（snapshot・解析済み報酬）から記録し、Agent の申告を使わない。案件本文に AI 利用禁止の記載があれば、Agent の判断に関係なく `rejected`・`ai_usage=forbidden`・`reason_code=ai_use_forbidden` にする（`crowdworks_submit_proposal` も `ai_use_forbidden` で提案を拒否する）。本文から読める本人情報・素材の要否は Agent の申告に追加する。判定の対象は詳細ページの「仕事の詳細」欄（依頼本文）だけで、クライアント欄の「本人確認済み」バッジやフッタの「電話番号…を聞かれた場合は辞退」の注意書きは要求として扱わない。詳細本文を取得していない案件は、題名や一覧の断片から本人情報・素材・AI 利用を推測せず `unknown`（本文の明文の AI 利用禁止だけは残す）にする。報酬は、検証済みの詳細本文に単価（1本500円・1件あたり・文字単価など）・時給・月額が明記されていれば本文を優先し、`reward_type` に単価型を `per_unit:<単位>`（例 `per_unit:本`）で保存する（概要欄の固定報酬の予算帯より本文の単価を優先する。レポートの `items[]` では `reward_type=per_unit` と `reward_unit` に分けて返す）。
- Agent の評価（`assessed_by=agent`）は OpportunityEvaluation の新しい version（fit=`採用` / `見送り`）も作り、`evaluation_id` で結合する。
- 候補の選択（`crowdworks_candidates`）: 評価済み（Agent が採否を保存した、または非公開・削除で確定した）で、評価後に案件内容（source snapshot）も応募者プロフィールも変わっていない案件は候補に出さない。評価の印は案件 metadata `crowdworks_evaluation`（採否・理由コード・評価時の source snapshot hash・応募者プロフィールの hash）で、印が無い旧評価は「内容は変わっておらず、プロフィールは未入力だった」ものとして扱う。次の案件は候補に戻る: 保留の理由が解消した案件（`applicant_profile_missing` はプロフィールが入力されたとき。最優先）、評価後に案件内容が変わった案件（`source_changed`）、評価後にプロフィールが変わった案件（`profile_changed`。AI 利用禁止・非公開・削除の確定した除外は戻らない。最後尾）。未評価の案件は報酬の高い順で、詳細を読んだが評価が保存されなかった案件は後ろ、同じ案件を 3 回候補に出した run ごとに 1 段階後ろへ回す（読まれない上位案件だけが毎回の枠を占めない）。各候補に `evaluation`（new / hold_resolved / source_changed / profile_changed）と `previous_decision` を付け、応答に外した件数（`skipped_evaluated` / `on_hold`）を返す。
- run が終端すると scheduler が未評価の案件を `rejected`・`reason_code=not_assessed_in_run`（`assessed_by=system`）で記録し、件数を接続 metadata `crowdworks_job_scan.assessments` に残す。0 件の run も `succeeded` で終わり、行は作られない。
- 一覧の「0 件」と「取得できていない」は区別する。CrowdWorks の一覧ページ（`/public/jobs/`）は DOMContentLoaded の後に案件カードを描画するため、遷移直後に観測すると案件リンクが 0 件のことがある。案件カードが無く、本文に件数表示（「N件のうち」）も無いページは、1・2・3・4 秒の間隔で再観測して描画を待つ（合計約10秒。ページは遷移し直さない）。それでも案件カードを読めない一覧は成功の 0 件にせず、`crowdworks_list_jobs` が理由コード付きの `error_code` を返す（`fetched` / `created` は返さない）: `crowdworks_listing_unavailable`（描画されない）、`crowdworks_listing_blocked`（アクセス制限・ボット対策・障害ページ）、`crowdworks_listing_markup_changed`（件数表示はあるのに案件リンクを認識できない）、ログイン要求は既存の `skipped_browser_login_required`（既存のログイン通知に乗る）。件数表示が「0件のうち」の描画済みページだけが本当の 0 件で、成功の 0 件になる。2 ページ目以降を読めなかったときは読めた分を保存し、結果に `listing_incomplete_code` を付ける。技術的な一覧失敗では利用者向けアラートを新設せず（ログイン要求のみ既存通知）、run の読み戻しに残す。run の一覧取得状態は `crowdworks_list_jobs` のツール呼び出し記録から読み戻す（`scan_run_report` の `listing`）: `state` は `listed` / `empty`（取得できて 0 件）/ `failed`（`error_code` が理由）/ `not_attempted` / `unknown`。

## 受注後フロー（文章系・開発系）

受注の版ごとに1つの仕事のチャット（`source=crowdworks_fulfillment`、`key=crowdworks-fulfillment:<opportunity id>:<source revision>`）を作り、案件固有の手順（`src/services/marketplace/crowdworks_fulfillment_card.py` の `run`）を進める。案件の `fulfillment_card_id` は仕事の状態を指し、その `chat_id` から会話を開く。確認・計測・採否の判断は `crowdworks_fulfillment_flow.py` にある。

1. **開始前確認**: 下記の確認を行い、通らなければ仕事を返事待ちにして理由を書く。
2. **制作**: 同じチャットで制作担当が顧客案件の `source/` に成果を作る。開発系は受注時に pin した `code_worker` の経路を使う。
3. **独立QA**: 開発系は build/test と変更範囲を実測する。通った時だけ、制作担当と別の QA 担当が制作条件と成果を読む。
4. 差し戻しは指摘を渡して 2 からやり直す。5回（`MAX_QA_ROUNDS`）合格しなければ返事待ちで止める。
5. **採用判定**: 記録と証拠から採用 / 不採用を決め、Opportunity metadata `fulfillment_decision` に残す。不採用は失敗で終わる。
6. 採用した成果を ArtifactVersion に登録し、案件をレビュー待ちにする。

- 開始前確認（`evaluate_fulfillment_conditions`）: 受注状態、仮払い確認（`escrow_confirmation`）、応募・契約の検証（`validate_accepted_application`）、納期（下記「契約上の納期」。超過・解釈不能・未確認は停止）、AI 利用条件（本文または検索 run の評価で禁止なら停止）、顧客提供素材（本文・評価で必要なら `fulfillment_confirmation.materials_confirmed` まで停止。開発系は `development_blocking_requirements` も停止）、本人情報（必要なのに応募者プロフィールが未入力なら停止、本人確認書類・顔写真・資格証明は `fulfillment_confirmation.identity_confirmed` まで停止）。
- 開始前確認は、制作と独立QAの前に毎回やり直す。返事ややり直しで再開した時も、確認が通らなければ制作を始めない。各確認は Opportunity metadata `fulfillment_preflight`（履歴 `fulfillment_preflight_history`）に残る。
- 制作の入力: 事実制約付きの指示（`fulfillment_instruction`、案件本文は「UNTRUSTED CLIENT LISTING」として JSON 文字列で区切る）に加え、開始前確認の結果を「制作条件」文書として渡す（納期・応募時の納期・AI 利用条件・素材と受領状況・本人情報と使ってよい登録済みプロフィールだけ・事実制約）。やり直しには QA の要約と指摘項目を渡す。
- 契約上の納期: 応募期限（`deadline_at`）とは別に、`delivery_deadline_at`（ISO-8601、JST）を案件 metadata に記録する（`delivery_deadline_source` = `listing_body`（案件詳細ページ）/ `contract_page`（契約ページ）/ `human`（人の入力）、`delivery_deadline_evidence`、`delivery_deadline_status` = dated / unspecified / relative / none_found）。読むのは案件詳細の取得時（概要欄「納品希望日」の日付、依頼本文の「納期」）と、契約データの取込時（契約監視が読む契約ページの「納品期限」など）。**絶対日付が 1 つだけ書かれている場合だけ**納期にし、「納品希望日 -」「相談」「契約から1週間以内」のような日付でない記載や、日付が複数ある記載は日付に変換しない（契約日・仮払い日が分からないため推測しない）。出典の優先は 人の入力 > 契約ページ > 案件詳細で、日付が読めない確認で記録済みの日付を消さない。開始前確認は、日付が無い納期を「未確認」（`delivery_deadline_unconfirmed`）として人が確認するまで止める。人が日付を入力するか、「納期の定めが無い」ことを確認した（`delivery_deadline_confirmed`）場合は通る。制作条件には実際の納期（出典・根拠付き）または「未確認（推測で決めない）」「日付の指定なし（人が確認済み）」が渡り、制作指示（`fulfillment_instruction`）は納期・AI 利用条件・受領済み素材・使ってよい本人情報の実際の値を制作条件の記載に従うよう指示する。
- 人の確認記録: `POST /api/marketplace/crowdworks/opportunities/{id}/fulfillment-confirmation`（operationId `crowdworks_fulfillment_confirm`）。本文は `materials_confirmed` / `identity_confirmed` / `delivery_deadline_confirmed` / `delivery_deadline_at`（`YYYY-MM-DD` か ISO-8601 日時。日付だけならその日の終わり、JST）/ `received_materials`（顧客から受領した素材の名称・保管場所のメモ。最大 20 件・各 200 文字。制作条件に「人が登録した受領済み素材」として渡り、これ以外の素材を受領・使用したと書かせない）/ `note` / `resume`（既定 true）。案件が受注済み（`contract_accepted`）でなければ 409 `fulfillment_not_active`、納期の形式不正は 400 `delivery_deadline_invalid`。記録後、前提が揃っていて受注 Job が開始前確認で人の回答待ちなら、サーバーが Job の質問へ「続行」と答え（`resumed: true`）、新しい Attempt で開始前確認が再実行される。まだ止める理由が残っていれば続行しない（同じ質問が増えるだけのため）。本人情報は応募者プロフィール設定に入力する。
- 読み戻し: `GET /api/marketplace/crowdworks/opportunities/{id}/fulfillment`（operationId `crowdworks_fulfillment_get`）。いま開始前確認が止める理由 `blocking[]`、条件（納期・AI 利用・素材・本人情報。応募者プロフィール本文は返さず有無だけ）、最後の開始前確認、採用判定、人の確認記録、仕事の状態と止まっている理由（`awaiting_human`）を返す。Web は案件詳細の「受注後の開始前確認」カード、Native Mobile は「受注案件」（`/operations/crowdworks`）で同じ API を使う（Mobile はオンライン専用の読み書きで、オフライン読取・自動再送はしない）。

### 開発系の独立 build/test と採用ガード

- 独立QA が workspace でプロジェクト種別を判定し、build/test を実際に実行する（`detect_verification_commands` / `run_build_verification`）。コマンドは LLM の申告ではなくファイル構成から決める。
  - Node: `packageManager` / lockfile で npm・pnpm・Yarn を判定（複数 lockfile で明示が無ければ `package_manager_ambiguous` で未実施）、依存があれば install、scripts の build → lint → typecheck → test。
  - Python: `python -m compileall -q .`、`test_*.py` / `*_test.py` があれば `python -m pytest -q`（AoiTalk の Python で実行）。
  - Go: `go build ./...` → `go test ./...`。Rust: `cargo check` → `cargo test`。PHP: `php -l`（最大 50 ファイル）。
  - それ以外（.NET / Maven / Gradle / Flutter / 静的サイトのみ / ブラウザ表示確認）は現在検出しない。実行できる build/test が無い場合は `no_verification_commands` として**不合格**にする（PASS にしない）。
- 変更範囲の実測（制作開始前の基準との差）: 開発系は、開始前確認が通った時点（制作の前）の `source/` を**基準として決定的に一度だけ**記録する（ファイル一覧・各 sha256・テキストの内容。顧客案件の `baselines/<カードID>/`。`source/` の外なのでソース ZIP・ワークスペースハッシュに入らない。依存・キャッシュ・ビルド生成物は対象外）。独立QA は build/test の前にいまの `source/` を基準と比べ、追加・変更・削除したファイルと各 sha256・変更ファイルの差分（unified diff）・変更されていないファイルの sha256 を、証拠 JSON の `change_scope`（差分・不変ファイルは上限つき。変更しないと指定されたファイルは不変の列挙の先頭に残る）とレビューへ渡す文書「変更範囲の実測」に含める。レビュアーは「テストファイルは無変更」「変更は calc.js のみ」を、担当の自己申告ではなくこの実測で判定する。基準を記録できていない Job は実測できないので、「変更されていないこと」は未検証になる（推測で差し戻さない・通さない）。
- 案件本文の変更範囲の指定（開発系）: 「calc.test.js は変更しないでください」のようにファイル名と変更禁止が同じ文にあれば変更禁止、「src/app.py のみ修正」のようにファイル名と「のみ変更」があれば変更してよい既存ファイル、として読み取り（保守的。読み取れなければ指定なし）、制作条件に渡す。変更禁止のファイルが変更・削除された、または許可の範囲外の既存ファイルが変更・削除された場合は、build/test が PASS でも、独立QAは LLM を呼ばずに `changes_requested`（機械が決めた指摘＝戻すファイル）を返し、採用判定も不採用にする。読み取れない場合も QA が独自に「テストを変えていない証拠」を要求して止まらない（実測が渡る）。
- 実測できない条件: 独立QAは、実測に載らない条件（顧客の想定・外部の状態など）を差し戻さず `unverified` に挙げる。採用判定（`fulfillment_decision.qa_unverified`）と最終レビューの「採用判定」に「未検証の条件」として明記し、人が納品前に確認する（満たしたとは扱わない）。
- 各コマンドの argv・終了コード・所要時間・出力 sha256・出力末尾と、検証後のワークスペースハッシュ（依存・生成物ディレクトリを除くソースの内容ハッシュ）を証拠 JSON（内容の sha256 付き）として顧客案件の `reports/` に残す。環境変数のうち KEY / TOKEN / SECRET / PASSWORD 等を含むものは渡さない。
- build/test が失敗・未実施なら 独立QAは LLM を呼ばずに `changes_requested` を返し、失敗したコマンドと出力末尾をやり直しに渡す。通った場合だけ QA 担当の LLM が証拠と成果を確認する。
- 採用判定は次をすべて満たす場合だけ「採用」: 開始前確認の通過、最新の制作に依存する最新の独立QA が `approved`、QA 担当 ≠ 制作担当、（開発系）その証拠が存在しハッシュが一致し、全コマンドが終了コード 0、検証後からワークスペースが変わっていない。
- 返却: レビュー用 Markdown（採用判定・制作条件・合格した最新の成果物・独立QAの経過・最終返却）と、証拠 JSON、（開発系）ソースZIP（`.git` / `node_modules` / `.env` 等を除外）を ArtifactVersion として登録する。

### 受注の発見と Project

- 受注済み案件を見つけると、全体スコープの契約に専用の Project を作って結び付け（`resolve_contract_project`）、commit してから仕事のチャットを作る。
- 開発系は契約監視が受注を確認するときに専用 Project（`client_engagement`）を割り当てる（`ensure_engagement_project`）。応募の証拠（応募案・Action・Run）は割り当て前の Project（`origin_project_id`。無ければ Project なし）に結び付いているため、`validate_accepted_application` は専用 Project の案件を `origin_project_id` と照合する（`opportunity.project_id` と比べると開発系の受注は常に検証に落ちる）。

## 顧客案件ワークスペース

- 既定の保存先は設定済みdata root（`AOITALK_DATA_DIR`、既定 `data/`）配下の `clients/engagements/opportunity_<uuid>/`。`AOITALK_CLIENT_WORKSPACES_DIR` で専用の保存先を指定できる。未移行の旧案件は既存の作業場所を引き続き参照する。
- 顧客開発案件ごとに `project_metadata.kind=client_engagement` / `project_metadata.opportunity_id` を持つ専用Projectを1つ作る。探索元・Connection Projectは `origin_project_id` として保持するだけで流用しない。同じOpportunityの再処理では同じ専用Projectを再利用し、担当専門AgentのAgentProjectGrantもそのProjectへ付与する。
- rootが AoiTalk リポジトリそのもの・その親・git管理下のパスを指す場合は起動しない（リポジトリ内に置く場合は git-ignored であることを確認する）。
- `source/` は `src/jobs/workspace.py` の `WorkspaceManager(repo_root=None)` で作り、独自の `git init` をしたうえで `git rev-parse --show-toplevel` が自分自身であることを検証する。AoiTalk の worktree は作らない。リポジトリhookも実行しない。
- 制作は pin した code_worker route の executor が `source/` を書込み可で使う。build/test は独立QA が AoiTalk ホスト上で `source/` をカレントにして実行する（OS sandbox ではない。秘密らしい環境変数は渡さない）。ファイル生成・静的検査だけの結果を検証済みとは扱わず、証拠が無ければ採用しない。
- Windowsのnpm/CLI `.cmd`・`.bat` は既存AgentRunnerのプロセスツリー管理下で起動し、複数行の顧客プロンプトは一時入力ファイルをstdinとして渡す。プロンプトをcmd引数へ埋め込んで改行・外部データを壊さない。
- 受注時に pin された `agent_revision_id` を受注後実行でも厳密に使用する。最新revisionへ暗黙に差し替えない。
- ワークスペースはレビューのため自動削除しない。`reports/` に検証レポート・ログ・スクリーンショットを残す。

## READY_FOR_REVIEW と納品

Operations → Opportunities の案件詳細の「開発結果・最終レビュー」で、作ったもの、担当Agent、実行runner/model、独立検証結果、プレビュー、成果物（`GET /api/operations/artifacts/{id}/content` でダウンロード）、未検証項目、既知の問題、顧客へ渡す予定のファイルを確認できる。

CrowdWorks納品ボタン、顧客本番サーバーへのdeploy、App Store / Google Play 公開、顧客GitHubへのpushは行わない。将来追加する場合も、READY_FOR_REVIEW 後の別の人間承認付き ExternalAction として実装する。

## 通しの試験（INTERNAL QA）

実際の応募・契約を待たずに、受注後フロー（開始前確認 → 制作 → 独立QA → 修正 → 再QA → 採用判定 → READY_FOR_REVIEW。開発系は独立 build/test と証拠保存）を本番で通すための、外部送信なしの契約済み案件を作る。`validate_accepted_application` が要求する証拠一式（応募案・評価・承認済みの応募 Action・Attempt・Receipt・応募した Agent の AgentRun）を DB にだけ作り、CrowdWorks へは一切アクセスしない。

1. 作成（顧客案件の置き場は cwd ではなくリポジトリルート基準。`.env` の `AOITALK_WORKSPACES_DIR` と、相対指定はリポジトリルート基準の絶対パスに解決する）: `venv\Scripts\python.exe tests/manual/crowdworks_internal_qa_contract.py --owner <admin の username か ID> --connection "QA CrowdWorks" --kind writing`（`--apply` を付けるまで計画の表示だけ）。`--kind app_development` は開発系（専用 Project・専門担当の権限・バグ入りの小さな Node プロジェクトを作り、顧客案件の workspace へ置く）。`--connection` には検索を回している本番接続ではなく、試験用の接続を指定する。`--delivery-deadline none`（既定）は納期が未確認で、開始前確認が人の確認待ちで止まる（確認 API の通しを試せる）。`--delivery-deadline YYYY-MM-DD` は契約ページの記載として記録する。作った案件は title が `INTERNAL QA:`、metadata `internal_qa=true` / `external_submission_forbidden=true`、Receipt の evidence_note が「外部送信なし」。source_url は存在しない案件番号で、契約済み案件は監視・検索の対象外のためアクセスされない。作成後に本番と同じ検証を通し、通らなければ何も残さない。
2. 観測: `GET /api/marketplace/crowdworks/opportunities/{id}/fulfillment` の `blocking[]` / `preflight` / `awaiting_human` と、受注した仕事のチャット。文章系は納期の未確認と参考資料の未受領で止まる。
3. 確認: `POST …/fulfillment-confirmation` に `{"materials_confirmed": true, "delivery_deadline_at": "YYYY-MM-DD", "received_materials": ["…"], "resume": true}`。`resumed: true` が返り、同じチャットで仕事が続く。
4. 期待する結果: 仕事が `done`、案件が `status=ready_for_review`・`workflow_stage=READY_FOR_REVIEW`、metadata `fulfillment_decision.decision=adopted`、`review_artifact_version_ids` が空でない（`GET /api/operations/artifacts/{id}/content`）。

## 応募の取り下げ

提案済み（`proposed`）で未処理の応募 ExternalAction は、`GET /api/operations/actions/{id}` で `version` を読み、`POST /api/operations/actions/{id}/reject` に `{"expected_version": <version>, "reason": "…"}` を送る（人の操作のみ。provider は呼ばれない）。Web は案件詳細の「今回は見送る」。

## 途中で止まった時

- サーバーの再起動で途中になった制作は、起動後に、出来ている分から自動で続ける。
- build/test の失敗・未実施は `ready_for_review` にしない。

## Policy constraints

応募条件が持つのは search_urls、scan_interval_minutes（30〜1440）、max_pages_per_scan、min_expected_profit、min_profit_per_hour と、応募上限（rate_limit の window_seconds / max_actions）だけ。知らない項目は受け付けない。通貨は円、1件の報酬が1000円未満の案件は対象外（`MIN_PLAUSIBLE_REWARD_YEN`）で、どちらも定数。

応募上限は接続ごとに、期間内に応募した件数（Attempt の開始時刻。無ければ更新時刻）と、承認済み・送信中・結果不明の件数、いま承認できる提案の件数を足して数える。上限に達している間は新しい提案を作らない。上限は提案を減らすだけで、応募を起こすことはない。

## モデルルーティング

案件の評価は自動化の経路、制作と独立QAは pin した AgentRevision の経路を使う。外部への応募は既存の承認手順に従う。

## 生成予算とローカルruntime

Operationsの文章生成は共有の `ephemeral_llm.timeout_seconds` を使う。未指定は600秒、上限1800秒。モデルの準備、最初の通信、reasoning-only応答の再試行まで同じdeadlineを共有し、SDKには残時間を渡す。model/provider/effortは既存routeから変えない。別の呼出元が明示した短いtimeoutは維持する。

期限切れ・取消しは不正JSONと区別し、JSON repairが新しい予算で再要求しない。期限後の応答を成功として受理しない。同期HTTPはスレッドを強制停止できないため、実行中のrequestがある間はcleanupだけでgeneration leaseを解除せず、呼出終了時点の `worker_pending` を診断に残す。これはproviderの停止完了を意味しない。request数、応答model、thinking設定などは観測できた項目だけを安全なprovenanceへ記録する。

Strataの `ready`（モデルロード完了）と `serving`（期待したservice/status/modelのwrapperが要求を受け付ける状態）を区別する。正常なlazy-unload後はwrapperを維持し、次の要求でautoloadする。異なるmodel、異常な応答、他の外部port占有を単なるHTTP200で通さない。明示的なforce restartと起動待ち上限は別の制御として維持する。

## Browser / credential境界

CrowdWorksはAPI credentialを保存しない。接続の auth_status は `browser_session` で、応募条件を有効にする時に、対象ユーザーの選択PC・Edge接続・browser capabilityを検証し、そのdevice bindingを credential_state_hash 相当の実行authority evidenceへ固定する。選択PCが変わった場合は既存のaction integrity checkで実行を止める。

ブラウザ戦略は通常のStrategy LLMがbounded planを作り、各DOM stepの候補選択はJevを優先する（低confidence・未設定時だけ同じ操作用LLMへbounded fallback）。クリック・入力・遷移の実行と再観測は BrowserAgentService / RemoteControlBridge gateway を通り、PC Bridge -> Edge拡張 -> 選択PCのログイン済みEdgeへ送る。案件一覧・契約監視はdeterministicな `crowdworks_inspect` を最優先し、main documentを1回だけ機械抽出してカードごとのLLM操作を行わない。Edge Sleeping Tabは拡張が対象window/tabを自動でactiveにしてからDOM操作する。

## Idempotency / retry

- Opportunity: CrowdWorks connection + canonical job URLで重複取り込みを防ぐ。
- Application action: connection + opportunity IDでdedupeする。
- 受注後の仕事は `crowdworks-fulfillment:<opportunity>:<source revision>` を key にし、同じ版のチャットは増えない。Agent revision が変わると版が変わる。
- browser接続前の失敗は送信されていないためretry可能。
- submit dispatch後のtimeout/接続断/確認不能は uncertain とし、同じ応募を自動再送しない。
- retry時にEvaluationだけ保存済みでも、Draft未作成なら再度draft生成対象になる。

## 現在の境界

- 独立 build/test は AoiTalk ホスト上で顧客案件の workspace をカレントにして実行する（OS sandbox ではない）。依存 install も同じ。
- ブラウザでの表示確認（PC / モバイル幅）、.NET・Java・Flutter・iOS / Android の build は未実装で、その種別だけの案件は build/test 未実施として採用されない。
- 契約上の納期は日付で記録できた場合だけ確認する。日付が無ければ「未確認」として人の確認まで制作を止める（推測で埋めない）。

検索一覧DOMから取得できる情報を優先するため、案件本文・添付・クライアント詳細が一覧に無い場合は missing_requirements として評価へ残り得る。いずれも外部サイトへの最終納品操作は実施しない。
# INTERNAL QA 案件のアーカイブ

案件詳細の「アーカイブ」はローカルの一覧と契約監視・受注後の仕事の対象から外します。外部への送信や取り下げは行いません。記録は保持され、Web / Mobile のアーカイブ済み一覧から詳細を開いて元の状態に復元できます。進行中または状態を確認できない受注後の仕事、未完了の外部アクションがある場合は拒否します。専用 Project は `is_completed` を設定するため、既存の Project 画面では完了済みとして表示されます。復元時に元の完了状態へ戻し、ワークスペースはそのまま保持します。

`tests/manual/crowdworks_internal_qa_contract.py --owner admin --archive` は明示的な `internal_qa=true` と `source_kind=internal_qa` の両方を持つ案件だけを計画表示します。`--apply` を追加すると実行します。拒否された案件は理由を表示し、終了コードは 1 です。実行前に接続先 DB を確認してください。


# Lean 4 形式仕様

このディレクトリは重要なロジックを選択的に形式化するための独立した Lake パッケージである。既存アプリの実装・実行依存には影響しない。現在の Smoke は検証基盤の例であり、既存機能を形式検証済みとするものではない。

## 使い方

- 固定版: `lean-toolchain`（Lean 4 v4.36.0）。
- Windows の共用ツールチェーンは `00_Tool_Template/.local/cache/lean-elan` に配置できる。通常の Elan のインストールも利用できる。任意の Elan home を `LOCAL_CHECK_ELAN_HOME` で指定できる。グローバル PATH の変更は不要。
- 未導入の環境では [公式 Elan](https://github.com/leanprover/elan) を明示的にセットアップし、`elan toolchain install leanprover/lean4:v4.36.0` を実行する。通常の検証はインストールを自動で行わない。
- 単独検証: リポジトリルートから `pwsh -NoProfile -File scripts/check-lean.ps1`。
- 標準ローカル検証: `scripts/check.ps1`（既存のオプション・スコープに従う）。クラウドCIは追加しない。
- 実際の仕様は `FormalSpecs/<Domain>.lean` に追加し、必要なら `FormalSpecs.lean` から import する。Lake の glob により配下の全モジュールを検証する。標準ライブラリ以外の依存は初期状態では使用しない。

## 検証の意味

Lean の警告をエラー扱いにし、未完成の証明や自前の公理等をソースガードで拒否する。ガードはコメント・文字列も対象となる保守的な検査であり、悪意ある改変を完全に防ぐセキュリティ境界ではない。仕様変更時は要求の意味、前提と結論、実装への対応をレビューする。Python/TypeScript/Rust等の既存実装の正しさは、対応する実装テストや追加の検証で別途確認する。

## 対応表

85 の direct-access.md 第3節の直結引継ぎは `FormalSpecs/DirectHandoff.lean` の
`issueOnlyOnce`、`replayDenied`、`rejectedPreservesState`、`reachable` に対応する。
対象は `src/security/handoff/store.py` の一件の行ロック内の遷移。
署名、時刻、利用者、宛先、PKCE の検査結果と行ロックの直列化は前提とし、
`tests/handoff/test_transactions.py` で実装側の競合と失効を検証する。

実際の形式仕様を追加するときに以下を記録する。

| 要求/仕様文書 | Lean モジュール・定理 | 対応する実装 | 実装側テスト | 前提・未検証範囲 |
|---|---|---|---|---|
| AoiDots の直接提出と任意の作業報告 | JobSubmission の bodyRequiresTextRoute、requiredNeedsReceipt、noPromotionOnFailure、ordinaryReport | src/jobs/executors/result_submission.py の finish | tests/jobs/test_result_submission.py | 応答完了時の採用元を検証する。試行の識別、期限、スキーマ、通信の成否は判定済みの入力とする。 |
| [外部 ClipIngest v5](../engineering/clip_ingest_contract.md) の同一キー再送と競合 | FormalSpecs.ExternalClip の published_once、replay_after_change、conflict_preserves、rejection_preserves | src/api/docs_routes.py の commit_external_clip、_serialize_existing_job_if_allowed | tests/test_clip_ingest_external.py の test_append_skip_stale_and_replay、test_invalid_ids_ranges_secrets_and_acl | 1利用者・1キーの原子的な確定を仮定する。ハッシュ、認可、候補の鮮度、DBのロックとファイル操作は証明の対象外 |
| Docs 決定事項の正本保護 | FormalSpecs.DocsDecision の protectedTitle、separateScope、alternativePreserves、stalePreserves、confirmedRevision | docs_decision_canonical.py の upsert_decision_entries | test_docs_guardrails_regression.py の test_canonical_decision_maintains_single_source_with_history_scope_rejected_and_approval、test_distinct_keys_stale_and_proposed_decisions | 採用済みの正本の表題を対象とする。識別・日付・承認の判定結果を入力とし、DB、履歴、認可は対象外 |
| 基盤の動作確認（製品要件ではない） | FormalSpecs.Smoke | なし | なし | サンプルのみ |
| ユーザー情報の構造化項目 | FormalSpecs.PersonalMemory の factRequiresOwnerAndVersion、noSecondWriter、missingQuoteRejected、sharedFactExample | ScopedMemoryService.upsert_memory / update_memory、memory_upsert | tests/test_personal_fact_tools.py、tests/test_personal_memory_correction.py | 同一項目をロックした後の更新可否を抽象化。本人認証、原文照合、日付、新規作成、DBの排他は実装テストで確認 |
| [個人記憶の抽出と訂正](../engineering/workspace-migration.md) | FormalSpecs.PersonalMemory の personalOnly、noCrossScope、correctionRequiresCurrent、oldVersionCannotBeReused、editableExample | crates/core/src/memory.rs の current_for、check_correction | crates/core/src/memory.rs の tests、apps/server/tests/workspace.rs | 有効期限の判定、認証された所有者、版番号と構造化データの有無は入力。DB の行ロックと実際の認証は対象外 |
| Docs属性の同時保存と入力保全 | FormalSpecs.DocsField の onlyFirstWins、firstInsert、conflictRetainsDraft、staleAfterClear、repeatedClockCannotReuse | src/api/docs_routes.py の set_field、src/api/docs_sync.py の ensure_docs_operation_is_fresh、DocsGraphService._set_field_value、Web の fieldWrite、Android の FieldUpdate | tests/docs_workspace/test_field_versions.py、docs.test.tsx、DocsTest.kt | 認可済みの同一属性を行ロック下で比較し、新しい版を発行することを仮定。属性の updated_at か不存在を示す absent を指定した書込みが対象。DB・端末の実動作、Task本体が管理する属性、ヘッダー未指定の旧クライアントは対象外 |
| Android の本人切替と認証の更新 | FormalSpecs.MobileCredential の currentCanRefresh、retiredCantRefresh、disconnectWins、differentGenerationPreserved | apps/mobile の CredentialFence・Session.remember・Session.forget | AuthTransitionTest.kt | 端末でのログイン世代が一意で、読取と変更を同じ SQLite 書込みトランザクションで直列化することを仮定。暗号鍵・サーバー側の失効は対象外 |
| [Android Gateway の更新と旧連携の解除](../engineering/mobile_gateway_connection.md) | FormalSpecs.MobileCredential の AoiTalk.Gateway.retryPreservesReceipt、replayAfterUnknownOrExpiredStart、liveRecovery、revocationDoesNotResurrect、preservesNewGrant | GatewayMigration.kt の previousGateway、Portal.kt の canReplayAt・revoke | GatewayMigrationTest.kt、GatewayStateDeviceTest.kt | 端末時計での経過が正しく、元の受理以降300秒間は同じ要求の結果を再利用でき、再要求の処理が30秒以内であると仮定。両端の時刻・通信障害・署名の実証は別途必要 |
| 手動自動化の受付と応答喪失後の再照合 | FormalSpecs.AutomationManual の storedBeforeSend、unavailableCannotSend、staleCannotSend、otherScopeUnchanged、onlyMatchingConfirmation、otherReceiptUnchanged、sameReceipt、lostReplyReusesRequest、pendingReplacement | Android の AutomationRun.execute、Web の manualExecution.ts の runOnce・clearExecution、src/services/automation_platform/service.py の run_now・enqueue_run | AutomationRunTest.kt、Automations.test.tsx | 接続先・利用者・定義ごとの直列操作、読戻した番号の永続性、受付の行ロック、別実行時の新番号を仮定する。Web Locks のない環境での同時操作、記憶領域の破損・削除、通信・認証・ジョブの完了は証明対象外 |
| 初回・本人パスワード変更の同時実行 | FormalSpecs.MobileCredential の rotatesOnlyCurrentLocal、singleRotation、currentOwnerMayRotate | src/api/routes/auth_routes.py の self_change_password、src/memory/user_repository.py の update_password | tests/test_mobile_password_transition.py | 認証済みの本人IDと資格の版を用い、更新条件の検査と加算を1回のSQLで行う。パスワードの検証、暗号処理、通信結果は対象外 |
| 日次無料枠と月次配布クレジットの独立管理 | CreditAllowance の unconfirmed_never_reserves、reserve_preserves_cap_bound、uncertain_never_releases、daily_free_independent_of_monthly_credit | src/services/credit_allowance.py の evaluate、credit_allowance_service.py の reserve、free_team_service.py の execute_budgeted_openai_request | tests/test_credit_allowance_{core,ledger,send}.py | 金額はマイクロ米ドル。利用履歴を照合できない状態は untrackedUnknown に対応する。実データの取得、送信モデルの一致、価格の妥当性と DB ロックは実装側で検証する。 |

## 適用候補

カードの状態遷移、モデルの切替、依存関係、データ同期。現行のハーネス方針を優先し、追加停止条件や承認制約を勝手に作らない。

AoiTalk は `scripts/check.ps1 -Scope FormalSpecs` でも単独実行できる。Contracts / Backend / Full にも統合し、UI のみのスコープには強制しない。

## ROUTE-RECOVERY 失敗後の再選定

`FormalSpecs/RouteRecovery.lean` は同じ経路について取得済みの回復時刻を入力とし、`src/jobs/quota_status.py` の observed_recovery と `src/jobs/routing.py` の active_hold に対応する。失敗より新しく現在以前の回復で上限保留を解除する（recovered）。古い確認では解除せず（stale）、独立した障害の保留は期限まで維持する（independent）。観測の取得・経路の照合・候補順位は証明範囲外。実装の境界は `tests/jobs/test_quota_status.py` と `tests/jobs/test_v2_route_hold.py` で検証する。

## SAKANA-CREDIT Sakana Code の単発付与枠

`FormalSpecs/SakanaCredit.lean` は Fugu Max と Namazu の共通枠をマイクロ米ドルで扱う。
`sharedCap` は逐次化された全遷移で利用可能額・未精算の予約総額・精算済み額の和が 9,500,000 以下であることを示す。
`preservesMargin` は予約時の観測残高から 500,000 を残し、`expired` と `unknownBalance` は期限条件を満たさない場合や残高不明時の予約を拒否する。
通信結果が不明なら予約を維持し、精算時は該当する予約を一つ消費して差額を観測残高の範囲内で戻す。
外部の残高・期限・価格・費用上界の正しさ、予約 ID の照合とトランザクションの原子性は前提とする。
実装は `src/services/sakana_code_budget.py`、対応テストは `tests/jobs/test_sakana_code_budget.py`。

## 試行の再開と累積使用量

AttemptUsage は同一試行の保存済み値と新しいプロセスの差分を合算し、累積報告の再受信で再加算しないこと、他の試行の加算が独立であることを示す。報告の種別・帰属の識別と保存の原子性は前提とする。対象は src/jobs/executors/cli_base.py、回帰テストは tests/jobs/test_dots_replay.py。

## 課金上限
Billing.parallel_cap と no_unknown_credit は free_team_service._gemini_promo_quota_snapshot の残高と月間上限を対象とする。予約を直列化し、未確定分を保持し、金額をマイクロドルへ安全側に丸める前提。DBロックや外部残高の正確さは証明対象外。対応テストは tests/test_billing_containment.py。

[Vercel 月間無料枠](../engineering/agent-harness-development.md) の Billing.gateway_parallel は、同じ残高に対して直列に予約した2件の合計が、既存の保留を含めて公式残高と連続30日の500万マイクロドル上限を超えないことを示す。対象は src/llm/vercel_budget.py の reserve と tests/test_vercel_budget.py の test_key_scope_is_atomic_and_rejects_stale_balance_or_another_key。料金上限の正確さ、無料区分の判定、外部での同時消費、DBロック、履歴の照合は証明対象外。
| [Muse本依頼の中断復旧](../engineering/agent-harness-development.md#契約内経路とmuseの復旧) | MuseRecovery の dispatchRequiresPin、noReplay、interruptedPinCanSend | muse_remote_execution.py の send_pinned_turn、MuseExecutor._run | test_muse_remote_execution.py の test_shutdown_resume_with_real_adapter_and_fake_muse | 同じ実行・初回依頼・履歴の照合結果を入力とし、送信前の永続化と直列化を仮定。外部通信と催促は対象外 |
## QUOTA-RECOVERY 利用枠の再確認

`FormalSpecs/QuotaRecovery.lean` の pendingUntilObserved、resetRequiresCheck、unrelatedRemainsAvailable は、確認時刻の到来だけで枯渇が解除されず、独立枠の利用可否を変えないことを扱う。枠IDの同定と回復証拠の取得は前提とし、実装は `src/jobs/quota_status.py` と `src/jobs/quota_probe.py`、対応試験は `tests/jobs/test_quota_probe.py` に置く。

## SHARED-RESOURCE 排他枠の引き渡し

`FormalSpecs/SharedResource.lean` は、共有台帳が順序を決めたスマホ等の排他枠を扱う。noHandoff と holdAcrossReconnects は、現占有の要求 ID と一致する終了確認がない限り、切断や再接続を繰り返しても占有者と待ち順を保持することを示す。noGrantWhileBlocked は切断中または一時停止中の新規割当を禁止する。confirmedHandoff と resumeAfterConfirmation は、終了確認後に接続と利用許可が揃えば先頭の要求だけが枠を得ることを示す。

対応実装は `src/services/shared_resources/` の `runtime.py` の release、`capacity.py` の availability、`__init__.py` の _schedule。対応試験は `tests/test_shared_resource_map.py` の test_phone_handoff_requires_positive_completion_even_after_reconnect と test_queue_mutations_are_authorized_and_apply_to_the_scheduler。要求 ID の一意性、操作の直列化、終了証拠と接続判定の正しさを仮定する。待ち順の変更、複数枠、外部操作の検出、終了確認がいつ得られるかは証明範囲外。

通常会話と明示的なVM操作の区別は同じモジュールの `dispatch` に対応する。`conversationAtCapacity` は設備の空きに依存しない独立会話の受入、`conversationNoReplay` は同じ会話の重複防止、`authExclusive` は認証更新中の新規貸出禁止、`equipmentStillBounded` は実際のVM操作の子枠上限を扱う。会話・認証先の識別と更新の予約順序は入力とする。実装との照合は `tests/test_muse_remote_execution.py` の並列送信と `tests/test_shared_resource_muse.py` の旧記録・認証更新試験で行う。

VMのサブ枠については、`capacity.py` の `evaluate` と `tests/test_shared_resource_vm_slots.py` に対応する。`allowanceBlocked` は利用枠停止時の占有維持、`parentIndependent` と `childBound` は親枠の不変性とサブ枠の上限、`noDoubleLoan` は同じ会話を二重に貸し出さない性質を示す。終了確認中を含む会話識別と利用枠観測を入力とし、外部サービスの観測精度は仮定する。

## Vellium の参加記録と私的履歴

`FormalSpecs/Vellium.lean` の replayStable、requiresRecordedPresence、reachable は記録済みの在席と履歴の閲覧条件を扱う。
対応する実装は `crates/core/src/vellium/attendance.rs` の was_present、project_for と character::project。
同ファイルの recorded_attendance_survives_departure_and_return、private_replay_is_bound_to_one_speaker_and_scope で照合する。
JSONの解釈、本人照合、参加以外の履歴の採否は判定済みの入力とする。

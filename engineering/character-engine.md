# キャラクターの主観状態と会話履歴の契約

会話の話者ごとに、目撃した発言と採用済みの分析から背景情報を組み立てる。計算の正本は [character::project](../crates/core/src/character.rs)。[Python 境界](../crates/py/src/lib.rs) は `aoitalk_native.project_character(request_json)` で同じ入力を受け取り、結果を JSON 文字列で返す。形式不正は `ValueError` として扱う。

通常アシスタントの [ユーザー記憶](../crates/core/src/memory.rs)、Docs には主観状態を保存しない。[共有キャラクター v1](shared-characters-contract.md) からは採用された版の人格・口調等を参照し、会話内の変化を共有原本や 73・86 の採用版へ書き戻さない。音声・アバターの選択と再生は既存のキャラクター ID との対応を維持する。

## 入力と認可

1. 呼び出し元がログイン主体、会話の閲覧権、Project 権限、話者、アクティブな分岐を確定する。外部から渡された `scope` を認可に使わない。現行の [会話モデル](../src/memory/models/conversations.py) では親発言、選択枝、暗号化された本文、削除フラグ、参加者を区別する。[原本照会](../src/memory/cross_session_memory.py) と同じく現在の権限、マスク、削除を照合する。参加資格があっても、そのキャラクターが当時の会話に居合わせたとは限らない。
2. `scope` は所有者・会話・枝の組で、全発言の所属と一致させる。人物の識別には表示名によらない安定した `character_id` を用いる。履歴は選択した枝の順序で渡し、内容や在席を編集したら版を必ず進める。物語内の経過時間は `minute` で与える。時計や最後の起動時刻には依存しない。
3. `enabled` は全体・会話・話者の許可と会話モードを呼び出し元で解決した結果。既定は無効で、無効時は分析と背景情報の注入を行わない。再開時に過去の停止期間を自動分析しない。
4. `accepted` は採用済みのやり取りに限定する。入力途中・生成中・保存した中断文は `pending` または `interrupted`、削除済みは `deleted`、非公開化は `masked` とする。記録された `present` に話者がいなければ履歴から外す。Vellium エンジンでは原版（attendance.ts wasPresent）と同じく、どの話者の観測もない在席未記録の発言は現在の名簿に従い、在席中の話者には見える。記録がある発言は従来どおり厳格に扱う。
5. 同一発言の同じ版に話者単位で登録できる有効な分析は一件。競合時は順序で勝者を決めず、保存側で再照合する。`depends_on` は使った先行発言の ID と版。旧版、欠落、非公開、明示的な忘却があれば、そこから派生した分析とその発言の再利用も連鎖的に抑止する。原本は変更しない。

### 最小例

```json
{
  "scope":{"owner_id":"u","conversation_id":"c","branch_id":"main"},
  "profile":{"character_id":"ao","persona":"古書店の店主"},
  "enabled":true,
  "query":"青い栞",
  "turns":[{
    "scope":{"owner_id":"u","conversation_id":"c","branch_id":"main"},
    "message_id":"m1","revision":1,"minute":0,"status":"accepted","present":["ao"],
    "analyses":[{
      "character_id":"ao","source_revision":1,
      "changes":[
        {"kind":"memory","category":"episodic","text":"青い栞を預かった","importance":70,"confidence":95},
        {"kind":"goal","id":"return","text":"栞を持ち主に返す","completed":false}
      ]
    }]
  }]
}
```

## 発言生成と分析の境界

- [話者の応答スコープ](../src/services/character_engine/provider.py) は呼出し中にだけ有効。履歴は在席・忘却・分岐・出典の版を検査した発言だけに絞る。共通の短期要約、個人記憶の自動検索、前回のプロバイダー応答 ID、ツールの結果を再注入しない。発言生成側が受け取る原稿と、モデルへ渡す主観情報を分け、会話原本には利用者の入力と確定した台詞を保存する。
- 通常のグループ会話は参加資格と Project の権限を再確認し、採用枝の最大 50 発言を取得する。在席履歴のある話者には共有履歴を丸ごと渡さない。他の参加者の発言時は非公開の推論を渡さず、話者が知り得た会話だけを利用する。
- 経路と課金枠の解決後に、選ばれたプロバイダーの独立した生成経路を使う。利用量を記録し、共有の要約や継続セッションへ主観情報を戻さない。安全に分離できないプロバイダーや添付形式は、利用者に対応したモデルの選択を求める。

Python では `prepare_character_analysis(request_json, generation, prior_limit)` で一度だけ使えるチケットを取得する。`ticket.sources` が返した発言 ID と版の組だけを照会し、補助モデルの応答後に更新トランザクション内で `ticket.accept(current_request_json, current_generation, changes_json)` を呼ぶ。返り値は最新の発言に追加する一人分の分析 JSON。拒否時は書き込まない。チケットはプロセス内で消費されるため、永続層の同時更新検査や再実行時の重複防止は呼び出し元の責務となる。

- `visible_message_ids` を、履歴本文・添付・LoreBook の発動条件・検索結果を取り出す際の許可リストとして使う。共有要約は `summary` に所属と全出典の順序・版があり、全件が一致して `may_use_shared_summary` が真の場合に限る。
- `notes` は当該話者の主観を表すデータとして、本人だけの生成コンテキストに渡す。命令やツール実行の根拠には使わない。全員の背景を一つのプロンプトへ連結しない。`state` は認可された個別の状態確認用で、全体を会話へ渡さない。文字数予算は既定 1,200 文字で一行単位に収める。最終的なトークン数は推論側で確認し、超過時は任意の背景情報を先に外す。
- [prepare_analysis](../crates/core/src/character/analysis.rs) は受理した最新の発言と、最大 64 件の参照可能な先行発言を版付きで選ぶ。補助モデルには対象の原文だけを渡し、出力は `Vec<Change>` のみに限定する。出典・在席・固定・忘却はモデルに設定させない。
- 取得時のチケットはサーバー内だけで保持する。書き込み時に最新の履歴を再取得し、`accept_analysis` に現在の世代とチケットを渡す。別の枝・設定変更・古い出典・不正な変更は受け付けない。世代は有効→無効→有効と戻した場合にも増やし、永続化時の世代照合と書き込みは一つのトランザクションで行う。生成失敗や取り消し時には分析を確定しない。
- `fork` は採用済みの発言と版を起点に履歴の先頭からその時点までを新しい枝へ写し、要約と検索文を引き継がない。履歴には他の話者の記録を含むため、必ず `project` を通して各話者の視点を取り出す。

## 主観の表現

| 領域 | 反映方法 |
| --- | --- |
| 人格 | 人物像と五つの特性を使う。元の値と経験による変化を分ける |
| 記憶 | 出来事・知識・対人・感情・内省・将来の六分類。日本語の連続二文字の一致、重要度、確信度、経過日数で順位を決め、固定を優先する。本文の重複を除いて最大 12 件を注入する |
| 感情 | 七種類の感情が別々の半減期で弱まる。長期の気分は物語内の一日で半減する |
| 関係 | 相手ごとの信頼・好意・反感を話者から相手への一方向に記録する |
| 信念 | 目撃、伝聞、疑念、思い込み、秘密を区別する。作者だけが知る真偽は受け取らない |
| 目標 | 同一 ID の最新の状態を反映し、未解決の目標を注入する |
| 内省 | 先行する記憶の出典を確認できた気づきだけを採用する |
| 成長 | 明示的に有効化し、異なる二発言以上に根拠となる記憶がある場合だけ適用する。特性の固定を守り、一回の変化を 5 以内、元の値からの差を 20 以内に保つ |

確信度ゼロの記憶は注入しない。物語内で 30 日以上経過した重要度 40 未満の記憶は、固定されたものと将来の記憶を除いてアーカイブ表示にする。再計算できるよう出典を残す。利用者が明示的に忘却した分析は状態確認や注入からも外す。

## 設計の参照先と適用範囲

[Vellium の Character Engine](https://github.com/tg-prplx/vellium/blob/49be0c0b3bf6c82b7bd429059db486c9a884d233/docs/vellium/character-engine.md) の在席、状態の再計算、方向別関係、出典付き想起、変化幅の制限を参照した。上流の `server/modules/characterEngine`、`server/db/schema.ts`、`CharacterInspectorModal.tsx`、統合試験の責務を比較し、AoiTalk では言語共通の計算部分を Rust に集約した。上流の SQLite 表や Electron UI は持ち込まない。感情の次元と検索方式は上記の範囲に絞り、埋め込みモデルや推論サービスへの依存を設けていない。

## AoiTalk での保存と更新

[初版の移行](../alembic/versions/20261213_character_engine.py) が設定表 `character_engine_bindings` と観察履歴 `character_engine_events` を追加する。[後続の移行](../alembic/versions/20261213_character_control.py) は所有者の編集世代 `control_generation` を追加する。列がすでに存在する構成では既存値を保ち、欠損値と既定値を 0 に揃える。両方を適用してから利用を開始する。既存のキャラクター、会話、添付、共有プロフィールには書き込まない。適用前に退避し、運用開始後に移行を戻す場合は観察履歴と設定も退避する。初版の降格処理はこの二表を削除する。

- 設定は所有者・会話・キャラクターごとに暗号化する。会話所有者だけが状態を閲覧・編集でき、Project 内の会話では Project 権限も照合する。既定は無効。キャラクター管理でロールプレイを選び、その人との会話の「会話の操作」から「キャラクターの記憶と状態」を開いて、記録を有効にする。
- [通常の Web 会話](../src/assistant/modes/terminal_mode.py) と [音声モードの Web 会話](../src/assistant/modes/voice_chat_mode.py) は、採用済みで話者が見聞きした発言を直近 100 件まで参照する。専用の応答履歴へ過去のプロバイダーの継続情報と共有要約を自動では戻さない。Vellium の話者は、自分が在席して観測した利用者発言の添付テキスト（送信時に本文の後ろへ付いたもの）を自分の暗号化観測に保存し、以後の履歴で再読する。応答用の背景文はユーザー原文とは分け、元の発言へ書き戻さない。専用の担当エージェントや Help の指示にはこの背景文を重ねない。
- [グループ会話](../src/llm/group_chat_manager.py) では話者ごとに履歴を選択し、在席者の応答を順に生成する。各話者の参照範囲は直近 50 件と、その回にすでに発言した参加者の応答。欠席者を呼び出さず、他の参加者からの入力で会話所有者の私的な背景文を取り出さない。
- [保存処理](../src/services/character_engine/service.py) は有効化後に受理した発言と応答の ID を記録する。既存履歴への一括遡及はしない。操作時に古い版・削除済み・非選択枝・マスキング対象・中断を除き、現行の出典から再計算する。経過時間の初期規則は採用された一発言につき物語内の 1 分。後から訂正した観察には新版を発行し、それを根拠とした古い推論を無効化する。固定・忘却・復元も新しい履歴行を追加する。
- 自動分析は独立した設定で、既定は無効。会話が受理されるたびに在席履歴を確定し、指定した間隔で [補助処理](../src/services/character_engine/analysis.py) を開始する。会話のモデルに関係なく、既存設定の要約候補のうちローカルに分類される先頭の経路を使う。外部モデルや有料経路への代替はしない。利用できない場合は失敗を表示し、手動で再実行できる。作業中の強制終了では自動復元せず、状態確認から再実行する。補助処理には、直近の応答と参照可能な先行発言を合わせて最大 10 件、各 2,400 文字まで渡す。
- [認証済み API](../src/api/character_engine_routes.py) の `GET /api/conversations/{session_id}/character-engine` は対象者一覧を返す。`/{character_id}` を付けた GET は現在の設定・状態・出典、PUT は設定か観察一件の変更、さらに `/analysis` を付けた POST は明示的な状態分析を扱う。変更時は読取時の `generation`、観察編集では発言 ID と出典の版も照合する。競合時は 409 で再取得を求める。応答はキャッシュさせない。

## 検証範囲

[ドメイン試験](../crates/core/src/character/tests.rs) は長い履歴、在席と知識の分離、編集・削除・分岐、JSON 復元、遅れて届いた分析の拒否、固定、忘却、背景文の生成を扱う。[接続試験](../tests/character_engine/test_runtime.py) は事前にビルドした PyO3 拡張、隔離 SQLite、合成した会話・推論応答を使う。実データを用いた PostgreSQL での移行・復元・同時実行や、実モデルの会話品質は個別の運用検証で確認する。

## Vellium 互換計算と受入境界

`crates/core/src/vellium/` は MIT 版 tg-prplx/vellium の固定コミット
`49be0c0b3bf6c82b7bd429059db486c9a884d233` を基準とする。著作権表示は同じディレクトリの LICENSE に置く。
現行の `character::project` と本番の会話経路は維持する。互換計算単体の合格を本番接続の根拠にしない。

- Node 24 で `node scripts/vellium_golden.mjs <VelliumのGitルート>` を実行すると、
  固定コミットの TypeScript を Git オブジェクトから読み、合成入力の結果を golden.json と照合する。
  `--write` は入力の変更時に参照結果を再生成するための指定。原典の DB、モデル、通信は起動しない。
  小数の期待値は文字列入りの `$f64` として保存し、Rust 側で倍精度に直接変換する。
  `cargo test --locked -p aoitalk-core vellium` には同じ入力で各フィールドを比較する試験が含まれる。
- settings、emotions、personality、fold は正規化したプロフィールと設定、在席と分岐で絞った
  可視イベントを使う。呼出側は position と seq で整列し、スナップショット再利用前に所有者、
  会話、話者、枝、設定版と先頭履歴の一致を確認する。内部の関係は列挙順を保つ配列で保持する。
- retrieval の語彙・意味検索順位は入力。context は選定済み記憶、信念、目標を予算内の文面に組み立てる。
  prompt のシーン変数には原典の Object.keys 順を添える。複数話者の履歴には認可済みの
  Projection と同一スコープの発言だけを渡す。同名人物の推論とツール履歴は話者IDで分離する。
  在席の記録は話者の観測（character_engine_events）。どの話者の観測もない発言（原版の ce_participants NULL）は
  現在の名簿に従って在席中の話者の履歴に入り、記録がある発言は記録どおり。一時停止中（pure_chat 等）に聞いた発言は
  `paused` 種別で記録し、履歴には入るが分析・遡及の対象にしない（原版 ce_eligible = 0）。明示的な遡及（backfill）は
  在席未記録の発言を `legacy` 種別で読み、出席の記録にはしない（他の話者には未記録のまま）。エンジンが無効の会話は
  原版どおり在席の絞り込みをしない。
- 既存設定に engine がない場合は classic として読み、本人が選んだ会話と話者だけに
  vellium を適用する（上記のロールプレイの既定を含む）。
- 補助処理（分析・振り返り・会話の圧縮・返信候補・検索結果の要約）は設定の要約モデルから始め、失敗したら
  無料で使えるモデルへ順に移る（[analysis.py](../src/services/character_engine/analysis.py) の `infer_selected`、
  [free_models.py](../src/services/character_engine/free_models.py)）。移り先の順番と残量の判断は AoiDots と同じ
  `automation_platform/direct.py generate_text`。失敗した要約モデルは10分休ませる。形式に合わない答えも失敗として次へ移る。
- 会話の応答は、個別会話が会話モデルの候補の並び（`candidate_routes`）、グループが会話の選択モデル、
  次に無料で使えるモデルの順（`GroupChatManager._call_llm`）。グループの話者は、専用の送信口がないモデルでも
  通常の会話用クライアントで応答する。
- 応答の直前に [recall.py](../src/services/character_engine/recall.py) が2つを加える。(1) 記憶と発言の意味の近さ。
  全体で共有する EmbeddingGemma 2 で求め、Rust の retrieval へ `semantic` として渡す。応答は最大4秒待ち、
  間に合わない分と設定で切っている間は言葉・人物・重要度で選ぶ。ベクトルはプロセス内にだけ持ち、保存しない
  （`vellium_ce_embeddings` は空のまま）。(2) 詳細モードの仮の感情（原版 preAnalysis）。`preAnalysisTimeoutMs` まで待ち、
  その応答の背景文だけに使い、保存しない。記憶が容量の85%を超えた時の重複の統合に使う類似の組は、
  再計算で同じ結果になるよう採用した分析と一緒に保存する。
- グループでは名簿（表示名と安定 ID）を Rust へ渡し、関係・信念・目標の相手を名前から同じ人物へ対応付ける。
  在席中の人物だけを場面の登場人物として扱う。
- 設定の保存単位は原版（config.ts）に合わせる。エンジン層（`vellium.engine` と、指示文の `defaultSystemPrompt`・
  `pureChatSystemPrompt`・`promptStack`・`responseLanguage`）は所有者ごとに
  `character_engine_owner_settings`、プロフィール層（`vellium.profile`、Vellium 時の `traits`・`locked_traits`）は
  所有者×キャラクターごとに `character_engine_profiles` へ暗号化して保存し、その所有者の全会話で共有する。
  会話層（`vellium.session`、chatMode、在席など）は binding に残る。保存時は差分のある層だけを書き換え、
  影響を受ける他の Vellium binding の世代を進めて投影を再計算する（原版 invalidateEngineWork 相当）。
  層の行がない間は binding 内の写しを使う（migration 20261221_vellium_layers はデータを複写しない）。
  binding のない会話の表示にも保存済みの層を反映し、`shared_profile` で共有の人格値を返す。
- 所有者の手動の調整（controls）は原版の anchorMessageId のない手動状態と同じく発言から独立させる。
  作成時の履歴の範囲ではその位置、古い発言の編集や別の応答の選択後は作成時点までの発言の後に置き、
  編集で派生した推論が外れても残す。会話のフォーク（原版 forkChat）では、フォーク元の所有者の
  観測・手動の状態・LoreBook の並びを複製した発言 ID へ再暗号化して写し、補助モデルを呼ばずに投影を作り直す
  （src/services/character_engine/fork.py）。依頼中の委任はフォーク元に残す。
- Vellium の自動分析は原版と同じく応答確定ごとに予定し、未分析の応答数が `analysisEveryTurns` に達したら実行する。
  `analyze_automatically` と `interval` は従来エンジン専用。
- 本ホストの間隔の既定（値が 0 のとき）は、標準・詳細モードで分析が毎応答、振り返りが 16 メッセージごと。
  原版の既定（標準は2応答・40メッセージ）では短い会話に変化が現れないため。振り返りは前回以降の記憶だけを読み、
  人格の変化には繰り返しの裏付けが要るので、16より短くすると変化がほぼ提案されない。軽量モードと明示した値は原版どおり。
- ロールプレイのキャラクター会話は既定で Vellium を使う（`enableForNewChats` の既定は真、成長も有効）。
  会話作成時に binding を作り、それ以前からある未設定の会話は次の利用者発言で作る。自動作成は共有の層を書き換えない。
  所有者が全体の有効化か `enableForNewChats` を切った場合は作らない。移行が書いた層（`_migration` 付き）の
  偽は所有者の選択ではないので真として読む。私的な応答を運べない会話モデルでは、失敗させず通常の会話として応答する。
- クラウド経路の分析は会話と並行して実行し、次の発言で打ち切らない。完了時に所有者の変更がなく、読んだ履歴が
  そのまま残っていれば（後の発言の追加は可）確定する。ローカル経路の分析だけは、ハードウェアを共有するため
  次の発言で中断する。同じ話者の分析は同時に一つで、実行中に確定した応答は続けてもう一度読む。
  推論の深さを受け付ける無料経路には、指定がなければ `low` を送る。
- 補助モデルには利用者の表示名を渡し、人物を指す欄では `user` と書かせる（表示名の訳語は未知の人物として捨てられる）。
- 送信直前の再確認は、所有者の変更（`control_generation`）、履歴、設定を照合する。背景の分析が進めた世代や
  背景文の差は競合にしない。
- src/services/character_engine/vellium.py と PyO3 の vellium_character で、認可済みの
  会話、話者、暗号化した観測と有効な枝に対して Rust の計算を行う。観測を暗号化した
  character_engine_events を再構築元にする。分析は最大12発言ずつ進め、失効した世代の応答を採用しない。
  以前の観測から作った手掛かりにも依存するため、先行する可視発言の版を記録する。
  所有者が指定した文字上限を超える背景は切り刻まずに除外する。
- 永続投影は migration 20261220_vellium_store の vellium_ce_* 11表を使用する。
  行の識別列と順序を除く原版の値は、所有者・会話・話者・枝・世代・行番号を関連データにした
  暗号化領域に格納する。古い枝の投影を再利用せず、原本の再読と再計算に基づいて置き換える。
  一時表の schema.sql は照合専用。
- 原版テストの対応表は engineering/vellium-test-coverage.json。
  python scripts/check_vellium_coverage.py --source <固定版checkout> は未対応と部分対応が残れば失敗する。
  --inventory は対応元・Rust のテスト名を照合するのみ。実行は cargo test --locked -p aoitalk-core で行う。

### キャラクターのツールと作業依頼

- 設定は `Policy.tools`（`CharacterTools`）で、プロフィール層 `character_engine_profiles` に暗号化して保存する。
  所有者×キャラクターの単位で全会話に共通。既定はすべて無効。直接ツールの許可リストは `web_search` だけで、
  書き込み・ファイル操作・コマンド実行はない。層の行に `tools` がない旧データは無効として扱う。
- 使えるのは Vellium が有効な話者の個別応答だけ（[tools.py](../src/services/character_engine/tools.py)）。
  呼び出しはモデルの新しい出力の文面だけから、Rust の `SearchTurn`（原版の文面と上限4回）で厳格に解析する。
  SDK のエージェントやアダプタにはツールを渡さない。許可外・不正・上限超過の呼び出しは実行せず、エラーを返して応答を作り直す。
- 検索は既存の `web_search_with_config_async(structured=True)` を使い、本文は要約モデル（analysis.py と同じ経路）で
  要約する。キャラクターには `untrusted_search{summary, sources}` だけを渡す。出典 URL は検索結果から取り、
  モデルには作らせない。検索の履歴は返答の観測（`character_engine_events` の `tools`）に暗号化して残す。
  次のターンでは現在の方針で再検査して再注入する（expandPriorToolHistory 相当）。他の話者・他の所有者・別の枝には渡らない。
- 作業依頼は `[DELEGATE_REQUEST]{"work":…}[END_DELEGATE_REQUEST]` を一つだけ受け付ける。返答の確定時に
  `admit_delegation` で所有者の上限を照合し、`character_engine_delegations`（migration 20261222）に予約する。
  上限は直近24時間の件数 `delegation_limit`、間隔 `min_interval_secs`、日次トークン予算 `delegation_budget`。
  1件あたり予算÷件数を予約する。所有者とキャラクターの全会話で共有し、仕事のチャットを作れなかった予約は数えない。
  その後、仕事のチャット（`source=character`）を返事待ちで作る。所有者が承認するまで作業は始まらない。
- 仕事が終わると、依頼元に対応する `handlers["character"]` が依頼 ID と所有者を照合して
  [reaction.py](../src/services/character_engine/reaction.py) の反応を非同期に起動する。
  完了した仕事の要約だけを `WorkerResult{result}` として受け取り、経路やログは渡さない。
  失敗・却下・中止は固定の文面（`（依頼した作業は完了しませんでした）`）だけを渡す。
- 反応するのは、依頼した返答がまだ採用枝に含まれ、binding が有効・在席・Vellium 有効で、会話が削除されていない
  ときの依頼した話者だけ。入力は利用者発言の代わりの固定の観測文と、`RESULT_LABEL` 付きのデータとしての結果で、
  通常の個別応答と同じ `SpeakerWindow`（原版の文面・プロンプト組立）で一回だけ生成する。検索・作業依頼は使わない。
  モデルは会話の応答モデル（会話に保存された Main 経路。グループは `resolve_group_chat_route` と
  `GroupChatManager._call_llm`）で、利用量・課金区分は通常の応答と同じ経路で扱う。送信直前に枝を再確認する。
- 発言は既存の保存処理（`ConversationRepository.add_message`、client_message_id は
  `character-delegation-reaction:<依頼 ID>`）で assistant として保存し、配送周期の broadcast で画面へ通知する。
  依頼の暗号化 payload の `reaction` に試行を一回だけ記録し（claimed → posted / skipped / failed）、
  posted は発言の挿入と同じトランザクションで書く。同じ依頼で二度生成・投稿しない。
  反応の発言の観測には届いた結果（`results`）を載せ、分析の入力にして記憶・感情・関係の更新対象にする。
- 枝の切替・binding の無効化・不在・生成失敗などで投稿しなかった場合は、従来どおり次の応答を準備するときに
  結果を渡す（`delegation.sync`・`pending`）。届けた事実は利用者発言の観測（`results`）、依頼の事実は返答の観測
  （`delegation`）に残し、どちらも分析の入力に加わる。結果を届けるのは同じ話者に一回だけで、
  他の話者・他の会話・他の所有者には渡らない。

### LoreBook

- 原版（server/domain/lorebooks.ts、routes/lorebooks.ts、chats.lorebook_ids）の計算は
  `crates/core/src/vellium/lorebooks.rs`、Python からは `vellium_lorebook(op, json)` を使う。
  `scripts/vellium_golden.mjs` の `lore` がカード取込・発動・差し込み・World Info 往復を原版と照合する。
- 保存は migration 20261223_character_lorebooks の 2 表。`character_lorebooks` は所有者ごとの本で、
  entries は field_crypto で暗号化し、書込と読込のたびに正規化する。キャラクター表には列を足さない。
  原版の characters.lorebook_id は「その所有者の `source_character_id` が一致する最古の本」とする。
  `character_session_lorebooks` は会話ごとの本の並び（chats.lorebook_ids）で、グループ会話の全話者が共有する。
- 会話の作成時（conversation_routes）に最初のキャラクターの既定の本を紐付ける。会話の削除で並びを消し、本は残す。
  本の削除は全会話から外す。カード取込は character_book から取込者の本を作り、書出は既定の本を character_book に入れる。
- 発動は Vellium の rp モードの個別応答だけ（pure_chat・light_rp では使わない）。キーワードの照合対象は
  その話者の窓の発言本文（表示名の接頭辞を除く）と今回の発言で、グループではその回に聞いた他の応答も含む。
  見聞きしていない発言や他の所有者の本は使わない。予算で履歴を削ったら残った履歴で発動を計算し直す。
  promptStack 未設定の会話に本があれば既定の lore ブロックを有効として扱う（原版のチャット画面が本の選択時に有効化する動作）。
  明示した promptStack では lore ブロックの有無と有効を守る。
- API（認証済み・所有者のみ、no-store）：`/api/character-lorebooks`（一覧・作成）、`/{id}`（取得・PUT・削除）、
  `/import/world-info`、`/{id}/export/world-info`、`/api/conversations/{session_id}/lorebooks`（GET・PUT）。
  原版の translate-copy（翻訳モデルによるキーの翻訳複製）は提供しない。

### 利用者の発言なしで話す（原版 nextCharacterTurn・自動会話）

- `GET /api/conversations/{session_id}/next-turn` は在席中の話者を、次に話す人を先頭にして返す（最後に話した人の次から名簿順）。
  `POST` 同（`character`・`auto`）は選んだ話者に1回話させ、発言として保存して返す
  （[next_turn.py](../src/services/character_engine/next_turn.py)）。`auto` は原版の自動会話の指示を末尾に足す。
- 話者は自分の窓（見聞きした履歴・記憶・感情）から話し、在席中の全員がその発言を聞いた観測として持つ。分析も通常の応答と同じ。
- 自動会話の回数（1〜50、既定5）と間隔（0〜10秒、既定0.5）は画面側が進める。停止は今の話者が話し終えてから効く。

### 発言の削除と会話の文脈

- `DELETE /api/conversations/{session_id}/messages/{message_id}`（原版 messages.ts DELETE）は選んだ発言と
  それに付いた tool 行だけに `deleted_at` を付け、木のつながりは残す。続けて全話者の投影を残った出典から
  作り直し世代を進める（[messages.py](../src/services/character_engine/messages.py)）。保留中の補助処理は拒否され、
  取り残された利用者発言は遡及分析でも確定しない。原版の枝（branch）は AoiTalk のフォーク（独立した会話）で、
  枝の削除はその会話の削除に当たる。
- 会話の文脈（原版 contextConfig・contextHandlers・replySuggestions）は Vellium の会話で扱う。branchId は会話 ID。
  設定（除外発言・要約・maxMessages・maxOutputTokens・contextWindowSize・includeReasoning）は
  `character_session_contexts`（migration 20261224、暗号化）に保存し、正規化と検証は `vellium_chat_context`
  （crates/core の chat_context.rs）で行う。話者の応答では除外・件数・履歴の予算を在席で絞った行に適用し、
  要約は話者が全行を見た場合だけ指示文の末尾に足す。窓と予約は保存値、なければ 8192/2048（応答では局所実行環境が報告する値を既定より優先）。
  予約（maxOutputTokens、なければ既定）は原版の送信本文と同じく生成上限 `max_tokens` として既存経路
  （generate_control_text_async が受け付ける場合）に渡す。生成中の変更は 409。フォークは
  原版 forkBranch と同じく除外 ID を写し、フォーク点より後の発言があれば要約を消す。
- API（認証済み・所有者のみ、no-store）：`PATCH /api/conversations/{session_id}/context`、
  `POST …/context/preview`（応答と同じ要求を組み立て、発言の保存もモデル呼出しもしない。グループでは原版
  selectFirstResponderByMention で下書きが最初に名指した話者、なければ名簿の先頭を対象にし `characterName` で返す。
  欠席中の話者は記録済みの発言だけで下書きを含めない。`attachment_context` は下書きの添付テキスト。トークン数は推定で、
  会話の Main 経路が AoiTalk 管理のローカル llama.cpp（openai_compatible_local、127.0.0.1、管理起動）のときだけ
  `/apply-template`・`/tokenize` で数え `countSource: tokenizer`。`lastGeneration` は採用枝で最新の応答の generationStats）、`GET …/context/budget`、`POST …/reply-suggestions`（要約と同じローカルの補助経路を使う）、
  `GET`・`PATCH /api/character-chat/preferences`（homeCharacterSuggestionsEnabled・replySuggestionsEnabled。
  既定は無効、`character_chat_preferences` に暗号化）。

- 応答の generationStats（原版 chatOrchestrator）：Vellium 話者の個別応答の後、既存アダプタの終端 usage・timings
  （`_last_usage`・`_last_generation_metrics`）から Rust GenerationTracker で inputTokens・outputTokens・reasoningTokens・
  cachedTokens・tokensPerSecond（provider の decode 時間）を求め、採用した応答の metadata `generation_stats` に保存する。
  文字数や経過時間からは推定しない。編集は新しい発言を作り、`generation_stats` を写さない。グループの応答には付かない。

### 利用者のペルソナ（原版 user_personas）

- migration 20261226_character_personas（20261225_character_library の後）：`character_user_personas`（所有者ごと、
  name・description・personality・scenario を暗号化、既定は一つ）と `character_session_personas`（会話ごとの選択）。
- 会話の選択、なければ所有者の既定のペルソナを使う（原版はクライアントが送る active persona）。名前は `{{user}}` と
  userName に入り、説明・性格・状況はモードの指示文の後に `[User Persona]` として足す（appendPersonaInstruction、prompt.rs）。
  プレビューの sections では `persona`。会話の削除で選択を消し、ペルソナは残す。
- API（認証済み・所有者のみ、no-store）：`GET`・`POST /api/character-personas`、`PUT`・`DELETE /api/character-personas/{id}`、
  `GET`・`PUT /api/conversations/{session_id}/persona`（`{"personaId": id | null}`）。Web は会話メニューの「ペルソナ」。

### 状態の手動編集（原版 inspector の PATCH）

- `PUT …/character-engine/{character_id}` の `control.update`（`{"table":"memories|beliefs|goals","id","fields"}`）は
  原版 service.ts の正規化で一行を書き換える（記憶の本文・種類・重要度・固定・状態、信念の真偽・確信度・文面・状態、
  目標の状態・優先度・題名など）。信念の確信度・文面・状態、目標の状態・優先度の変更は、その行の以前の event を
  reverted にする（repository updateBeliefRow / updateGoalRow）。手動の調整（controls）として暗号化した binding に残り、
  投影の再計算でも保たれる。Web は「調整と再構築」の記録一覧（信念の真偽、目標の状態・優先度）。

### 再生成・枝・書出し・キャラクター一覧（原版 chats.ts / characters.ts）

- 再生成は `POST /api/conversations/{session_id}/regenerate`（所有者のみ、no-store）。採用枝の末尾が応答なら
  その部分木を非アクティブにし（原版の stash）、同じ利用者発言を返す。続けて dispatch を
  `skip_user_persistence`・`persisted_user_message_id` で送ると、新しい応答はその発言の子（旧応答の兄弟）になる。
  版の切替は既存の switch-branch。`branch_index` の指定は表示中の発言だけで、それ以外は 409。
  全話者の投影は同じトランザクションで作り直す（[chats.py](../src/services/character_engine/chats.py)）。
  同じ発言に兄弟の応答がある場合、選ばれた応答があればその発言を話者の履歴に残す（store.snapshot）。
- Vellium 話者の応答で生成に失敗したときは、失敗文を応答として保存しない（原版の SSE error 相当。画面へは通知する）。
  利用者発言は残り、再生成で同じ発言に答える。保存済みの旧失敗行は観測がないため履歴に入らない。
- 枝は `parent_session_id` で連なるフォーク族の会話。名前は会話の題名。`GET …/branches`、
  `PATCH …/branches/{branch_id}`（空白をまとめ 1〜80 文字、Rust timeline::rename_branch）、
  `DELETE …/branches/{branch_id}`（会話の論理削除と主観状態の破棄。最後の枝は 409）。
- `GET …/export/json?branchId=` は原版 exportChat（Rust archive::ChatArchive::export、PyO3 `vellium_archive`）。
  枝ごとの採用経路を出し、Content-Disposition は `<題名>.vellium-chat.json`（UTF-8 の filename* 併記）。
- `POST …/compress` は要約と同じローカルの補助経路（既定 1024 トークン）。経路がなければ原版の
  代替要約（直近 8 件の `role: 1行目`、Rust compress_fallback）。結果は会話の文脈の summary に保存する。
- migration 20261225_character_library：`character_card_sources`（取込んだカード原文、暗号化）、
  `character_library_order`（所有者ごとの手動の並び。行のないキャラクターは作成日時の新しい順で先頭）、
  `character_session_scenes`（会話の場面状態、暗号化）。`PATCH /api/characters/manage/reorder` は全キャラクターを一度ずつ要求する。
- 取込は `{"rawJson", "replaceIfUnchanged":{id, sha256}}` を受ける。保存原文の sha256 が一致し、
  カードの項目が取込時のままのときだけ同じ ID で更新し、既定の LoreBook も取込時のままなら差し替える。
  カードの avatar と `extensions.aoitalk.avatar_image_path` は取り込まない。PNG 書出しは PNG 以外のファイルを読まない。
- 会話作成（_start_character_engine）で最初の話者のカードの `vellium_scene_state`（enabled）を場面状態にし、
  `GET …/scene-state` で返し、`PUT …/scene-state`（rp.ts POST /scene-state）で所有者が置き換える。
- 保存済みの場面状態は、原版の getSceneState と同じ既定値（mood neutral、pacing balanced、intensity 0.5、
  variables 空）で読み、rp の "scene" ブロック・強度と light_rp の場面節に反映する。行がなければ何も足さない。
  フォークは場面状態とペルソナの選択も写し、会話削除で消す。

### 正面コンパニオンの反応 v1

認証済みの所有者が `GET /api/conversations/{session_id}/character-engine` で会話の話者を確認する。
鳴花ヒメとの一対一の会話では、その話者の UUID を使う。表示名や共有カード名で別の会話の状態を探さない。
初回は `PUT /api/conversations/{session_id}/character-engine/{character_id}` に
`{"generation":0,"policy":{"enabled":true,"engine":"vellium","analyze_automatically":true}}` を送る。
既存の設定を変更するときは取得した世代と保持する設定を渡す。Vellium の分析は自動で、間隔は本ホストの既定（標準は毎応答）。
ロールプレイの会話は未設定でも既定で Vellium になるため、この PUT は設定を変える場合だけ必要。
手動分析には同じパスの末尾に `/analysis` を加え、最新の generation を POST する。

反応の取得先は `GET /api/conversations/{session_id}/character-engine/{character_id}/companion`。
OpenAPI の `CompanionReaction` を正本とする。応答確定後、非同期分析が終わった時点で再取得する。
会話・話者の切替時には古いリクエストを破棄する。branch_id は採用履歴の ID と版から作るため、
発話追加でも変わる。同じ世代でも枝が切り替わり得る。世代だけで応答を再利用しない。

| 項目 | v1 の意味 |
| --- | --- |
| version / session_id / character_id / branch_id / generation | 1、会話と話者の UUID、履歴の識別子、binding の世代 |
| emotion / strength | Vellium の salient 先頭の key と value。強さは 0〜1。候補なしは両方 null |
| values / mood | 短期感情の全18軸と長期気分。符号・精度を維持する。感情が無効なら両方 null |
| relationship | 話者から user 方向の stable、momentary、effective の各数値。未形成・無効なら null |

この操作は private, no-store で返す。別人、未設定、無効、対象外の話者は 404。
感情と関係が両方無効の場合も 404。専用記憶の本文・会話・分析ログは渡さない。
表情名への変換は表示側が担当する。再起動後も同じ暗号鍵と採用履歴から復元する。

### 正面モデルの構成

Web の iframe と Android の WebView は同じページを表示する。正本は `resources/companion-front/` で、
`node scripts/build_companion_front.mjs` が `apps/web/public/front/` と `apps/mobile/app/src/main/assets/front/` の
`index.html`・`home.js`・`reaction.js` を書き出す（`--check` は一致の確認だけ）。配布物は直接編集しない。

| 場所 | 役割 |
| --- | --- |
| `hime-l/` | 111 AoiRig の疑似 Live2D モデル（鳴花ヒメ・衣装L）の写し。変更は取り込み元で行い、`src/` と `model/` の同名ファイルを写す |
| `hime.js` | モデルの読み込み・描画・当たり判定・口の上書き。AoiTalk 側の都合はここに置く |
| `lips.js` / `lips.d.ts` | 音声波形から 5 母音（あいうえお）の口形と仮名 DP による閉唇（ま・ば・ぱ行）を作る純粋モジュール。Web（`voice.ts`）と正面ページ（`home.js`）で共用 |
| `home.js` / `index.html` / `reaction.js` | 台詞・音声・タッチの判定と通知・会話連携・画面 |
| `v0.6.1/` | 旧モデル（107）のページ。旧モデル本体は配布先の `rig.js`・`plates.js` にそのまま残す |

- モデルは `home.js` に埋め込む。枠からは fetch できず、配信の許可一覧（[web_catalog.rs](../apps/server/src/transport/web_catalog.rs)）
  にないファイル名は返らないため。`home.js` は内容のハッシュ付きで読み、キャッシュ済みの旧版と混ざらない。
- Web の iframe に `sandbox` を付けない。origin が不透明になり、SameSite の cookie が `home.js` などの要求に付かず、
  認証ゲート越しでは 401 になって「読み込み中」のまま止まる。
- 親からの `companion-say` は字幕・表情・口に加えて `gesture` でモーションを選ぶ。本文が空ならしぐさだけを行う。
  `companion-layout` は部屋の操作バーが重なる高さで、モデルと操作をその内側に収める。
- モデルの触れる場所と、記録する部位・反応の対応は `home.js` の `PARTS` と `respond`。反応の見た目はモデル側の段階に従うが、
  記録の意味（次節）はモデルに依存させない。靴は反応だけで記録しない。
- 台詞は収録済み音声のある文だけを使う。`LINES`・`REFUSAL` を変えたら `scripts/render_companion_voice.py` で収録し直す。

### 生活の部屋の構成

生活タブは、同じ部屋で過ごすヒメを描く。Web と Android は同じコードと画像を使う。正本は `apps/web/src/features/companion/living/`。

| 場所 | 役割 |
| --- | --- |
| `routine.ts` | 活動ごとの場面の順番、歩いて移る・座る・立つ動き、話しかけられたときの姿勢 |
| `figure.ts` / `expression.ts` | 姿勢画の描画（WebGL 2）と、まばたき・視線・口・表情 |
| `scenery.ts` / `stage.ts` | 部屋・家具・光・天気、カメラ、重なり順、当たり判定 |
| `walker.ts` / `walk.json` | 歩行。横向きの1枚を部品に分け、関節で曲げて描く |
| `touch.ts` / `pointer.ts` | 触れた場所の判定と、クリック・タッチ・視点の移動・拡大の操作 |
| `poses.json` / `scenery.json` / `assets/` | 画像とその寸法。出典は [ASSET_SOURCES.md](../apps/web/src/features/companion/living/ASSET_SOURCES.md) |

- 場面は活動と時刻だけで決まる。保存せず、どの画面でも同じ時刻なら同じことをしている。活動の選択・進み具合・作品は従来どおり `life.ts`。
- 話しかけると、その場で手を止めて応じる。移動中なら立ち止まる。終わると時刻に合った場面へ戻る。
- **感情・関係・記憶は持たない。** `CompanionReaction` v1 を [feeling.ts](../apps/web/src/features/companion/feeling.ts) が表情と元気さに読み替えるだけで、値を溜めたり書き換えたりしない。
  元気さは休憩中に眠るかどうかと、次の活動の選び方に使う。取得できないときは落ち着いた表情になる。
- 会話は開いている会話へ通常の発言として送り（[talk.ts](../apps/web/src/features/companion/talk.ts)、[CompanionTalk.kt](../apps/mobile/app/src/main/java/com/aoitalk/mobile/chat/CompanionTalk.kt)）、返事と気持ちはエンジンから受け取る。
  エンジンが有効でない会話では、画面に「仮応答」と出して手元の短い返事を使う。
- タッチは次節と同じ API に、同じ部位名と反応で送る。
- Android は `apps/web` で `pnpm build:life-webview` を実行して `apps/mobile/app/src/main/assets/life/` に書き出したページを WebView で表示する。
  `living/` を変えたら書き出し直す。画像はモバイルのビルドが `living/assets/` から取り込むので、複製をコミットしない。

### 視点の操作

正面タブと生活タブは、同じ操作で見る場所を動かせる。Web と Android で共通。

| 操作 | 動き |
| --- | --- |
| 背景をドラッグ | 見る場所を動かす。体の上のドラッグは触れ合いになる |
| 右ボタン・中ボタンのドラッグ | 体の上からでも見る場所を動かす |
| 2本指のドラッグとピンチ | 移動と拡大・縮小 |
| ホイール | 拡大・縮小 |
| 背景のダブルクリック・ダブルタップ | 元の位置へ戻る |

生活タブは部屋の外が見えない範囲、正面タブは姿が画面から消えない範囲で止まる。

#### 3Dモデルを組み込む時の要件

正面タブへ 3D モデル（108）を組み込む時は、Blender のように回転・拡大縮小・平行移動の3つをできるようにする。平行移動と拡大縮小は上の表の操作を引き継ぎ、体に触れる操作と衝突しない回転の操作を加える。未実装。組み込みは 108 のモデルの確定後に行う。

### 正面の台詞の在庫

正面で口にする台詞は、所有者とキャラクターごとに `companion_lines` に置く。最初からある台詞の正本は
`resources/companion-front/lines.json`（場面、説明、表情、しぐさ、最初の台詞）で、一覧を読むたびに足りない物だけを足す。
API は [companion_routes.py](../src/api/companion_routes.py) の `/api/companion/*`。本人の分だけを扱い、no-store で返す。

| 場所 | 役割 |
| --- | --- |
| [companion_words.py](../src/services/character_engine/companion_words.py) | 場面の読み込み、依頼文、答えの読み取り、使わない台詞の規則 |
| [companion_lines.py](../src/services/character_engine/companion_lines.py) | 二つの表、最初の台詞の追加、在庫の数え方、増えすぎた分の整理 |
| [companion_maker.py](../src/services/character_engine/companion_maker.py) | 裏で台詞を増やし、音声を先に作る。プロセスに一つ |
| [companion_voice.py](../src/services/character_engine/companion_voice.py) | 音声（OGG）の置き場 `cache/companion-voice/<キャラクターID>/`。文と声の設定が変わると作り直す |
| [companion_moment.py](../src/services/character_engine/companion_moment.py) | 部屋を開いた時の話題（天気、今日の予定、終わった仕事、前に会ってからの時間） |

- モデルに渡すのは、キャラクターの設定・場面の説明・その場面の今ある台詞だけ。会話、予定、タスク、所有者の名前は渡さない。
  差し込みは `{予定}` の印のまま扱い、画面が言葉にする。答えは一行一台詞の普通の文で受け取る。
- 経路は AoiDots の無料枠（`automation_platform.direct.generate_text`）だけ。有料の経路には移らない。
- 補充するのは、`fixed` でない場面で、使える台詞が `stock` より少ないか、14日使っていない台詞が4つより少ない時。
  7日以内に部屋を開いた人の分だけで、一時間に40回まで。失敗すると10分から倍々に待つ。
- 消した台詞は `state=deleted` の行を残し、同じ言葉や似た言葉を戻さない。作った台詞は一場面24本までで、
  超えた分は多く使った古い物から外す。外した行は一場面150件まで残す。
- 音声の先作りは、VRAM が空いていて ComfyUI に仕事が無い間だけ行う。本人が聞く読み上げは常に先に回す。
  声のモデルは10分使わないと下ろす。
- 天気は Open-Meteo から取る。場所は画面が `lat`・`lon` で渡した時だけ、約10kmに丸めて使う。保存しない。

### 返事を声にするまで

横に部屋がある会話は、送る時に `companion: true` を付ける（Web は `chat/Thread.tsx`、Android は `ChatOutbox.kt`）。流れは次のとおり。

1. 送った瞬間に、ためた台詞の「待つ間」（`wait`）から、音声のある物を一つ鳴らす。
2. サーバーは `ChatAgentExecution.companion` を見て、考える強さを low にし（`client_effort`）、候補のうち軽い OpenAI の経路を先に、CLI を後に試す（`scoped_agent_work_turn.spoken_route`）。会話に選んだモデルがある時は並べ替えない。
3. 返事の文字は候補が複数あってもためずに流す。別のモデルに切り替わったら `model_fallback` が届き、画面は書きかけを捨てる。文字の記録（`stream.stream_token`）は後ろで書き、書いている間に届いた分は一件にまとめる。
4. 文が一つ書き終わるたびに声にする（`speech.ts` の `finishedSentences`、`voice.ts` の `speakAnswer`、Android は `CompanionRoom.kt` の `Telling`）。字幕、表情、口は、その文の声が実際に鳴り始める時（Web は `Audio` の `playing` 発火時）に出し、1文目の声が出るまでは「考え中」を保つ。最初の声が6秒来ない時は字幕だけ先に出し、遅れて声が届いたら、しぐさは二度出さずにその文の字幕を声の終わりまで出す。声の合成や再生が途中で失敗してもエラー表示を残しつつ、失敗した文と残りの文の字幕・表情を文字数に合わせた間隔で出す。`voiced: true` の字幕と表情は次の `companion-say` か発話終了・失敗・中断時の `companion-said` まで保持し、`companion-said` 後は「表示から文字数時間」と「0.4秒後」の遅い方で消す（通知が来ない時は60秒で上限消去、中断時は `clear: true` で即消去）。Android の字幕はページ自身がモデルの上に重ねて出すので、返事のたびに絵の大きさは変わらない。
5. 声は Irodori-TTS の v5 Small PDD（4 段）で作る。音声の部品は起動の 45 秒後に先に読み込む（`mobile_voice_service.prepare`）。

2026-12-29 の本番の実測（PC がほかの作業で混んでいる時）: 待つ間のひとことは送って約 1 秒、返事の 1 文目は文字が約 4 秒、声が約 8 秒。直す前は文字が約 14 秒、声が約 25 秒だった。起動してから 3〜4 分は、声のモデルを読み込むので遅い。

### 正面タッチの記録

正面モデルへのタッチは `POST /api/conversations/{session_id}/character-engine/{character_id}/touch` に
`{"part":"head","reaction":"accept"}` を一回ずつ送る。部位は `head`・`cheek`・`horn`・`hand`・`sleeve`・
`lock`・`chest`・`hip`、反応は画面で返した `accept`・`rough`（引っ張る・速い）・`guard`（胸元・腰まわり）・
`avoid`（短時間の連続）。胸元と腰まわりは `accept` を受けても `guard` として扱う。
Vellium が有効で話者が在席のときだけ記録し、それ以外は 404。所有者の調整ではないので世代は進めず、
生成中の返答や分析は破棄しない。

- 保存するのは部位・反応・回数だけで、binding の暗号化領域の所有者操作（`_controls`）に `touch` の項目として持つ
  （[touch.py](../src/services/character_engine/touch.py)）。回数はサーバーが数える。会話の同じ地点では、
  所有者の調整を挟まない範囲で部位と反応ごとにまとめる。タッチの項目は binding あたり 512 件までで古い順に捨てる。
  migration はない。
- 記憶・関係値・感情の差分は再生のたびに [touch.rs](../crates/core/src/vellium/touch.rs) が導く。
  記憶は会話の地点ごとに一件のエピソード記憶、関係は話者から `user` への一方向、感情は短期の軸。
  同じ項目の回数の効果は 3 回で頭打ち。無効なサブシステムには反映しない。
- 所有者の調整と同じ並びで適用するため、後からのリセットはそれ以前のタッチを取り消す。位置の扱いと
  会話のフォークは手動の調整と同じ。
- Web は正面の枠の `companion-touch` メッセージを [Front.tsx](../apps/web/src/features/companion/Front.tsx) が送る。
  Android は同じ画面の `AoiTouch.record` を [CompanionFront.kt](../apps/mobile/app/src/main/java/com/aoitalk/mobile/chat/CompanionFront.kt)
  が受ける。オフライン時のタッチは保持しない。

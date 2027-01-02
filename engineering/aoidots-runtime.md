# AoiDots の会話と仕事の実行

個人版で AoiDots を使う時、本人が話しかける窓口はその会話の中で作業する。本人が頼んだ時、長い仕事、並べたい仕事だけ、依頼ごとに [仕事のチャット](chat.md) を始める。カンバンは仕事のチャットを状態ごとに並べた表示である。

## 構成

| 部品 | 役割 |
| --- | --- |
| `src/services/terrarium/` | 通常の会話、窓口、仕事のチャットで KT の会話を開く。モデル中継と会話ごとの MCP を共有する |
| `src/services/aoidots_relay.py` | 送信ごとに利用枠を予約・精算し、プライバシー設定を適用する。提供元の鍵は中継が持つ |
| `src/services/aoidots_chat.py` / `aoidots_desk.py` | 普段の会話と AoiDots との会話のターン。ローカルのモデルを明示した会話はその経路で答える。途中でモデルが止まっても同じ会話セッションのまま次の候補へ自動で引き継ぎ（CLI・Gemini Web と実行基盤の間では `aoidots_handover.py` の短い記録を渡し、全候補が尽きた時だけ案内文を返す）、AoiDots との会話の実行中に届いた発言は `/input` で渡す（CLI・Gemini Web は止めて元の依頼と合わせてやり直し、まとめて答えた発言は `reply_to_client_message_ids` で返事済みにする）。起動時には直近2時間以内で未返答のAoiDots との会話の発言を1回だけ続きから再開する |
| `src/services/aoidots_files.py` | AoiDots との会話の添付。発言の本文の後ろに1件1行で名前と場所を残すので、どのモデルも仕事の担当も同じ文を読む。画像は、読めるモデルを先に並べて画像のまま渡し、読めないモデルが答える時だけ文章にした内容を添える。10万字を超える貼り付けは画面が .txt の添付にする |
| `src/services/aoidots_speed.py` | AoiDots との会話で試すモデルの順番を、1回あたりの時間で直す。直近24時間の新しい方から10回で比べる。CLIは1手あたりの時間で比べる。混み合いや使い切りで断ったモデルは、使えるようになる時刻まで一番後ろに回し、再起動しても忘れない |
| `src/services/aoidots_cli_desk.py` | Claude Code、Antigravity と Gemini Web が答える会話。CLI は会話ごとにセッションを1つ持ち続け、次の発言は同じセッションの続きになる。Gemini Web は毎回新しい会話で、それまでの会話を添える。ファイル・コマンド・Web は CLI 自身の道具、仕事のチャット・タスク・予定・Docs・過去の会話は AoiTalk の道具を MCP で渡す。CLI には、間に別のモデルが答えた分だけを次の発言に添える |
| `src/services/chats/desk_tool.py` | 窓口の道具 `chats`。本人の発言を会話から選び、原文、指した所、添付、本人の指名を引き継ぐ。窓口で計画を決めない |
| `src/services/chats/owner.py` | 本人の開始、発言、停止、再開。既存のタスクには `add_task`、新規の依頼には `add_new` を使う |
| `src/services/aoidots_kanban.py` | 仕事の状態を保存し、依頼元やタスクに結果を返す。固有の手順を持つアプリは `runners`、結果を受け取るアプリは `handlers` に接続する |
| `src/services/chats/store.py` / `rules.py` | 発言と配達を同時に保存する。宛先と次に動く担当を決め、変更を本人のすべての画面へ送る |
| `src/services/chats/engine.py` / `turns.py` | 担当の1回を開始し、入力の受領を照合し、結果の記録と反映を行う。再起動時も PostgreSQL の記録を使う |
| `src/services/chats/people.py` / `tools.py` | 参加、交代、休止、担当の道具 `chat`。作業の最後の返事も同じチャットの発言になる |
| `src/services/chats/window.py` | 外で開いた CLI の窓への配達と受領。窓が読みに来るのを待つ間も、ほかの担当は仕事を終えられる |
| `src/services/card_worktree.py` / `card_landing.py` | チャットの作業ツリーを用意し、責任者が `chat` の `land` で取り込む。`chat` を使えない責任者の[取り込み](chat.md)はエンジンが行う。再起動が要る変更の反映は `aoidots_update.py` が担う |
| `src/services/chats/made.py` / `diffs.py` | 作った物と版、差分、取り消しとやり直し |
| `src/services/chats/asks.py` / `today.py` / `day.py` | 本人への質問と回答、今日、日記 |

## 会話とカードの実行

[KohakuTerrarium](https://github.com/Kohaku-Lab/KohakuTerrarium) 3.0.5 を無変更で使う。新しい checkout ではルートで `pwsh -File apps/terrarium/setup.ps1` を実行する（uv、Python 3.13）。

仕事のチャットの「担当のグラフ」は、担当が実際に使う KT セッションを開く。Web と Android で同じ internal reference を使い、`GET /api/aoidots/chats/{chat_id}/graph` で担当を選び、同じ経路への POST でその回の構成を編集する。複数の担当がいるときはセッションを切り替える。KT 以外の窓や完了後に閉じたセッションから新しいグラフを作らない。

`Kanban.host(owner)` が `kt serve start` で常駐を確かめ、`run/web.json` のポートに接続する。担当の会話ごとに1セッションを使い、作業場所の変更は `working-dir`、停止したセッションの再開は保存名で行う。AoiTalk の終了時は接続だけ閉じる。
本人の停止は同じ会話の親子に `interrupt` を送り、残る `jobs` を `tasks/{job_id}/stop` で止める。仕事の担当は背景の結果待ちも含めて回が終わった時にも止め、窓口と通常会話の自然終了では残す。
シェルを離れたプログラムは KT と CLI 共通の `card_programs` が作業場所と担当の回で判定する。KT の常駐サーバーは待つ親に数えず、本人と共用の場所では `bash` が渡す `AOITALK_CARD_MEMBER` で区別する。

`chat_inputs.id` を `/input` の `event_id` にする。途中の発言も同じ。チャットの WebSocket で更新を知り、保存した履歴位置から発言・道具・使用量と受領番号を読む。再起動後も同じ実行・入力に戻る。中継が戻るまでの待機は KT の標準動作。背景のコマンドが返って次の回が始まることがあるので、`/sessions/open` の会話全体の `turn` が落ち着いてから先頭の担当の最後の答えを採る。

依頼文、学んだスキル、思い出した記録、貸す道具、取り込み、完了判定はカードの共通処理を通す。画像は途中入力も含めて KT の `/input` に本文と `image_url` で渡す。移行前の会話（`native_session` に `kt` がないもの）は記録を添えて新しく開く。

Codex は KT の組み込み `codex/<モデル>@reasoning=<強さ>` で ChatGPT の契約を直接使う。CLI のログインを読み、更新するのは KT。Codex は中継を通らないため、送信時に秘匿処理が必要な会話ではカードと同じく中継できる経路を選ぶ。AoiTalk は実行器名 `codex` のまま利用枠、同時数（2）、一時優先、実行統計を扱う。`processing_error.refusal.kind=limit` は `quota_exhausted` として記録し、`provider_quota_blocked=codex` と、分かれば `returns_at` または通知文の復旧時刻を `quota_reset_at` に残す。CLI 開発セッション（`source=cli_session`）の本人が開いた窓は CLI の会話を直接再開する。そこへ招いた API・pool・ローカルの担当は KT で動く。外で開いた窓は引き続き自分で未読を取りに来る。

親の経路が拒否されたら窓口は本人のモデル順、通常会話は会話の候補順、カードはカンバンの選出順で次を選ぶ。KT 内の交代は Codex と API の間も Codex 同士も、同じ担当の `/model` と `/go-on` で行う。依頼本文は再送しない。

### CHANGE 2027-01-01　KT の処理途中に合流した仕事の終端

- 先に始まった処理に `/input` が合流すると、保存位置より後に `processing_start` が無い。仕事の `Host.follow` は今回の `pending_id` の受領からも追跡する。通知の静まりや時刻を終端の証拠にしない。配達ロック内で保存名・runtime・入力・親と全体の turn・`processing_end` 後の履歴末尾を照合し、新しい処理・質問・履歴リセットを完了としない。
- `aoidots_external._record` が担当の回と実行をロックし、入力・所有者・カード・実行先を照合して結果、使用量、終端イベントを一緒に保存する。接続・保存失敗は同じ実行の照合待ち。保存後は `Engine._finish` と `_settlement` が既存の配達・発言・作業場所の精算を行う。確定した末尾に最終メッセージがなければ途中の表示を採用せず、`missing_reply` で保留する。
- 対応試験：`tests/test_chat_engine.py::test_kt_terminal_receipt`（合成KT、隔離PostgreSQL）。
- KT は補助担当（`explore` など）を背景に回すと親の回を `processing_end` で閉じ、結果が届くと次の回を始める。`Host.follow` は、最後の答えが無い回と、補助担当が動いている回では残ったジョブを止めず、同じ実行のまま待つ。残ったジョブを止めて精算するのは、最後の答えがあって `tool` のジョブだけが変化なく残る時と、回が失敗で閉じた時。対応試験：`tests/test_aoidots_external.py::test_a_turn_that_waits_for_its_sub_agent_goes_on`。

### 同じ会話での分担

各回の前にカードと同じ `aoidots_choice.choose` の作業担当（`work`、`part=True`）を難しさごとに選出する。点数・利用枠・優先順とローカル指定を引き継ぎ、KT で動く経路を順に使う。`group_status` の `models` に担当番号（窓口・通常会話では会話番号）の先頭12桁を渡すと、その担当用の `light`、`standard`、`hard` が見える。`group_add_node` の `llm` に選んだ名前を渡す。子の起動、連絡、同じチームでの MCP 共有は KT が行う。

再接続時は `link.json` から子ごとの難しさ、試したモデル、入力時点の履歴位置を復元する。子の履歴は個体ごとに読み、利用量を親の回に足し、返答と失敗を「担当 名前：モデル」の作業記録に残す。提供元に断られて止まった子は同じ難しさの次の経路へ、その子だけ `/model` と `/go-on` で切り替える。

### 窓口と通常の会話

`terrarium/desk.py` が会話ごとにセッションを開き、以後同じセッションに送る。キャラクターと会話の指示をシステムプロンプトに、今回の記録や仕事のルールを今回の発言と一緒に渡す。初回は PostgreSQL の直近のやりとりを添え、以後は別の経路が答えた分と後から届いた報告だけを補う。過去の発言を編集した時は現在の履歴から開き直す。

窓口は本人の発言 ID と経路、KT の会話名と履歴位置を送信前に `link.json` に記録する。再起動時はモデルを選び直す前にこの記録を照合する。送信済みなら KT の履歴から答えを受け取る。途中の発言にも保存した ID を使う。道具の実行中に発言が届くと KT がその実行を背景に回すことがある。最後の答えまで追い、使用量、途中の文章と道具の開始・終了を会話に返す。

確認したいことはモデルが返答の中で尋ねる。AoiTalk の外部サービス利用許可は引き続き「返事がいる」で扱う。仕事や画像・動画生成が後で終わると、AoiTalk が結果に配達用の ID を付けて元の会話へ直接届ける。

### KT の既定から変えるものと理由

- `KT_CONFIG_DIR=data/aoidots/terrarium` に設定、実行記録、ログをまとめ、利用者の KT と分ける。子プロセスの一時領域もその下に置く。
- 起動環境は AoiTalk の鍵を渡さず、本人の Git・SSH の場所とゴミ箱用のシェル設定を引き継ぐため、既存のコマンド環境を使う。
- 本人の Windows 環境で契約を使うため、起動時に KT の `login_consent` で `codex-cli` を一度許可する。疎通試験や既定モデルの変更は行わない。
- Codex の preset は、選んだ推論の強さと、Codex が契約に示す文脈長（`models_cache.json` の `context_window`）を重ねる。KT の既定は 100 万で、要約が 80 万まで始まらず、一手ごとに送り直す量が増え続けるため。
- 難しさごとに選ぶため子のプリセットを3種類用意し、指定のない子に `child_models.default` で standard を渡す。KT のプリセットは全会話で共有されるため名前の末尾に担当番号を付ける。
- Chat Completions と Responses に各1つの backend を置く。中継のアドレスと認証を `endpoint.json` に固定し、再起動後に `routes/` から同じ経路を引けるようにする。経路の拒否は HTTP 402 とし、中継の不通と区別する。
- 経路ごとの preset は用途ごとに送信時の利用枠とモデルを照合するため `model=RouteRelay.key` とし、選出した推論の強さ、判明している文脈長、画像入力の可否を伝える。
- 同じモデルでも利用者の枠を分けるため、preset の `extra_body.aoitalk_owner` を中継で照合して取り除く。提供元には渡さない。
- 窓口と通常の会話はカードと同じ `coder` のプロンプトに会話固有の指示を追加する。ファイル操作やコマンドも会話内で行う。設定と作業対象を分けるため、作業場所は `KT_CONFIG_DIR/work/<利用者>/<会話>` とする。
- 窓口はほぼ毎回 AoiTalk の道具を使うため `mcp_tool_listing: full` にする。名前と引数を最初から示し、`mcp_list` を一往復せず `mcp_call` で呼べる。
- 付属の `coder` に Web 閲覧用の `web_search` と `web_fetch`、その回に貸す道具用の MCP（会話別の Streamable HTTP）を加える。名前と作業場所は担当の会話と作業フォルダに合わせる。
- KT 3.0.5 の `explore` と `fork` が親から借りる道具をそろえるため、補助担当を使える `coder` に KT 標準の `tree` を加える。
- Git のない共有先を読むだけの担当は、書き込みやコマンド実行を許さないため、読み取り・Web・MCP に絞り、補助担当の起動も外す。

`tests/test_terrarium.py` は一時的な KT と模擬提供元で接続を試す。Codex の試験も模擬の codex 型 backend に送る。KT の仮想環境がない時はスキップする。

## 受付と結果の返し方

- 画面から始める時は、依頼の原文または既存タスクを指定する。二重押しや応答消失後の再送には同じ `client_message_id` を使う。
- 窓口の会話（`context.surface="aoidots"`）と仕事（`"chat"`）は別のセッションを使う。仕事の状態は `kanban_cards` が持ち、`chat_id` は仕事のチャット、`conversation_id` は依頼元の会話を指す。移行前の番号は `store.load` がまとめ先へ解決する。`folded_into` のある行は表示・実行しない。
- 開始日や期限が来たタスク、空いた時に頼むタスク、自動化（`execution_mode=card`）、CLI セッション、キャラクターからの委任、アバター制作、CrowdWorks は、依頼元と重複防止用の `key` を指定する。仕事が終わると `Kanban._tell` がタスク、元の会話、依頼元へ結果を戻す。
- 秘書、司書、学んだスキルの整理などは日記に記録する。会話を検索・要約する時は、仕事の発言を普段の会話に混ぜない。

## 担当と復旧

[モデル選出](aoidots_model_selection.md) は担当ごとに行う。1人で済む依頼はその人が責任者も兼ねる。分担する仕事とこの PC の中だけの仕事は AoiDots が責任者になる。KT の中では子に分担し、別契約の GPT dots は同じチャットに招く。最後の候補として GPT dots に全工程を任せる場合は分担しない。本人が名指しした担当の枠が切れたら回復を待つ。自動選択で別の種類の担当に替わる時は、受け持ち、未読、責任者の役割を引き継ぎ、元のセッションを渡さない。

同時数（`aoidots.kanban.max_concurrent`）は動いている担当の人数を数える。待機と休みは数えない。同じフォルダで書き込める担当は一度に1人。読み取り専用の担当は並行できる。作業ツリーは原則チャットに1つで、片付けた後の続きには同じパスを使う。

担当の回（`chat_turns`）、入力（`chat_inputs`）、配達（`chat_deliveries`）を確定してから外部に頼む。実行器の受領記録と入力番号を照合し、読んだと確認できるまでは未確認として扱う。停止は対象の回だけに効く。復旧、宛先、完了判定は [仕事のチャット](chat.md) を参照する。

## API

仕事の経路は `src/api/routes/chat_work_routes.py`、入出力は `src/api/schemas/chats.py` が定める。本人の全画面へ `store.publish` で変更を伝え、再接続時は画面が読み直す。

| 操作 | 用途 |
| --- | --- |
| `GET /api/aoidots/today` | 今日 |
| `GET` / `POST /api/aoidots/chats` | 一覧と開始 |
| `GET` / `PATCH /api/aoidots/chats/{chat_id}` | 詳細、題名、固定、優先度、既読 |
| `GET` / `POST /api/aoidots/chats/{chat_id}/messages` | 発言の取得と追加 |
| `POST /api/aoidots/chats/{chat_id}/stop`、`POST …/again` | 停止、再開 |
| `POST /api/aoidots/chats/{chat_id}/members`、`PATCH …/members/{member_id}` | 担当の追加と変更 |
| `GET /api/aoidots/chats/{chat_id}/did`、`POST …/decisions` | 作業記録の取得、決まったことの追加 |
| `GET /api/aoidots/asks`、`GET /api/aoidots/made`、`GET /api/aoidots/diary` | 返事がいるもの、作った物、日記 |

### 設定と外部連携

- `GET /api/aoidots/kanban` は同時に動く人数（`max_concurrent`）、全体の一時停止（`paused`）、変更権限（`can_update`）を返す。管理者は `PATCH` で人数と一時停止を変更できる。仕事の一覧は `GET /api/aoidots/chats` を使う。
- `GET` / `PATCH /api/aoidots/skills` は学んだスキルの一覧と学習設定、`PATCH` / `DELETE /api/aoidots/skills/{skill_id}` は1件の編集と削除を扱う。

## 記憶と手順書

会話に必要な記憶は `context_memories`、仕事から学んだスキルは `card_skills` から読む。`config/agent_skills/*.md` で `name:` と `runtime:` を持つ手順書（research-brief、review-spec、review-standards）は、窓口と通常の会話を初めて開く時に KT の `prompts/skills/<名前>/SKILL.md` に置く。`runtime:` が使う場面の説明になる。

CardSkill の自動学習（`aoidots.skills.learn`）は、司書の Project Docs・記憶や秘書のタスク整理と別に行う。案件のメモや失敗時の自由文は手順書にしない。初回だけで完了した仕事の `AgentRun` で、検索結果の UUID と読み取りの引数・結果が一致した場合だけ、カードに観測を残す。対象は `aoidots_skill_flows.FLOWS` の読み取り専用の組（Docs・タスク・過去の会話）。同じ利用者、OS、実行器、役割、読み取り制約で、60日以内の別案件・別依頼・別対象でも成功した時だけ汎用化する。`card_skills.evidence` に適用条件、2件の出典（案件・カード・実行ID）、供給後の成功・失敗・不一致件数を持ち、評価済み件数を分母に率を求める。文面には記録の引数値も応答も転記しない。出典が失効したもの、従来の未検証の自動生成分は使わない。

選定は責任者の初回のみ。正式Skillの指定や同じ道具の組を扱う正式Skillを優先する。依頼で道具名が明示され、両方の道具が実際に貸され、適用条件も一致した場合だけ、判定モデルに依頼（題名込み600字以内）と道具の必要性1問を渡す。候補名・本文は渡さない。0.9未満、2秒超、曖昧、停止中、再試行時は自動注入しない。手動編集した手順の明示指定も含め最大1件、注意書き込み480字以内。実際に渡した時だけ `given` に加算する。対象の手順が通った時だけ `helped` とし、失敗・不一致が連続2件、または4件以上の評価で成功率60%未満なら自動停止する。手動編集・手動再有効化は自動停止や上書きの対象外。手動再有効化だけでは出典不明の手順に根拠を与えない。

以前の `data/aoidots/<利用者UUIDの32桁>/` にある記憶や手順書は会話に読み込まない。同じ場所の `external/` は外部担当の作業場所として使う。

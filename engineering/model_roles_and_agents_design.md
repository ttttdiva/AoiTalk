# モデル役割と Agent の実行経路

AgentRevision は役割ごとの順序付き経路を持つ。Executor が API、ローカルモデル、CLI や Muse などの実行手段を提供する。経路の選択と切替は、失敗の種類、課金方針、副作用の有無と Executor の能力で決まる。道具は AgentRevision の `tool_ids` と tool policy に従う。

仕事のチャットの担当と通常の会話・窓口の経路は [モデル選出](aoidots_model_selection.md) に従う。

## 用途別の設定

Web は「設定」→「モデル」、Android は「設定」→「接続・ツール」→「用途別モデル」から操作する。変更はサーバー共通で、ログイン中の管理者本人に限定する。実行中の担当の経路や個別の会話設定、課金の許可、認証キーと接続先は、この画面の保存で変更しない。

| 対象 | 取得と保存 | 競合と再試行 |
| --- | --- | --- |
| Project 自動化 | `GET /api/settings/model-selection` で実効モデル、継承した場合の実効モデル、用途ごとの候補を取得。同じ URL への `PUT` で専用または継承を選ぶ | 本人に紐付く `expected_revision` と保存時の設定値を照合する。サーバー再起動、認証先、モデル台帳、課金許可、主モデルなどの変更時は再取得する |
| チャットの切替順、要約、コード、レビュー、調査、タイトル | `GET /api/model-roles` の `roles` のうち対象用途だけを編集する。同じ URL への `PUT` で `expected_version` と `roles` を送る | 新しい従量課金先は、その提供元の許可を保存時にも照合する。旧クライアントが省略した追加用途は保持する。既定に戻す用途には空の `routes` を明示する |

| 画像認識、クリップ取り込み、クリップ取り込み（高精度） | `GET /api/settings?section=preferences` の `model_routing.classes`。`PATCH /api/settings/batch` で provider、model、inherit をまとめて保存する | 候補は `model-selection` の `vision`（画像を読める）と `clip`（道具なしで文章を書ける） |

各用途の最初のモデルはここで決める。答えられないときは、どの用途も `services/model_fallback.py` から AoiDots と同じ順位、停止、利用枠で次の無料モデルへ移る。道具を使う Project の自動処理は、無料モデルだけの会話と同じ順で移る（`project_automation_model.run_with_next_models`）。答えられなかったモデルは10分後回しにする。

専用設定を選ぶ場合は `mode=dedicated` と表示されている provider、model、billing を指定する。既存の専用キーや専用 URL を他社サービスに引き継がない。継承は `mode=inherit` と確認した版だけを指定する。OpenRouter の会話設定を継承する場合、自動化では無料ルーターに限定する。提供元が有料版を案内しても自動的に有料へ移さない。

モデル台帳の `automation` は自動化、`route` は用途別の追加候補、`character` はローカル状態分析の選択条件を表す。候補への掲載は、実行時のサービス稼働や利用枠の残量を保証しない。表示用に外部の推論を実行しない。課金区分は一つの表示処理内でだけ共有し、次の要求では再評価する。Gemini の無料枠は認証元の確認を伴う[Free Teamのプール](free_team_gemini_credit.md)を使用する。

会話の要約も要約に選んだモデルを最初に使う。キャラクターの状態分析は要約の先頭のローカルモデルを使用する。モデルが未指定、接続先が一致しない、実際の送信先がローカルと確認できない場合は分析を行わない。補助出力が単一の JSON コードブロックの場合は囲みのみを取り除き、Rust が要素の型と値、会話の出典、分岐、制御の版を検査してから確定する。エラーや訂正があった場合に元の会話を置き換えない。

権限失効時は操作を中止する。応答が失われた保存要求は自動で再送しない。端末では変更内容の指紋と操作 ID を本人に紐付け、次の読込みで結果を照合する。認証情報・サーバー固有の設定値をその記録に含めない。

## Web の「モデル」ページ

- 1用途を1行とし、用途、モデル（提供元のアイコン・名前・強さ・状態）、提供元と料金、「変更」の列を全部の行でそろえる。見えるボタンは「変更」だけにし、読み上げ名は「要約のモデルを変更」のように用途を含める。ページと同じ題名の区分見出しは画面に出さず、読み上げ用の名前だけを残す。
- 選択画面は `showModal` で画面中央に開く。左に提供元、右に候補を置き、狭い画面では縦に並べる。保存の結果と失敗は、開いている選択画面の中に出す。
- 選べる候補はサーバーが返した `options` を用途で絞ったものだけとする。選べない提供元は操作できない一覧に理由を付けて出し、選択肢には混ぜない。理由は `settings/providerOptions.ts` が `options` と `GET /api/llm/models` から決め、表示にだけ使う。
- 無料枠の Gemini は `routing-profile` の `gemini-free:*` として届く。画面では「Gemini（無料枠）」とし、従量課金の「Gemini API」と分ける。

### 提供元が候補に出ない条件

| 条件 | 判定する場所 | 画面の理由 |
| --- | --- | --- |
| 要約は状態分析に使えるモデルだけを出す。従量課金、CLI、`routing-profile`（無料枠の Gemini を含む）は対象外 | `services/character_engine/analysis.py` の `summarize_route_eligible` | 従量課金は対象外／状態分析に非対応 |
| 直接の Gemini API などは常に従量課金として扱い、提供元の課金許可がなければ候補に入れない | `services/model_selection.py` の `_METERED` と `_choices` | 従量課金が未許可 |
| 認証キーがない | `_choices` の `_has_provider_key` | APIキー未設定 |
| 提供元の非表示、停止、配布環境の制限、外部送信をしない設定 | `_choices` | 非表示に設定／停止中／利用不可／外部送信をしない設定 |

Gemini API は、キーの有無が `GET /api/llm/models` の `settings` に含まれない。キーと課金許可のどちらが足りないかを画面で区別できないので「APIキーまたは従量課金の許可なし」と出す。

## モデルの周りの設定の置き場所

| ページ | 区分 | 役目 | 保存先 |
| --- | --- | --- | --- |
| モデル | モデル、判定モデル | 用途ごとに使うモデル | 上の「用途別の設定」 |
| モデル | 読み取り | 画像・動画を読む条件。音声認識・動画認識は現在の経路の表示だけ | `PATCH /api/settings` の `model_routing.media.*` |
| 提供元 | 提供元 | 提供元ごとの状態と既定モデル、カスタムモデル ID、Free Team の候補 | `POST /api/llm/provider-settings` |
| 機密保護 | クラウド送信 | 伏せ字と、クラウドへの作業依頼 | `cloud-masking` の設定 |
| 機密保護 | 外部送信 | サーバー全体の送信方針と、送信前の確認 | `PATCH /api/settings` の `external_model_privacy.*` |
| 使用量 | 使用量 | 無料枠、月のクレジット、提供元の枠の現在値 | 読み取り。確認記録だけ従来の API で保存 |

- 「提供元」の既定モデルは「モデル」の用途別の選択と重複しない。提供元だけを指定してモデル名を省いた処理（`src/llm/specialist_delegate.py` の `_select_model`）などが使い、会話の主モデルは変えない。現在の会話で使っている提供元は、この画面では変更できない。
- 読み取り、外部送信、提供元の既定モデルを保存できるのは管理者だけとする。送信方針を「直接送信」にする時は確認を挟む。認証キーの入力欄は Web の設定になく、設定済みかどうかだけを出す。
- メニューと見出しは短い名詞にする。変える前の名前は `searchIndex.ts` の検索語に残し、セクションの key（URL）は変えない。

## 「使用量」の棒

- 棒は現在の使用率だけを表す。読む API は `GET /api/usage/free-tier`、`GET /api/provider-usage/limits`、`GET /api/credit-allowance/{provider}` の3つで、どれも現在値を返す。過去の推移は受け取っていないので描かない。
- 使用率は使用量と上限、または API が返した使用率から求める（`Quotas.tsx` の `windowPercent`）。足りない時は 0% にせず、破線の枠と「使用率 不明」を出す。金額が `null` の時は「未確認」とする。
- 提供元は1件1本とし、使用率が最も高い枠を出す。並びは枠切れ、使用率の高い順、前回値、不明とする。全部の枠は「提供元の内訳」の表に出す。取得できない提供元は、前回の値とその時刻を弱い色の棒で出す。
- 75%以上は「残り少」、100%以上か残り 0 は「枠切れ」と言葉でも示す。

### 変更履歴　設定の名前と「使用量」の棒（2027-01-01）

- 「モデルの接続」の目的が分かりにくかったのは、提供元の既定モデル、画像などの読み取り方、外部送信の方針という別の設定が1ページに同居していたため。読み取りを「モデル」、外部送信を「機密保護」へ移し、残りを「提供元」とした。保存するキー、権限、確認、エラーの扱いは変えていない。
- 「利用枠と料金」を「使用量」へ変え、設定メニューと見出しを短い名詞にそろえた。
- `Page.test.tsx`、`SettingsSources.test.tsx`、`searchIndex.test.ts`、`DuetQuota.test.tsx`、`App.test.tsx` を新しい名前と置き場所に合わせ、移した設定の保存先と権限、棒の値、不明の表示、呼ぶ API の確認を加えた。
- 試験、型検査、lint、ビルド、実ブラウザの確認は未実施。

### 変更履歴　モデル設定の画面を作り直し（2027-01-01）

- 行の余白は、広いラベル列と操作欄の右寄せ（`.inUse`）が原因だった。選択画面が端へ寄るのは、右端のボタンに追従する `showDropdown` へ幅 60rem のパネルを渡していたため。
- 要約の提供元が NVIDIA、OpenRouter、OpenAI だけに見えるのは、上の表の1行目の条件による。ソースを読んで確認した結果で、稼働環境の設定値や候補は見ていない。候補の条件、課金の許可、保存の契約は変えていない。
- `ModelRoutes.test.tsx` と `Page.test.tsx` を新しい画面に合わせ、選べない提供元の理由、無料枠の Gemini の名前、中央のモーダル、見出しの確認を加えた。
- 試験、型検査、lint、ビルド、実ブラウザの確認は未実施。作業した worktree に `node_modules` がなく、`node` と `scripts/check.ps1` の実行も許可されなかった。

### Independent verification (2027-01-01)
Focused model routes, model settings page, decision models, settings sources, quota meters and search index: 63/63 passed. Model routes and decision models rechecked after typing/history fixes: 21/21 passed. The same three App/Settings tests fail on unchanged main (password-change API order, MCP timeout and existing Moltskin fixture expectation); independent typecheck has no errors in changed settings files after fixing the nullable display, decision history callback contract and fixture type. Earlier unrelated Chat/Timeline type errors and isolated local TTS relative dependencies remain outside this change. No live model, credential, actual browser session or paid request was used. Visual browser verification and deployment follow the official gates.

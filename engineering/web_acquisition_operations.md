# Web情報収集基盤（Firecrawl Local / Scrapling）運用文書

AoiTalk の共通 Web 情報収集基盤の運用手順、設定、診断方法をまとめる。実装は `src/services/web_acquisition/` にあり、通常チャット、Web検索、DeepResearch、imozuru、Docs、Agent Team、AoiDots、定期フィードが同じ基盤を使う。

## 役割分担と自動選択

| 用途 | 優先経路 | 縮退 |
| --- | --- | --- |
| 静的ページ本文（html） | 認可付き HTTP で取得し、Scrapling で抽出 | 品質不足・回復可能な失敗時に、同じ HTML を既存パーサーで抽出 |
| 特定要素の抽出（selector） | Scrapling | なし |
| JavaScript 描画（javascript） | Firecrawl Local | 回復可能な失敗時は認可付き HTTP で静的 HTML を取得。描画実行後は主パーサーだけを使い、起動不可時は通常の HTML 抽出順に従う |
| 文書（PDF・Office） | 認可付き HTTP で取得し既存変換（office_reader） | 品質不足・一時失敗時に Firecrawl Local |
| Map | Firecrawl Local | 認可付き HTTP で取得した起点ページのリンクのみ。結果に `coverage: seed_links` を記録 |
| Crawl | Firecrawl Local | なし。バックエンドの障害を呼び出し元へ返す |
| Batch | Firecrawl Local | 回復可能な障害時は、各 URL を認可付き HTTP で取得 |
| 非公開・認証付き（private） | 所有者・プロジェクトで分離した制限付きブラウザ、または認可付き HTTP | HTML 抽出で Scrapling が使えない場合は既存パーサー |

- `config/web_acquisition_selection.json` に測定日・構成の版・選択結果を記録する。比較値は後述の検証記録を参照。`web_acquisition.selection_profile` で切り替え、バイナリ・Scrapling・Chrome・サニタイザ・コーパスの版が記録と一致しない場合や測定から90日を超えた場合は、自動で conservative（安全側の固定配分）に戻る。
- Windows では Chrome を起動せず実行ファイルの版情報を照合する。ブラウザ無効・版情報を取得できない環境でも conservative で動く。比較用コーパスを更新するときは、再計測の記録と `selection.py` のコーパス版を一緒に更新する。
- 成功時は単一経路のみで取得し、全経路で同じページを取り直すことはしない。試行回数と理由は結果の `provenance.attempts` に記録される。認可が拒否された場合は、別経路へは送信しない。

## 採用版

| 対象 | 採用版 | 備考 |
| --- | --- | --- |
| Firecrawl Local | 0.1.1（AoiTalk 認可ブリッジ・オフライン TLS 検証パッチ適用ビルド） | SHA-256 は設定 `patched_sha256` と一致するものだけが起動する。再ビルド手順は `resources/firecrawl-local/README.md` |
| Scrapling | 0.5.1（pyproject.toml で固定） | Selector の CSS / XPath 抽出と適応的要素再発見に使用 |
| Chrome | システムの Google Chrome（実測環境は 158） | Firecrawl Local の描画と画面取得に使用 |
| Edge | システムの Microsoft Edge | 認証済みブラウザ状態のブローカーに使用 |

## 標準導入・更新

1. 通常のセットアップ（`setup.bat` / `setup.sh`）で pyproject.toml の依存を導入する。Scrapling 0.5.1、click、mcp を含む。
2. 導入後は `venv\Scripts\python.exe -m pip check` で依存の整合を確認する（正常時は "No broken requirements found."）。
3. Firecrawl Local は採用済みの配布バイナリを配置し、管理画面（Web / Mobile の検索設定）または設定ファイルで `binary_path` と `patched_sha256` を保存する。設定値・実ファイル・実装で承認済みの SHA-256 の一致が必要。
4. 再ビルドで SHA-256 が変わる場合は、新しいバイナリで送信前認可の実機試験を行い、レビュー後に承認済みダイジェストを更新する。選択プロファイルの版情報と一致しない間は conservative で動く。

## 起動・停止

- Firecrawl Local は常駐させず、最初の利用時に遅延起動する（実測: プロセス起動からヘルスチェック正常まで約1.0秒）。`idle_shutdown_seconds`（既定600秒）使われなければ自動停止し、アプリ終了時は子孫プロセスごと終了する。
- Chrome が作る一時プロファイルはデーモンごとの専用領域に置く。子孫の停止を確認した後に専用領域を削除し、`serve.log` を保持する。OS の強制終了などで回収できなかった場合は、デーモンとブラウザの終了を確認してから該当する領域を回収する。
- アイドル停止後は必要になった時点で再起動する。利用不可・回復可能な失敗時の取得範囲は上表のとおり。静的な代替で JavaScript 描画やスクリーンショットを再現することはできない。
- Scrapling はライブラリとしてプロセス内で動作し、常駐プロセスは持たない。

## 設定（`web_acquisition` セクション）

| キー | 既定値 | 説明 |
| --- | --- | --- |
| `selection_profile` | measured | measured / conservative の切替 |
| `scrapling_enabled` | true | Scrapling 経路の有効化 |
| `public_cache_ttl_seconds` | 900 | 公開取得キャッシュの保持秒数 |
| `public_cache_max_entries` | 256 | キャッシュ最大件数 |
| `min_quality_score` | 0.45 | 本文品質の合格下限（未満は縮退対象） |
| `firecrawl_local.enabled` | true | Firecrawl Local の有効化 |
| `firecrawl_local.binary_path` | （空） | パッチ済みバイナリのパス。管理画面からも設定可 |
| `firecrawl_local.patched_sha256` | （空） | バイナリの SHA-256。管理画面からも設定可 |
| `firecrawl_local.chrome_path` | （空） | Chrome のパス（空なら自動検出） |
| `firecrawl_local.browser` | auto | auto / always / never |
| `firecrawl_local.start_timeout_seconds` | 20 | 起動待ち上限 |
| `firecrawl_local.idle_shutdown_seconds` | 600 | 無使用時の自動停止 |
| `firecrawl_local.scrape_timeout_ms` | 30000 | 1件の取得上限 |
| `firecrawl_local.job_timeout_seconds` | 120 | Map / Crawl 等の処理上限 |
| `firecrawl_local.max_concurrency` | 4 | 同時取得数 |
| `firecrawl_local.map_limit_max` / `crawl_limit_max` / `crawl_depth_max` | 500 / 50 / 3 | Map・Crawl の上限 |

## 機能別の利用例

- 通常の Web 検索: 検索結果の本文取得が有効な場合、結果ページを共通基盤で取得し、本文・原文引用（本文中の文字範囲）・出典 URL・取得日時・取得状態を回答生成へ渡す。検索エンジンは SearXNG、再ランキングは Jev を継続利用する。
- DeepResearch / imozuru: 調査計画と反復検索は従来どおりで、下層の検索・取得・引用元探索が共通基盤を使う。
- エージェントツール: `web_fetch(url, query?)`（本文取得）、`web_map`（サイト内 URL 探索）、`web_crawl`（サイト横断取得）、`web_follow_links`（リンク追跡）。いずれも呼び出し元の所有者・プロジェクト文脈で認可される。
- 特定要素の抽出: CSS セレクター指定で Scrapling が抽出する。サイト構造が変わった場合は適応的要素再発見（`adaptive_storage_path` の保存要素との照合）で追随する。
- スクリーンショット: Firecrawl Local（Chrome 描画）で取得する。
- 文書: PDF・Office は認可付き HTTP で取得して既存変換で Markdown 化するのが優先経路。スキャン文書など変換で本文が得られない場合は失敗理由が記録される。
- 定期取得: JSON・RSS フィードは共通の認可付き HTTP とキャッシュを使う。リダイレクトは同一オリジン制限に従う。

取得方式は Web の「設定 → ナレッジ・検索 → 検索プロバイダ」と Mobile の「設定 → Web検索・取得」で確認できる。管理者が設定 API から選択を固定する場合は、`PATCH /api/settings` に `{"key":"web_acquisition.selection_profile","value":"conservative"}` を渡す。`GET /api/settings` の `web_acquisition` には診断結果があり、バイナリや保存先のパスは管理者にだけ返る。

エージェントの本文取得例は `web_fetch(url="https://example.com/", query="example")`。結果の出典 URL と引用範囲を使って照合する。Python から見出しを抽出する例は `await web_fetch_async("https://example.com/", css_selectors={"heading":"h1::text"}, structured=True)`。

## ブラウザ状態の共有と分離

- 認証済みブラウザ状態は所有者・プロジェクト単位で分離され、ブローカー（Edge）がプロジェクトごとのプロファイルを保持する。別所有者・別プロジェクトの状態は送信前に拒否され、公開取得に Cookie や認証情報が混入することはない。
- Firecrawl Local の Chrome は公開ページ描画専用で、認証済み状態とは共有しない。
- 閲覧・取得と、フォーム送信などの状態変更操作は区別され、本基盤は取得のみを行う。

## Cloud 遮断

- Firecrawl Cloud は使用しない。Firecrawl Local の全送信は AoiTalk の認可ブリッジを通り、URL 単位の送信前認可（SSRF・宛先ポリシー・所有者/プロジェクト境界）を通らない送信は行われない。Cloud 専用機能（Search 等）は 501 `CLOUD_ONLY` で拒否される。
- 実測では、Firecrawl プロセスツリーの接続先はループバックのみで、Cloud への接続は観測されなかった。

## 失敗診断

起動前診断（preflight）の主な拒否理由:

| 理由 | 意味 | 対処 |
| --- | --- | --- |
| `binary_missing` | バイナリ未配置またはパス未設定 | `binary_path` を設定し、配置を確認する |
| `egress_boundary_missing` | パッチ済みバイナリでない、または SHA-256 不一致 | パッチ済みビルドを配置し `patched_sha256` を登録する |
| `scrapling_missing` | Scrapling 未導入 | 標準セットアップで依存を導入し直す |

取得の失敗理由は結果の `failure_reason` と `provenance.attempts`（経路ごとの理由）で確認できる。代表例: `low_quality`（本文品質不足。縮退対象）、`empty_body`（本文なし）、`http_5xx`（相手側またはデーモン側の障害。一時失敗として縮退対象）、`SSRF_BLOCKED` / `POLICY_DENIED`（認可拒否。別経路へは送信しない）。

## 運用上の制約

- 同時取得は `max_concurrency`（既定4）で制限され、取得ごとに期限（timeout）が適用される。期限超過は失敗として記録され、デーモン停止後も HTTP 縮退で継続できる。
- ピーク RSS は取得方式で大きく異なる（実測では静的ページで Scrapling 系が約0.73 GB、Firecrawl 系が約0.89 GB、Crawl 時は約1.07 GB。いずれも取得サービスと子孫プロセスの合算）。大量の Crawl を同時実行する場合はメモリに注意する。
- 文書の自動取得は変換経路が優先で、Firecrawl の失敗を先に待つことはない（過去の実測で DOCX の Firecrawl 経路は約92秒を要して失敗したため、この順序に変更済み）。
- 測定プロファイルは採用版のいずれかが変わると自動で無効化される。版を更新したら再測定し、`config/web_acquisition_selection.json` を更新すること。

## 検証記録（2026-11-30、Job ed017e78）

- 同一コーパス（静的・JS必須・PDF・DOCX）での経路別3回実測: 静的は Scrapling / HTTP が同品質（0.752）で約0.01秒、Firecrawl は約0.67秒。JS必須は Firecrawl のみ成功（0.54）。PDF は Firecrawl が empty_body で失敗し変換経路が成功（0.525）。公開ページ実測では PDF は Firecrawl が成功（品質1.000）し、自動選択は変換優先で成功した。詳細は Job の検証記録（selection-summary / selection-measurements）を参照。
- 公開ページ比較（Quotes to Scrape / PDFObject）: 静的は Scrapling（再取得0.211秒）と Firecrawl が同品質（0.845）、JS ページは Firecrawl のみ成功（0.879）。
- Map / Crawl（Job内サイト、3回）: Map 約0.66秒で3リンク、Crawl 約1.55秒で3文書すべて成功。cold 起動は約0.97秒、初回取得0.74秒、warm 取得0.66秒。
- 関連試験: Web 取得系と統合系の指定スイート、設定画面（Web / Mobile）の試験と型検査、バックエンドの pip check が通過している。個別の実行条件と件数は各工程の検証記録に残る。

同一コーパスの比較ではサービス内キャッシュを使わず、あらかじめデーモンを起動した状態で各方式を3回実行した。RSS はサービスと子孫プロセスの合算ピーク、転送量は配信元が計上した本文バイト数。デーモン起動時間は上記の cold 計測を参照。

| コーパス・経路 | 成功 | 品質 | 初回 / 2–3回目平均（秒） | ピーク RSS（MB） | 配信元本文（byte） |
| --- | ---: | ---: | ---: | ---: | ---: |
| 静的・Scrapling | 3/3 | 0.752 | 0.015 / 0.010 | 728.4 | 2496 |
| 静的・Firecrawl Local | 3/3 | 0.752 | 0.671 / 0.671 | 891.6 | 2496 |
| JS 必須・Firecrawl Local | 3/3 | 0.540 | 0.641 / 0.659 | 883.0 | 521 |
| PDF・既存文書変換 | 3/3 | 0.525 | 1.367 / 1.306 | 864.3 | 765 |
| DOCX・既存文書変換 | 3/3 | 0.525 | 1.312 / 1.296 | 723.3 | 1015 |

## 候補の再検証（2026-12-01、Job 28812d83）

- Scrapling 0.5.1 と採用済みの Firecrawl Local 0.1.1 を使った取得スイートは320件収集し、312件成功。公開ページ専用の7件と公開比較の1件はモード設定により SKIP。同一コーパスの比較値は上記の旧 Job 記録を再利用した。
- ローカル配信で静的 HTML は Scrapling、PDF と DOCX は既存文書ワーカーで本文を取得し、各 URL で GET は1回だった。専用 Edge では2つの認証状態が分離され、別スコープからの2件の利用が拒否された。
- Firecrawl Local の実プロセスで JS 描画、スクリーンショット、Map、Crawl、Batch、キャンセル後の子孫終了、停止後の縮退を確認。子孫プロセスの TCP 接続先は試験用ループバック内で、Cloud 専用操作は拒否された。
- Chrome プロファイルの回帰試験では、停止後に専用一時領域だけが消え、ログと外部の一時ファイルが保持されることを確認した。採用済みバイナリと Chrome 158 の通常設定で `measured` が有効になり、ブラウザ無効時と版不一致時の `conservative` への縮退も確認した。
- Windows の checkout では配布用パッチを LF に固定した。元アーカイブの SHA-256 を照合し、`git apply --check --whitespace=error` と Cargo 1.94.0 のオフラインビルドを確認した。

### 独立 QA の差し戻しに対する実測

独立 QA の判定は `FAIL (verification_profile_incomplete)`。補完プロファイルでは初回の SKIP から16件を再実行して合格し、指定プロファイルの未検証は0件だった。以下は候補 `647fdc425` と機能導入直前の `f7cfcde6a` を使った再現。QA の判定とは別の実行結果として扱う。

| 再実行した pytest ファイル | 各チェックアウトの成功 / 失敗 | 共通の失敗箇所 |
| --- | ---: | --- |
| `tests/test_agent_runtime_p5_config.py` | 0 / 1 | 既定設定の schema version が12、試験の期待値が7 |
| `tests/jobs/test_in_place_auxiliary_hygiene.py` | 1 / 4 | ホスト側の `workspaces/.locks` の存在確認 |
| `tests/jobs/test_slow_executor_roles.py` | 10 / 2 | `work` と `work_workspace` の候補に `gpt_dots` が含まれない |

候補と導入直前の隔離コピーで、ファイルごとに `python -m pytest -q -p no:cacheprovider -p no:warnings --basetemp <専有一時領域> <試験ファイル>` を実行した。子プロセスのみ `core.longpaths=true` とし、全4ファイルが両方で終了コード1、失敗したテストIDも一致した。候補を元の作業コピーで一括実行した際は、テスト用 worktree の作成中に `Filename too long` も観測した。導入直前のコピーでも `core.longpaths=false` で同じエラーを再現した。統合先では `8ec889de4` と `1b820875b` に Windows の検証用パスを短くする対策がある。

今回の Web 取得7ファイルの再実行では `AOITALK_REQUIRE_SCRAPLING=1`、`AOITALK_LIVE_FIRECRAWL_LOCAL=1`、`AOITALK_LIVE_ACQUISITION_BROKER=1` を指定した。320件中304件成功、5件失敗、11件 SKIP（終了コード1）。失敗は Firecrawl Local 0.1.1 と Chrome を検出できなかった4件、および Edge ブローカーが `edge_broker_edge_not_found` を返した1件。SKIP はパッチ済みバイナリ指定が必要な送信前認可試験2件、公開ページ・公開比較9件。Scrapling 0.5.1 を必須にした取得・呼び出し元の再実行は268件すべて成功し、Web 取得7ファイルとの重複を含む。

前回のローカル実機取得、Cloud 非通信、同一コーパスの速度・RSS・転送量は上記の記録を参照。今回の Firecrawl Local と Edge の実機確認、および公開比較の再測定は未実施。導入直前の Edge ブローカーでも実行ファイルの検出は同じエラーになった。

変更対象の Python 61ファイルは `compileall` が成功した。設定画面は Web の Vitest 10件、Mobile の Jest 15件が成功し、両方の TypeScript 型検査も成功した。Web の隔離ビルドは `npm run build -- --webpack` で終了コード0。対象外のタスク担当者モジュールに関する警告があった。既存の検証用仮想環境での `pip check` は両チェックアウトで終了コード1を返し、`descript-audiotools` の要求する `protobuf<3.20` と導入済みの `protobuf 5.29.6` の不一致を報告した。


#### 2026-12-01 10:05 JST のホスト実機での追試

上記の CLI 検証で残った項目を、候補 `4226b932f` で再実行した。元ジョブの保存済み QA 記録から16件のテスト ID を取り出し、Windows ホストの統合先 `7228ed1c9` に登録された3種類の pytest 環境で測定した。Firecrawl Local の実行ファイルは登録済み SHA-256 と照合した。

| 実行環境 | 選択数 | 成功数 | 終了コード | 実行時間 |
| --- | ---: | ---: | ---: | ---: |
| Firecrawl Local・Scrapling | 14 | 6 | 0 | 47.94秒 |
| 公開ページ取得 | 9 | 9 | 0 | 49.34秒 |
| 分離ブラウザーによる取得 | 1 | 1 | 0 | 9.86秒 |

最初の環境でスキップした8件も公開ページ取得の環境で成功し、重複を除く16件すべてが成功した。パッチ済みバイナリの送信前認可2条件、ローカルサービスの起動・停止、公開ページの JavaScript 描画と画像取得、PDF、Map・Crawl・Batch、バックエンド比較、認証済み Edge セッションの分離を含む。開始前と終了後の候補コミットと作業ツリーの内容ハッシュは一致した。

詳細は運用記録 `artifacts/operations/aoidots-web-acquisition-20261201/retained-4226b932-live-profiles.json` に保存した（SHA-256 `d132305502c6a3d18ca35e14440151d2ccd9c4829b359e1babee4ad6d9a55658`）。同名の ZIP に各実行の JUnit XML とテスト実行記録を収録した。

### 独立 QA の実機結果と修正工程の検証

独立 QA 試行 `186de6c9-c3cf-427c-ad55-5df68367463e` は、候補 `647fdc425` とプロファイル設定 `8a9c93862` の組み合わせを測定した。全体判定は `FAIL (verification_profile_incomplete)`。実機の補完プロファイルは Firecrawl Local・Scrapling が14件中6件成功、公開ページ取得が9件中9件成功、分離ブラウザーが1件中1件成功し、すべて終了コード0。最初のプロファイルで成功を確認できなかった8件は公開ページ取得のプロファイルで成功した。重複を除いた実機成功は16件、対象ノードとファイルの未確認はいずれも0件。

修正工程では、作業ブランチの Python 変更61ファイルを `python -m compileall -q` で確認し、終了コード0だった。`AOITALK_REQUIRE_SCRAPLING=1` で Web 取得7ファイルと Web検索・DeepResearch・imozuru・URL取り込み・Agentツール連携7ファイルを `python -m pytest -q -rs -p no:cacheprovider -p no:warnings --basetemp <専有一時領域>` で実行し、547件中531件成功、失敗0件、16件 SKIP、終了コード0だった。Scrapling の専用試験は33件すべて成功した。SKIP はパッチ済みバイナリの送信前認可2件、Firecrawl Local の実機4件、公開ページの実機9件、認証済み Edge の実機1件。実機16件の確認には上記の独立 QA 記録を使った。

独立 QA で失敗した4ファイルは、機能導入前 `f7cfcde6a`、修正開始時 `f9b3fd781`、手元の `origin/main`（`080bcf12c`）をそれぞれ `git archive` で展開して比較した。各ファイルを上表の pytest コマンドで個別実行し、各版とも44件中34件成功、10件失敗、SKIP 0件で、4コマンドとも終了コード1だった。実行ごとに変わる ID などを除き、失敗したテスト ID とアサーションは3版で一致した。独立 QA が測定した `647fdc425` から `f9b3fd781` への差分はこの運用文書のみ。手元の `origin/main` には `647fdc425` が含まれ、取得基盤本体、選択プロファイル、取得系7試験の内容は作業ブランチと一致する。

### 候補 `6279891e9` の再検証と既存失敗の切り分け（2026-12-01）

独立 QA 試行 `9c0ff91c-7868-4973-bf76-07aacbf3602a`（候補 `6279891e9`、プロファイル設定 `080bcf12c`）では、補完プロファイル3環境が16件中16件成功（未検証0）となった一方、pytest 9バッチのうち5バッチが終了コード1となった。また前回修正試行では `TEMP` 上書きによる `AOITALK_QA_GIT_FIXTURE_ROOT` 境界外れと長い作業パスに起因する `ref updates aborted by hook`／`Filename too long` を含め45件が失敗した。作業ブランチ `job/28812d83` 上で `AOITALK_QA_GIT_FIXTURE_ROOT` を維持して再検証した結果は次のとおり。

- Python 変更61ファイルの `python -m compileall -q` は終了コード0。
- `AOITALK_REQUIRE_SCRAPLING=1` での Web 取得・検索関連10ファイル（`tests/test_settings_public.py`、`tests/test_url_ingest_service.py`、`tests/test_web_acquisition_*.py`、`tests/test_web_search_provider.py`）は407件中391件成功、16件 SKIP、失敗0件（終了コード0）。SKIP 16件は上記補完プロファイル3環境で合格済みの実機・バイナリ指定テストと一致する。
- QA で終了コード1となった第4バッチ（`tests/test_deep_research_service.py` ほか計8ファイル・243件）は、通常環境・QA分離環境変数・`qa_pytest_runner.py`（`-P --aoitalk-record-job-outputs --junitxml`）・`PYTHON_DOTENV_DISABLED` 解除のいずれでも243件すべて成功（終了コード0）を確認した。
- 第6・第7バッチのうち前回 `TEMP` 境界や長いパスで失敗していた非既存失敗ファイルは、`tests/jobs/test_aoidots_desk_delivery_scenario.py` 29件、`tests/jobs/test_aoidots_integration.py` 17件、`tests/jobs/test_development_flow.py` と `tests/jobs/test_job_coding_routes_followup.py` 36件、および `tests/jobs/test_agent_tool_id_migration.py` ほか8ファイル128件がいずれも全件成功（終了コード0）した。
- Web（Vitest 10/10、`tsc --noEmit` 0、変更ファイル ESLint エラー0）および Mobile（Jest 3スイート15/15、`tsc --noEmit` 0、変更ファイル ESLint エラー0）もすべて通過した。

## 2026-12-01 引継ぎ：現行 main と保存済み実測証拠

旧Jobの実装成果を再取り込みする必要はない。運用者が Git を実行して、機能コミット \`647fdc42595d98dda8b7527851cb16b896e4a5cd\` が引継ぎ直前の main \`a223970b1e6a96aa20f352cf9e39e5ca9a55b962\` に含まれること、local main と origin/main の SHA が一致すること、旧Job \`40d76db95ab48137add2cacbd9bbc03d9486505b\` の機能コミット以降の変更が本運用文書のみであることを確認した。この文書にはその旧Job文書の内容を引き継いだ。

- 読み取り専用工程からも使える実測証拠: AoiTalkアプリ内の開発作業記録「Web acquisition verification evidence (2026-12-01)」。旧候補の保存JSONのSHA-256、実物のJUnit XMLから抽出した各ノードの結果、DBの正式QA証拠のSHA-256照合結果、各実機プロファイルの対象・成功・未検証・終了コードを収録している。旧worktreeや未追跡のログを新しい担当が開けなくても、ここに引き継いだ測定結果とGit照合記録を使える。
- 旧候補と引継ぎ直前mainの取得基盤・呼び出し元の差分はJSONの \`git.relevant_source_diff_old_to_main\` を参照。変更前の実測はその版の証拠であり、新しいコードの合格扱いにはしない。
- 旧Jobの正式な全体QAは不合格である。実機プロファイル16件の合格と、最後のタイムアウト・不完全な生成物記録による正式QA不合格は区別する。新しい実装の受入判定は必要な追試を行う。

引継ぎ先の読み取り担当はこの記録を同等のGit・実測証拠として参照し、旧Jobや統合先のGitメタデータへのアクセス権を必要とする追加作業を前提としない。新しい版の検証や実環境に依存する確認は、その実行能力と権限を持つ後続工程へ引き継ぐ。

## 最終仕上げの実機検証（2026-12-01）

旧バイナリで公開ページを取得した際、送信前認可の記録にない TCP 接続先を1件観測した。Windows の証明書検証には検証中に外部へ通信する経路があるため、認可ブリッジ経由の HTTPS では OS から読み込んだ信頼アンカーを使い、証明書の連鎖とホスト名を Rustls でオフライン検証する。新しいビルドの公開ページ試験では303回サンプリングし、Firecrawl の外部 TCP 接続先はすべて認可時に記録した IP とポートに含まれた。Chrome の接続先はループバックで、停止後の残存子孫は0だった。

新ビルド・Scrapling 0.5.1・Chrome 158 で公開データを各経路3回測定した。時間は中央値、ピーク RSS はプロセスと子孫の合算最大値。

| 対象・経路 | 成功 | 品質 | 中央値（秒） | ピーク RSS（MiB） |
| --- | ---: | ---: | ---: | ---: |
| 静的 HTML・Scrapling | 3/3 | 0.845 | 0.40 | 761 |
| 静的 HTML・Firecrawl Local | 3/3 | 0.845 | 1.12 | 761 |
| JavaScript ページ・Scrapling の静的抽出 | 0/3 | 0.037 | 0.36 | 768 |
| JavaScript ページ・Firecrawl Local | 3/3 | 0.879 | 3.19 | 962 |
| 公開 PDF・Firecrawl Local | 3/3 | 1.000 | 0.18 | 780 |
| 公開 PDF・自動選択（既存文書変換） | 3/3 | 1.000 | 4.28 | 919 |

静的 HTML は Scrapling、描画が必要なページは Firecrawl Local を使う。公開 PDF の単一サンプルでは Firecrawl Local が速かった。過去の PDF・DOCX も含めた取得成否を踏まえ、文書全体では既存変換を優先し Firecrawl Local を補完に使う。

DeepResearch は Job の所有者・プロジェクト・会話が一致する場合に元の Agent 実行権限を保持し、本文取得前にもスコープを再確認する。本文取得と再ランキングは追加調査の期限内に行い、期限を超えた場合は検索時の根拠を保持したままレポートを生成する。この PC の本番設定に SearXNG の接続先がなかったため、かな・漢字のみ・英語の言語選択は自動テストで確認した。

独立 QA の補完プロファイルが期限超過した場合に、記録済みの試験生成物だけで差分を説明できるかを照合する。期限超過は不合格のまま記録する。既存ファイルの変更や不正な記録は別の失敗として扱う。`test_qa_evidence.py` の既存5件の失敗は、この作業前の `d0db84e94` を展開した隔離ソースでも同じテスト ID を確認した。

新ビルドでローカル取得・分離 Edge・Agent ツール・DeepResearch のスイートが384件成功し、公開専用の8件はスキップした。別の公開取得プロファイルが9件成功し、ローカル専用の4件はスキップした。DeepResearch と QA の対象回帰試験は82件成功した。各スイートは重複を含む。

## Windows ホストの SearXNG

通常チャットのローカル検索と DeepResearch は、リポジトリ直下の `.env` に保存した `AOITALK_DEEP_RESEARCH_SEARXNG_URL=http://127.0.0.1:8888` を共通の接続先として使う。Windows 側から JSON 検索を実行し、英語、漢字のみ、かなを含む日本語で結果が返ることを確認した。既存の検索プロバイダー設定は維持している。

- 既存の WSL `Ubuntu-22.04` にある Docker Engine で `aoitalk-searxng` を運用する。画像は公式の `ghcr.io/searxng/searxng` のダイジェスト `sha256:7d1e975e820c560e7779ed6b6e60d813027211b43114f2cc2b41ce4b065f5f23` に固定した。
- WSL のミラーネットワークでは Docker のポート公開を使わず、ホストネットワークの `127.0.0.1:8888` にだけ待ち受ける。設定は Git 管理外の `data/web_acquisition/searxng/settings.yml` に保存し、コンテナには読み取り専用で渡す。JSON 検索を有効にしている。
- Windows のログオンタスク `41_AoiTalk - SearXNG` が `scripts/start_searxng.ps1` を非表示で実行する。ランチャーは起動済みコンテナを待機する WSL プロセスを維持する。手動停止時はログオンタスクを止めたあと、対象コンテナだけを停止する。

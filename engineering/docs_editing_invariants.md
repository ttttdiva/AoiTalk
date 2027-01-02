# Docs編集不変条件

Docsノードの本文正本は `knowledge_nodes` の子ノード階層で表現する。

- `knowledge_nodes.body_text` は表示本文ではなく、title 由来の検索ミラーだけを入れる。
- 段落、箇条書き、補足、理由、属性は子ノードとして保存する。
- `body_json` は原則として `block_type` や bookmark などの構造メタデータ専用にする。ただし
  `format=doc_block` の typed block は、編集可能な表示本文を暗号化した
  `body_json.content` に保持してよい。typed block の `title` と `body_text` は検索用の
  label mirrorであり、contentの代替・不変本文ではない。
- 通常のoutlineで利用者が明示的に作成した空行は、空paragraph blockとして保存してよい。
  canonical representationは `title=""`、`body_text=""`、`node_type="node"`、
  `body_json.format="doc_block"`、`body_json.block_type="paragraph"`、
  `body_json.blank=true` の組み合わせに限る。この組み合わせを満たさない任意の空title
  KnowledgeNode（legacy/import由来を含む）は引き続き保存・表示してはならない。空paragraph
  に可視ラベルを補うことも禁止し、titleとbody_textのmirror原則は空文字同士で維持する。
  `body_json` は暗号化保存されるため、一覧・子・outline・共有のSQL投影は
  `knowledge_nodes.is_explicit_blank`（writerがmarkerから導出する非機密discriminator）を
  使う。migrationのcrypto-aware backfillが完了しない環境では空行をfail-closedで表示しない。
- 短い1行のprompt、command、URL、引用は通常の編集可能nodeとして保存してよい。複数行、
  整形依存、長い行を含むClipIngest原文も、`markdown` または `code` の typed child
  KnowledgeNodeとして保存する。表示本文をreadonlyの `body_json.verbatim_blocks` /
  `body_json.verbatim_content` に保存してはならない。
- typed blockの `body_json.content` は入力から直接切り出し、許可される変換は改行コードの
  CRLF/CR→LFだけとする。空行、タブ、行頭・行末空白、連続空白、Markdown、コードフェンスは
  変更せず、contentを別の行ノードへ分割しない。`body_json.clip_ingest` にはsource、hash、
  flat line/char/blank metricsだけを保持する（legacy migration childの監査用aliasは除く）。
- コードの照合情報（line、SHA、excerpt）はtyped blockの `clip_ingest` provenanceと
  revision/source_refsに保持する。編集後の本文をsystem-managed immutable contentとして扱わない。
- 例外として、system-managed なユーザー添付の原本参照は許可する。`[[file:<path>|<ラベル>]]` 形式のリンク子ノードと、`email_source_path` などの型付きFieldへ保存する原本pathがこれにあたる。原本pathはワークスペース基準の相対pathに限り、excerptやSHAは持たせない。
- 普通のoutline nodeではMarkdown風の `# 見出し` や `- 箇条書き` を本文文字列として保存しない。
  ただし `doc_block` の `markdown`/`code` contentはraw入力を編集可能に保持するため例外とする。
- Foam由来の生 `[[参照]]` は残さない。解決できる参照は実在node IDを持つ移動可能な参照へ変換し、解決不能なら意味の通る通常文へ直す。

ノード文体は次の粒度にする。

- 1ノードは1主張にする。
- 理由や補足は子ノードへ落とす。
- 「ラベル: 値」は親ノードと属性ごとの子ノードに分解する。
- 整理時のtitleは原則500字以下の自己完結した主張にする。既存Web編集との保存互換上、writerは改行なし20,000字まで受け入れる。保存時に黙って切り詰めたり前後空白を削除したりしない。

system-managed な構造化レコードは、検索・関連付け・原文保持に使う型付きFieldを正本にしてよい。

- `system_key=project_mail:*` かつメールSupertagを持つメールノードは、ヘッダー、本文、原本情報をメールFieldへ一度だけ保存し、同値の属性・本文を子ノードへ複製しない。
- メールへ利用者が追加した通常の子ノードはFieldの複製とは扱わず、通常の編集可能nodeとして保持する。
- `system_key=project_inbox_item:*` かつInbox項目Supertagを持つノードは、1回の `/inbox` 受付を1ノードとして扱う。Inbox ID、分類、対応状態、受付元、受付内容、取りまとめは型付きFieldへ保存する。本文は `概要` を最優先し、資料内容に必要な章だけを作る。複数回の応酬は必要な場合だけ `経緯` として意味的に圧縮し、各事実の直下へ根拠ノードをリンクする。追加情報は追記ログにせず、同じノードの文書全体へ統合する。`確認事項`、`次の対応`、`参考資料`、`原資料`、`更新履歴` を固定章として生成しない。

実装上の入口は `frontend/src/lib/server/docs-node-writer.ts` に統一する。
`knowledgeNodes` へ直接 `insert` / `update` したり、呼び出し側から `bodyText` を渡したりしない。
Python経路は `DocsGraphService` をwriterとして扱い、任意の長文を `body_text` へ保存しない。
typed blockの長文は暗号化された `body_json.content` に保存する。
ClipIngestの原文契約は `engineering/clip_ingest_contract.md` を正本とする。

既存ノードの `verbatim_blocks` / `verbatim_content` は表示経路として使わず、
`scripts/migrations/migrate_verbatim_content_to_typed_blocks.py` のdry-run後に
typed childへmaterializeする。block順序、label、content、hash/char/line/blank metricsを
検証し、子作成と完全性検証が成功した親だけlegacy keyを除去する。migration markerで
再実行を検出し、child missing/edited/conflictはfail closedする。

案件に属するノードはDocsルートへ直接置かない。

- ルートの `プロジェクト` (`system_key=project_information_root`) は1件だけにする。
- 各案件の正本は `プロジェクト` の子にし、`system_key=project_information:<project_id>` を付ける。
  Projectの `knowledge_node_id`、Personal Library、hub親/root、`project_info` tag が正本identityであり、
  generic Docsのrename/move/archive/delete/supertag操作では変更できない。完了・削除済みProjectや
  orphan/duplicateは専用のowner/admin cleanup APIで明示的に子孫ごと処理する。
- 旧名「案件情報」と新名をどちらも読み取れるサーバーが、起動時に `backfill_project_navigation_titles` で
  旧名が残るPersonal Libraryだけを開き、所有者を `user_id` として
  `src.services.project_information_docs.migrate_project_navigation_titles` を Library ごとの独立トランザクションで適用する。
  同じIDのまま題名・検索ミラー・前後のリビジョンを更新し、`updated_at` の変化で同期へ届ける。`project_info` タグの名前は維持する。
  改名後の復旧にも新旧両方の名称を認めるサーバーを使う。旧名に限定した版を改名済みDBへ接続しない。
  Home直下の「案件一覧」は既定検索が一意の場合だけ「プロジェクト一覧」にする。利用者が付けた独自名、既定外の検索、
  構造が想定と違うLibraryは変更せずログに残し、他のLibraryの移行と起動を止めない。再実行では何も変更しない。
- 司書・決定事項・節の更新では、親の移動を行ロック後に再検査し、親ID・Library・Projectがすべて一致する有効な子だけを再利用する。個人領域のProject未指定も一致が必要。兄弟同士の同名は許すが、一意に決まらない名前だけでは自動更新しない。指定IDが古い場合は別の子に書き込まない。
- 会議メモは案件正本配下の `会議メモ`、メール原本は案件正本配下の非表示管理領域 `メール管理` に置く。引用チェーンは個別メッセージへ分割し、Inbox本文から該当メッセージへ直接リンクできるようにする。
- `/inbox` の管理ノードは各プロジェクトの案件情報正本直下に `Inbox` として1件だけ置き、その子を1受付=1つの `Inbox項目` とする。
- default Inbox projectには案件情報正本を作らない。プロジェクトに属さない従来のDocsルート `Inbox` は一時投入先であり、`/inbox` の管理ノードとして使わない。
- ページを開くだけで「未記入」や一般的な説明文を生成しない。節は根拠のある内容を明示的に保存する時だけ作る。

## 所有者限定の再配置とアーカイブ復元

通常のDocs移動（`DocsGraphService.move_node`）はProject間とProjectから個人領域への移動を拒否する。誤ったProjectに入った記録や、
アーカイブ後に戻したいsubtreeは、REST・同期・Agent toolには公開しない次の所有者限定操作だけで扱う。どちらも個人Docs Libraryの所有者本人
（`user_id` が `docs_libraries.owner_user_id` と一致）だけが呼べ、`dry_run=True` で何も書かずに検証と差分（`DocsSubtreePlan.rollback`）を得られる。
呼び出し側は適用前の `rollback`（ID・親・並び順・題名・project_id・root_page_id）をJob成果物などへ保存し、同じ操作で元へ戻せるようにする。

- `relocate_subtree(node, new_parent, user_id)`: nodeを配下ごと、同一IDのまま別Projectまたは個人領域（`project_id` NULL）の親の下へ移す。
  - 許可: Project→別Project、Project→個人領域、およびsubtree内の誤った `project_id` を移動先に揃える同一親での再配置。
    移動元に現れる全Projectと移動先Projectの両方に書込権限が必要で、移動先Projectは削除・完了済みでないこと。同一Docs Library内に限る。
  - 拒否（`DocsRelocationRejected.code`）: `canonical_identity`（Projectの正本hub・正本root）、`project_pointer`（`projects.knowledge_node_id` が指すnode）、
    `managed_node`（`managed_docs_policy` の対象: `project_inbox_item`・`workspace_file_reference`・`aoitalk_guide`・`project_mail` 等。親チェーンも確認）、
    `system_key`（system_keyを持つnode）、`archived`（nodeまたは移動先がアーカイブ済み）、`cycle`、`project_hub`、`cross_library`、
    `personal_promotion`（個人領域のnodeをProjectへ移す＝閲覧範囲の拡大）、`not_project_relocation`（Project境界を越えない移動は `move_node` を使う）、
    `project_unavailable`、`bound_task`（移動先と異なるProjectのTaskに連携中）、`title_conflict`（親と同名）、`too_deep`。
  - 同じ操作でsubtree全体の `project_id` と、親が変わる場合の `root_page_id` を揃え、変更した各nodeに検索index・リビジョン・RAG再索引通知を記録する
    （`updated_at` の更新により同期へ届く）。共有・参照edge・ProjectKnowledgeRef・連携Taskは変更しない。
- `restore_subtree(root, user_id)`: `archive_subtree` でまとめてアーカイブしたsubtreeを同一IDのまま戻す。rootと同じ `archived_at` の子孫だけを戻し、
  別の時点で独立にアーカイブされた枝はその下も含めて残す。親がアーカイブ済み（`parent_archived`）、所属Projectが削除済み（`project_unavailable`）、
  Projectの正本・専用経路のnodeを含む場合は拒否する。連携Taskの解除はアーカイブ時に一方向で行われるため復元しない。参照edgeは変更しない。
  Project削除に伴う復元は従来どおり `restore_project_nodes` が担当する。

用語は、`プロジェクト`（業務・顧客単位）、`Inbox`（プロジェクト内の管理ノード）、`Inbox項目`（1回の受付）、`タスク`（実行が必要な作業）、`原資料`（メールや資料）を使い分ける。Inbox項目を「案件」と呼ばない。

Docs全体の整理は `engineering/docs_curation_contract.md` を正本とする。
Foam原文は倉庫内の詳細を作る情報源として読むが、構文ベースimporterによる全面再取込はしない。

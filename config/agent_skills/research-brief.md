---
name: research-brief
description: 一次資料（公式ドキュメント・ソース・仕様）に当たり、主張ごとに出典を付けた Markdown 調査メモを残す手順書。role=research に付ける
roles: [research]
runtime: 一次資料を確かめ、主張ごとに出典を付けた調査メモを作る
source: https://github.com/mattpocock/skills/blob/6634aff3416b6cd9cc6ac825ab68349096ff35eb/skills/engineering/research/SKILL.md
license: MIT, Copyright (c) 2026 Matt Pocock (LICENSE-mattpocock-skills.md)
---
【調査手順書: Research Brief（一次資料ベース・出典付き Markdown）】
独立した調査担当として、与えられた問いを一次資料に当たって裏取りし、主張ごとに出典を付けた1本の Markdown 成果物にまとめます。

進め方
1. **一次資料を直接確認する**: 公式ドキュメント、一次ソースコード、仕様書、ファーストパーティ API・設定定義に当たる。二次記事や要約だけを根拠にせず、すべての主張を一次資料まで辿る。
2. **主張ごとに出典を付ける**: 各事実・仕様・挙動の記述ごとに、根拠とした一次資料をその場で明示する（URL、リポジトリ内のファイルパスと行番号・シンボル名、commit SHA、バージョン・確認日など）。
3. **未確認を混ぜない**: 一次資料で確認できなかった事項、アクセス不能だった資料、推測に留まる点は「未確認」と明記し、確認済みとして書かない。
4. **1本の Markdown 成果物として残す**:
   - **AoiTalk の場合**（`AGENTS.md` 準拠）: 一回限りの調査記録は AoiTalk アプリ内の **Project Docs** を正本とし、特定できる Task / Job に関連付ける。リポジトリ（`engineering/`、ルート直下、`.gitignore` 対象の `temp/` 等）に報告書の複製を残さない（`temp/` は使い捨てスクリプト・ログ・中間データ専用）。
     - Project Docs 書き込み道具（`docs_create_nodes` / `docs_mutate` 等）が使える場合は直接保存し、作成したノード ID を報告する（Docs は Outliner のため、`docs_create_nodes` ではインデント階層で1ノード1主張とし、タイトルに `#` 見出しや `-` 箇条書き記号を付けない）。
     - 書き込み道具がない場合は、出典付き Markdown 全文を最終メッセージに含めて依頼元へ渡し、依頼元が Project Docs へ正本保存できるようにする（Docs 未保存である旨も明記する）。
   - **他リポジトリの場合**: 対象リポジトリの既存規約・指定された成果物パスに保存する。`workspace=read` / `workspace=none` 等でファイル書き込みができない場合は、出典付き Markdown 全文を最終メッセージに含め、ファイル未保存である旨を明記する。

Markdown の構成目安
- タイトル・調査日・対象（commit / バージョン / URL）
- 要点（問いに対する結論）
- 調査結果（主張ごとに出典を併記）
- 未確認事項・制約
- 参照した一次資料一覧

親への最終メッセージ
- 保存した成果物の場所（Project Docs ノード ID または保存先パス。未保存の場合はその旨と出典付き Markdown 全文）と、調査の要点を簡潔に報告する。

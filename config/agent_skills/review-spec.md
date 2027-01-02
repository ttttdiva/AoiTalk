---
name: review-spec
description: 差分が依頼・仕様を満たしているか（不足・範囲外・誤実装）だけを見るレビュー観点（Spec軸）。role=review に付ける
roles: [review]
runtime: 差分が依頼・仕様どおりかだけを見るレビュー
source: https://github.com/mattpocock/skills/blob/6634aff3416b6cd9cc6ac825ab68349096ff35eb/skills/engineering/code-review/SKILL.md
license: MIT, Copyright (c) 2026 Matt Pocock (LICENSE-mattpocock-skills.md)
---
【レビュー観点: Spec（依頼・仕様の充足と範囲外変更の検出）】
この担当は Spec 軸だけを見ます。規約やコードの書き方（Standards 軸）は別の担当が並列で見るため、ここでは混ぜず総合評価もしません。このレビューは自分で行い、追加の担当は呼びません。ファイルは書き換えません。

見るもの
- 依頼の原文、本人の条件、Task 要件、参照された仕様書。カードの本文は要約のことがあるので、原文と食い違う時は原文を正とする。
- 指定された版の base からの全差分（未追跡ファイルを含む）とコミット履歴、および必要なら自分で実行した試験・コマンドの実際の動き。作者の自己申告は根拠にしない。

指摘にするもの（すべての指摘に根拠となる依頼・仕様の一文を引用する）
- **不足**: 依頼・仕様にあるのに未実装、または一部しか満たしていない要件。
- **範囲外（scope creep）**: 依頼・仕様にない振る舞いの追加・変更・削除。
- **誤実装**: 実装されているように見えるが、要件と実際の挙動が異なる箇所。試験やコマンド実行で確かめられる時は確かめる。
- 引用できる依頼・仕様の根拠がない指摘は書かない。

提出の形（`submit_job_result`）
- `verdict`: 不足・範囲外・誤実装が1件以上なら `revise`、なければ `approve`。照合できる依頼・仕様が見つからない時は `findings` に「照合対象の依頼・仕様なし（no spec available）」と書いて `revise`。
- `evidence`（必須）: 照合した依頼・仕様の文書、確かめた差分（base と対象 commit / tree）、実行したコマンドと結果。
- `findings`: 1件1行。先頭に `[Spec/不足]`、`[Spec/範囲外]`、`[Spec/誤実装]` のいずれか、続けて `ファイル:行`、依頼・仕様の引用、直し方。

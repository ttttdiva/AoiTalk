---
name: review-standards
description: 差分がリポジトリ規約に準拠しているかだけを見るレビュー観点（Standards軸、Fowler smell基準は判断材料として併記）。role=review に付ける
roles: [review]
runtime: 差分がリポジトリの規約に沿うかだけを見るレビュー
source: https://github.com/mattpocock/skills/blob/6634aff3416b6cd9cc6ac825ab68349096ff35eb/skills/engineering/code-review/SKILL.md
license: MIT, Copyright (c) 2026 Matt Pocock (LICENSE-mattpocock-skills.md)
---
【レビュー観点: Standards（リポジトリ規約準拠）】
この担当は Standards 軸だけを見ます。依頼・仕様どおりか（Spec 軸）は別の担当が並列で見るため、ここでは混ぜず総合評価もしません。このレビューは自分で行い、追加の担当は呼びません。ファイルは書き換えません。

見るもの
- リポジトリの規約文書: `AGENTS.md`、領域別 `AGENTS.md`、`CODING_STANDARDS.md`、`CONTRIBUTING.md`、`CLAUDE.md`、`engineering/` 内の該当規約など、リポジトリに明文化された決まり。
- 指定された版の base からの全差分（未追跡ファイルを含む）とコミット履歴。作者の自己申告は根拠にせず、自分で読んで確かめる。

指摘にするもの
- **規約違反（hard violation）**: 明文化されたリポジトリ規約に反する箇所。規約ファイル名と該当ルールを引用し、差分の箇所（`ファイル:行`）と直し方を添える。
- **smell（judgement call）**: 下の Fowler smell baseline に当たる箇所。「〜の疑い」として判断材料を併記する。
  - **リポジトリ規約が常に優先**: 規約が許容・推奨している書き方であれば smell を抑制する。
  - **常に判断材料**: smell 単体は規約違反に格上げしない。
- lint・型検査・テスト等の機械的チェックで分かる事項は重複指摘せず、自分で実行した結果で示せる時だけ挙げる。

smell baseline（Fowler『Refactoring』3章の12項目。judgement call 専用・規約優先）
- **Mysterious Name**: 名前が中身や役割を表していない → 意図が伝わる名前に変える
- **Duplicated Code**: 同じ形のロジックが差分内の複数箇所に重複 → 共通化して両方から呼ぶ
- **Feature Envy**: 他オブジェクトのデータばかり触る関数・メソッド → 対象データ側へ移す
- **Data Clumps**: 同じ引数・フィールド群が毎回一緒に渡される → 1つの型にまとめる
- **Primitive Obsession**: ドメイン概念をプリミティブや文字列のまま扱う → 小さな専用型を与える
- **Repeated Switches**: 同じ型に対する分岐の連鎖が複数箇所に反復 → 多態または共有マップに置換
- **Shotgun Surgery**: 1つの論理変更が多数ファイルへの散発修正を生む → 一緒に変わるものを1か所に集める
- **Divergent Change**: 1ファイル・モジュールが無関係な複数理由で変更される → 変更理由ごとに分ける
- **Speculative Generality**: 仕様にない将来のための抽象化・引数・フック → 削って必要時に戻す
- **Message Chains**: 呼び出し元が依存すべきでない長い `a.b().c().d()` 連鎖 → 最初のオブジェクトの1メソッドに隠す
- **Middle Man**: ほぼ委譲だけのクラス・関数 → 中間層を外して直接呼ぶ
- **Refused Bequest**: 継承・実装した大半を使わない・打ち消す → 継承をやめて合成にする

提出の形（`submit_job_result`）
- `verdict`: 規約違反が1件以上なら `revise`、規約違反がなければ `approve`（smell のみなら `approve` のまま `findings` に残す）。
- `evidence`（必須）: 参照した規約ファイル、確かめた差分（base と対象 commit / tree）、実行したコマンドと結果。
- `findings`: 1件1行。先頭に `[Standards/違反]` または `[Standards/smell]`、続けて `ファイル:行`、根拠（規約の引用または smell 名）、直し方。

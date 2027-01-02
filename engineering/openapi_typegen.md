# OpenAPI → TypeScript 型生成パイプライン

Rust の操作仕様と Python の登録済み操作・Pydantic モデルを合わせた API は、
`contracts/openapi/fastapi.json` を Web と Native Mobile が共有する唯一の正本とする。
手書き DTO やクライアントごとの API 複製を正本にせず、backend の変更を決定論的な
生成 artifact へ伝搬させる。

## 正本と生成 artifact

```
apps/server (schemars) + src/api/operations (Pydantic)
        │ app.openapi()（サーバー起動なし）
        ▼
scripts/generate_openapi.py
        │ 決定論的（キー順ソート）
        ▼
contracts/openapi/fastapi.json       … 共有 OpenAPI 正本
        ├─ frontend/openapi.json      … Web 互換 artifact（同一スキーマ）
        │    └─ frontend/src/lib/api-types.gen.ts  … Web 生成型
        └─ mobile/src/types/api-types.gen.ts       … Native Mobile 生成型
contracts/openapi/personal-features.json … 個人版の機能だけが足す経路と型
        └─ frontend/src/lib/api-types.personal.gen.ts
```

## 個人版の機能の契約

`src/feature_modules/`(CrowdWorks・SNS)と `src/special_routes/` が足す経路は、配布版と共有する契約に載せない。
`feature_modules` の分は `generate_openapi.py` の引数なし実行(と `--canonical-only`)が `personal-features.json` に分けて書く。
個人版の機能を扱う画面は、共有の型と個人版の型を合わせた `frontend/src/lib/api-types.personal.ts` を参照する。
Mobile の型生成は両方の契約を合わせて読むため、出力は全量のまま変わらない。全量の仕様書が要るときは
`generate_openapi.py --include-personal --output <出力先>` を使う。

`frontend/openapi.json` は既存 Web の `npm run typegen` を保つための派生 artifact であり、
Mobile の入力ではない。Mobile の `mobile/scripts/generate-api-types.mjs` は必ず共有正本を
読み、Mobile 専用の出力先へ型を生成する。いずれの JSON / `.gen.ts` も手編集しない。

## 再生成手順

Rust や Python で API を変更したら、リポジトリルートで次を実行する。開発用に Web の型生成ツールを準備しておく。生成には同じバージョンのネイティブ拡張が必要。

```powershell
$env:PYO3_PYTHON = (Resolve-Path venv/Scripts/python.exe).Path
$env:AOITALK_NATIVE_PROFILE = "debug"
cargo build --locked -p aoitalk-py
if ($LASTEXITCODE) { throw "ネイティブ拡張をビルドできません" }

# 1. 共有 OpenAPI 正本だけを更新（Mobile / contract の通常入口）
venv\Scripts\python.exe scripts/generate_openapi.py --canonical-only

# 2. Web 互換 artifact も更新する場合（canonical + frontend/openapi.json）
venv\Scripts\python.exe scripts/generate_openapi.py

# 3. Web の型を再生成（frontend/src/lib/api-types.gen.ts）
cd frontend
npm run typegen
cd ..

# 4. Native Mobile の型を再生成（mobile/src/types/api-types.gen.ts）
cd mobile
npm run api:typegen
cd ..

# 5. Product Contract の operationId / route / scope / transport を検証
venv\Scripts\python.exe scripts\validate_mobile_product_contract.py
```

`--canonical-only` は共有正本だけを更新し、`scripts/generate_openapi.py` の引数なし実行は
共有正本と `frontend/openapi.json` の両方を更新する。Mobile 型生成は
`frontend/node_modules/openapi-typescript` を共有実行環境として利用するため、frontend の
依存を先にインストールしておく。どのコマンドも uvicorn 等のサーバーを起動しない。

- 出力は**決定論的**（辞書キーを再帰的にソート）で、同じ backend から再実行しても drift
  が出ない。 `npm run typegen` / `npm run api:typegen` は生成ヘッダーも付与する。
- API 型を直したい場合は backend の Pydantic response/request model と共有正本を更新して
  再生成する。生成された型ファイルの手編集や、frontend と mobile の片方だけへの API 型の
  手動複製は禁止する。

## 配信と生成の境界

`contracts/openapi/fastapi.json` のファイル名と既存の operationId は既存の型生成・外部連携との契約として維持する。起動時に FastAPI の import や旧 Web サーバーへの問い合わせは行わない。認証・検証・入力の必須条件は `src/api/operations`、公開するスキーマの組立ては `src/api/operation_schema.py` が所有する。Rust が直接処理する API は `apps/server/src/contract.rs` と `crates/core` の型を参照する。

| 利用側 | 契約と実装 |
| --- | --- |
| SolidJS | `apps/web/src/openapi.ts` から既存の生成型を型として参照する。実行時は `platform.ts` を経由し、同じ origin の API に接続する。 |
| Android | Kotlin の API 実装と `contracts/product-contract.json` の権限、操作 ID、オフライン条件を照合する。旧 Mobile 用 TypeScript は更新前データと旧契約の比較にも使用する。 |
| 旧 Web | `frontend/src/app/api` の経路は移行元の比較対象。同一の変更を新しいサーバーと旧 Web の両方で受理・保存する構成を作らない。 |
| Enterprise | 個人向けの操作と画面を除外し、配布時に生成型と公開経路の一致を検査する。 |

生成はサーバーや実 DB を起動せずに行う。既存メソッドの消失を防ぐには `scripts/generate_openapi.py --baseline contracts/openapi/fastapi.json` を使用する。その後、追加の必須項目、認可、競合時の応答、WebSocket の変更もテストする。比較時に一時出力が必要なら `temp/` の専用領域を使う。

## 型の参照

```ts
import type { components, paths } from './openapi';

type Schemas = components['schemas'];
type DispatchBody =
  paths['/api/conversations/{session_id}/dispatch']['post']['requestBody']['content']['application/json'];
```

- 応答が未定義のときは保存側の型と認可境界を確認し、必要な `response_model` を登録して再生成する。
- `openapi-typescript` でサーバー側の既定値が必須に見える場合、利用側で送信の省略条件を型にする。生成したファイルの手編集や lint のための書き換えは行わない。
- `scripts/check_migration_contract.py` は一覧・非公開メソッド・別名・旧クライアント参照などの変更を検出する。差分が生じたら `--list` で所有領域を照合し、`--candidate` が出力する新しい比較基準を確認してから更新する。

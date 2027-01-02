# Enterprise scope and distribution

この文書は、AoiTalk Enterprise の**機能範囲**と**配布方式**を分離して判断する正本です。
`README.enterprise.md` は運用runbook、`src/features.py` と
`engineering/feature_distribution_matrix.md` はruntime capabilityの正本です。

## 結論

Enterprise は Personal 版の全機能入りではありません。会社サーバー上で、社内の
project / task / schedule / document / file / chat / code-maintenance を扱うための
curated profileです。Personal・趣味・media・voice・外部consumer連携を除外し、
認証・権限・永続化・監査・安全な更新を追加します。

通常の配布物は sanitized-source handoff です。完全なrestricted-network dependency closureは
Enterpriseの普遍要件ではなく、対象環境にair-gap/no-network要件がある場合だけ選ぶ配布variantです。

## 判断根拠

この判断はrepositoryで追跡できる次の履歴に基づきます。別途、顧客契約・受入仕様・RFP等で
これより強い要件が確認された場合は、その一次資料をこの文書へ追加して再判定します。

| 時点 | commit | repository上の意味 |
| --- | --- | --- |
| 2026-01-09 | `e5d9afbc4c5a2b00156db5825234602db17898a3` | Enterprise profileを「コード保守向けの最小機能」として導入。個人向け・娯楽向けの機能を無効化し、code agentを有効化 |
| 2026-06-16 | `22e373dc5c4b0fef1309b6a664397f0b0c94328a` | 社内project/task/schedule/document検索をcompany serverで扱い、個人・趣味機能を除くEnterprise説明を導入 |
| 2026-08-31 | `9b25bdeb429dfac2515d945aee5642269a922c86` | Windowsはsanitized sourceをhandoffし、production buildはtarget Linuxで行う二段階方式を明文化 |
| 2026-09-05 | `0cfb93826bff6a92acfcc0ea231d97a353ee449a` | restricted-network用の`OfflineInputRoot` companionを任意機能として追加 |
| 2026-09-16 | `8f6464838a4869f61e728cb041cf250bc2c7c01e` | complete offline producerを通常経路へ変更。ただし、それ以前のEnterprise要件にair-gapを必須化する一次資料はrepository内で確認できない |
| 2026-09-22 | `76d5e4371c01c2cfb139e0b04a23159e1e943a09` | Windows Docker不在時のWSL2 Docker fallbackをoffline producerへ追加 |
| 2026-09-22 | `aed030ad6cdc47273833f3c4911724b68dbcdbee` | optional offline producerのnpm bundled dependency判定を修正 |

`contracts/product-contract.json` の `offline` はmobile clientのcache / queue / reconnect契約であり、
Enterprise releaseをair-gap配布にする契約ではありません。

## A. Enterpriseに必要

### Product capability

- company server上のworkspace、project、task、status、due date、calendar、notification
- chat、社内document/file管理、検索、reporting
- project-management / filesystem / skills / code-maintenance assistant
- Enterprise profileで明示された`code_agent`
- user authentication、project/workspace scope、role/permission enforcement
- PostgreSQL/Qdrant等のdurable state、schema migration、backup/restore、transactional update/rollback
- secrets管理、HTTPS、監査可能なbuild/runtime verification
- Personal機能をUI表示だけでなくbackend capabilityでもfail closedにすること

### Distribution and operations

- canonical remote `origin/main` のexact commitを固定すること
- launch checkoutの未commit変更を混入させないisolated snapshot
- sanitized source、branding、import closure、secret/personal-data exclusion
- manifest、SHA-256 coverage、source commit/provenance binding
- target Linux上でのproduction image build、startup、HTTPS、persistence、machine verification
- 現在唯一保守されているdeployment pathとしてのtarget-side Docker/Compose
  - Dockerは現行運用実装として必要であり、Enterprise product capabilityそのものではない

## B. Enterpriseから除外すべき

### Personal / consumer capability

- 個人向けの対話入出力（読み上げ・聞き取り）と、そのための個人Windowsソフト連携
- 外部の会話・娯楽サービス連携、consumer向けの収集機能
- 個人向けの画像生成ツール連携
- Personal remote-server/mobile固有機能
- Personal版の全機能を「コードに存在する」という理由だけでEnterpriseへ同期すること

独立アプリとして提供する機能は、Enterprise除外対象ではなく41のcodebaseに存在しない。
Apps画面から外部リンクするだけである。過去の版が作ったDBテーブルは削除せず保持するだけで、
41 runtimeからは使用しない。

### Universal release requirementとして不要

- 通常の`Enterprise.bat`でWSL2を起動すること
- 通常releaseごとにDocker producerを起動すること
- 全OCI imageをproducer PCへ大量取得すること
- APT offline closure、Python wheelhouse、npm offline cacheを毎回生成すること
- `--network=none` build proofを全Enterprise配布の完成条件にすること
- source-only/sanitized-source handoffを不完全なEnterprise配布と扱うこと
- standard external backendしか使わない環境でもROCm vLLM、CUDA SGLang、llama.cppを一括取得すること

## C. 要件確認が必要

- 対象顧客・siteでair-gap / restricted-networkが必須か
- offline handoffで必要なinference backend
  - `external`
  - `gemma-vllm` (AMD/ROCm)
  - `sglang-cuda` (NVIDIA/CUDA)
  - `deepseek-llamacpp`
- EnterpriseAssistant PC Bridgeを全配布へ常に含めるか
- Active Directory transportを標準要件にするか
- native Agent execution / autonomous agent runtimeを許可するか
- Docker以外のtarget runtimeを保守対象にするか
- optional manual MediaOps / EngagementOpsの具体的範囲

判断保留項目は「実装済みだから必要」と扱いません。対象環境、operator、hardware、network、
security policy、acceptance testを一次資料で確認した後にAまたはBへ移します。

## Offline producerの評価

| 項目 | 通常Enterprise | restricted-network variant | 判定 |
| --- | --- | --- | --- |
| WSL2 | 不要 | Windows Docker不在時の実装fallback | 通常はB、offline実装手段としてC |
| Docker Engine (producer) | 不要 | no-network proof生成に必要 | 通常はB、offlineでは条件付きA |
| Docker/Compose (target) | 現行の正式deployment path | 同じ | 現行運用としてA |
| OCI image取得 | targetが必要pinだけ取得 | selected backendを含むclosureが必要 | backend選択はA、全backend一括はB |
| APT offline closure | 不要 | targetがapt repositoryへ接続できない場合だけ必要 | 条件付きA |
| Python wheels | 不要 | targetがpackage indexへ接続できない場合だけ必要 | 条件付きA |
| npm offline cache | 不要 | targetがnpm registryへ接続できない場合だけ必要 | 条件付きA |
| no-network build | 不要 | air-gap acceptanceとして必要 | 条件付きA |

## 依存ZIPの範囲と削減

依存ZIPは選択した inference backend が起動する image だけを持ちます。既定は `external` で、次の3つは
`-DependencyBackend` で明示した場合だけ含めます（2026-12-24 に public manifest の圧縮 layer を合計した実測）。

| image | backend | 圧縮サイズ |
| --- | --- | --- |
| `lmsysorg/sglang` | `sglang-cuda` | 13.26 GiB |
| `rocm/vllm` | `gemma-vllm` | 9.62 GiB |
| `ghcr.io/ggml-org/llama.cpp` | `deepseek-llamacpp` | 0.29 GiB |

常に含む image（PostgreSQL、Qdrant、Caddy、busybox、curl、Node / Python の build base）の合計は
0.36 GiB です。APT / Python / Rust / pnpm の入力はここに含みません。producer、offline validator、
updater、deploy launcher は、manifest の `offline_build.backends` と依存ZIPの pin 集合を同じ規則
（`deploy/enterprise/dependency_set.py`）で照合します。

## 現在の配布契約

### 既定

```bat
.\Enterprise.bat
```

- sanitized-source handoffのみ生成
- Docker / WSL2 / OCI大量取得 / offline closure生成なし
- manifestは`offline_build.enabled=false`, `mode=none`
- target serverでpinned dependenciesを取得しproduction buildを実施

### 明示的なrestricted-network variant

```bat
.\Enterprise.bat -Offline
```

- source の handoff ZIP と、source ZIP から分離した依存ZIP（receipt 付き）を生成
- 依存ZIPは `dependency_key`（依存定義ファイル・image pin・NodeSource pin・backend）に結び付く。
  source だけの変更では再利用し、依存が変わった時だけ Docker/Buildx の取得と no-network build proof を行う
- 依存の不一致・改変された依存ZIPは拒否する

別の場所にある依存ZIP、または検証済みの未梱包の入力を使うときは、次を使います。

```bat
.\Enterprise.bat -DependencyZip <ZIP>
.\Enterprise.bat -OfflineInputRoot <directory>
```

## 変更gate

将来、Personal側の機能やoffline資材をEnterpriseへ追加するときは、少なくとも次を記録します。

1. 利用者と業務use case
2. capabilityを有効にするEnterprise要件の一次資料
3. data/secret/network/security boundary
4. target hardwareとbackend
5. positive/negative acceptance test
6. package size、download時間、storage、update/rollbackへの影響
7. A/B/C分類の更新

この記録なしに「Personalにある」「実装済み」「全部入りが完全版」という理由で同期しません。

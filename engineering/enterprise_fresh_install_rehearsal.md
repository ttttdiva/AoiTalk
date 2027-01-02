# Enterprise 新規構築の確認手順(開発側)

会社サーバーをまっさらから構築する手順の正本は配布物の `START_HERE.md`
(`deploy/enterprise/setup/`)。会社 PC の担当は、作業の結果を `notes` コマンドの作業メモ
(雛形は同じフォルダの `FIELD_NOTES.template.md`)に残し、開発側はそのメモを基に直す。この文書は、開発側がその手順を **配布前に確かめる** 方法をまとめる。
配布物には含めない。

## 1. 自動テスト(Windows / Linux)

```
venv\Scripts\python.exe -m pytest tests/test_enterprise_fresh_install.py --noconftest ^
    --basetemp <repo 内の絶対パス> -p no:cacheprovider
```

`/mnt/` 配下(WSL)で実行する場合は `--capture=sys` を付ける。このテストは配布物の展開を
偽物にする。製品の ZIP 検証(manifest の厳格な契約)を本物で通すのは、次の予行演習だけである。

## 2. コミットから合成した配布物での予行演習

```
pwsh -NoProfile -File tests/enterprise_fresh_install_rehearsal_release.ps1 -OutputDirectory <新規フォルダ> [-Commit <コミット>]
python3 tests/enterprise_fresh_install_rehearsal.py --release <上のフォルダ>/release --work <新規フォルダ>   # Linux
```

ブランド置換・manifest・SHA256SUMS・source の hash は、そのコミットのビルダーの本物の関数を使う。
合成なのは次の部分で、実配布物・実サーバーの確認の代わりにはならない。

- 依存同梱 ZIP(companion)は中身の無い代用品。PC Bridge は入れない。
- 旧ビルダーでは境界化パッチを適用しない(通るかどうかは `release-report.json` に記録する)。
  `edition.py build` を使うビルダーでは build を実行し、不合格なら記録して、境界化していない
  source で演習を続ける。
- モデルは固定版の名前だけを保った数百バイトの代用品。
- 配布検査の合格記録(`edition_verification`)は演習側で作る。
- Docker・router・画面・bootstrap は偽物。

## 3. 実配布物で確かめる項目

上の演習では確かめられないもの。配布候補ごとに上から順に行い、どれかが不合格ならそこで止める。

| # | 項目 | 合格条件 |
| --- | --- | --- |
| 1 | `python scripts/edition.py audit` | 0 件 |
| 2 | `Enterprise.bat -Offline -Clean` | handoff と companion の組が出る。`START_HERE.md` が ZIP 直下にある |
| 3 | `python scripts/edition.py verify <handoff.zip> --prefix source/` | 0 件 |
| 4 | manifest の `edition_verification` | ビルダーが書いている(下の「配布物が満たす契約」)。無い配布物は `verify` が拒否する |
| 5 | 予行演習(上の 2.)を配布候補のコミットで再実行 | `result` が `as-expected` |
| 6 | Linux 検証機(Docker・Compose 2.30 以上)に旧版を置き、`inspect` → `verify` → `plan` → `execute` | すべて exit 0。companion の検査が本物で合格する |
| 7 | `screens --also-old-openapi <開発 repo の contracts/openapi/fastapi.json> --also-old-public <同 apps/web/public>` | 旧版に無い個人版専用の URL も含めて 404 |
| 8 | `checklist` の全項目を実画面で確認して `record` | 一般社員と管理者の両アカウントで必須項目がすべて pass(4 機能: `feature-masking` / `feature-cloud-request` / `feature-skill` / `feature-people-chat`)。検証機では模擬の送信先を使い、任意項目の `feature-masking-review` / `feature-cloud-request-review` も確かめる |
| 9 | 復元の訓練: もう一度旧版を置き、`execute` を途中で失敗させて `restore` | 旧版が起動し、旧データが読める |
| 10 | 会社 PC・会社サーバーでの通し 1 回(持ち主と会社側 Codex) | `START_HERE.md` のとおりに `finalize` まで。`field-notes.md` が返ってきて、失敗と直すべき点を次の版へ反映できる |

### 配布物が満たす契約

- ビルダーは、配布検査(`edition.py build` と `verify --built`)に合格した時だけ、`New-HandoffManifest` の
  返り値の中に次の1項目を書く。検査を実行しないビルダーは書かず、`verify` はその配布物を止める。
  後から `$manifest` だけに足すと、依存 ZIP の照合に使う manifest の内容と合わなくなる。

  ```powershell
          edition_verification = [ordered]@{ status = "pass"; findings = 0; source_tree_sha256 = (Get-EnterpriseSourceTreeDigest $SourceRootPath) }
  ```

- `source_tree_sha256` は、ビルダーの `Get-EnterpriseSourceTreeDigest` と製品の `offline_inputs.source_tree_digest`
  が同じ並び(小文字化したパスの文字コード順)で数える。
- ZIP 直下の `START_HERE.md` は `deploy/enterprise/setup/START_HERE.md` の写しだけにする。別の手順を
  書き出す処理を足さない(`verify` の `start-here` が止める)。版ごとの要約は別のファイル
  (`release_guide.py` が作る `release-notes.json`)に書く。
- `update-on-server.sh` が要求する helper は、すべてビルダーの必須一覧にも載せる。
- 依存 ZIP の名前と SHA-256 は handoff の manifest が決める。手順書やセットアップ側に固定しない。

## 4. モデル

固定版は `deploy/enterprise/setup/models.json`。版を替える時はファイル名・サイズ・SHA-256・
revision を取得元で確かめて一緒に更新する。

主モデル候補の Glimmer 1.5(4 ビット GGUF)は `candidate` として持ち込みと router での応答確認まで
できる。必須モデルは製品側の契約(ビルダー・`update-on-server.sh`・`deploy-compose.sh`・
`.env.example`・`compose.external.yml`)が `qwen3.8-27b` と `qwen3.8-flash-next` に固定しているため、
差し替えるにはそれらを一緒に変える必要がある。router の llama.cpp が Glimmer 1.5 に対応していることも
先に確かめる。

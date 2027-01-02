# AoiTalk 用 Firecrawl Local 0.1.1

対象は crates.io の `firecrawl-local-0.1.1.crate`（AGPL-3.0）です。元アーカイブの SHA-256 は `5a0f837d8b3687aab45c6d4ad5c2dddf21849c883501e24145df4c32787be964` です。パッチでは、既存ロック済みの `rustls-native-certs` を直接依存に追加します。全依存がキャッシュされていない場合は、パッチ適用後に `cargo fetch --locked` で揃えてください。
[公式アーカイブ](https://static.crates.io/crates/firecrawl-local/firecrawl-local-0.1.1.crate)

## オフラインビルド

Job で使用したツールチェーンは Windows x64 の Cargo / Rust 1.94.0 です。アーカイブを `$archive` に、空の作業ディレクトリを `$scratch` に、checkout の絶対パスを `$checkout` に指定します。以下を作業専用の PowerShell プロセスで実行します。

```powershell
$expected = '5a0f837d8b3687aab45c6d4ad5c2dddf21849c883501e24145df4c32787be964'
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $archive).Hash -ne $expected) {
    throw 'Firecrawl Local 0.1.1 crate の SHA-256 が一致しません'
}
tar.exe -xf $archive -C $scratch
if ($LASTEXITCODE -ne 0) { throw 'crate の展開に失敗しました' }

$source = Join-Path $scratch 'firecrawl-local-0.1.1'
$patch = Join-Path $checkout 'resources/firecrawl-local/0.1.1-aoitalk-egress.patch'
$env:GIT_CEILING_DIRECTORIES = $scratch
git -C $source -c core.autocrlf=false apply --whitespace=error $patch
if ($LASTEXITCODE -ne 0) { throw 'パッチの適用に失敗しました' }

$env:TEMP = $scratch
$env:TMP = $scratch
$env:TMPDIR = $scratch
cargo build --offline --locked --manifest-path (Join-Path $source 'Cargo.toml') --target-dir (Join-Path $scratch 'target') --bin firecrawl-local -j 4
if ($LASTEXITCODE -ne 0) { throw 'Firecrawl Local のビルドに失敗しました' }
```

## 起動と検証

- `web_acquisition.firecrawl_local.binary_path` と `patched_sha256` に確認済み実行ファイルの絶対パスと SHA-256 を設定します。管理者は既存の `PATCH /api/settings` で `key` と `value` を指定できます。Chrome の場所を自動検出できない環境では `chrome_path` も設定します。Manager が確認済み SHA-256 を照合し、認可ブリッジと子プロセスを起動します。ビルド環境が変わると実行ファイルの SHA-256 も変わり得ます。
- `AOITALK_FIRECRAWL_EGRESS_TEST_BINARY` と `AOITALK_FIRECRAWL_EGRESS_TEST_CHROME` に実行ファイルの絶対パスを設定し、`tests/test_web_acquisition_firecrawl.py -k patched_firecrawl_process` を pytest で実行します。テストは専用ホスト名だけをループバックに割り当て、本番のブリッジはループバック宛ての認可を拒否します。
- HTTP は各リダイレクトを個別に認可します。Chrome は捕捉したリクエストを Rust へ渡し、認可されたリクエストのレスポンスを CDP で受け取ります。Chrome の SOCKS プロキシはすべての接続を拒否します。Rust の送信側は認可された IP を解決結果として固定し、元の URL の HTTP authority と TLS の検証を維持します。
- HTTPS の検証は OS の信頼アンカーを読み込んだ Rustls が行います。TLS 検証中のネットワーク取得は使いません。必要な中間証明書は接続先が提示する必要があります。Windows x64 の検証済みビルドは `artifacts/firecrawl-local/aoitalk-0.1.1-windows-x64-offline-tls/firecrawl-local.exe` で、SHA-256 は `e56944e56b3e259e2e6dd5fa10dae7573a57a17044f908703f5ca1fb0fd3f7f7` です。
- 単一ページの Chrome 描画では、同じスキーム・ホスト・ポートのサブリソースをリクエストごとに認可します。メインフレームの移動と内蔵 HTTP のリダイレクトには取得対象 URL の完全一致が必要です。
- Crawl は 0.1.1 の Rust 正規表現とパススコープを巡回と送信で共有します。種 URL は上流の規則に従って別に扱い、ルートの `robots.txt` と `sitemap.xml` は取得前に操作のオリジンで認可します。既定のパススコープ外への Crawl のリダイレクトと追加通信は拒否されます。

公開比較を再現するには、`AOITALK_FIRECRAWL_BINARY` と `AOITALK_FIRECRAWL_CHROME_PATH` に実行ファイルの絶対パスを設定します。`AOITALK_LIVE_FIRECRAWL=1` と `AOITALK_MEASURE_PUBLIC_ACQUISITION=1` を設定して `python -m pytest -q -s tests/test_web_acquisition_firecrawl_live.py` を実行します。試験は固定の公開静的ページ・JavaScript ページ・PDF を共通サービス経由で各方式3回取得し、本文品質、所要時間、子孫を含むピーク RSS を JSON で表示します。

# Mobile Auto Update Standard

AoiTalk mobile の自前配布APKと自動更新に関する標準。

## 基準

- `apps/mobile/release.json` がAndroidの版と署名証明書の正本。Gradleは `versionName`、`versionCode`、`applicationId`、`certificateSha256` を読み込む。
- 同じversionのAPKを上書きしても、インストール済みアプリは更新を検知しない。
- 配布メタデータは公開用Publicリポジトリ `ttttdiva/AoiTalk` の `latest.json` を参照する。
- APK asset名は `aoitalk-mobile.apk` に統一する。
- APKビルドと公開は `scripts/build_apk.bat` または `scripts/build_apk.sh` を使う。
- Androidの更新導線は日本語表示にする。
- 公開版のアプリIDは `com.aoitalk.mobile`。`.workspace` 接尾辞を持つdebug版は独立した確認用アプリとして扱う。
- Android 9（API 28）以上が対象。旧署名のままの版（0.1.403以前）には上書き更新できないため、アンインストールしてから入れ直す。
- Kotlin / Compose を `apps/mobile` からビルドする。ネイティブライブラリがある場合は配布に必要な `arm64-v8a`、エミュレーター検証には追加で `x86_64` の各ライブラリを検査する。
- `scripts/build_apk.bat -PublishOnly` / `scripts/build_apk.sh --publish-only` は、同じversionの既存APKを再buildせず公開する明示経路である。隣接する immutable manifest と別ファイルのQA承認markerが無い場合は停止する。

### Windows APK launcher

Windowsではリポジトリルートから次を通常入口として実行する。

```bat
cmd /d /c scripts\build_apk.bat
```

通常実行は公開を行わないbuild-onlyである。launcherは設定済みの`origin`から実際の`origin/main`をfetchして固定snapshotを作り、snapshotの`apps/mobile/release.json`のversionName/versionCodeを使ってAPKとimmutable manifestを生成する。起動checkoutの未commit変更、別branch、index、untracked fileはbuild sourceに使わず、元のGit状態を保持する。 Windows launcherはGit 2.49以降の `clone --revision` を使って、ローカルmain refを作らない detached snapshot とする。Jobの統合先ref保護を解除する必要はない。

PowerShell 7.4 以上、Git 2.49 以上、JDK 17、既存のAndroid SDK、リポジトリの `venv\Scripts\python.exe` を使う。Gradle Wrapperは8.14.3の配布URLとSHA-256を固定。Git Bashの `scripts/build_apk.sh` もWindowsの同一ランチャーへ委譲し、既定ではローカルビルドだけを行う。署名に使うWindows CurrentUser DPAPIを利用できる環境が必要。

固定snapshot、一時ファイル、Gradle作業領域とロックは、物理パスを検証した起動元リポジトリ内の `temp\a<repo hash>` に隔離する。所有者markerとnonceを照合してから、この起動で使用した領域だけを回収する。公開候補は `artifacts/releases/mobile/v<versionName>/aoitalk-mobile.apk` に置く。

`scripts/check_mobile_release_gate.ps1 -Base <base> -Target <target>` で `apps/mobile/`、`crates/core/`、`crates/android/`、共有資産と旧Mobile領域の差分を確認する。比較元が移行前のコミットであれば履歴中の `mobile/app.json` を読み取る。移行先では両方の版の増加と署名証明書の一致が必要。削除や改名も検査対象に含む。

release gateのbaseを指定しない場合、first-parent上でtargetよりversionとversionCodeがともに低い直前の異versioncommitを自動選択する。同じversion/versionCodeの追随commitはスキップする。履歴が不正、rollback、候補なし、または増分が不完全な場合は停止するため、明示的な`-ReleaseBase <commit>`（`-Base <commit>` alias）または`AOITALK_MOBILE_RELEASE_BASE`を指定して再実行する。`-ReleaseBase`指定は同名環境変数より優先する。

## latest.json

公開用Publicリポジトリの `latest.json` は次の形にする。

```json
{
  "mobile": {
    "version": "0.1.0",
    "url": "https://github.com/ttttdiva/AoiTalk/releases/download/v0.1.0/aoitalk-mobile.apk",
    "notes": "更新内容",
    "date": "YYYY-MM-DD",
    "bytes": 12345678
  }
}
```

`mobile.bytes` は後方互換のため任意項目である。存在する場合は、公開した
`aoitalk-mobile.apk` の実ファイルサイズを表す正の安全な整数（byte単位）にする。
release entrypoint はmanifestや手入力の値を使わず、アップロード対象と同じAPKから
canonicalな値を取得する。古いmetadataで `bytes` が無くても、version/url/notes/date
が有効なら更新チェックは継続する。`bytes` が欠落または不正な場合も、サイズ行だけを
省略して更新を提示する。

## 更新チェック

モバイルアプリ側は以下を満たす。

- 現在版は `BuildConfig.VERSION_NAME`、更新候補の版は `latest.json` の `mobile.version` を読む。
- `latest.json` はキャッシュを避けて取得する。
- `mobile.version` が現在より新しい場合だけ更新ありと扱う。
- セマンティックバージョンは `major.minor.patch` の数値比較にする。
- 通信失敗、JSON不備、メタデータ未公開はクラッシュさせず、更新なしとして扱う。
- `mobile.bytes` が正の安全な整数の場合、Androidの更新Alertに `約 NN MB` を表示する。
  `NN` は `ceil(bytes / 1,000,000)` とし、versionとnotesは従来どおり残す。
  欠落、0、負数、文字列などの場合はサイズ行を省略し、更新提示は継続する。
- 更新Alert、失敗、フォールバック表示は日本語にする。

ユーザー表示文言の標準:

- タイトル: `アプリの更新があります`
- キャンセル: `後で`
- 実行: `更新する`
- 失敗: `ダウンロードに失敗`
- フォールバック: `ブラウザで開く`

### ダウンロード開始後の表示

Androidで `更新する` を選び、DownloadManagerへのenqueueが成功した時は追加の成功Alert／
モーダルを開かず、アプリ内の進捗表示（進捗バー、受信byte/総量/%、総量不明時は不定進捗）で
完了まで案内する。完了後はアプリ内の操作から、署名等を検証済みのインストーラーIntent
（FileProvider）を起動する。enqueueが失敗した場合だけ失敗Alertを表示し、`ブラウザで開く`
のフォールバックを提供する。更新の開始・進捗・完了・失敗はアプリ内だけで完結させ、
更新用のnative notificationは表示しない。

## Android native installer

APKインストーラーは以下を満たす。

- `android.permission.REQUEST_INSTALL_PACKAGES` を含める。
- Android `DownloadManager` を使い、アプリ内の進捗表示と完了後のインストーラー起動で完結させる。
- 既存の同名APKを削除してからenqueueする。
- ファイル名は `aoitalk-mobile-update.apk` のように固定する。
- MIME type は `application/vnd.android.package-archive` にする。
- DownloadManager の通知は `VISIBILITY_HIDDEN` とし、更新用の通知は表示しない。APKはアプリ専用領域に保存され、完了後のインストールはアプリ内の操作から署名等を検証済みのインストーラーIntent（FileProvider）へ渡す。Android 13以降の通知権限は更新フローの前提にしない。

### Compose APKと署名の照合

1. 固定snapshotで `:app:lintRelease`、`:app:testReleaseUnitTest`、`:app:assembleRelease` を実行し、R8処理済みの未署名APKを作る。署名前に `verify_mobile_apk.ps1 -RequireUnsigned` がアプリID、版、minSdk 28、debuggable無効、更新用権限、非公開FileProvider、更新処理のDEXクラスを検査する。署名前と配布候補の両方で `scripts/stage_mobile_runtime.py --verify-apk` を実行し、固定再生パッケージ、実行用ブリッジ、ライセンス、4 ABI のネイティブライブラリとチャット背景の一致も確認する。
2. 未署名APKは構造検査の前後と署名直前に同じSHA-256を要求する。署名処理は受け取ったSHA-256を保護された作業領域のコピーと照合し、差し替え時には停止する。署名の直前にsnapshotとrelease gateを再確認する。`scripts/sign_mobile_apk.ps1` が既存の保護済み署名情報を解決し、現行の署名鍵だけで署名したAPKを作る。署名元が未設定・不一致の場合は停止する。鍵やパスワードをリポジトリ、ログ、引数、環境変数に格納しない。
3. `scripts/mobile_release_manifest.py verify-apk --project-root . --apk-path <apk>` が完成物の版、更新機能、署名を再検証する。署名はV3で、署名者が `certificateSha256` の証明書1件だけであることを要求する。非公開の通知受信用コンポーネントも確認する。参考資料は [apksigner](https://developer.android.com/tools/apksigner)。
4. 更新時は従来のアプリIDを保つ。現行版をインストールした検証用エミュレーターで、データ消去やアンインストールを行わずに更新し、ログイン状態・ローカルデータ・未同期内容が保全されることを確認する。合成アプリの署名試験と製品の復元試験を区別する。APKのハッシュが変わればエミュレーターでのQAをやり直す。

## Release と merge

Mobile APK を公開する場合は次を同時に満たす。

公開対象のversion/versionCode変更と必要なMobile修正をcommitし、意図したrelease commitが`origin/main`に存在する状態にしてからbuildする。通常はbase指定を手動で準備せず、launcherがfixed `origin/main` snapshot上で自動選択する。build成功時のimmutable manifestは解決したbaseと固定targetのMobile release gate結果を保持する。

1. `apps/mobile/release.json` の `versionName` と `versionCode` をリリース版へ更新し、対象commitを`origin/main`へ反映する。
2. `pwsh -NoProfile -File scripts/check.ps1 -Scope Android` と比較範囲を指定した上記のrelease gateを通す。
3. リポジトリルートで `cmd /d /c scripts\build_apk.bat` を実行し、ローカルの検証済みAPKを生成する。この実行では公開しない。
4. [Android 実UI QA](android_emulator_qa.md) に従ってエミュレーターで認証済みの対象フローと更新時のデータ保持を確認したらQA完了とし、担当者が[QA 承認マーカー](#qa-承認マーカー)を作成する。実機確認は任意で、実機が使用中・未確認でも配布を止めない。
5. QA済みartifactを公開するときだけ `cmd /d /c scripts\build_apk.bat -PublishOnly` を明示実行する。artifact、immutable manifest、QA承認markerの3ファイルをfixed snapshotへ取り込み、canonical verifier、source chain、署名、installer、release gate、QA承認を再照合した後にRelease uploadと`latest.json`更新を行う。
6. `gh release view v<version> --repo ttttdiva/AoiTalk` でReleaseを確認する。
7. `gh api repos/ttttdiva/AoiTalk/contents/latest.json` でメタデータを確認する。
8. 可能ならAndroid環境で、更新検出、Alert文言、ダウンロード開始までを確認する。

### 署名鍵の保全

- 署名鍵の作成は専用端末で一度だけ明示的に行う。通常のビルドで鍵は作らない。Windows の署名用アカウントの `%APPDATA%\AoiTalk\keys` で `android-release-v1.dpapi` を管理する。現在の公開鍵の指紋は `venv\Scripts\python.exe -B scripts/mobile_signing_identity.py fingerprint` で確認する。
- 鍵の復元には署名した本人の Windows 保護情報が必要となる。暗号化ファイルだけを新しい端末へ複製しても、復元できる保証はない。Windows アカウントの移行・削除・初期化の前に、署名環境の正規の復旧手段と指紋の一致を確認する。鍵を失った場合は再作成して既存 ID の更新を続けない。
- 公開鍵の検証に失敗した場合は公開を停止し、アプリをアンインストールしない。復旧時はビルド・承認・署名の三つの証跡と配信済みのバイト列を照合する。配布後の修正も大きい版番号で発行する。

### 既存artifactの再利用

build成功時に `aoitalk-mobile.apk.manifest.json` をAPKの隣へ生成する。manifestはAPKのbytes/SHA-256、version/versionCode/package、build時の固定 `origin/main` revision、tracked Mobile inputのworking-tree raw hash、release gate、installer検証、署名証明書の検証結果を保持する。GitのEOL filterでblobが正規化されるため、publish-only検証はblob raw hashを再計算して比較せず、build revisionのancestor関係、compiled Mobile inputのGit差分なし、current fixed inputのclean status、manifestとcurrent working-tree raw hash一致を連鎖検証する。EOLだけが変わった場合もmanifest raw hashと一致しないため停止する。publish-only検証ではbuild source revisionを現在HEADへ上書きせず、現在のfixed `origin/main` がbuild revisionの後続であり、compiled Mobile inputsが同一であることを検証する。

### QA 承認マーカー

`aoitalk-mobile.apk.qa-approved.json` は公開用 APK のエミュレーター QA に合格した証跡である。ビルドでは自動生成しない。QA 担当は確認した APK の SHA-256 が隣接する manifest の `artifact.sha256` と一致することを確認し、同じディレクトリに次の JSON オブジェクトを UTF-8 で保存する。別途の承認待ちは不要。未検証の APK への転用は禁止する。

| キー | 値または manifest の参照先 |
| --- | --- |
| `schema` | `"aoitalk-mobile-qa-approval/v1"` |
| `approved` | `true`（真偽値） |
| `artifact_sha256` | `artifact.sha256` |
| `version` | `artifact.version` |
| `version_code` | `artifact.version_code`（整数） |
| `source_revision` | `source.revision`（ビルド時のコミット） |
| `certificate_sha256` | `verification.signature.certificate_sha256` |

公開時の判定には、manifestとQA承認を照合した `validate` が返す `artifact_sha256` と `bytes` を使う。APKを読み取り専用でロックし、アップロード前後の実体を両方の値と照合する。さらに [GitHub Releases API](https://docs.github.com/en/rest/releases/releases#get-a-release-by-tag-name) で配信先のタグ、ファイル名、状態、URL、サイズ、SHA-256を照合する。アップロードに成功しても照合できなければ `latest.json` は更新しない。更新後は `main` からJSONを再取得し、版、URL、日付、更新メモの有無、バイト数を確認する。同じタグに再試行する前に、Releaseと更新用JSONのどちらが反映済みかを個別に確認する。

publish-onlyはcanonical verifierを再実行し、manifestとAPK・現在の固定source・release gate・署名・installerを再照合したうえで、別QA markerのartifact hash/version/source/certificateが一致した場合だけRelease uploadと`latest.json`更新へ進む。manifest、QA marker、release gate、署名のいずれかが欠落または不一致ならfail closedする。既存artifactへ後付けでsource保証を作らないため、対応manifestが無いAPKは通常のcanonical build-onlyで再生成し、hashが変わった場合はエミュレーターで対象フローとデータ保持のQAをやり直す。`AOITALK_BUILD_ONLY=1` と `-PublishOnly` は併用できない。

同じversionのReleaseが既に存在する場合、通常はversionを上げる。`ALLOW_SAME_VERSION_RELEASE=1` は、同一version上書きをユーザーが明示的に求めた場合だけ使う。

### main統合前のQA branch-build

候補branchをエミュレーターで検証する場合だけ、通常のbuild entryに次の明示設定を渡す。QAでは自動base選択を使わず、`AOITALK_MOBILE_RELEASE_BASE` に比較元の固定commitを指定する。候補は現在checkoutしている `main` 以外のbranchで、元checkoutがfull-clean、`AOITALK_MOBILE_QA_BRANCH`と`AOITALK_MOBILE_QA_SOURCE_REVISION`が明示され、`origin`上の同名branchと完全SHAが一致している必要がある。remote tracking refだけの一致では通さない。

```powershell
$env:AOITALK_BUILD_ONLY = "1"
$env:AOITALK_MOBILE_QA_BUILD = "1"
$env:AOITALK_MOBILE_QA_BRANCH = (git symbolic-ref --short HEAD)
$env:AOITALK_MOBILE_QA_SOURCE_REVISION = (git rev-parse HEAD)
$env:AOITALK_MOBILE_RELEASE_BASE = "<base-commit>"
.\scripts\build_apk.bat
```

Bashでも同名の環境変数を明示して `scripts/build_apk.sh` を使う。QA modeは`AOITALK_MOBILE_QA_BUILD=1`、`AOITALK_BUILD_ONLY=1`、branch/source revision/baseの明示が必須で、publish-onlyとの混用を拒否する。version/release gate、APK verifier、署名検証は維持する。

QA artifactのmanifestは `schema=aoitalk-mobile-qa-build/v1`、`build_mode=qa`、`publishable=false`。実際のsource SHA・candidate branch・照合したremote SHAと、取得済みの実際の `origin/main` refを別々に保存する。APK検証記録の `verification.installer.source_revision` も同じsource SHAを必須とする。これはbuild sourceの記録であり、APK内からSHAを抽出したという意味ではない。

QA artifactはrelease承認markerを付けられず、markerが存在する場合はQA build/invalidateを拒否する。外部からmarkerを付けてもpublish検証はQA schemaを拒否する。main統合後の公開用artifactは、QA用環境変数を解除して通常release modeで再buildし、そのAPKでエミュレーターQAを行ってからrelease承認markerを作成する。release modeの `HEAD=origin/main` 要件は変わらない。

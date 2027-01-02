# Docs メディアの保存と復旧

Photo、Contact の共有画像、Docs 添付の `image/*` と `video/*` は同じ管理ルートを使用します。Photo の再生・表示用ファイルは `.aoitalk/docs/albums/<library>/<sha256>/<variant>`、Contact は `_docs/attachments/contact-media/`、通常の Docs メディア添付は既存の `_docs/attachments/` 相対キーで保存します。DB の ID、相対キー、共有権限は移行前後で共通です。PDF などの書類、タスク・チャットの添付、Docs 本文は従来の保存先を使います。

## 管理者設定

| 環境変数 | 用途 | 個人環境の値 |
| --- | --- | --- |
| `AOITALK_DOCS_MEDIA_ROOT` | 管理ファイルの絶対パス。未設定または空欄なら従来のワークスペースを使う | `F:\AoiTalk\Media\managed` |
| `AOITALK_DOCS_ALBUM_IMPORT_ARCHIVE` | 取り込み時に保全する復旧用原本の絶対パス | `F:\AoiTalk\Media\originals` |

管理・原本・取り込み inbox・ワークスペースには互いに重ならない既存ディレクトリを指定します。シンボリックリンク、ジャンクション、再解析ポイントを経由させず、管理ルートは AoiTalk の実行アカウントに書き込みを許可します。原本ルートは取り込み元の同期対象から外します。

下記の検証後、サービス起動時に両方の環境変数が渡るよう永続設定を更新し、Python、Next.js、メディアを処理するワーカーをすべて再起動します。ディスクが外れた場合は該当メディアの操作が失敗します。接続を復旧してから再試行します。

## 移行と切り戻し

1. 管理用と原本用の受け入れディレクトリを確保します。旧ストア、PostgreSQL、現在の設定を復旧できるバックアップを確保します。旧アーカイブがある場合は、管理用ファイルと別に計画を作ります。
2. AoiTalk・Next.js・取り込みなどの書き込みを止め、PostgreSQL を稼働させたまま計画、コピー、検証を行います。新しい環境変数は未設定のまま実行できます。マニフェストは両ストアの外に保管します。
3. 管理・原本の設定を切り替えて再起動し、所有者と共有先で Photo のサムネイル・動画の Range 再生、Contact、Docs 添付を開きます。読み取り専用の共有先、アクセス権のないアカウント、PDF 添付も確認します。書き込みテストには破棄可能な Docs を使います。
4. 58 の独立レーンでバックアップを取得・検証します。旧ファイルを削除する場合は再度書き込みを止め、データの同一性を検証する `cleanup` を実行します。不明なファイルは調査対象として保持します。

`scripts/maintenance/cleanup_workspace_orphans.py` の `external_docs_orphans` は外部ストアの未参照候補です。外部の候補は監査専用です。通常の `--apply` が作るワークスペースの復元バッチには含めません。通常 Docs 添付の表示用サムネイルは、認可済み原本から再生成する実行時キャッシュです。

PowerShell の例では、`$workspace` に既存ワークスペースの絶対パス、`$manifest` に未作成の JSON ファイルの絶対パスを指定します。`AOITALK_MEDIA_MIGRATION_DATABASE_URL` へ対象 PostgreSQL の同期 SQLAlchemy 接続 URL を安全に渡します。マニフェストには相対キー、ハッシュ、ファイル識別情報が含まれるため管理者だけがアクセスできる場所に置きます。保存先はハードリンクをサポートするファイルシステムを使用します。

```powershell
$managed = 'F:\AoiTalk\Media\managed'
$archive = 'F:\AoiTalk\Media\originals'
$cli = 'scripts\migrate_docs_media.py'
$files = @('--source-root', $workspace, '--destination-root', $managed,
           '--manifest', $manifest)
venv\Scripts\python.exe $cli plan @files
venv\Scripts\python.exe $cli copy @files
venv\Scripts\python.exe $cli verify @files
```

旧アーカイブがある場合は、別のマニフェストで `--archive` を指定し、同じ順序で実行します。

```powershell
$originals = @('--archive', '--source-root', $oldArchive, '--destination-root', $archive,
               '--manifest', $archiveManifest)
venv\Scripts\python.exe $cli plan @originals
venv\Scripts\python.exe $cli copy @originals
venv\Scripts\python.exe $cli verify @originals
```

切り替え後の検証を終え、全書き込みを停止した状態で旧コピーを整理する例です。実行シェルにも切り替え後の設定を渡します。

```powershell
$env:AOITALK_DOCS_MEDIA_ROOT = $managed
$env:AOITALK_DOCS_ALBUM_IMPORT_ARCHIVE = $archive
venv\Scripts\python.exe $cli cleanup @files --offline-confirmed --cutover-confirmed
venv\Scripts\python.exe $cli cleanup @originals --offline-confirmed --cutover-confirmed
```

切り戻す場合は書き込みを停止し、切り替え後の追加・更新を確認します。新ストアにしかない現行ファイルは、送受信ルートを逆にした新しい計画でコピー・検証してから旧設定へ戻します。管理用の逆移行では `--workspace-root $workspace` も指定します。サイズまたは SHA-256 が異なる既存ファイルがある場合は CLI が停止します。稼働中の DB が参照する内容を確認して、衝突分を個別に復旧してください。管理ルートを空に戻し、必要な場合は旧アーカイブ設定も復元し、全サービスを再起動します。破損や喪失時は DB と媒体の対応が取れているバックアップから復旧します。

## 58_BackupOrchestrator との契約

`backup/aoitalk-backup.yaml` の既存 schema v1 の `files` と `hard_excludes` は従来の設定です。トップレベルの `docs_media` は 58 の `aoitalk_docs_media` 独立レーン用です。旧パーサーはこの項目を読み飛ばすため、外部保存の本番切り替え前にレーン対応版を準備します。

- `enabled_by_env` に指定した `AOITALK_DOCS_MEDIA_ROOT` が空なら、従来のバックアップがワークスペースのメディアを含めます。設定時は管理ルートが必須です。`AOITALK_DOCS_ALBUM_IMPORT_ARCHIVE` は設定済み、または `docs_album_imports` に原本参照がある場合に必須です。両設定の値は AoiTalk の有効な起動環境から読みます。設定済みルートの切断や検証エラー時は、そのスナップショットを完了扱いにしません。
- 58 は管理・原本を別のルート ID として記録し、DB スナップショットと対応付けます。復旧時は対象の実行環境で指定された絶対パスに展開し、元の相対キー、サイズ、SHA-256 を確認します。`docs_album_imports.archive_relative_path` は原本ルート相対です。削除済みアルバム項目の取り込み台帳も有効です。
- ワークスペース側に旧コピーが残る場合、DB の参照と候補プレフィックスを照合し、独立レーンの同じ相対キーでサイズ・SHA-256 が一致して検証済みのファイルだけを通常レーンから除外します。Photo はアセットの library と SHA からバリアントを列挙します。Contact は `contact_media_assets.file_path`、Docs 添付は `knowledge_attachments.file_path` と MIME を参照します。同一キーを通常書類が参照する場合、そのワークスペースコピーは維持します。
- 管理ルートに属するファイルが独立レーンから正常に復旧できることを確認してから通常レーンの除外を有効にします。専用の非公開 Hugging Face 保管先と保持ポリシーは 58 が管理します。

## Web と Android の確認

合成 DB と独立した管理ルートで、所有者、閲覧権限だけを共有された利用者、共有されていない利用者を用意します。所有者で画像・短尺 MP4・PDF を添付し、Photo と Contact にも画像を登録します。再読み込み、範囲付き動画リクエスト、削除を確認します。権限のないアカウントから同じ URL を開いても配信されないことと、ルートを一時的に利用不能にしてもワークスペースへメディアが生成されないことを確認します。各操作で Console、Network、サーバーログのエラーも確認します。

Android では画像の一覧を開き、動画をタップしてダウンロードと再生を確認します。「写真・動画の保存」で自動取得や一括取得を選べます。動画の自動取得は初期状態ではオフです。回線を切って取得済み動画を再度開き、回線を戻してアカウント切替・共有取消・ダウンロード中止と再試行を確認します。切断中は、そのアカウントと資格情報で最後に取得できた内容まで利用できます。再接続後は取得し直した一覧と、認可を確認したキャッシュを使います。

## 残り 93 本の取り込み

[Docs アルバムの取り込み設定](docs_album_import.md) に従い、Personal Docs 所有者、管理ルートと原本ルート、空の専用 inbox を指定します。まず合成の短尺 MP4 でサムネイル、再生、タグ、原本の照合を確認します。本バッチでは `$sourceDirectory` に確認済みの MP4 93 本だけが直下にあるフォルダを指定します。inbox・管理・原本のそれぞれで空き容量を確認します。同じボリュームを共有する場合は合算します。取り込み処理は 1 本ずつ実行します。

下記はコピーと SHA-256 照合を行い、成功したコピーだけを inbox の最終名で公開します。取り込みによる削除は inbox のコピーが対象です。スクリプトを実行するシェルにもサービスと同じ inbox 設定を渡します。

```powershell
$ErrorActionPreference = 'Stop'
$source = Get-Item -LiteralPath $sourceDirectory
$inbox = Get-Item -LiteralPath $env:AOITALK_DOCS_ALBUM_IMPORT_INBOX
if (!$source.PSIsContainer -or !$inbox.PSIsContainer -or $source.FullName -eq $inbox.FullName) {
    throw 'Choose separate source and inbox directories.'
}
$videos = @(Get-ChildItem -LiteralPath $source.FullName -File -Filter '*.mp4' | Sort-Object Name)
if ($videos.Count -ne 93) { throw "Expected 93 MP4 files, found $($videos.Count)." }
$needed = ($videos | Measure-Object -Property Length -Sum).Sum
$inboxDrive = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($inbox.FullName))
if ($inboxDrive.AvailableFreeSpace -lt $needed) { throw 'Insufficient space for the inbox copies.' }
foreach ($file in $videos) {
    if ($file.Length -gt 64GB -or $file.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "Unsupported input: $($file.Name)"
    }
    $target = Join-Path $inbox.FullName $file.Name
    $partial = Join-Path $inbox.FullName ('.' + [Guid]::NewGuid().ToString('N') + '.part')
    $sha = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash
    if (Test-Path -LiteralPath $target) {
        if ((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -ne $sha) {
            throw "Inbox name collision: $($file.Name)"
        }
        continue
    }
    try {
        [IO.File]::Copy($file.FullName, $partial, $false)
        if ((Get-FileHash -LiteralPath $partial -Algorithm SHA256).Hash -ne $sha) {
            throw "Copy verification failed: $($file.Name)"
        }
        [IO.File]::SetLastWriteTimeUtc($partial, $file.LastWriteTimeUtc)
        [IO.File]::Move($partial, $target)
    } finally {
        if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial }
    }
}
```

取り込みを有効にした Windows サービスを起動し、ログの `Docs album import` で登録・重複・保留を確認します。保留ファイルは inbox に残ります。既登録分は元の SHA-256 を使って判定します。93 本の元ファイルに対応する原本の台帳とアーカイブを照合し、Photo の管理動画を再生してから 58 の独立レーンを検証します。

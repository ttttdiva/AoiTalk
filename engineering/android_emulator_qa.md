# Android 実UI QA

Native Mobile の画面、操作、同期、認証、画像表示を変更したら、単体テストと APK のビルドだけで完了扱いにせず、対象 APK でユーザーの実操作を確認する。共通規約は AGENTS.md、配布は [Mobile Auto Update Standard](mobile-auto-update-standard.md) に従う。

## APK 配布の QA 完了条件

公開用 APK を検証用エミュレーターに上書きインストールし、更新前後のログイン状態・ローカルデータ・未同期内容の保持と、認証済みの対象フローを実際に確認したら QA 完了とする。実機確認は任意で、実機が使用中でも空くのを待たずに配布へ進む。

QA 担当は使用した AVD、対象 APK の SHA-256、確認した操作と結果を記録し、その場で [QA 承認マーカー](mobile-auto-update-standard.md#qa-承認マーカー) を作成する。所有者による別途の承認は不要。未確認・失敗時や候補ブランチの検証用 APK には作成しない。

## 認証情報

- 正本はメイン checkout の repo root `.env.qa-login`。Web QA と共通で、Git 管理外のファイルである。新規 worktree に存在しなくても未設定と判断しない。
- 通常の認証済み QA には `AOITALK_QA_USER_USERNAME` と `AOITALK_QA_USER_PASSWORD`、管理権限が対象機能に必須の場合だけ `AOITALK_QA_ADMIN_USERNAME` と `AOITALK_QA_ADMIN_PASSWORD` を利用する。通常利用者・bootstrap 管理者の認証情報を既定にしない。
- 値をログ、エージェントへの指示文、ツールの出力、スクリーンショット、コマンド履歴、報告、commit に出力しない。秘密値はローカルの認証入力に限って利用する。
- アプリの正規ログイン画面と許可された認証手段を利用する。認証を省略するデバッグ機構、トークンや DB の直接注入、認証無効化、権限変更は行わない。認証操作が制限されたら原因を明記し、認証済み画面を PASS としない。
- 既存の有効な QA セッションは再利用できるが、アカウント・接続先・権限を確認する。ゲストモードは認証済み機能の検証環境ではない。

## エミュレーター準備

**現在の認証済みQA環境:** `AoiTalkQa345_20261106`。利用者が2026-12-09に通常のログイン画面から認証情報を入力し、接続先確認後にログイン成功を確認済み。この端末内の既存セッションを優先して再利用する（認証情報・トークンの抽出、複製、スクリプトへの保存は不要）。通常利用者のセッションが入っているため、明示された範囲の閲覧・画面検証のみとし、データを書き換えるQAは専用アカウントで実施する。

**3D描画QA環境:** `AoiTalkQa36_20261224`（android-36 google_apis x86_64、WebView 133、RAM 6GB、720x1600）。旧 `AoiTalkQa345_20261106`（android-34、WebView 113）では112のWebGLコンテキストが作成失敗／lostして空白になるため、3Dモデル・WebGLの描画確認は36側で行う（`-Avd AoiTalkQa36_20261224`）。旧AVDはログイン済みセッション保持のため通常QA用に残す。

毎回の準備はリポジトリルートから以下の共通入口を使う。既存AVDを探索し、必要な場合のみ起動し、ローカルAPI・ABI・ADB reverseを確認してから更新する。ログイン済みのユーザーデータを保持する。

```powershell
pwsh -NoProfile -File scripts/verification/android_emulator_qa.ps1 -SkipInstall
# 対象のビルド済みAPKで上書き更新する場合
pwsh -NoProfile -File scripts/verification/android_emulator_qa.ps1 -ApkPath artifacts/releases/mobile/v<version>/aoitalk-mobile.apk
```

- エミュレーターは既定でホストGPU上のANGLE（`-gpu angle_indirect`）で起動する。SwiftShaderのソフトウェア描画では3Dモデル（112）が空白になり、`-gpu host` でも旧AVDではWebGLコンテキスト作成に失敗するため、GPUの無い環境でのみ `-GpuMode swiftshader_indirect` を明示する。
- `-SkipInstall` は現在のAPKのまま再利用する。指定なしでは `apps/mobile/release.json` の対象APKを更新する。
- AVDの通常userdataを利用し、古いsnapshotの復元・`-wipe-data`・アンインストール・`pm clear`・ログアウトを行わない。検証が終わっても、この認証済みQA環境は維持する。
- ホスト/ADB/エミュレーター再起動時は共通入口でreverseを再設定する。認証有効期限やサーバーidentity変更による再ログインの可能性は残る。接続先確認を先に実施し、同じ入力済み情報でログインを再試行する。
- 共通入口の成功は起動・接続準備の成功であり、認証済みUIの確認とは区別する。


1. `emulator -list-avds` と `adb devices -l` で利用可能な AVD を確認する。現在の Windows 環境には x86_64 の `AoiTalkQa345_20261106` がある。存在や ABI は毎回確認する。
2. 起動した検証専用 AVD の serial を明示し、`adb -s <serial> shell getprop sys.boot_completed` が `1` になってから操作する。利用者の実機には明示指示なしでインストールしない。
3. 対象 APK の version/versionCode と ABI を確認する。ネイティブライブラリがある場合は、公開する同一の APK に配布用の `arm64-v8a` と検証用の `x86_64` が揃っていることを確認する。
4. `adb -s <serial> install -r <apk>` でデータを保持して更新し、`adb -s <serial> shell am start -W -n com.aoitalk.mobile/.MainActivity` で起動する。更新前のデータ保持確認が必要なときは同じ検証端末上で前後を比較する。

## 接続・ログイン

- QA に適した既存のサーバーまたは隔離 QA サーバーを明示して利用する。現在の Windows 環境では AoiTalk API が `127.0.0.1:3000` で応答したが、ポート・サービスは毎回確認する。
- Windows 側の loopback にのみ公開されている API へは、対象 AVD に `adb -s <serial> reverse tcp:<port> tcp:<port>` を設定する。アプリの「直接接続」から `http://127.0.0.1:<port>` を使用する。既存の接続情報を無断で別サーバーに上書きしない。
- Docs のゲスト表示では「再ログイン」から「サーバーに接続してログイン」を開ける。上記 QA 一般ユーザーを正規画面で認証し、ゲスト表示が消えて対象機能へ進めることを確認する。
- API 側の認証成功だけでは Android UI のログイン成功とはみなさない。接続先検証、権限、画面状態を別々に確認する。
- 本番利用者の写真・ノートを変更しない。表紙画像などが必要なら、QA アカウント専用の合成テスト素材を利用する。対象データが空なら空状態しか確認できていないと記録する。

## 確認と片付け

- 変更した機能を実際に開き、変えた操作を1回確かめる。Photo の場合は Supertag → Photo → アルバム一覧 → 表紙画像 → アルバム詳細 → 戻るを確認し、複数回の権限同期後も選択中の画面が維持されるか調べる。
- 実画面での成功と、回帰テスト、API、ビルド、起動のみの成功は分けて記録する。認証済み対象フローを確認できなければ `INCOMPLETE`。リリース QA 承認 marker を作成しない。
- 作業終了時は自分の一時 reverse 設定、検証プロセス、作業用ファイルを回収する。ただし上記の再利用する認証済みQA環境とそのreverseは保持する。既存 AVD のユーザーデータ・既存 QA アカウント・共有キャッシュを初期化しない。認証情報と QA データは既存の管理領域に置き、不要な複製を残さない。

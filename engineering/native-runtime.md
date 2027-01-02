# Axum と Solid クライアントのビルド・世代切替

[ビルド管理](../scripts/build_native_runtime.py) は、Windows の同じアプリケーションプロセスで使う PyO3 拡張と、Axum が配信するクライアントを一組で扱う。Python とアプリケーションサービスのソース、DB、モデル、ユーザーの保存領域は各々の配備・復旧手順で管理する。

## ビルド入力と保存先

[再起動](restart_operation.md)と Web 単独更新は、[固定コピー](runtime_source_isolation.md)のファイルを入力とする。Windows では home の venv、Visual Studio Build Tools（x64）、`rust-toolchain.toml`、Web の `packageManager` と Node.js の指定を使う。ビルド子プロセスに限り MSVC の環境を読み込む。

- Rust の入力、Web の入力と共有契約を別々に照合する。公開設定と ABI が一致し、検証済みの DLL や配信中のクライアントが同じ入力なら再利用する。Supervisor と launcher もソースの指紋で再利用する。
- Cargo は home の `target/`、Vite は `cache/vite/` を使う。pnpm の依存は宣言と lock ごとに `cache/runtime-node/` に導入し、各コピーから参照する。Web のビルドはその Vite を直接実行する。
- 85 の公開パス、ポート、ブランド設定、Personal / Enterprise のプロフィールは起動時と同じものを使う。新しい DLL は別プロセスで読み込み、Web は HTML・チャンク参照・内容・公開設定を検査する。世代名はマニフェストの SHA-256。選択前にファイル・ABI・公開設定を照合する。

## 起動

起動時は API と Web の両ポートを先に予約する。アプリの初期化が成功してから両方の待ち受けを準備し、一方で失敗すれば操作を受理せず両方を解放する。準備中の接続は受け付けない。監視側はポートの占有とアプリケーションの起動完了を区別し、`/api/health` の応答と起動 ID を確認する。

最初の Python ヒープ整理は標準でアプリの初期化後、接続受付前に一度だけ実行する。`AOITALK_GC_SETTLE_SECONDS` に待機秒数の明示設定がある場合はその値を優先する。管理機能・初回凍結の無効化や、稼働後の定期処理とメモリ増加時の回収条件も維持する。

マニフェスト、DLL、クライアントは `cache/native-runtime/generations/<generation>/` に残す。Rust launcher は選択ロック内で検証し、その revision の Python を起動してロックを解放する。Web 単独更新の配信表と切戻しは [配信手順](restart_operation.md) を参照する。DB の変更は世代を戻しても残る。

## 利用者が接続を閉じたとき

Axum の送信チャネルが閉じた場合、または受信側で `http.disconnect` を確認した場合は、その接続への送信を終える。業務処理やストリームの読み出しで起きた入出力エラーは引き続き診断対象にする。送信済みのヘッダーは変更できないため、本文の途中で失敗した場合は転送の中断として扱う。

ファイルや一時アーカイブなどの解放処理は `ResponseCleanup` で登録する。応答の完了・中断のどちらでも操作の終了時に一度だけ呼び出す。通常の応答後処理は区別する。接続が切れていても更新が確定済みのことがある。クライアントは同じ操作IDで受付記録を確認し、新しい操作として再送しない。

## 直接実行する自動化と再起動

手続きの直接実行は、開始の確定から成功・失敗の保存までを `automation_direct` として記録する。[管理画面やCLIの再起動](restart_operation.md)は実行中の処理を待たずに即時停止する。障害などで実行が途切れた後に開始記録だけが残った場合は、外部処理の成立を推測せず、期限経過後に `direct_execution_interrupted` として照合に回す。

# モバイルの音声会話

チャット入力欄の「音声会話」から開始する。音声機能にはAoiTalkサーバーへの接続とログインが必要で、認識モデルやVOICEVOXなどの合成エンジンはスマートフォンには配置しない。

## 操作

- 初めて開始するときだけ、OSのマイク権限を確認する。通常のチャット画面を開いただけでは録音しない。
- マイクと読み上げはそれぞれ独立してミュートできる。マイクを拒否・ミュートしていても、文字で入力した内容への返答を読み上げられる。
- 音声モード中も文字入力と送信は使える。認識した発言は通常のチャット送信経路へ渡すため、既存のモデル選択・プロジェクト・会話履歴を引き継ぐ。
- 発話後の無音で認識へ進む。無音だけの録音は送信しない。1回の録音は最大30秒。応答の生成中と読み上げ中はマイクを一時停止し、スピーカーの音を次の発言として送らない。
- 読み上げ対象は、開始後に完了した新しいアシスタントの返信。過去の履歴、生成途中、失敗した返信、非アクティブな分岐は読まない。長い返信は分割し、コード・URLなどは音声向けに整える。
- 「×」、別の会話への移動、ログアウト、切断で録音・再生を停止する。アプリをバックグラウンドへ移すと両方をミュートし、戻っただけでは録音を再開しない。

## サーバーの設定

音声認識はサーバーの `speech_recognition` 設定（`speech_recognition.current_engine`）、読み上げは返信したキャラクターの音声設定を利用する。Web 設定画面の「音声入力の認識」で、`AOITALK_TINYASR_DIR` に必要なファイルが揃っている環境では `TinyASR` と `Whisper` を切り替えられる（未配置のエンジンは候補に出さない）。TinyASR を選択した場合、対応するブラウザーでは WASM + Silero VAD によるリアルタイム認識と発話終了検出を端末側 CPU で実行し、ブラウザー側で起動できない場合は録音データをサーバーへ送り、AoiTalk PC 側の TinyASR C API（CPU・GPU 不要）で認識する。モデル・ランタイムの配置先と GPL-3.0 以降の分離方針は [ローカルLLMストレージ運用規約](local_llm_storage_policy.md) を参照。

Gemini TTS などのクラウドTTSもサーバー側で合成したWAVを返すため、アプリ側の追加設定は不要（[Gemini TTS](gemini_tts.md)）。VOICEVOXの起動パスは通常の `Config.voicevox_path` と同じ設定・環境変数・標準配置の解決規則を使う。音声認識のモデルが未取得の場合は、サーバー側で初回取得・読み込みが必要になる。認識・合成が利用できない場合も文字入力は失わない。

録音変換にはサーバーの `ffmpeg` が必要。アプリはAAC/M4Aを最大2MBで送り、サーバーで16kHz・モノラルPCMへ変換する。録音一時ファイルは認識・中止後に削除し、合成したWAVもスマートフォンでの再生後に削除する。録音を保留送信キューへ永続保存することはしない。

## API

`GET /api/mobile-voice/capabilities` が音声入力・出力の利用可否、現在選択中の `recognition_engine`、利用可能な `recognition_engines` の一覧を返す。`GET /api/mobile-voice/tinyasr/{name}` がブラウザー側認識用の配置済みファイル（`tinyasr.wasm`、`ja.tzf.gz`、`silero_vad.onnx.gz`）を認証付きで配信する（未配置・対象外名は 404）。`POST /api/mobile-voice/transcriptions` が録音を認識し、`POST /api/mobile-voice/speech` が文字列とキャラクター指定からWAVを返す。いずれも通常のモバイル認証を使い、会話・プロジェクトを指定したリクエストでは書き込み権限を検証する。

アプリは開始時のサーバー識別子にリクエストを固定し、接続先切り替えで別サーバーへ録音を誤送信しない。同じ会話のローカルIDからサーバーIDへの昇格は音声モードを維持し、その後のリクエストには昇格後のIDを使う。サーバー側では認識と合成をそれぞれ直列化し、切断やタイムアウトの後も処理中のネイティブ資源を並行再利用しない。

## 回帰テスト

Python: `tests/test_mobile_voice.py`、`tests/test_tinyasr.py`、`tests/test_tts_engine_bootstrap.py`、`tests/test_voicevox_query_transport.py`。

Web: `apps/web/src/features/tinyasr/capture.test.ts`、`apps/web/src/features/tinyasr/words.test.ts`、`apps/web/src/features/chat/personal/voice.test.tsx`。

Mobile: `voice-session.test.ts`、`voice-audio.test.ts`、`chat-voice-controls.test.tsx`、`chat-render-boundaries.test.tsx`。録音開始・停止、権限拒否、文字入力併用、切断、バックグラウンド、会話ID昇格、履歴の読み上げ抑制、一時ファイル解放を検証する。

## 2026-09-23: Android検証とv0.1.195配布

配布APKは `1f009b9017c10a3ec4c17aaa295957ea65d29e9c` の追跡済みソースから公式ビルドスクリプトで生成した。新しいbranch/worktreeは使用していない。並行作業中の未コミットのチャットメニュー等はAPKに取り込まず保持した。

追加修正:

- `81a4889f`: 音声中止のAbortSignalをHTTP通信・レスポンス本文の受信・認証更新待機へ伝播する。音声の中止だけでサーバーを切断扱いにせず、共有認証更新や別の同期要求を停止しない。中止後の自動再送もしない。
- `1f009b90`: Androidの権限画面による一時的なbackgroundと実際の離脱を区別する。拒否時にも文字入力・読み上げを維持し、許可後はforegroundに戻った場合だけ録音する。待機は有限とし、読み上げのミュート設定を勝手に解除しない。

自動検証: mobile 180 suites / 1,354 tests、API通信回帰29 tests、音声関連backend 65 testsが成功。typecheck成功、lintは0 errors（既存の未使用関数等のwarningは残る）。音声・録音・権限のfocused testsは3 suites / 42 tests。release gateのversion/versionCode増加検査とAPKのinstaller/manifest検査も成功。

Androidは接続中のEmulator `emulator-5590`、実際のrelease APK（versionCode 195）で確認した。実サーバーのWhisper/VOICEVOXと通常のLLM送信経路を使用し、STT/TTS/LLMをモックに差し替えていない。

- OSでマイクを拒否しても操作不能にならず、文字入力・読み上げを維持。マイクボタンから再要求して許可すると録音を開始した。
- Emulatorの認証付きgRPC音声入力に日本語のテスト音声を投入し、アプリのネイティブ録音→AAC送信→サーバー認識→通常のユーザーメッセージ→LLM回答→Android AudioTrackの再生を確認した。認識文は「これはモバイル音声の接続テストです」。
- マイクをミュートしたまま文字送信しても回答を読み上げた。Android出力のPCMを取得し、検証用に音量を正規化して再認識すると、画面の回答「にっこり笑って手を振る／やあ、聞こえるのだ！ 音声テスト、バッチリなのだ」に一致した。製品の音量・音声データは変更していない。
- 実際にstarted状態のAudioTrackを検出してからスピーカーミュートを操作し、再生停止を確認。ミュート解除後も過去の回答は再生されなかった。
- 録音中のHOME移動で録音停止、復帰時はマイク・読み上げともミュート。会話一覧への遷移でも録音を停止し、戻っただけでは音声会話を再開しない。
- EmulatorのWi-Fiとモバイル通信を切り、default networkがnoneの状態で録音停止・接続切断理由・文字入力欄の維持を確認した。通信設定は検証後に元へ復旧した。
- 通常の会話履歴に音声認識の重複送信はなく、AudioServiceの記録でも読み上げ中の録音は行われていない。

配布: public repository `ttttdiva/AoiTalk` の `v0.1.195`、asset `aoitalk-mobile.apk`。`latest.json` も0.1.195へ更新済み。公開assetのSHA-256が検証APKに一致し、公開ダウンロードのHTTP 200を確認した。

- ABI: arm64-v8a / x86_64
- size: 60,112,114 bytes
- SHA-256: `01486e468c1d42ae4580bc170b0301972446a5b591adc313fcecade723fccb8f`
- 検証したローカルAPK: `artifacts/releases/mobile/v0.1.195/verified-voice/aoitalk-mobile.apk`
- 検証ログ: `.local/voice-completion/`（認証情報は記録しない）

未検証の範囲: 物理Android端末・Bluetoothイヤホン・実空間の音質とエコー。マイク入力はEmulatorへの音声注入であり、人が実機へ発話した検証ではない。既存WebUIはLive Voice画面と実装・API経路まで確認し、WebUI固有のRealtime native音声往復はツール操作制限により確認していない。モバイルのサーバー型音声往復の結果とは区別する。

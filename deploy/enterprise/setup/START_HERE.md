# START HERE — AoiTalk Enterprise をまっさらな状態から構築する

この文書は、会社 PC で作業する担当(Codex を含む)向けの唯一の手順です。古い版の「更新」ではありません。
会社サーバーの古い環境と古いモデルは撤去し、新しい版を最初から構築します。

手順は1本道です。**現状確認 → 検証 → 計画表示 → 実行 → 画面確認 → 後片付け**。
成功しても失敗しても、最後に作業メモを残します(「作業メモ」の節)。

## 守ること

- この順番のコマンドだけを使います。`update-on-server.sh`、`deploy-compose.sh update`、`rm`、`docker rm` を自分で実行しません。
- 依存を自分で集めません。必要なものは handoff ZIP と companion ZIP に入っています。pip・apt・npm・docker pull を実行しません。
- 検査を外したり、`setup/` の中身やファイルを書き換えたりしません(ZIP の中身と違うと検証で止まります)。
- 失敗したら、そこで止めて診断ファイルを持ち主へ渡します。別の方法を探して先へ進みません。
- 会社の接続情報、パスワード、トークンをチャットや文書へ書きません。

## 0. 受け取るもの

| もの | 内容 |
| --- | --- |
| `*_Enterprise_Handoff_<commit>.zip` | 製品の source(この文書を含む) |
| handoff が名前と SHA-256 を指定する依存 ZIP | 依存一式(companion) |
| handoff の SHA-256 | **ZIP とは別の経路**で持ち主から受け取る値 |

2つの ZIP は同じフォルダに置きます(以下 `<release>`)。companion の名前と SHA-256 は handoff の中に
書かれていて、手順4が照合します。モデル本体は ZIP に入っていません(手順2)。
この版の source commit、依存 ZIP の名前と SHA-256、前回配布版との差分(追加された DB migration・環境変数)、
必須モデルは、handoff ZIP 直下の `release-notes.json` にまとまっています。

## 1. 会社 PC: ハッシュを確かめて、セットアップ一式を取り出す

```powershell
(Get-FileHash <release>\<handoff>.zip -Algorithm SHA256).Hash   # 持ち主の値と一致すること
python -I -c "import sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); [z.extract(n, sys.argv[2]) for n in z.namelist() if n.startswith('source/deploy/enterprise/')]" <release>\<handoff>.zip <作業フォルダ>
```

一致しない場合はここで終了です。

## 2. 会社 PC: モデルを用意する

サーバーに同じ版のモデルが残っていれば、そのまま使います(ファイルの SHA-256 で判定するので、手順4の verify が不足を教えてくれます)。
持ち込む場合は、固定版だけを取得します。

```powershell
python -I <作業フォルダ>\source\deploy\enterprise\setup\fresh_install.py fetch-models --out <モデル保存先>
```

主モデル候補も置く場合は `--candidate muse-glimmer-1.5-30b-q4k` を付けます。この候補は router の llama.cpp が
対応している必要があり、起動後に応答を返さなければ構築は止まります。対応が確認できていない場合は付けません。

## 3. サーバーへ転送する

`<release>` の2つの ZIP と、持ち込むモデルを、サーバーの `/var/tmp/aoitalk-delivery/` へ転送します
(`/opt/aoitalk`、`/etc/aoitalk`、`/var/lib/aoitalk` の中には置きません)。容量の大きい companion が入る場所が必要です。

サーバーで(以降はすべて root):

```bash
sha256sum /var/tmp/aoitalk-delivery/<handoff>.zip     # 持ち主の値と一致すること
python3 -I -c 'import sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); [z.extract(n, sys.argv[2]) for n in z.namelist() if n.startswith("source/deploy/enterprise/")]' \
  /var/tmp/aoitalk-delivery/<handoff>.zip /var/tmp/aoitalk-kit
SETUP=/var/tmp/aoitalk-kit/source/deploy/enterprise/setup
cp "$SETUP/site.example.json" /var/tmp/aoitalk-delivery/site.json
```

`site.json` を書き換えます。

| 項目 | 書く内容 |
| --- | --- |
| `public_url`、`env.AOITALK_PUBLIC_HOST`、`env.AOITALK_HTTPS_PORT` | 社員が開く URL。3つは一致させる |
| `env.AOITALK_AD_*` など | 旧環境で使っていた設定。手順4の `inspect.json` の `environment` を写す(秘密の値は書かない) |
| `router.url`、`router.models_dir`、`router.restart_command` | サーバー内の llama.cpp router。モデル置き場と再起動コマンド |
| `router.preset_file` | router が preset(ini)で起動する場合だけ、そのパス。古い内容は退避して作り直す |
| `candidate_models` | 主モデル候補を置く場合だけ ID を書く |
| `keep.router_files` | モデル置き場で残したいファイル(置き場からの相対パス)。書かないものは退避される |
| `remove.extra_paths` | 旧版が残した他の置き場(例: 古い配布物を置いたフォルダ) |
| `remove.build_cache` | このサーバーが本製品専用の場合だけ `true` |
| `carry_over` | 引き継ぐファイル。会社の証明書は `data/caddy/certs`。社内 CA を使い続けるなら `data/caddy/data/caddy/pki`、router の API キーを使う場合は `config/secrets/openai_compatible_local_api_key` を足す |

データベース・文書・会話などの**旧データは引き継ぎません**。

## 4. 現状確認と検証(何も変えない)

```bash
python3 -I "$SETUP/fresh_install.py" inspect --site /var/tmp/aoitalk-delivery/site.json
python3 -I "$SETUP/fresh_install.py" verify  --site /var/tmp/aoitalk-delivery/site.json \
  --release /var/tmp/aoitalk-delivery --trusted-sha256 <持ち主の値> \
  --model-source /var/tmp/aoitalk-delivery/models
```

すべて `[OK]` になるまで進みません。`NG` の意味と直し方:

| NG | すること |
| --- | --- |
| `trusted-hash`、`companion-sha256` | ファイルと SHA-256 を受け取り直す |
| `tool-integrity` | `/var/tmp/aoitalk-kit` を消して手順3をやり直す |
| `start-here`、`offline-bound`、`edition-verification`、`router-contract-*`、`companion-contract` | 配布物の問題。持ち主へ連絡して止める |
| `model-files` | 手順2で不足分を取得して転送する |
| `docker-*`、`command-*`、`linux`、`root` | サーバーの準備不足。持ち主へ連絡する |
| `space-*` | 空きを作る。**自分で判断して削除しない**(持ち主に確認する) |

## 5. 計画表示(何も変えない)

```bash
python3 -I "$SETUP/fresh_install.py" plan --site /var/tmp/aoitalk-delivery/site.json
```

表示される計画(`/var/lib/aoitalk-setup/plan.md`)を**持ち主へ見せて承認をもらいます**。
「退避する」「削除する」「触らない」に、想定外のもの(他のシステムのデータやモデル)が入っていないことを確かめます。
「失敗時に旧環境を起動まで戻せるか」が「いいえ」の場合は、その点も承認が必要です。

## 6. 実行

持ち主の承認後に、計画 ID を指定して実行します。

```bash
python3 -I "$SETUP/fresh_install.py" execute --site /var/tmp/aoitalk-delivery/site.json --confirm <計画ID>
```

順に、旧環境の起動設定の控え → モデルの配置 → 旧環境の停止 → 退避 → router の確認 → 新規構築
→ 引き継ぎ → 設定 → 起動と機械検査 を行います。途中で止まった場合は `status` と診断ファイルを確認し、
原因を直したら同じコマンドをもう一度実行します(終わった段階は飛ばします)。直せない場合は「失敗したとき」へ。

旧環境は `*.retired-<ID>` という名前で残っています。**まだ削除しません。**

## 7. 画面確認

1. `checklist` で項目を表示します。初めに `bootstrap-password`(管理者の初期パスワード変更)を行います。
   変更するまで公開 URL は開きません。
2. 管理者のログイン情報を `{"username":"admin","password":"..."}` の形で `/var/tmp/aoitalk-delivery/login.json` に書き、
   `chmod 600` してから自動確認を実行します。旧版にあって新版にない URL が 404 になることも調べます。

```bash
python3 -I "$SETUP/fresh_install.py" checklist
python3 -I "$SETUP/fresh_install.py" screens --url <public_url> --login-file /var/tmp/aoitalk-delivery/login.json
python3 -I "$SETUP/fresh_install.py" record --item employee-login --result pass --note "社員Aで表示を確認" --by "<確認した人>"
shred -u /var/tmp/aoitalk-delivery/login.json
```

会社 PC のブラウザで、管理者と一般社員のアカウントを使って項目を1つずつ確かめ、`record` で残します。
見ていない項目を `pass` にしません。「(任意)」の項目は、会社が送信先を承認していない間は記録せず、
未確認のまま残します(作業メモに未確認として載ります)。

## 8. 後片付け

すべて合格したら(`record` の表示が「次: finalize」)、持ち主の了承を得て実行します。
退避した旧環境、古いモデル、古い Docker イメージを削除します。**この後は旧環境へ戻せません。**

```bash
python3 -I "$SETUP/fresh_install.py" finalize --confirm <計画ID>
```

## 失敗したとき

```bash
python3 -I "$SETUP/fresh_install.py" status
python3 -I "$SETUP/fresh_install.py" restore --confirm <計画ID>
```

- `restore` は、失敗した新環境を `*.failed-<ID>` として残し、退避した旧環境・モデルを元の場所へ戻して、
  控えた起動設定で旧環境を起動します。起動できたことは旧 URL を開いて確かめます。
- 失敗するたびに `/var/lib/aoitalk-setup/diagnostics/failure-*.json` が作られます。持ち主へ渡します
  (秘密らしい値は伏せていますが、社外へは送りません)。
- `restore` も失敗した場合は、何も削除せず、そのまま持ち主へ連絡します。

## 作業メモ(成功しても失敗しても)

失敗・直してほしい点・環境の事実を1つのファイルに残し、持ち主へ返します。次の版はこのメモを基に直します。

```bash
python3 -I "$SETUP/fresh_install.py" notes
```

- `/var/lib/aoitalk-setup/field-notes.md` ができます。環境、実行したコマンドと結果、検証の NG、診断ファイルの一覧は
  自動で入ります。残りの欄(失敗の状況、直してほしい点、画面で気付いたこと)を書きます。
- 止まるたびに、また `finalize` の前後に、もう一度実行します。書いた内容は残り、自動記録だけが新しくなります。
- IP アドレスと公開ホスト名は自動記録から伏せますが、ほかの社内の名前が残っていないかを読んで確かめます。
- サーバーへ進む前(手順1〜3)に止まった場合は、`setup/FIELD_NOTES.template.md` を別の場所へ写して書きます。

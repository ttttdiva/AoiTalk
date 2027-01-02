# 同梱 Web フォント

Web クライアントが外部 CDN を使わず自サーバーから配信する UI 用フォント（WOFF2）を格納している。
`../fonts.css` の `@font-face` から参照され、`src/App.tsx` で読み込む（Android 向け WebView バンドルに含めないため `base.css` からは読み込まない）。

## 入手元・固定バージョン

| 書体 | 入手元（npm） | バージョン | 収録範囲 | ライセンス |
| --- | --- | --- | --- | --- |
| Inter | `@fontsource-variable/inter` | `6.0.1` | `latin`, `latin-ext`（標準可変 `standard`、weight `100 900`） | SIL OFL-1.1（[OFL-Inter.txt](./OFL-Inter.txt)） |
| IBM Plex Sans JP | `@fontsource/ibm-plex-sans-jp` | `6.0.0` | weight `400` / `600`（`unicode-range` 分割サブセット） | SIL OFL-1.1（[OFL-IBM-Plex-Sans-JP.txt](./OFL-IBM-Plex-Sans-JP.txt)） |

### 取得元 tarball 検証値（SHA-512）

- `@fontsource-variable/inter@6.0.1`: `sha512-VFakf7imBMTVCdtuReS2pq/Bg7oD+aN6iEl50LgA9Xtw8+IiI94JDRfTNhzbtSrOB5a30GddSB0xLOxqvaa8Hw==`
- `@fontsource/ibm-plex-sans-jp@6.0.0`: `sha512-7ZgVpOEYgAj9oPHLo8IkNlMN5FJKSAoPwc0d7nMrEX7FqzmnaqPmIjLQl+DSCpj49Qec5CYnZBpPG1Ns7z8YXA==`

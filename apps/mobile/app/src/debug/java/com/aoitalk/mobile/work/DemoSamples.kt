package com.aoitalk.mobile.work

import android.graphics.Bitmap
import androidx.core.graphics.createBitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream

internal const val sample = """
{
  "asks": [
    {
      "id": "price",
      "chat_id": "0",
      "chat_title": "議事録アプリの販売ページ",
      "kind": "choice",
      "question": "出品サービスの値段は、いくらにしますか",
      "about": "「議事録アプリの販売ページ」— ページはできています。値段だけ、あなたの決めごとです。",
      "state": "open",
      "version": 1,
      "choices": [
        {
          "id": "0",
          "label": "4,980円",
          "detail": "近い3製品の中央値",
          "recommended": true
        },
        {
          "id": "1",
          "label": "2,980円",
          "recommended": false
        },
        {
          "id": "2",
          "label": "無料で始めて後で決める",
          "recommended": false
        }
      ]
    },
    {
      "id": "login",
      "chat_id": "0",
      "chat_title": "議事録アプリの販売ページ",
      "kind": "login",
      "question": "公開先に、もう一度ログインしてください",
      "about": "見本では、ログイン済みとして続けられます。",
      "state": "open",
      "version": 1,
      "choices": [
        {
          "id": "0",
          "label": "ログインしました",
          "recommended": true
        }
      ]
    }
  ],
  "look": [
    {
      "chat_id": "1",
      "title": "クリップ取り込みの入口を1つにした",
      "summary": "画像・URL・ファイルを同じ欄に入れられます。スマホ幅も確認済み。",
      "unsure": "スマホの共有メニューからの取り込みは試していません",
      "made": []
    },
    {
      "chat_id": "5",
      "title": "プロジェクトの設定を、右クリックで変えられるようにした",
      "summary": "一覧から名前・色・目的を直接変えられます。",
      "unsure": "",
      "made": []
    }
  ],
  "diary": [
    {
      "id": "0",
      "kind": "tidy",
      "state": "done",
      "text": "新しいクリップの保存先を整理しました",
      "effects": [
        {
          "label": "クリップの保存先",
          "before": "受信箱",
          "after": "Docs › クリップ取り込み"
        }
      ],
      "can_undo": true
    },
    {
      "id": "1",
      "kind": "tidy",
      "state": "done",
      "text": "Codexの枠が朝に切り替わる前に、残りで壊れたリンクを直しました"
    },
    {
      "id": "2",
      "kind": "tidy",
      "state": "done",
      "text": "昨日の会話から、仕事のルール1件とDocs 4件を整理しました"
    },
    {
      "id": "3",
      "kind": "tidy",
      "state": "done",
      "text": "家計簿の試験が同じ所で3回止まったので、読み取り方を変えました"
    }
  ],
  "messages": [
    {
      "id": "m0",
      "by": "owner",
      "handle": "あなた",
      "text": "画像もURLもファイルも、1か所に投げたら勝手に片付くようにして。入口が3つあって迷う",
      "refs": [
        {
          "kind": "doc",
          "node_id": "clip",
          "label": "Docs › クリップ取り込み"
        }
      ]
    },
    {
      "id": "m1",
      "by": "A",
      "handle": "AoiDots",
      "text": "入口を1つにまとめ、種類は中で見分けます。\n@Codex 受け口と画面をお願いします。@Antigravity できたら、実際の画面で確かめてください。"
    },
    {
      "id": "m2",
      "by": "C",
      "handle": "Codex",
      "text": "@Antigravity 受け口を1つにしました。見てください。",
      "made": [
        "drop"
      ]
    },
    {
      "id": "m3",
      "by": "G",
      "handle": "Antigravity",
      "text": "@Codex 右クリックのメニューが、押した所から約700px右に出ます。ほかは合っています。",
      "made": [
        "before"
      ]
    },
    {
      "id": "m4",
      "by": "C",
      "handle": "Codex",
      "text": "@Antigravity 標準の余白が残っていました。直したので、もう一度見てください。",
      "made": [
        "menu"
      ]
    },
    {
      "id": "m5",
      "by": "G",
      "handle": "Antigravity",
      "text": "@AoiDots 押した所に出ます。スマホ幅と明るい配色でも確認しました。",
      "made": [
        "image"
      ]
    },
    {
      "id": "m6",
      "by": "A",
      "handle": "AoiDots",
      "text": "本番に入れました。直したい所は、画面を開いて指してください。",
      "made": [
        "page"
      ]
    }
  ]
}
"""

internal fun demoDiff(id: String, context: Int): JSONObject {
    val menu = id == "menu"
    val file = if (menu) "ClipMenu.tsx" else "ClipDrop.tsx"
    val lines = JSONArray()
    fun line(kind: String, old: Int?, new: Int?, text: String) {
        lines.put(JSONObject().put("kind", kind).put("old", old).put("new", new).put("text", text))
    }
    val wide = context > 3
    if (wide) line("same", 15, 15, if (menu) "function openMenu(x: number) {" else "function drop(data: DataTransfer) {")
    if (menu) {
        line("same", 16, 16, "  const panel = menu()")
        line("same", 17, 17, "  showContextMenu(panel)")
        line("del", 18, null, "  panel.style.left = x + 'px'")
        line("add", null, 18, "  panel.style.inset = \"auto\"")
        line("add", null, 19, "  panel.style.margin = \"0\"")
        line("add", null, 20, "  panel.style.left = clamp(x) + 'px'")
        line("same", 19, 21, "  panel.focus()")
    } else {
        line("same", 16, 16, "  const files = data.files")
        line("del", 17, null, "  if (files.length) upload(files)")
        line("del", 18, null, "  else saveURL(data)")
        line("add", null, 17, "  const url = data.getData('text/uri-list')")
        line("add", null, 18, "  saveClip({ files, url })")
        line("same", 19, 19, "  focusInput()")
    }
    if (wide) line("same", 20, if (menu) 22 else 20, "}")
    val start = if (wide) 15 else 16
    val size = if (wide) 6 else 4
    val hunk = JSONObject().put("head", "@@ -$start,$size +$start,${if (menu) size + 2 else size} @@").put("lines", lines)
    val change = JSONObject().put("path", file).put("change", "changed").put("handle", "Codex")
        .put("added", if (menu) 3 else 2).put("removed", if (menu) 1 else 2).put("hunks", JSONArray().put(hunk))
    return JSONObject().put("made_id", id).put("base", "base").put("head", "head")
        .put("files", JSONArray().put(change))
}

/** A synthetic clip screen. Never capture the device or read any local photos for example data. */
internal fun demoPreview(id: String): ByteArray {
    val bitmap = createBitmap(720, if (id == "image") 980 else 540)
    val canvas = Canvas(bitmap)
    val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    val ink = 0xff14243c.toInt()
    val muted = 0xff556982.toInt()
    val blue = 0xff1469ab.toInt()
    fun box(x: Int, y: Int, w: Int, h: Int, color: Int) {
        paint.color = color
        canvas.drawRoundRect(x.toFloat(), y.toFloat(), (x + w).toFloat(), (y + h).toFloat(), 18f, 18f, paint)
    }
    fun text(value: String, x: Int, y: Int, size: Int, color: Int = ink) {
        paint.textSize = size.toFloat()
        paint.color = color
        canvas.drawText(value, x.toFloat(), y.toFloat(), paint)
    }
    canvas.drawColor(0xffedf3fa.toInt())
    text("クリップ", 35, 70, 39)
    box(32, 104, 656, 96, Color.WHITE)
    text("写真・URL・ファイルを追加", 63, 164, 29, muted)
    box(586, 118, 80, 68, blue)
    text("＋", 605, 165, 39, Color.WHITE)
    text("最近取り込んだもの", 38, 266, 26, muted)
    val values = listOf("販売ページの見本", "会議のメモ", "見積書", "操作手順", "料金表")
    repeat(if (id == "image") 5 else 2) { i ->
        val y = 294 + 122 * i
        box(32, y, 656, 110, Color.WHITE)
        text(values[i], 60, y + 46, 28)
        text(listOf("写真", "Docs", "PDF", "リンク", "PDF")[i], 60, y + 85, 22, muted)
        text("•••", 600, y + 65, 36, blue)
    }
    val x = if (id == "before") 655 else 400
    box(x, 348, 245, 157, 0xff233859.toInt())
    text("開く", x + 30, 410, 26, Color.WHITE)
    text("名前を変える", x + 30, 474, 26, Color.WHITE)
    return ByteArrayOutputStream().use { out ->
        bitmap.compress(Bitmap.CompressFormat.PNG, 100, out)
        bitmap.recycle()
        out.toByteArray()
    }
}

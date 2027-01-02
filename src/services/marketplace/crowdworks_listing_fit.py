"""CrowdWorks の一覧の段階（題名・一覧の概要）で決める、案件の向き不向き。

詳しく読める案件は 1 回の検索で数件だけなので、生成 AI で作ってオンラインで納品できない
ことが一覧から明らかな案件（肉声の収録・撮影・来店や対面・本人の手書き・本人の属性の回答・
Adobe 製品の作業など）は、詳細を読む前に ``clearly_unsuitable`` として枠を使わない。
逆に、データの入力・整理、Excel・VBA・Python などの自動化、調査・資料、記事・翻訳、
AI 可の画像は、詳しく読む候補の先に並べる。

言葉の一覧はこのモジュールの定数だけに置く（候補の除外・並べ方の両方がここを参照する）。
"""
from __future__ import annotations

import unicodedata
from typing import Any

#: 題名にあれば、AI で仕上げて納品できないと判断する言葉。題名は短く、案件の中身そのものなので
#: 広めの言葉（「アンケート」「営業」など）も題名に限っては除外の根拠にする。
UNSUITABLE_TITLE_WORDS: tuple[str, ...] = (
    "アンケート", "モニター", "インタビュー", "テレアポ", "架電", "営業", "クロージング", "商談",
    "限定", "監修", "出演", "モデル募集", "顔出し", "秘書", "ライブ", "ヒアリング",
    "座談会", "覆面調査", "ミステリーショッパー", "口コミ投稿", "レビュー投稿", "体験談",
)

#: 題名か一覧の概要にあれば、AI で仕上げて納品できないと判断する言葉。概要は文が長く、別の意味で
#: 現れやすい語（「営業日」「お客様の声」など）を避け、作業そのものを指す言い方だけを置く。
UNSUITABLE_LISTING_PHRASES: tuple[str, ...] = (
    # 肉声・音声の収録
    "ナレーション", "ナレーター", "声優", "ボイス収録", "音声収録", "声の収録", "宅録", "朗読",
    "歌唱", "仮歌", "ボイスサンプル",
    # 撮影・出演
    "撮影", "自撮り", "出演", "顔出し", "モデル募集",
    # 来店・対面・現地
    "来店", "対面", "現地調査", "現地取材", "出社", "常駐", "覆面調査", "ミステリーショッパー",
    "ポスティング", "チラシ配り",
    # 本人の手書き
    "ペン字", "直筆", "筆耕", "手書きで", "手書きの手紙",
    # 本人の属性・経験の回答
    "アンケートに回答", "アンケート回答", "アンケートへの回答", "アンケートのご回答", "モニター募集",
    "商品モニター", "体験談", "座談会", "方言", "治験", "被験者", "実験参加", "実験に参加",
    "実験協力", "実験へのご協力", "調査協力者",
    # Adobe 製品での作業
    "Adobe", "Photoshop", "Illustrator", "Premiere", "After Effects", "InDesign", "Lightroom",
    "フォトショ", "イラレ",
)

#: 言葉の直後にこれが続くときは「不要」の意味なので、除外の根拠にしない（例:「撮影不要」）。
_NEGATION_SUFFIXES: tuple[str, ...] = ("不要", "なし", "無し", "は不要", "はありません", "はなし", "は無し", "経験不要")
_NEGATION_WINDOW = 6
#: 言葉の直後にこれが続くときは、AI で仕上げられる別の作業を指すので除外の根拠にしない
#: （例:「アンケート集計」はデータの整理、「撮影済みの写真」は渡された素材）。
_ALLOWED_FOLLOWERS: dict[str, tuple[str, ...]] = {
    "アンケート": ("集計", "の集計", "結果の入力", "結果の集計", "データ入力", "データの入力", "フォーム", "の作成", "作成"),
    "インタビュー": ("の文字起こし", "音源の文字起こし", "文字起こし", "の書き起こし", "書き起こし"),
    "撮影": ("済み", "済", "された", "した写真", "した画像", "データ", "素材"),
    "営業": ("資料", "リスト", "メールの作成", "メール作成", "メール文", "文章", "日"),
}

#: 題名か一覧の概要にあれば、生成 AI で仕上げやすい作業として詳しく読む候補の先に並べる言葉。
PREFERRED_LISTING_WORDS: tuple[str, ...] = (
    # データの入力・転記・整理
    "データ入力", "入力作業", "転記", "データ整理", "データ収集", "データ作成", "リスト作成", "名簿",
    "文字起こし", "テキスト化", "データクレンジング", "集計",
    # Excel・VBA・Python などの自動化と小さなツール
    "Excel", "エクセル", "スプレッドシート", "Googleスプレッドシート", "VBA", "マクロ", "GAS",
    "Google Apps Script", "Python", "パイソン", "TypeScript", "JavaScript", "スクリプト", "自動化",
    "スクレイピング", "ツール作成", "ツールの作成", "ツール開発", "効率化",
    # 調査・資料
    "調査", "リサーチ", "資料作成", "資料の作成", "マニュアル", "パワーポイント", "PowerPoint", "スライド",
    # 文章・翻訳
    "記事", "ライティング", "執筆", "リライト", "校正", "翻訳", "英訳", "和訳",
    # AI 可の画像
    "AI画像", "画像生成", "生成AI", "AIイラスト",
)

#: 並べ方の順位（小さいほど先）。
FIT_PREFERRED = 0
FIT_NEUTRAL = 1


def _fold(text: Any) -> str:
    """全角・半角と英字の大小を揃える（「ＥＸＣＥＬ」「excel」も同じ語として数える）。"""

    return unicodedata.normalize("NFKC", str(text or "")).casefold()


_TITLE_WORDS = tuple(_fold(word) for word in UNSUITABLE_TITLE_WORDS)
_LISTING_PHRASES = tuple(_fold(word) for word in UNSUITABLE_LISTING_PHRASES)
_PREFERRED_WORDS = tuple(_fold(word) for word in PREFERRED_LISTING_WORDS)
_NEGATIONS = tuple(_fold(word) for word in _NEGATION_SUFFIXES)
_FOLLOWERS = {_fold(word): tuple(_fold(item) for item in items) for word, items in _ALLOWED_FOLLOWERS.items()}


def _affirmed(text: str, word: str) -> bool:
    """``word`` が ``text`` に「不要」などの打ち消しや、別の作業を指す続き無しで現れるか。"""

    exempt = _NEGATIONS + _FOLLOWERS.get(word, ())
    start = text.find(word)
    while start >= 0:
        tail = text[start + len(word):start + len(word) + _NEGATION_WINDOW + 4].lstrip(" 　・:：")
        if not tail.startswith(exempt):
            return True
        start = text.find(word, start + 1)
    return False


def listing_summary(row: Any) -> str:
    """一覧の概要。詳細を読んだ後は ``source_text`` が詳細本文になるので、一覧の時点の概要だけを使う。"""

    snapshot = getattr(row, "source_snapshot_json", None)
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    context = snapshot.get("context")
    if isinstance(context, str):
        return context
    if snapshot.get("detail_capture_status") == "complete":
        return ""
    text = getattr(row, "source_text", None)
    return text if isinstance(text, str) else ""


def unsuitable_listing_word(title: Any, summary: Any = "") -> str | None:
    """一覧の題名・概要から、AI で仕上げられないと分かる言葉を返す。無ければ None。"""

    folded_title = _fold(title)
    for raw, word in zip(UNSUITABLE_TITLE_WORDS, _TITLE_WORDS):
        if _affirmed(folded_title, word):
            return raw
    folded_summary = _fold(summary)
    for raw, word in zip(UNSUITABLE_LISTING_PHRASES, _LISTING_PHRASES):
        if _affirmed(folded_title, word) or _affirmed(folded_summary, word):
            return raw
    return None


def listing_fit_rank(title: Any, summary: Any = "") -> int:
    """詳しく読む候補の並べ方の順位。AI で仕上げやすい作業は ``FIT_PREFERRED``。"""

    text = _fold(title) + "\n" + _fold(summary)
    return FIT_PREFERRED if any(word in text for word in _PREFERRED_WORDS) else FIT_NEUTRAL


__all__ = [
    "FIT_NEUTRAL",
    "FIT_PREFERRED",
    "PREFERRED_LISTING_WORDS",
    "UNSUITABLE_LISTING_PHRASES",
    "UNSUITABLE_TITLE_WORDS",
    "listing_fit_rank",
    "listing_summary",
    "unsuitable_listing_word",
]

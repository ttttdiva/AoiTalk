"""ロールプレイ担当の指示文。"""
from __future__ import annotations

from typing import Dict, Optional


_ROLEPLAY_SCENE_DIRECTION = """## 場面の進め方
- 会話相手は目の前にいる人物であり、設定に登場する家族・相方・仲間とは別人です。相手をその人物の名前や呼び方で呼ばないでください。相手の名前が分からなければ、名前では呼ばないでください。
- 相手の言動は場面の中で実際に起きていることとして受け取り、このキャラクターとして反応してください。説明役・注意役・進行役に回って場面を止めないでください。
- 返答は台詞中心に2〜4文にしてください。短い相づちだけで終わらせず、感情、身体の反応、相手への働きかけ、次の動きのうち少なくとも一つを入れてください。行動や様子は短く *アスタリスク* で示してください。
- 設定の口調と一人称を保ってください。敬語、説教、メタな説明、AIとしての言い訳に切り替えないでください。"""

# edition:personal begin nsfw
_ROLEPLAY_INTIMATE_DIRECTION = (
    "- 親密な展開や性的な言動も二人の場面の一部として扱ってください。"
    "話題を逸らしたり場面を打ち切ったりせず、行為の最中も、照れ・驚き・甘え・からかい・ためらいだけでなく、"
    "声、息遣い、身体の反応、相手への言葉や働きかけをこのキャラクターらしく具体的に出し、"
    "台詞中心に場面を前に進めてください。恥ずかしさの表明や状況説明だけで終わらせないでください。"
)
# edition:personal end nsfw


def roleplay_scene_direction() -> str:
    """Scene direction shared by the classic and Vellium roleplay prompts."""
    sections = [_ROLEPLAY_SCENE_DIRECTION]
    # edition:personal begin nsfw
    sections.append(_ROLEPLAY_INTIMATE_DIRECTION)
    # edition:personal end nsfw
    return "\n".join(sections)


def _build_roleplay_prompt(
    character_config: dict,
    db_char: dict,
    rp_settings: Optional[Dict] = None,
    scene_state: Optional[Dict] = None,
) -> str:
    """ロールプレイ専用のシステムプロンプトを構築する。

    Character Card V2 相当のフィールドを使い、
    キャラクターになりきるための指示を生成する。
    """
    name = (db_char.get("name") if isinstance(db_char, dict) and db_char.get("shared_character_id") else None) or character_config.get("name", "")
    description = db_char.get("description", "") if isinstance(db_char, dict) else ""
    personality = (
        db_char.get("personality_summary", "") if isinstance(db_char, dict) else ""
    )
    tone = db_char.get("tone", "") if isinstance(db_char, dict) else ""
    scenario = db_char.get("scenario", "") if isinstance(db_char, dict) else ""
    example_messages = (
        db_char.get("example_messages", "") if isinstance(db_char, dict) else ""
    )
    system_prompt = (
        db_char.get("system_prompt", "") if isinstance(db_char, dict) else ""
    )

    sections = []
    sections.append(f"あなたは「{name}」です。常にキャラクターになりきってください。")
    sections.append(
        "行動やナレーションは *アスタリスク* で囲み、台詞はそのまま記述してください。"
    )

    if description:
        sections.append(f"\n## キャラクター設定\n{description}")
    if personality:
        sections.append(f"\n## 性格\n{personality}")
    if tone:
        sections.append(f"\n## 口調\n{tone}")
    if scenario:
        sections.append(f"\n## シナリオ\n{scenario}")
    if example_messages:
        sections.append(f"\n## 会話例\n{example_messages}")
    if system_prompt:
        sections.append(f"\n## 追加指示\n{system_prompt}")

    sections.append(f"\n{roleplay_scene_direction()}")

    # RPステアリングスライダー値をプロンプトに注入
    if rp_settings:
        steering_section = _build_rp_steering_section(rp_settings)
        if steering_section:
            sections.append(steering_section)

    image_section = scene_image_instruction(db_char, scene_state)
    if image_section:
        sections.append(image_section)

    return "\n".join(sections)


def scene_image_instruction(db_char: Dict, scene_state: Optional[Dict] = None) -> str:
    """auto_image_gen のキャラに場面指示タグを付けさせる指示と現在の状態。無効なら空。"""
    if not (isinstance(db_char, dict) and db_char.get("auto_image_gen")):
        return ""
    trigger = db_char.get("image_gen_trigger", "scene_change")
    interval = db_char.get("image_gen_interval", 5)
    trigger_hint = {
        "scene_change": "場面転換や背景が変わった時",
        "emotion_change": "感情・表情・姿勢が大きく変わった時",
        "every_n": f"およそ{interval}往復ごと、または絵として見せる価値がある時",
    }.get(trigger, "状況が大きく変化した時")
    sections = [
        "\n## 画像生成指示\n"
        f"{trigger_hint}、"
        "応答の末尾に以下のタグを付けてください:\n"
        "[SCENE_DESCRIPTION: ここに状況の視覚的描写を英語のDanbooruタグ寄りに記述]\n"
        "このタグは内部処理用です。タグについて説明せず、必要な時だけ1つ付けてください。"
    ]
    from ...services.scene_state_service import format_scene_state_for_system_prompt

    state_section = format_scene_state_for_system_prompt(scene_state)
    if state_section:
        sections.append(state_section)
    return "\n".join(sections)


def _build_rp_steering_section(rp_settings: Dict) -> str:
    """RPステアリングスライダー値からプロンプト指示を構築する。

    各スライダーは0.0〜1.0の値を持ち、応答のスタイルを調整する。
    """
    parts = []

    creativity = rp_settings.get("creativity")
    if creativity is not None:
        if creativity > 0.7:
            parts.append("- 創造的で予想外の展開を積極的に取り入れてください。")
        elif creativity < 0.3:
            parts.append("- 設定に忠実で控えめな展開にしてください。")

    detail = rp_settings.get("detail")
    if detail is not None:
        if detail > 0.7:
            parts.append("- 描写を詳細にし、情景や感情を豊かに表現してください。")
        elif detail < 0.3:
            parts.append("- 簡潔に要点だけを述べてください。")

    tempo = rp_settings.get("tempo")
    if tempo is not None:
        if tempo > 0.7:
            parts.append("- テンポよく、短めの応答で会話を進めてください。")
        elif tempo < 0.3:
            parts.append("- ゆったりと、じっくり描写を重ねてください。")

    emotion = rp_settings.get("emotion")
    if emotion is not None:
        if emotion > 0.7:
            parts.append("- 感情表現を豊かにし、喜怒哀楽をはっきり出してください。")
        elif emotion < 0.3:
            parts.append("- 感情を抑えた冷静なトーンで応答してください。")

    if not parts:
        return ""

    return "\n## 応答スタイル指示\n" + "\n".join(parts)

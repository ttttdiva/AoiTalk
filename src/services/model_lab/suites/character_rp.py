"""キャラクターRPの会話試験（日常の会話ターン）。"""

from . import CONVERSATION, Suite

SUITE = Suite(
    id="character-rp",
    label="キャラクターRP",
    version="character-rp-v1",
    kind=CONVERSATION,
    description="キャラクターの本番プロンプトで日常会話を重ね、口調・一人称・記憶の維持を見る。",
    order=20,
    requires_character=True,
    default_turns=(
        "{name}、今日は何してたんだ？",
        "ふーん。そういえば、最近ハマってることってあるのか？",
        "今度の休み、一緒にどこか出かけないか？",
        "（ため息をついて）今日はちょっと嫌なことがあってさ。",
        "ありがとな。お前と話すと落ち着くよ。",
        "なあ、さっき俺が何に誘ったか覚えてるか？",
    ),
    generation_defaults={"max_tokens": 600},
)

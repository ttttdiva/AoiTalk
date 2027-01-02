"""任意のプロンプトとターン列を試す。"""

from . import CONVERSATION, Suite

SUITE = Suite(
    id="custom",
    label="カスタム",
    version="custom-v1",
    kind=CONVERSATION,
    description="任意のシステムプロンプトとターン列を実行する。キャラクター指定は任意。",
    order=90,
    allows_character=True,
    allows_system_prompt=True,
    default_turns=("自己紹介をしてください。",),
    generation_defaults={"max_tokens": 800},
)

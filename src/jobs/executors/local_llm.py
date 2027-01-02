"""ローカル経路の登録。モデルの取得と解放は aoidots_local が行う。"""
from .api_llm import ApiLLMExecutor


class LocalLLMExecutor(ApiLLMExecutor):
    id = "local_llm"

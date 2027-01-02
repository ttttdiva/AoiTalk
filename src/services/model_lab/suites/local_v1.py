"""速度・VRAM・タスク所要時間（scripts/local_llm_benchmark.py の固定条件）。"""

from scripts.local_llm_benchmark import SUITE_VERSION

from ..records import LOCAL_V1_ID, LOCAL_V1_LABEL
from . import BENCHMARK, Suite

SUITE = Suite(
    id=LOCAL_V1_ID,
    label=LOCAL_V1_LABEL,
    version=SUITE_VERSION,
    kind=BENCHMARK,
    description="固定プロンプトの生成速度・VRAM peak・合成ツールタスク4件を測る（条件固定）。",
    order=10,
)

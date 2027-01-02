"""PostgreSQL のデッドロック（SQLSTATE 40P01）の判定と、犠牲になった取引の再試行。

PostgreSQL は循環待ちを検出すると片方の取引だけを 40P01 で中断する。中断された
取引は全体が rollback されているので、取引を最初からやり直せば成功できる。
取引を開始して終わらせる関数だけがこの再試行を使う。呼び出し元が開いた取引の
途中を再実行してはならない。
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from typing import TypeVar

logger = logging.getLogger(__name__)

DEADLOCK_SQLSTATE = "40P01"
DEFAULT_DEADLOCK_ATTEMPTS = 3

_T = TypeVar("_T")


def is_database_deadlock(exc: BaseException) -> bool:
    """``exc`` またはその原因の連鎖に、PostgreSQL のデッドロックがあるか。

    SQLAlchemy は ``DBAPIError.orig`` に、asyncpg は ``sqlstate`` 属性と
    ``DeadlockDetectedError`` 型に、psycopg2 は ``pgcode`` 属性にコードを持つ。
    """

    seen: set[int] = set()
    pending: list[BaseException | None] = [exc]
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        if (
            getattr(current, "sqlstate", None) == DEADLOCK_SQLSTATE
            or getattr(current, "pgcode", None) == DEADLOCK_SQLSTATE
            or type(current).__name__ == "DeadlockDetectedError"
        ):
            return True
        pending.extend(
            [getattr(current, "orig", None), current.__cause__, current.__context__]
        )
    return False


async def _backoff(attempt: int) -> None:
    """相手の取引が終わるまでの間隔を、衝突し続けないようにずらして待つ。"""

    await asyncio.sleep(0.05 * attempt + random.random() * 0.1)


async def retry_on_deadlock(
    operation: Callable[[], Awaitable[_T]],
    *,
    label: str,
    attempts: int = DEFAULT_DEADLOCK_ATTEMPTS,
) -> _T:
    """``operation`` を呼び、デッドロックで中断されたときだけ最大 ``attempts`` 回まで再実行する。

    ``operation`` は毎回、自分の取引を開いて閉じ、副作用が取引の中だけに収まる
    ものでなければならない。デッドロック以外の例外はそのまま伝える。
    """

    attempts = max(1, int(attempts))
    for attempt in range(1, attempts + 1):
        try:
            return await operation()
        except Exception as exc:
            if not is_database_deadlock(exc) or attempt >= attempts:
                raise
            logger.warning(
                "Database deadlock in %s (attempt %d/%d); retrying the transaction",
                label,
                attempt,
                attempts,
            )
            await _backoff(attempt)
    raise AssertionError("unreachable")  # pragma: no cover

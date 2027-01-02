"""Owner-facing wording for every Local Browser reason code.

The watcher publishes a fixed reason code when the dedicated browser is not usable. A
bare code tells the owner nothing, so a notification explains what is happening and what
to do about it. Each text below was written from the place in ``broker.py`` /
``cdp_broker.py`` that produces the code; keep them in step when a code changes meaning.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from ... import feature_modules


_BROKER_COMMAND = "python -m src.services.local_browser.cdp_broker --serve"
_BROKER_LOG = r"%LOCALAPPDATA%\AoiTalk\browser-broker\broker-diagnostics.log"
_SAFE_DETAIL = re.compile(r"^[A-Za-z0-9_]{1,64}$")


@dataclass(frozen=True, slots=True)
class ReasonGuidance:
    summary: str  # one line: what is wrong
    cause: str  # what is happening
    auto: str  # what AoiTalk keeps doing by itself
    action: str  # what the owner should do once it has lasted this long


@dataclass(frozen=True, slots=True)
class LoginGuidance:
    summary: str
    cause: str
    action: str


REASON_GUIDANCE: dict[str, ReasonGuidance] = {
    "cdp_disconnected": ReasonGuidance(
        summary="専用ブラウザ(Edge)との接続が切れています",
        cause=(
            "broker(専用ブラウザの管理プロセス)は動いていますが、専用 Edge との CDP 接続が"
            "切れたまま戻っていません。専用 Edge が閉じられた、固まった、といった場合に起こります。"
        ),
        auto="AoiTalk は broker に再接続を要求し続けます。専用 Edge が無ければ broker が起動し直します。",
        action=(
            f"broker のプロセス({_BROKER_COMMAND})を終了してください。"
            "AoiTalk が broker と専用 Edge への接続を起動し直します。"
        ),
    ),
    "broker_unavailable": ReasonGuidance(
        summary="broker に接続できないか、broker が専用ブラウザに接続できません",
        cause=(
            "AoiTalk から broker へのやり取りに失敗したか、broker が専用 Edge への接続に失敗しました。"
            "接続の途中段階が時間切れになった場合や、broker 側の自動再接続が上限(10分に5回)に達した場合も"
            "この理由コードになります。どの失敗かは詳細で分かります。"
        ),
        auto="AoiTalk は broker がいなければ起動し直し、再接続を繰り返します。",
        action=(
            f"broker の診断ログ({_BROKER_LOG})の最後の行を確認し、"
            f"broker のプロセス({_BROKER_COMMAND})を終了して起動し直させてください。"
        ),
    ),
    "broker_start_failed": ReasonGuidance(
        summary="broker を起動できません",
        cause=(
            f"AoiTalk が broker のプロセス({_BROKER_COMMAND})を起動できませんでした。"
            "起動に使う Python 実行ファイルや作業フォルダを開けない場合などに起こります。"
            "broker の監視処理そのものを開始できなかった場合も、この理由コードになります。"
        ),
        auto="AoiTalk は間隔を空けて broker の起動をやり直します。",
        action=(
            "AoiTalk のログで「local browser」を含む直近の警告(スタックトレース付き)を確認し、"
            "原因を取り除いたうえで AoiTalk を再起動してください(scripts/restart_aoitalk.py)。"
        ),
    ),
    "broker_start_timeout": ReasonGuidance(
        summary="broker を起動しましたが応答しません",
        cause=(
            "AoiTalk が broker のプロセスを起動しましたが、待ち時間内に応答しませんでした。"
            "すでに動いている broker が応答しない場合、多重起動を防ぐため新しい broker は起動できません。"
        ),
        auto="AoiTalk は間隔を空けて broker の起動をやり直します。",
        action=(
            f"応答しない broker のプロセス({_BROKER_COMMAND})が残っていれば終了してください。"
            f"それでも解消しない場合は broker の診断ログ({_BROKER_LOG})の最後の行を確認してください。"
        ),
    ),
    "broker_mode_unknown": ReasonGuidance(
        summary="動いている broker が専用モードではありません",
        cause=(
            "応答した broker が、モード dedicated(専用)を返しませんでした(モード情報が無い、または別のモード)。"
            "旧版の broker など、別の broker が動いたままになっている可能性があります。"
        ),
        auto=(
            "AoiTalk は定期的に確認し直しますが、専用モードの broker にしか接続せず、"
            "新しい broker も起動しません。"
        ),
        action=(
            f"その broker のプロセス({_BROKER_COMMAND} など)を終了してください。"
            "AoiTalk が専用の broker を起動し直します。"
        ),
    ),
    "browser_restart_limit": ReasonGuidance(
        summary="自動復旧を一時停止しています",
        cause=(
            "AoiTalk の自動復旧が10分間に5回失敗したため、再試行を止めています。"
        ),
        auto="5回の失敗のうち最も古いものから10分たつと、AoiTalk は再試行を再開します。",
        action="直前の失敗の原因を取り除いてください。",
    ),
    "edge_broker_profile_in_use": ReasonGuidance(
        summary="旧版の専用ブラウザがまだ動いているため、プロファイルを移行できません",
        cause=(
            "専用ブラウザのプロファイルを旧版の保存場所から AoiTalk の保存場所へ移す必要がありますが、"
            "旧版のプロファイルを使っている Edge がまだ動いているため、移行を中止しました。"
            "旧版の Gateway が起動した専用 Edge や broker が残っている場合に起こります。"
        ),
        auto="AoiTalk は間隔を空けて接続をやり直します。旧版の Edge が止まれば、自動でプロファイルを移行して接続します。",
        action=(
            "旧版の Gateway が起動した専用 Edge と broker(タスク スケジューラの旧 broker タスクを含む)を"
            "停止してください。"
        ),
    ),
    "browser_not_ready": ReasonGuidance(
        summary="ローカルブラウザが準備できていません",
        cause=(
            "ローカルブラウザが準備完了にならず、失敗の理由も記録されていません。"
            "ローカルブラウザが無効(環境変数 AOITALK_LOCAL_BROWSER=0、または Windows 以外)のとき、"
            "または起動処理が終わる前の状態です。"
        ),
        auto="この状態では AoiTalk は復旧処理を行いません。",
        action=(
            "ローカルブラウザを使う設定なら、AOITALK_LOCAL_BROWSER が 0 になっていないか確認し、"
            "AoiTalk を再起動してください(scripts/restart_aoitalk.py)。使わない設定なら対処は不要です。"
        ),
    ),
}

# The two ways the owner-session login (AoiTalk's own cookie in the dedicated profile) fails.
LOGIN_FAILURE_GUIDANCE: dict[str, LoginGuidance] = {
    "login_issue_failed": LoginGuidance(
        summary="AoiTalk のログイン用 cookie を発行できません",
        cause=(
            "セッション cookie を発行する処理(src/services/local_browser/owner_store.py)が"
            "失敗しました。"
        ),
        action=(
            "データベースに接続できるか、NEXTAUTH_SECRET が設定されているか、"
            "AOITALK_LOCAL_BROWSER_OWNER_USER_ID のユーザーが有効でパスワード再設定待ちではないかを"
            "確認してください。"
        ),
    ),
    "login_cookie_set_failed": LoginGuidance(
        summary="専用ブラウザへ AoiTalk のログイン状態を入れられません",
        cause="専用ブラウザへ接続して cookie を読み書きする処理が失敗しました。",
        action="専用ブラウザ(Edge)が開いていて操作できる状態か確認してください。",
    ),
}

_UNKNOWN_REASON = ReasonGuidance(
    summary="ローカルブラウザに異常があります",
    cause="想定していない理由コードです。",
    auto="自動復旧の内容は分かりません。",
    action="AoiTalk のログで「local browser」を含む直近の行を確認してください。",
)


def _count(value: int) -> int:
    return max(0, int(value))


def unhealthy_message(
    reason: str,
    *,
    minutes: int,
    broker_restarts: int,
    reconnect_attempts: int,
    detail: str | None = None,
    last_failure: tuple[str, str | None] | None = None,
) -> str:
    """Body of the 'browser not usable for N minutes' notification.

    ``broker_restarts`` and ``reconnect_attempts`` are the numbers actually counted since
    the browser was last ready: how often AoiTalk started the broker process again, and how
    often it asked the broker to reconnect to Edge.
    """
    guidance = REASON_GUIDANCE.get(reason, _UNKNOWN_REASON)
    lines = [
        f"{guidance.summary}(理由コード: {reason})",
        f"【状況】{guidance.cause}",
    ]
    if detail and detail != reason and _SAFE_DETAIL.fullmatch(detail):
        lines.append(f"【詳細】{detail}")
    lines.append(f"【継続】異常が{max(0, int(minutes))}分続いています。")
    lines.append(
        f"【自動復旧】この異常の間に、broker の再起動 {_count(broker_restarts)} 回 / "
        f"再接続の試行 {_count(reconnect_attempts)} 回。{guidance.auto}"
    )
    action = guidance.action
    if reason == "browser_restart_limit":
        # The limit replaces the reason that caused it, so name that cause and its remedy.
        if last_failure is None:
            action = "AoiTalk のログで「local browser」を含む直近の警告を確認してください。"
        else:
            last_code, last_detail = last_failure
            last_guidance = REASON_GUIDANCE.get(last_code)
            shown = f"{last_code} / {last_detail}" if last_detail else last_code
            lines.append(f"【直前の失敗】{shown}" + (f": {last_guidance.summary}" if last_guidance else ""))
            if last_guidance is not None:
                action = last_guidance.action
    lines.append(f"【対処】{action}")
    return "\n".join(lines)


def login_message(
    *,
    minutes: int,
    failure_code: str,
    failures: int,
    recheck_minutes: int,
) -> str:
    """Body of the 'AoiTalk's own login could not be placed in the browser' notification."""
    guidance = LOGIN_FAILURE_GUIDANCE[failure_code]
    sites = "・".join(feature_modules.external_login_sites())
    examples = f"{sites} など" if sites else ""
    return "\n".join(
        (
            f"{guidance.summary}(理由コード: browser_login_required)",
            "【状況】専用ブラウザは使える状態ですが、AoiTalk 自身のセッション(cookie)を専用ブラウザへ入れる処理が"
            f"失敗し続けています。{guidance.cause}{examples}外部サイトのログインとは別の問題です。",
            f"【詳細】{failure_code}",
            f"【継続】失敗が{max(0, int(minutes))}分続いています。",
            f"【自動復旧】AoiTalk は{max(1, int(recheck_minutes))}分ごとに再確認します(これまでの失敗 {_count(failures)} 回)。",
            f"【対処】{guidance.action}",
        )
    )

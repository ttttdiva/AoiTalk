"""Sakana Chat through the public, rendered browser UI only.

One persistent profile belongs to one AoiTalk owner. No private HTTP endpoints,
cookie export, challenge bypass, account rotation or automatic resubmission.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager, suppress
import hashlib
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from urllib.parse import urlsplit
from uuid import uuid4

from src.jobs.team_composition import setting
from src.jobs.types import FailureClass

HOME = "https://chat.sakana.ai/"
PROVIDER = "sakana-web"
MODELS = {"fugu-max": "Fugu Max", "sakana-namazu": "Namazu"}
# Only labels observed for the configured models. Do not silently opt in
# to another model when the service adds a new variant.
MODEL_LABELS = {"fugu-max": ("Fugu Max", "Fugu Max 1.0", "Fugu Max 2.0"), "sakana-namazu": ("Namazu",)}
COMPOSER = "textarea[data-slot=textarea]:visible"
PICKER = re.compile(r"モデルと回答スタイルを選択|select model and response style", re.I)
SEND = 'button[data-dd-action-name="send-message"]:visible'
NEW_CHAT = 'button[data-dd-action-name="new-chat"]:visible'
LOGIN = 'button[data-dd-action-name="open-login-modal"]:visible'
STOP = re.compile(r"^(?:生成を停止|回答を停止|停止|Stop(?: generating| response)?)$", re.I)
NOTICES = '[role="alert"]:visible,[role="dialog"]:visible,[data-sonner-toast]:visible'
_LIMIT = re.compile(r"利用上限|利用回数の上限|(?:usage|message|rate) limit (?:reached|exceeded)|quota exhausted", re.I)
_AUTH = re.compile(r"ログインで利用可能|ログインが必要|sign in to (?:use|continue)|login required", re.I)
_ERROR = re.compile(r"接続できません|接続に失敗|エラーが発生|something went wrong|connection failed", re.I)
_GUARD = threading.Lock()
_STABLE_REPLY_SECONDS = 5


class SakanaWebError(RuntimeError):
    def __init__(self, failure: FailureClass, message: str):
        self.failure = failure
        super().__init__(message)


def owner_id(config) -> str:
    value = setting(config, "sakana_web.owner_user_id", "")
    return value.strip() if isinstance(value, str) else ""


def owner_allowed(config, identity: str) -> bool:
    bound = owner_id(config)
    return bool(bound and bound == str(identity or "").strip())


def profile_dir(identity: str) -> Path:
    if not identity:
        raise SakanaWebError(FailureClass.AUTHENTICATION, "Sakana Chat の所有者が未設定です。")
    root = os.environ.get("LOCALAPPDATA")
    base = Path(root) / "AoiTalk" if root else Path.home() / ".aoitalk"
    return base / "sakana-web-profiles" / hashlib.sha256(identity.encode()).hexdigest()


def _ready_file(identity: str, model: str) -> Path:
    if model not in MODELS:
        raise ValueError("Unsupported Sakana model")
    return profile_dir(identity) / (model + ".ready")


def record_ready(identity: str, model: str, ready: bool) -> None:
    path = _ready_file(identity, model)
    if ready:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    else:
        path.unlink(missing_ok=True)


def sakana_web_ready(config, model: str | None = None) -> bool:
    identity = owner_id(config)
    models = [model] if model else MODELS
    return bool(identity and any(m in MODELS and _ready_file(identity, m).is_file() for m in models))


def response_markers(token: str) -> tuple[str, str]:
    return f"AOITALK_RESULT_BEGIN_{token}", f"AOITALK_RESULT_END_{token}"


def correlated_prompt(prompt: str, token: str) -> str:
    # The complete markers do not occur in the submitted prompt, so the
    # rendered user-message echo cannot be mistaken for a model reply.
    return (prompt + "\n\n最終回答の前後には、次の文字列を結合したマーカーをそれぞれ独立した行に出力してください。"
            "開始行は AOITALK_RESULT_BEGIN_ と " + token +
            " を空白なしで結合した文字列、終了行は AOITALK_RESULT_END_ と同じ識別子を結合した文字列です。"
            "回答本文のみを両者の間に置き、マーカーの前後には空行を入れ、説明・コードフェンスで囲わないでください。")


def extract_answer(rendered: str, token: str) -> str | None:
    begin, end = response_markers(token)
    # Match whole, visible lines only; reject missing/duplicate boundaries.
    starts = list(re.finditer(r"(?m)^[ \t]*" + re.escape(begin) + r"[ \t]*\r?$", rendered))
    ends = list(re.finditer(r"(?m)^[ \t]*" + re.escape(end) + r"[ \t]*\r?$", rendered))
    if len(starts) != 1 or len(ends) != 1 or starts[0].end() >= ends[0].start():
        return None
    return rendered[starts[0].end():ends[0].start()].strip() or None


def classify_notice(text: str) -> SakanaWebError | None:
    if _LIMIT.search(text):
        return SakanaWebError(FailureClass.QUOTA_EXHAUSTED, "Sakana Chat の利用上限に達しました。")
    if _AUTH.search(text):
        return SakanaWebError(FailureClass.AUTHENTICATION, "Sakana Chat に再ログインしてください。")
    if _ERROR.search(text):
        return SakanaWebError(FailureClass.UNAVAILABLE, "Sakana Chat の画面に接続エラーが表示されました。")
    return None


def _on_sakana(page) -> bool:
    url = urlsplit(page.url)
    return url.scheme == "https" and url.hostname == "chat.sakana.ai" and url.port in (None, 443)


async def _check_page(page):
    if not _on_sakana(page):
        raise SakanaWebError(FailureClass.AUTHENTICATION, "Sakana Chat の画面に戻ってログインを確認してください。")
    for notice in await page.locator(NOTICES).all_inner_texts():
        error = classify_notice(notice)
        if error:
            raise error


@asynccontextmanager
async def browser(identity: str):
    """An ordinary dedicated Edge session; never attach to the user's daily Edge."""
    if not _GUARD.acquire(blocking=False):
        raise SakanaWebError(FailureClass.RATE_LIMITED, "Sakana Chat の専用ブラウザは使用中です。")
    context = None
    try:
        from playwright.async_api import async_playwright
        from src.utils.subprocess_env import build_aoitalk_subprocess_env
        path = profile_dir(identity)
        path.mkdir(parents=True, exist_ok=True)
        async with async_playwright() as pw:
            try:
                context = await pw.chromium.launch_persistent_context(
                    str(path), channel="msedge" if os.name == "nt" else "chromium",
                    headless=True, locale="ja-JP", env=build_aoitalk_subprocess_env(),
                    timeout=20000,
                )
                page = await context.new_page()
                yield page
            finally:
                if context is not None:
                    with suppress(Exception):
                        await context.close()
    finally:
        _GUARD.release()


def _selected_model(text: str, model: str) -> bool:
    label = " ".join(text.split())
    return any(label == name or label.startswith(name + " ") and
               label[len(name) + 1:] in {"高", "中", "低", "思考あり", "思考なし", "High", "Medium", "Low", "Thinking"}
               for name in MODEL_LABELS[model])


class SakanaWebTransport:
    async def prepare(self, page, model: str):
        if model not in MODELS:
            raise SakanaWebError(FailureClass.UNAVAILABLE, "未対応の Sakana Chat モデルです。")
        await page.goto(HOME, wait_until="domcontentloaded", timeout=30000)
        await _check_page(page)
        new = page.locator(NEW_CHAT).first
        if await new.is_visible():
            await new.click(timeout=5000)
        picker = page.get_by_role("button", name=PICKER).first
        await picker.wait_for(state="visible", timeout=20000)
        # Wait for account hydration before treating the guest UI as definitive.
        composer = page.locator(COMPOSER).first
        await composer.wait_for(state="visible", timeout=20000)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            await _check_page(page)
            placeholder = await composer.get_attribute("placeholder") or ""
            if await composer.is_enabled() and not re.search(r"準備|preparing|connecting", placeholder, re.I):
                break
            await asyncio.sleep(0.5)
        else:
            if await page.locator(LOGIN).count():
                raise SakanaWebError(FailureClass.AUTHENTICATION, "Sakana Chat の専用プロファイルにログインしてください。")
            raise SakanaWebError(FailureClass.UNAVAILABLE, "Sakana Chat の接続準備が完了しません。")
        if await page.locator(LOGIN).count():
            raise SakanaWebError(FailureClass.AUTHENTICATION, "Sakana Chat の専用プロファイルにログインしてください。")
        if not _selected_model(await picker.inner_text(), model):
            menu = page.locator('[role="menu"]:visible').first
            for _ in range(2):
                await picker.click(timeout=5000)
                try:
                    await menu.wait_for(state="visible", timeout=10000)
                    break
                except Exception:
                    continue
            else:
                raise SakanaWebError(FailureClass.UNAVAILABLE, "Sakana Chat のモデルメニューを開けません。")
            if model == "fugu-max" and _AUTH.search(await menu.inner_text()):
                raise SakanaWebError(FailureClass.AUTHENTICATION, "Fugu Max はログインが必要です。")
            labels = {line.strip() for line in (await menu.inner_text()).splitlines()}
            choices = labels.intersection(MODEL_LABELS[model])
            if len(choices) != 1:
                raise SakanaWebError(FailureClass.UNAVAILABLE, "Sakana Chat で指定したモデルを一意に確認できません。")
            await menu.get_by_text(choices.pop(), exact=True).click(timeout=5000)
        # Selection and menu dismissal render asynchronously.
        selection_deadline = time.monotonic() + 5
        while not _selected_model(await picker.inner_text(timeout=5000), model):
            if time.monotonic() < selection_deadline:
                await asyncio.sleep(0.1)
                continue
            raise SakanaWebError(FailureClass.UNAVAILABLE, "Sakana Chat のモデル選択を確認できません。")
        await _check_page(page)
        return composer

    def __init__(self):
        self._receipt = None

    async def verify_turn(self, page, model):
        """Confirm the exact previous assistant reply before any local tool call."""
        return await self._check_receipt(page, model, self._receipt)

    async def _check_receipt(self, page, model, receipt):
        if receipt is None:
            raise SakanaWebError(FailureClass.INTERRUPTED, "Sakana Chat の元の回答を確認できません。")
        old_page, old_model, url, marker, digest, history = receipt
        if page is not old_page or model != old_model or page.url != url:
            raise SakanaWebError(FailureClass.INTERRUPTED, "Sakana Chat の元の会話が切り替わりました。")
        await _check_page(page)
        picker = page.get_by_role("button", name=PICKER).first
        if (await page.locator(LOGIN).count() or await page.get_by_role("button", name=STOP).count()
                or not _selected_model(await picker.inner_text(timeout=5000), model)):
            raise SakanaWebError(FailureClass.INTERRUPTED, "Sakana Chat の元の会話とモデルを確認できません。")
        rendered = await page.locator("body").inner_text(timeout=10000)
        answer = extract_answer(rendered, marker)
        # A previous answer may remain visible in a later conversation turn;
        # reject any intervening visible history change, not just missing markers.
        if (answer is None or hashlib.sha256(answer.encode()).digest() != digest
                or hashlib.sha256(rendered.encode()).digest() != history or page.url != url):
            raise SakanaWebError(FailureClass.INTERRUPTED, "Sakana Chat の元の回答が変わりました。")
        composer = page.locator(COMPOSER).first
        if not await composer.is_visible() or not await composer.is_enabled():
            raise SakanaWebError(FailureClass.INTERRUPTED, "Sakana Chat の元の入力欄を利用できません。")
        return composer

    async def send(self, page, model: str, prompt: str, *, before_submit, on_wait, timeout: float = 900):
        self._receipt = None
        composer = await self.prepare(page, model)
        return await self._send(page, model, composer, prompt, before_submit, on_wait, timeout)

    async def follow_up(self, page, model: str, prompt: str, *, before_submit, on_wait, timeout: float = 900):
        receipt, self._receipt = self._receipt, None   # Single-use, even on timeout.
        composer = await self._check_receipt(page, model, receipt)
        # No prepare(), navigation, model selection, or new-chat action.
        return await self._send(page, model, composer, prompt, before_submit, on_wait, timeout, receipt=receipt)

    async def _send(self, page, model, composer, prompt, before_submit, on_wait, timeout, *, receipt=None):
        token = uuid4().hex
        submitted = correlated_prompt(prompt, token)
        await composer.fill(submitted, timeout=10000)
        send = page.locator(SEND).first
        # Check normal UI actionability, without forcing a disabled button.
        await send.click(trial=True, timeout=15000)
        await _check_page(page)
        if receipt is not None:
            await self._check_receipt(page, model, receipt)
        await before_submit()
        if receipt is not None:
            await self._check_receipt(page, model, receipt)
        await send.click(timeout=10000)
        deadline = time.monotonic() + timeout
        last_report = time.monotonic()
        stable_since = 0.0
        previous = None
        while time.monotonic() < deadline:
            await _check_page(page)
            rendered = await page.locator("body").inner_text(timeout=10000)
            answer = extract_answer(rendered, token)
            busy = (await page.get_by_role("button", name=STOP).count() > 0
                    or not await page.locator(SEND).count())
            now = time.monotonic()
            if answer is None or busy:
                previous = None
                stable_since = 0
            elif answer != previous:
                previous = answer
                stable_since = now
            elif now - stable_since >= _STABLE_REPLY_SECONDS:
                self._receipt = (page, model, page.url, token, hashlib.sha256(answer.encode()).digest(),
                                 hashlib.sha256(rendered.encode()).digest())
                return answer
            if now - last_report >= 15:
                await on_wait()
                last_report = now
            await asyncio.sleep(0.5)
        raise SakanaWebError(FailureClass.TIMEOUT, "Sakana Chat の回答完了を確認できませんでした。自動再送はしません。")


async def bind_owner(identity: str) -> str:
    """Resolve an active AoiTalk user without copying another user's profile."""
    from uuid import UUID
    from sqlalchemy import select
    from src.app_config_store import APP_CONFIG_MISSING, load_stored_app_config_sync, update_app_config_keys_sync
    from src.memory.database import get_database_manager
    from src.memory.models.users import User

    identity = identity.strip()
    try:
        criterion = User.id == UUID(identity)
    except ValueError:
        criterion = User.username == identity
    db = get_database_manager()
    if not await db.initialize(max_retries=1):
        raise ValueError("AoiTalk のデータベースを開けません。")
    with db.get_sync_session() as session:
        resolved = session.scalar(select(User.id).where(criterion, User.is_active.is_(True)))
    if resolved is None:
        raise ValueError("指定した AoiTalk ユーザーが見つかりません。")
    owner = str(resolved)
    stored = load_stored_app_config_sync()
    key = "sakana_web.owner_user_id"
    previous = setting(stored, key, APP_CONFIG_MISSING)
    if previous != owner and not update_app_config_keys_sync(
        {key: owner}, expected_values={key: previous}, raise_on_error=True,
    ):
        raise ValueError("同時に設定が変更されました。再実行してください。")
    return owner


def open_native_login(identity: str) -> None:
    """Open normal Edge for manual account registration/sign-in, not automation."""
    if os.name != "nt":
        raise ValueError("このセットアップコマンドは Windows の Edge 用です。")
    from src.services.local_browser.cdp_broker import DedicatedEdge
    path = profile_dir(identity)
    edge = DedicatedEdge(profile_dir=path)
    if edge._matching_profile_processes():
        raise ValueError("Sakana Chat の専用 Edge を閉じてから実行してください。")
    for model in MODELS:
        record_ready(identity, model, False)
    path.mkdir(parents=True, exist_ok=True)
    from src.utils.subprocess_env import build_aoitalk_subprocess_env
    subprocess.Popen([str(edge._edge_executable()), f"--user-data-dir={path}", "--new-window", HOME],
                     shell=False, env=build_aoitalk_subprocess_env(),
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)


async def check_model(identity: str, model: str) -> None:
    """Explicit operator-invoked, one-message E2E proof; no automatic retry."""
    record_ready(identity, model, False)
    async def noop():
        return None
    async with browser(identity) as page:
        answer = await SakanaWebTransport().send(page, model, "接続確認です。回答本文は OK のみとしてください。",
                                                before_submit=noop, on_wait=noop, timeout=180)
    if answer.strip() != "OK":
        raise SakanaWebError(FailureClass.INVALID_OUTPUT, "接続確認の回答が期待値と一致しません。")
    record_ready(identity, model, True)


async def _main(args):
    from src.app_config_store import load_stored_app_config_sync
    if args.action == "login":
        if not args.owner:
            raise ValueError("login には --owner が必要です。")
        identity = await bind_owner(args.owner)
        await asyncio.to_thread(open_native_login, identity)
        print("専用 Edge でアカウント登録・ログインしてください。メールの認証リンクは通常ブラウザで開かず、専用 Edge のアドレス欄に貼り付けて開いてください。認証後は専用 Edge を閉じて check を実行してください。")
        return
    from src.memory.database import get_database_manager
    if not await get_database_manager().initialize(max_retries=1):
        raise ValueError("AoiTalk のデータベースを開けません。")
    identity = owner_id(load_stored_app_config_sync())
    if not identity:
        raise ValueError("先に login --owner を実行してください。")
    await check_model(identity, args.model)
    print(f"{MODELS[args.model]} の送信・回答取得を確認しました。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sakana Chat の専用プロファイルと接続確認")
    parser.add_argument("action", choices=("login", "check"))
    parser.add_argument("--owner", help="AoiTalk のユーザー名または UUID（login）")
    parser.add_argument("--model", choices=tuple(MODELS), default="fugu-max")
    try:
        asyncio.run(_main(parser.parse_args()))
    except (SakanaWebError, ValueError) as error:
        raise SystemExit(str(error)) from None

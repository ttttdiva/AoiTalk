"""Gemini Apps turns in the signed-in, provider-owned Edge profile."""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from src.runtime_paths import HOME_ROOT
from src.jobs.types import FailureClass
from src.services.local_browser.cdp_broker import DedicatedEdge, open_gemini_browser

HOME = "https://gemini.google.com/app"
_CONVERSATION = re.compile(r"https://gemini\.google\.com/app/[A-Za-z0-9_-]+")
GEMINI_WEB_NEON = "gemini-4-neon-high"
GEMINI_WEB_HELIUM = "gemini-helium-high"
GEMINI_WEB_MODELS = {
    GEMINI_WEB_NEON: "Neon",
    GEMINI_WEB_HELIUM: "Helium",
}


def _model_pattern(model):
    if model not in GEMINI_WEB_MODELS:
        raise ValueError("unsupported Gemini Web model")
    return re.compile(r"\b(?:Gemini\s*)?(?:4\s+)?" + GEMINI_WEB_MODELS[model] + r"\b", re.I)

_HIGH = re.compile(r"^(?:High|高)(?:$|[\s（(：:])", re.I)
# The buttons in the list of conversations are named after their titles, and a title can hold any words.
_PICKER = re.compile(r"^(?!「|More options).*(?:モード選択ツールを開く|(?:open|select|choose).*(?:mode|model).*picker|current model)", re.I)
_LEVEL = re.compile(r"^(?!「|More options).*(?:思考レベル|thinking level|reasoning level)", re.I)
_ROLES = "[role=menuitemradio]:visible,[role=radio]:visible,[role=option]:visible,[role=menuitem]:visible"
_COMPOSER = '[contenteditable=true][role=textbox]:visible,rich-textarea [contenteditable=true]:visible'
_LOGIN = re.compile(r"^(?:ログイン|Sign in)$", re.I)
_SEND = re.compile(r"^(?:プロンプトを送信|メッセージを送信|送信|Send(?: message| prompt)?)(?:$|[ (（])", re.I)
_ALLOWED = re.compile(r"^(?:[a-zA-Z0-9_-]{8,100}|\[\[[a-zA-Z0-9_:-]{8,108}\]\])$")
_STOP = re.compile(r"^(?:Stop (?:response|generating|task)|回答の生成を停止|回答を停止|生成を停止|タスクを停止)", re.I)
_GUARD = threading.Lock()
logger = logging.getLogger(__name__)
_probing = set()
_next_probe = {}
# Chat and Task for both models all navigate the same signed-in profile.
_PROFILE_BACKOFF = 300
_PROBE_SPACING = 90
# Every check is one more page Google counts, and too many of them end in its limit on new connections.
# So a receipt holds until something fails; only then is the profile checked, more rarely each time.
_CHECK_AT_MOST = 3600
# A page that did not get ready on this PC says nothing about Google, and is well again as soon as the PC is.
_LOCAL_CHECK_AT_MOST = 600
_failed_checks = {}
_refused_in_a_row = 0
# The single shared navigation slot must never outlive a hung browser check.
_PROBE_TIMEOUT = 150
_PROBE_STUCK_AFTER = _PROBE_TIMEOUT + 60
_next_profile_probe = 0.0
_profile_blocked_until = 0.0
# Several new pages within seconds make Google refuse the whole profile for minutes.
_START_SPACING = 20.0
_next_start = 0.0
_probe_started = {}
# Observed result of the latest check, kept in memory only: what the readiness
# receipt cannot say (why a route is not admitted). Never extends a receipt.
_OUTCOME_UNAVAILABLE = "unavailable"
_OUTCOME_QUOTA = "quota"
_outcomes = {}
_authentication_required = False


def _profile_limited() -> bool:
    return time.monotonic() < _profile_blocked_until


def limited_seconds() -> float:
    """How long Google still turns away new conversations of the shared profile."""
    return max(0.0, _profile_blocked_until - time.monotonic())


async def _space_starts() -> None:
    global _next_start
    with _GUARD:
        now = time.monotonic()
        at = max(now, _next_start)
        _next_start = at + _START_SPACING
    if at > now:
        await asyncio.sleep(at - now)


def readiness_recheck_seconds() -> float | None:
    """Delay until the shared profile can be checked again, without navigating."""
    with _GUARD:
        now = time.monotonic()
        if _profile_blocked_until > now:
            return _profile_blocked_until - now
        if _probing or _next_profile_probe > now:
            return _PROBE_SPACING
    return None


def _navigation_limited() -> GeminiWebError:
    global _profile_blocked_until, _refused_in_a_row
    with _GUARD:
        _profile_blocked_until = time.monotonic() + min(_CHECK_AT_MOST, _PROFILE_BACKOFF * 2 ** min(_refused_in_a_row, 6))
        _refused_in_a_row += 1
    return GeminiWebError(FailureClass.RATE_LIMITED, "Google が Gemini Web の新規接続を制限しています。しばらく待って再確認します。")


def _navigation_works(refused: int) -> None:
    """Google let a page in. ``refused`` is the count from before that: a refusal since then stands."""
    global _profile_blocked_until, _refused_in_a_row
    with _GUARD:
        if _refused_in_a_row == refused:
            _profile_blocked_until, _refused_in_a_row = 0.0, 0


#: The name of a turn's tab, and the turns this process has open.
_TAB = "aoitalk-gemini:"
_open_markers: set[str] = set()
# A finished conversation stays open for the next message in it: loading a page is what Google refuses.
_KEPT = "aoitalk-gemini-kept"
_KEEP_SECONDS, _KEEP_AT_MOST = 3600.0, 4
_kept: dict[str, float] = {}  # The address of the conversation and when it was last used, in this order.


def keeps(conversation: str | None) -> bool:
    """Whether this conversation can go on without loading its page."""
    return conversation in _kept


async def _named(page, name: str) -> bool:
    try:
        return _on_gemini(page) and await asyncio.wait_for(page.evaluate("window.name"), 5) == name
    except Exception:
        return False


async def _close_unused(context) -> None:
    late = time.monotonic() - _KEEP_SECONDS
    for url in [url for at, url in enumerate(reversed(_kept)) if at >= _KEEP_AT_MOST or _kept[url] < late]:
        del _kept[url]
    for page in list(context.pages):
        if page.url not in _kept and await _named(page, _KEPT):
            with suppress(Exception):
                await asyncio.wait_for(page.close(), 5)


class GeminiWebError(RuntimeError):
    def __init__(self, failure: FailureClass, message: str, *, reset_at: str | None = None,
                 model_unavailable: bool = False):
        self.failure = failure
        self.reset_at = reset_at
        self.model_unavailable = model_unavailable
        super().__init__(message)


class GeminiConversationMissing(GeminiWebError):
    def __init__(self):
        super().__init__(FailureClass.UNAVAILABLE, "Gemini Web の前の会話を開けません。")


_LIMIT_NOTICE = re.compile(
    r"\b(?:reached|hit|exceeded)\s+(?:your|the|its)\s+(?:(?:weekly|daily|session|usage|message|current)\s+)*limit\b"
    r"|\b(?:usage|weekly|session)\s+limit\s+(?:reached|exceeded)\b|\bquota\s+(?:exhausted|exceeded)\b"
    r"|(?:使用量|利用|使用|週次|週間)(?:回数)?(?:の)?上限(?:に(?:達し|到達し)(?:ました|ています)|を超え(?:ました|ています))"
    r"|\bswitched\s+to\s+(?:(?:a|the|gemini|4)\s+)*(?:flash[-\s]?lite|fast,?\s+lightweight|lightweight)\b"
    r"|(?:Flash[-\s]?Lite|軽量(?:版)?モデル)\s*(?:に|へ)(?:自動的に)?切り替(?:わりました|えました|えて続行|え(?:$|[。.!！]))",
    re.I,
)


def _quota_notice(text: str) -> GeminiWebError | None:
    if not _LIMIT_NOTICE.search(text):
        return None
    reset_at = None
    if len(re.findall(r"\bresets?\b|リセット", text, re.I)) == 1:
        from src.services.provider_quota_browser import _reset_at

        reset_at = _reset_at(text, None, datetime.now(timezone.utc))
    return GeminiWebError(FailureClass.QUOTA_EXHAUSTED, "Gemini Web の現在の利用枠では指定したモデルを続行できません。", reset_at=reset_at)


async def _check_notices(page):
    alerts = page.locator('[role=alert]:visible,[role=status]:visible,mat-snack-bar-container:visible')
    notices = await alerts.evaluate_all("""els => els
        .filter(e => !e.closest('user-query,model-response,[contenteditable=true]'))
        .map(e => e.innerText || '')""")
    for notice in notices:
        if limited := _quota_notice(notice):
            raise limited


def _state_file(workspace: bool) -> Path | None:
    root = os.environ.get("LOCALAPPDATA")
    filename = "aoitalk-neon-task-gateway.ready" if workspace else "aoitalk-neon-high.ready"
    return Path(root) / "AoiTalk" / "gemini-web-profile" / filename if root and os.name == "nt" else None


def _model_state_file(workspace: bool, model: str):
    path = _state_file(workspace)
    if model == GEMINI_WEB_NEON or path is None:
        return path
    if model == GEMINI_WEB_HELIUM:
        name = path.name.replace("neon", "helium")
        return path.with_name(name if name != path.name else "helium-" + name)
    raise ValueError("unsupported Gemini Web model")


def _probe_key(workspace: bool, model: str):
    return workspace if model == GEMINI_WEB_NEON else (workspace, model)


def _note_failure(failure: FailureClass, *, workspace: bool, model: str) -> None:
    """Remember why the latest check failed, so a route is excluded for its real reason."""
    global _authentication_required
    with _GUARD:
        if failure == FailureClass.AUTHENTICATION:
            _authentication_required = True
        elif failure == FailureClass.QUOTA_EXHAUSTED:
            _outcomes[_probe_key(workspace, model)] = _OUTCOME_QUOTA
            _failed_checks[_probe_key(workspace, model)] = _failed_checks.get(_probe_key(workspace, model), 0) + 1
        elif failure != FailureClass.RATE_LIMITED:
            # A Google navigation limit is tracked by _profile_blocked_until.
            _outcomes[_probe_key(workspace, model)] = _OUTCOME_UNAVAILABLE
            _failed_checks[_probe_key(workspace, model)] = _failed_checks.get(_probe_key(workspace, model), 0) + 1


def _record(ready: bool, *, workspace: bool, model: str = GEMINI_WEB_NEON) -> None:
    global _authentication_required, _refused_in_a_row
    if ready:
        with _GUARD:
            _authentication_required, _refused_in_a_row = False, 0
            _outcomes.pop(_probe_key(workspace, model), None)
            _failed_checks.pop(_probe_key(workspace, model), None)
    path = _model_state_file(workspace, model)
    if not path or not path.parent.is_dir():
        return
    with suppress(OSError):
        if ready:
            path.touch()
        else:
            path.unlink(missing_ok=True)


def workspace_gateway_verified() -> bool:
    path = _state_file(True)
    return bool(path and path.with_suffix(".verified").is_file())


def record_workspace_gateway(verified: bool) -> None:
    path = _state_file(True)
    if path and path.parent.is_dir():
        with suppress(OSError):
            proof = path.with_suffix(".verified")
            if verified:
                proof.touch()
            else:
                proof.unlink(missing_ok=True)


def gateway_always_allowed() -> bool:
    path = _state_file(True)
    return bool(path and path.with_suffix(".always-allow").is_file())


def record_gateway_always_allow() -> None:
    path = _state_file(True)
    if path and path.parent.is_dir():
        path.with_suffix(".always-allow").touch()


def gemini_web_ready(config, *, workspace: bool = False, model: str = GEMINI_WEB_NEON) -> bool:
    """Whether the last turn or check of this model and mode succeeded; after a failure, check onboarded profiles again."""
    global _next_profile_probe
    from src.jobs.gemini_web_owner import gemini_web_owner_bound
    from src.jobs.model_ledger import route_enabled

    if not route_enabled(config, "gemini_web", "gemini-web", model):
        return False
    if not gemini_web_owner_bound(config) or _profile_limited():
        return False
    if workspace and not workspace_gateway_verified():
        return False
    path = _model_state_file(workspace, model)
    if not path or not path.parent.is_dir():
        return False
    if path.is_file():
        return True
    key = _probe_key(workspace, model)
    with _GUARD:
        # Reserve one navigation, not four queued tabs. A failing first
        # candidate must leave a slot for every other mode and family.
        now = time.monotonic()
        _expire_stuck_probes(now)
        if not _probing and now >= max(_next_profile_probe, _next_probe.get(key, 0)):
            _probing.add(key)
            _probe_started[key] = now
            _next_profile_probe = now + _PROBE_SPACING
            most = _LOCAL_CHECK_AT_MOST if _outcomes.get(key) == _OUTCOME_UNAVAILABLE else _CHECK_AT_MOST
            _next_probe[key] = now + min(most, _PROBE_SPACING * len(GEMINI_WEB_MODELS) * 2 * 2 ** min(_failed_checks.get(key, 0), 6))
            threading.Thread(target=_refresh, args=(workspace, model), daemon=True, name="gemini-web-readiness").start()
    return False


def _expire_stuck_probes(now: float) -> None:
    """Free the shared navigation slot of a check that never returned (caller holds _GUARD)."""
    for key in list(_probing):
        started = _probe_started.get(key)
        if started is not None and now - started > _PROBE_STUCK_AFTER:
            _probing.discard(key)
            _outcomes[key] = _OUTCOME_UNAVAILABLE
            logger.warning("Gemini Web readiness check did not finish; releasing its slot: key=%s", key)


def gemini_web_model_ready(config, model, *, workspace=False):
    if model in (None, "", GEMINI_WEB_NEON):
        return gemini_web_ready(config, workspace=workspace)
    if model == GEMINI_WEB_HELIUM:
        return gemini_web_ready(config, workspace=workspace, model=model)
    return False


def gemini_web_any_ready(config, *, workspace=False):
    return (gemini_web_model_ready(config, GEMINI_WEB_NEON, workspace=workspace) or
            gemini_web_model_ready(config, GEMINI_WEB_HELIUM, workspace=workspace))


def readiness_probe_pending() -> bool:
    with _GUARD:
        _expire_stuck_probes(time.monotonic())
        return bool(_probing)


def readiness_blocker() -> str | None:
    """Profile-wide reason no route can be admitted, if one was observed.

    ``authentication`` (Google sign-in required) and ``rate_limited`` (Google's
    navigation limit) hold for every model and mode; None means only that the
    receipts are missing or stale, i.e. the readiness is unconfirmed.
    """
    if _authentication_required:
        return "authentication"
    if _profile_limited():
        return "rate_limited"
    return None


async def _bounded_probe(workspace: bool, model: str) -> None:
    try:
        async with asyncio.timeout(_PROBE_TIMEOUT):
            await _preflight(workspace=workspace, model=model, automatic=True)
    except TimeoutError:
        raise _unavailable("Gemini Web の自動確認が時間内に終わりませんでした。") from None


def _refresh(workspace: bool, model: str = GEMINI_WEB_NEON) -> None:
    key = _probe_key(workspace, model)
    started = _probe_started.get(key)
    try:
        if not _profile_limited():
            asyncio.run(_bounded_probe(workspace, model))
    except GeminiWebError as exc:
        _note_failure(exc.failure, workspace=workspace, model=model)
        logger.warning("Gemini Web readiness failed: model=%s task=%s failure=%s", model, workspace, exc.failure.value)
    except Exception as exc:
        _note_failure(FailureClass.UNAVAILABLE, workspace=workspace, model=model)
        logger.warning("Gemini Web readiness failed: model=%s task=%s error_type=%s", model, workspace, type(exc).__name__)
    finally:
        with _GUARD:
            # A check released by the watchdog must not free a newer one.
            if _probe_started.get(key) == started:
                _probing.discard(key)
                _probe_started.pop(key, None)


def _on_gemini(page) -> bool:
    return urlsplit(page.url).netloc.lower() == "gemini.google.com" and urlsplit(page.url).scheme == "https"


def _unavailable(message: str) -> GeminiWebError:
    return GeminiWebError(FailureClass.UNAVAILABLE, message)


def _one_required(message: str) -> GeminiWebError:
    return _unavailable(f"Gemini Web: {message} を確認できません。")


async def _selected(item) -> bool:
    return any([await item.get_attribute(attribute) == "true" for attribute in ("aria-checked", "aria-selected", "aria-pressed")])


async def _visible(locator) -> bool:
    return await locator.count() == 1 and await locator.is_visible()


async def _enabled(item) -> bool:
    return await _visible(item) and await item.is_enabled() and await item.get_attribute("aria-disabled") != "true"


async def _click(item) -> None:
    """Operate the exact visible control, including an occluded OS window.

    Chromium suspends animation frames in background tabs, which can stall
    Playwright's geometry-stability check indefinitely. Check the DOM hit target
    and its enabled state together with the click; never click through a modal.
    """
    for _ in range(80):  # While Gemini gets the page ready, its controls show and do not work yet.
        if await _enabled(item):
            break
        await asyncio.sleep(0.15)
    else:
        raise _one_required("有効な操作対象")
    check_and_click = """el => {
        if (el.matches(':disabled,[aria-disabled=true]') || el.closest('[inert]')) return false;
        el.scrollIntoView({block:'nearest', inline:'nearest', behavior:'instant'});
        const rect = el.getBoundingClientRect();
        const x = (Math.max(0, rect.left) + Math.min(innerWidth, rect.right)) / 2;
        const y = (Math.max(0, rect.top) + Math.min(innerHeight, rect.bottom)) / 2;
        if (rect.width <= 0 || rect.height <= 0 || !el.contains(document.elementFromPoint(x, y))) return false;
        el.click();
        return true;
    }"""
    for _ in range(10):
        if await item.evaluate(check_and_click):
            return
        await asyncio.sleep(0.15)
    raise _one_required("他の表示に遮られていない操作対象")


@asynccontextmanager
async def _target_input_session(page, session=None):
    if session is not None:
        yield session
        return
    session = await page.context.new_cdp_session(page)
    try:
        await session.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
        yield session
    finally:
        with suppress(Exception):
            await session.send("Emulation.setFocusEmulationEnabled", {"enabled": False})
        with suppress(Exception):
            await session.detach()


async def _submit_click(item, before_click, *, session=None) -> None:
    """Send one trusted target-local mouse click, never retry after mouseDown."""
    if not await _enabled(item):
        raise _one_required("有効な送信ボタン")
    async with _target_input_session(item.page, session) as session:
        for _ in range(10):
            pos = await item.evaluate("""el => {
                if (el.matches(':disabled,[aria-disabled=true]') || el.closest('[inert]')) return null;
                el.scrollIntoView({block:'nearest', inline:'nearest', behavior:'instant'});
                const r = el.getBoundingClientRect();
                const x = (Math.max(0, r.left) + Math.min(innerWidth, r.right)) / 2;
                const y = (Math.max(0, r.top) + Math.min(innerHeight, r.bottom)) / 2;
                return r.width > 0 && r.height > 0 && el.contains(document.elementFromPoint(x,y)) ? {x,y} : null;
            }""")
            if pos is not None:
                break
            await asyncio.sleep(.15)
        else:
            raise _one_required("他の表示に遮られていない送信ボタン")
        await before_click()
        await session.send("Input.dispatchMouseEvent", {**pos, "type": "mousePressed", "button": "left", "buttons": 1, "clickCount": 1})
        await session.send("Input.dispatchMouseEvent", {**pos, "type": "mouseReleased", "button": "left", "buttons": 0, "clickCount": 1})


async def _picker(page):
    return page.get_by_role("button", name=_PICKER).or_(
        page.locator('button[data-test-id="bard-mode-menu-button"]')
    ).filter(visible=True)


def _model_option(page, model):
    return page.get_by_role("menuitemradio", name=_model_pattern(model)).filter(visible=True)


def _level_option(page):
    # Gemini uses a separate menuitem, not a button or a submenu of Neon.
    return page.get_by_role("menuitem", name=_LEVEL).or_(
        page.get_by_role("button", name=_LEVEL)
    ).filter(visible=True)


def _high_option(page):
    return page.get_by_role("menuitemradio", name=_HIGH).filter(visible=True)


async def _used_up(page, model) -> GeminiWebError | None:
    """A model whose allowance is used up has the hour of its return in the menu, in place of its name."""
    from src.services.provider_quota_browser import _gemini_reset_at

    others = [_model_pattern(other) for other in GEMINI_WEB_MODELS if other != model]
    limits = []
    for text in await page.locator("[role=menuitemradio][aria-disabled=true]:visible").all_inner_texts():
        found = re.search(r"^.*(?:上限.*リセット|limit.*resets?\b).*$", text, re.I | re.M)
        if found and not any(other.search(text) for other in others):
            zone = await page.evaluate("Intl.DateTimeFormat().resolvedOptions().timeZone")
            when = re.sub(r"^\W*(?:上限は|(?:(?:usage|your|the)\s+)*limit)\s*", "", found[0].strip(), flags=re.I)
            limits.append(_gemini_reset_at(when, None, datetime.now(timezone.utc), zone, 18000))
    if not limits:
        return None
    # Two models without their names: the later hour is right for both.
    return GeminiWebError(FailureClass.QUOTA_EXHAUSTED, "Gemini Web の現在の利用枠では指定したモデルを続行できません。",
                          reset_at=max(limits, key=lambda at: at or ""))


async def _select_model(page, *, task=False, model=GEMINI_WEB_NEON):
    """Select the exact requested family; Task has no separate effort selector."""
    label = GEMINI_WEB_MODELS[model]
    picker = await _picker(page)
    # The composer and mode buttons can be interactive while Gemini still
    # hydrates the account-specific model selector (especially after sign-in).
    await picker.first.wait_for(state="visible", timeout=30000)
    selected_model = _model_option(page, model)
    level = _level_option(page)
    high = _high_option(page)

    async def open_model_menu():
        if not await _visible(selected_model):
            await _click(picker)
        for _ in range(60):
            if await _enabled(selected_model):
                return
            if limit := await _used_up(page, model):
                raise limit
            await asyncio.sleep(0.2)
        await selected_model.first.wait_for(state="visible", timeout=1000)
        if not await _enabled(selected_model):
            raise GeminiWebError(FailureClass.UNAVAILABLE,
                                 f"Gemini Web: 利用可能な Gemini 4 {label} を確認できません。",
                                 model_unavailable=True)

    async def open_level_menu():
        await level.first.wait_for(state="visible", timeout=12000)
        if not await _visible(high):
            await _click(level)
        await high.first.wait_for(state="visible", timeout=12000)
        if not await _enabled(high):
            raise _one_required(f"{label} の思考レベル High（高）")

    await open_model_menu()
    if not await _selected(selected_model):
        await _click(selected_model)
        # Choosing a model dismisses the picker. Wait for its transition
        # before reopening the independent reasoning submenu.
        await selected_model.wait_for(state="hidden", timeout=12000)
        await open_model_menu()
    if not await _selected(selected_model):
        raise _one_required(f"選択済み Gemini 4 {label}")
    if task:
        if await _visible(selected_model):
            await _click(picker)
        await selected_model.wait_for(state="hidden", timeout=12000)
        return

    async def high_on_picker():
        # The collapsed selector displays the actual selected effort, on
        # its own line (Neon / 高), independently of the menu transition.
        return any(re.fullmatch(r"High|高", part.strip(), re.I)
                   for part in (await picker.inner_text()).splitlines())

    if not await high_on_picker():
        await open_level_menu()
        if not await _selected(high):
            await _click(high)
            await high.wait_for(state="hidden", timeout=12000)
            # Wait for the selection label before trying the submenu again.
            for _ in range(20):
                if await high_on_picker():
                    break
                await asyncio.sleep(0.1)
            await open_model_menu()
            if not await _selected(selected_model):
                raise _one_required(f"選択済み Gemini 4 {label}")
            if not await high_on_picker():
                await open_level_menu()
                if not await _selected(high):
                    raise _one_required("選択済みの思考レベル High（高）")
    # Close both menu levels before the composer is used.
    if await _visible(high):
        await page.keyboard.press("Escape")
    if await _visible(selected_model):
        await _click(picker)
    await selected_model.wait_for(state="hidden", timeout=12000)
    await high.wait_for(state="hidden", timeout=12000)


def _sign_in_required() -> GeminiWebError:
    return GeminiWebError(FailureClass.AUTHENTICATION, "Gemini Web 専用 Edge で Google にログインしてください。")


def _check_gemini_origin(page) -> None:
    if _on_gemini(page):
        return
    url = urlsplit(page.url)
    if url.scheme == "https" and url.netloc.lower() == "www.google.com" and url.path.startswith("/sorry/"):
        raise _navigation_limited()
    if url.scheme == "https" and url.netloc.lower() == "accounts.google.com":
        raise _sign_in_required()
    raise _unavailable("Gemini Web のページを開けませんでした。")


async def _authenticated(page) -> None:
    _check_gemini_origin(page)
    buttons = page.get_by_role("button", name=_LOGIN).filter(visible=True)
    links = page.get_by_role("link", name=_LOGIN).filter(visible=True)
    if await buttons.count() or await links.count():
        raise _sign_in_required()


async def _select_mode(page, *, task=False):
    # Task is the mode that actually executes custom MCP calls.
    mode = "Task" if task else "Chat"
    button = page.get_by_role("button", name=re.compile(r"^(Task|タスク)$" if task else r"^(Chat|チャット)$", re.I))
    await button.first.wait_for(state="visible", timeout=15000)
    if not await _enabled(button):
        raise _one_required(f"{mode} モード")
    if not await _selected(button):
        await _click(button)
        for _ in range(30):
            if await _selected(button):
                break
            await asyncio.sleep(0.1)
    if not await _selected(button):
        raise _one_required(f"選択済み {mode} モード")


async def _new_turn_tab(context):
    # Keep setup checks and work tabs behind the user's active tab. Match the
    # target we created even if another attempt opens a page at the same time.
    browser = context.browser
    session = await browser.new_browser_cdp_session()
    url = "about:blank#aoitalk-gemini-" + uuid4().hex
    target = None
    try:
        target = (await session.send("Target.createTarget", {"url": url, "background": True}))["targetId"]
        for _ in range(50):
            for page in context.pages:
                if page.url == url:
                    return page
            await asyncio.sleep(0.1)
        raise _one_required("バックグラウンドの試行タブ")
    except BaseException:
        if target:
            with suppress(Exception):
                await session.send("Target.closeTarget", {"targetId": target})
        raise
    finally:
        await session.detach()


async def close_old_tabs(known) -> int:
    """Close the turns of an AoiTalk that has ended. ``known``: the markers of those that are listened to again.

    The browser outlives AoiTalk, so what nobody waits for any more would stay open in it.
    """
    root = os.environ.get("LOCALAPPDATA")
    if not root or DedicatedEdge(profile_dir=Path(root) / "AoiTalk" / "gemini-web-profile")._available_port() is None:
        return 0
    driver, context = await open_gemini_browser(visible=False)
    closed = 0
    try:
        for page in list(context.pages):
            with suppress(Exception):
                name = await asyncio.wait_for(page.evaluate("window.name"), 5) if _on_gemini(page) else ""
                if name == _KEPT and page.url not in _kept:
                    _kept[page.url] = time.monotonic()
                if name.startswith(_TAB) and name.removeprefix(_TAB) not in {*known, *_open_markers}:
                    await asyncio.wait_for(page.close(), 5)
                    closed += 1
    finally:
        with suppress(Exception):
            await asyncio.wait_for(driver.stop(), 5)
    return closed


def _normalized_input(text: str) -> str:
    return " ".join(text.replace("\ufeff", "").split())


async def _edit_composer(editor, text: str, *, append: bool = False) -> None:
    """Edit only the target document, preserving its connector chip when appending."""
    applied = await editor.evaluate(
        """(el, {text, append}) => {
            el.focus();
            const range = document.createRange();
            range.selectNodeContents(el);
            if (append) range.collapse(false);
            const selection = el.ownerDocument.getSelection();
            selection.removeAllRanges();
            selection.addRange(range);
            return el.ownerDocument.execCommand(text ? 'insertText' : 'delete', false, text);
        }""", {"text": text, "append": append})
    if not applied:
        raise _one_required("入力欄の編集")


async def _insert_prompt(editor, text: str, *, append: bool = False, session=None) -> None:
    """Insert literal text using the target's trusted Chromium input path.

    Gemini's paste handler interprets Markdown (e.g. '- item' becomes a list
    and loses the literal prefix), while execCommand can leave Quill's model
    out of sync for multiple paragraphs. CDP inserts through the editor's
    native input path, without the system clipboard or bringing Edge forward.
    """
    async with _target_input_session(editor.page, session) as session:
        await editor.evaluate(
            """(el, append) => {
                el.focus();
                const range = document.createRange();
                range.selectNodeContents(el);
                if (append) range.collapse(false);
                const selection = el.ownerDocument.getSelection();
                selection.removeAllRanges();
                selection.addRange(range);
            }""", append)
        if not append:
            await session.send("Input.insertText", {"text": text})
        else:
            # With an inline connector chip, one multiline insert renders all
            # paragraphs but Gemini serializes only the first one. Use native
            # Shift+Enter and literal single-line input to update Quill's model.
            for index, line in enumerate(text.replace("\r\n", "\n").replace("\r", "\n").split("\n")):
                if index:
                    key = {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "modifiers": 8}
                    await session.send("Input.dispatchKeyEvent", {**key, "type": "keyDown"})
                    await session.send("Input.dispatchKeyEvent", {**key, "type": "keyUp"})
                if line:
                    await session.send("Input.insertText", {"text": line})


def prompt_digest(normalized: str) -> str:
    return sha256(normalized.encode("utf-8")).hexdigest()


# Read the displayed query's paragraphs, excluding the duplicate accessibility
# label. A connector chip is represented by its visible label.
_USER_QUERY_TEXT = """e => {
    const content = e.querySelector('.query-text') || e;
    // Read the complete clamped DOM, including inline spans and explicit breaks.
    // Never consult titles, clipboard data or a different user bubble.
    const read = node => {
        if (node.nodeType === Node.TEXT_NODE) return node.data;
        if (node.nodeName === 'BR') return ' ';
        if (node.matches?.('button, .cdk-visually-hidden, .sr-only')) return '';
        const body = [...node.childNodes].map(read).join('');
        const block = /^(DIV|P|LI)$/.test(node.nodeName) || node.classList?.contains('query-text-line');
        return block ? ' ' + body + ' ' : body;
    };
    return read(content);
}"""


def _log_mismatch(stage, text, marker, expected_length=None):
    logger.warning("Gemini Web mismatch stage=%s expected_chars=%s observed_chars=%d marker_present=%s",
                   stage, expected_length, len(_normalized_input(text)), marker in text)


async def _queries(turns, marker, continues):
    texts = await turns.evaluate_all("els => els.map(" + _USER_QUERY_TEXT + ")")
    if not continues:
        return texts
    return texts[next((i for i, body in enumerate(texts) if marker in body), len(texts)):]


async def _received_query(page, expected: str, marker: str, *, continues=False) -> None:
    """A click is not a receipt: confirm the whole delivered user turn."""
    turns = page.locator("user-query:visible")
    text = ""
    for _ in range(150):
        texts = await _queries(turns, marker, continues)
        if len(texts) > 1:
            raise _one_required("送信した依頼の一意な受領")
        if len(texts) == 1:
            text = texts[-1]
            if marker in text and _normalized_input(text) == expected:
                return
        await asyncio.sleep(0.2)
    if texts:
        _log_mismatch("receipt", text, marker, len(expected))
        raise _unavailable("Gemini Web の送信本文が一致しません（途中欠落の可能性）。再送せず確認します。")
    raise _unavailable("Gemini Web の依頼受領を確認できません。")


def _unexpected_active_model(active: str, model: str) -> bool:
    # A provider-selected Auto/Flash or different Gemini family must not be
    # reported as the requested model, even when the response looks valid.
    named = re.findall(r"\b(?:Neon|Hydrogen|Helium|Carbon|Flash(?:-Lite)?|Argon)\b", active, re.I)
    if named:
        return any(name.casefold() != GEMINI_WEB_MODELS[model].casefold() for name in named)
    return bool(re.search(r"自動モード|\bAuto(?:matic)?\b|日々の暮らしをサポート|コードと複雑な作業", active, re.I))


class GeminiWebTransport:
    """One tab per attempt. Recovery never submits or adopts a different turn."""

    def __init__(self):
        self.driver = self.page = None
        self.marker = ""
        self.workspace = False
        self.sent = False
        self.receipt_verified = False
        self.continues = False
        self.conversation_url = None
        self.recovery_turn_verified = False
        self.recovery_url = None
        self.approval_shown = False
        self.final_snapshot = None
        self.observation = None
        self.activity = (0, 0)
        self._away = False
        self.expected_digest = None
        self._focus_session = None
        self.task_mode = False
        self.model_id = GEMINI_WEB_NEON
        self.always_allow_gateway = False
        self.approved_banners = set()
        self.automatic_probe = False

    async def _enable_target_focus(self):
        # This affects only the attempt's CDP target, not the OS foreground.
        # Keep it alive through polling: Gemini's animated Markdown can remain
        # aria-busy indefinitely in a hidden tab even after the server finished.
        self._focus_session = await self.page.context.new_cdp_session(self.page)
        await self._focus_session.send("Emulation.setFocusEmulationEnabled", {"enabled": True})

    async def open(self, marker: str, *, workspace: bool = False, resume: bool = False,
                   task_mode: bool | None = None, conversation: str | None = None) -> None:
        if not isinstance(marker, str) or not _ALLOWED.fullmatch(marker) or self.driver is not None:
            raise ValueError("invalid Gemini Web attempt identity")
        self.marker, self.workspace, self.sent = marker, workspace, False
        if not resume:
            if conversation is not None and (not isinstance(conversation, str) or not _CONVERSATION.fullmatch(conversation)):
                raise GeminiConversationMissing()
            self.conversation_url = conversation
            self.continues = conversation is not None
        self.receipt_verified = False
        self.task_mode = workspace if task_mode is None else task_mode
        # A transient navigation or picker failure must not discard a recent
        # successful check before trying a fresh tab. Never replay a sent turn.
        # A Google navigation limit blocks the shared profile for a few
        # minutes. The caller hears of it at once: another route goes on, and
        # this one rests without holding anybody's place.
        for attempt in range(2):
            if not resume and not keeps(conversation):
                if not _profile_limited():
                    await _space_starts()
                if _profile_limited():  # Also where a start before this one was refused while it waited.
                    raise GeminiWebError(FailureClass.RATE_LIMITED, "Gemini Web の新規接続は再確認待ちです。")
            try:
                # CDP attachment and window.name evaluation can stall before
                # the first send. Bound setup only, never a running turn.
                try:
                    async with asyncio.timeout(_PROBE_TIMEOUT):
                        await self._open_tab(resume=resume)
                except TimeoutError:
                    raise _unavailable("Gemini Web の接続準備がタイムアウトしました。") from None
                return
            except GeminiWebError as exc:
                if resume or isinstance(exc, GeminiConversationMissing):
                    raise
                if self.automatic_probe and exc.failure == FailureClass.UNAVAILABLE:
                    # A background refresh may not erase a still valid receipt.
                    raise
                if not attempt and exc.failure == FailureClass.UNAVAILABLE:
                    await asyncio.sleep(1)
                    continue
                _note_failure(exc.failure, workspace=workspace, model=self.model_id)
                if exc.failure == FailureClass.AUTHENTICATION:
                    for model in GEMINI_WEB_MODELS:
                        _record(False, workspace=False, model=model)
                        _record(False, workspace=True, model=model)
                elif exc.failure != FailureClass.RATE_LIMITED:  # That passes by itself. It says nothing about the model.
                    _record(False, workspace=workspace, model=self.model_id)
                raise

    async def _open_tab(self, *, resume: bool) -> None:
        name = _TAB + self.marker
        _open_markers.add(self.marker)
        workspace = self.workspace
        stage = "browser"
        try:
            self.driver, context = await open_gemini_browser(visible=False)
            matches = []
            for page in context.pages:
                if _on_gemini(page) and await page.evaluate("window.name") == name:
                    matches.append(page)
            if resume:
                if len(matches) != 1:
                    raise _one_required("この試行のタブ")
                self.page, self.sent = matches[0], True
                await self._enable_target_focus()
                return
            if matches:
                raise _unavailable("この試行のタブが既に存在します。")
            stage = "new_tab"
            kept = None
            if keeps(self.conversation_url):
                del _kept[self.conversation_url]
                found = [page for page in context.pages if page.url == self.conversation_url and await _named(page, _KEPT)]
                kept = found[0] if found else None
                if kept is None and _profile_limited():  # Somebody closed it.
                    raise GeminiWebError(FailureClass.RATE_LIMITED, "Gemini Web の新規接続は再確認待ちです。")
            self.page = kept or await _new_turn_tab(context)
            await self._enable_target_focus()
            self.page.set_default_timeout(15000)
            stage = "navigation"
            response = None if kept else await self.page.goto(
                self.conversation_url or HOME, wait_until="domcontentloaded", timeout=45000)
            if response is not None and response.status == 429:
                raise _navigation_limited()
            _check_gemini_origin(self.page)
            if self.continues and response is not None and response.status in (404, 410):
                raise GeminiConversationMissing()
            try:
                await self.page.locator(_COMPOSER).first.wait_for(timeout=25000)
            except Exception:
                await _authenticated(self.page)
                if self.continues:
                    await _check_notices(self.page)
                    self._check_conversation()
                raise
            await _authenticated(self.page)
            if self.continues:
                await _check_notices(self.page)
                self._check_conversation()
                # A few minutes after its last answer a conversation can stay empty on the first load.
                for last in (False, True):
                    try:
                        async with asyncio.timeout(40):  # A long conversation takes its time on a busy PC.
                            await self.page.locator("user-query:visible").first.wait_for(timeout=0)
                        break
                    except TimeoutError:
                        await _authenticated(self.page)
                        await _check_notices(self.page)
                        if last:
                            raise GeminiConversationMissing() from None
                        response = await self.page.reload(wait_until="domcontentloaded", timeout=45000)
                        if response is not None and response.status == 429:
                            raise _navigation_limited() from None
                        if response is not None and response.status in (404, 410):
                            raise GeminiConversationMissing() from None
                        await self.page.locator(_COMPOSER).first.wait_for(timeout=25000)
                        self._check_conversation()
            await self.page.evaluate("name => {window.name = name}", name)
            if self.continues:  # The turn before this one may still be at work, when its page was lost.
                stage = "stop_answer"
                with suppress(Exception):  # The button comes a little after the conversation.
                    await self.page.get_by_role("button", name=_STOP).filter(visible=True).last.wait_for(timeout=5000)
                await self._stop_answer()
            stage = "model_and_mode"
            if not self.continues:  # A conversation keeps the mode it was started in, and shows no choice.
                await _select_mode(self.page, task=self.task_mode)
            await _select_model(self.page, task=self.task_mode, model=self.model_id)
            # Gemini restores its previous draft on a new /app page.
            # Never append a Job to that draft.
            if await self._already_sent():
                raise _one_required("新規チャット")
            editor = self.page.locator(_COMPOSER)
            if _normalized_input(await editor.inner_text()):
                await _edit_composer(editor, "")
            if _normalized_input(await editor.inner_text()):
                raise _one_required("空の入力欄")
            if workspace or self.task_mode:
                stage = "gateway_attach"
                await self._attach_gateway()
        except GeminiWebError as exc:
            logger.warning("Gemini Web open failed: model=%s task=%s stage=%s failure=%s reason=%s",
                           self.model_id, self.task_mode, stage, exc.failure.value, exc)
            if stage == "model_and_mode" and exc.failure == FailureClass.UNAVAILABLE:
                exc.model_unavailable = True
                _note_failure(exc.failure, workspace=workspace, model=self.model_id)
                _record(False, workspace=workspace, model=self.model_id)
            await self.close(keep_tab=resume)
            raise
        except BaseException as exc:
            await self.close(keep_tab=resume)
            if not isinstance(exc, Exception):
                raise
            logger.warning("Gemini Web open failed: model=%s task=%s stage=%s error_type=%s",
                           self.model_id, self.task_mode, stage, type(exc).__name__)
            if stage == "model_and_mode":
                _note_failure(FailureClass.UNAVAILABLE, workspace=workspace, model=self.model_id)
                _record(False, workspace=workspace, model=self.model_id)
                raise GeminiWebError(FailureClass.UNAVAILABLE,
                                     "Gemini Web: ブラウザ、モードまたはモデル設定 を確認できません。",
                                     model_unavailable=True) from None
            raise _one_required("ブラウザ、モードまたはモデル設定") from None

    def _gateway_chip(self):
        return self.page.locator(_COMPOSER).locator(
            '[data-at-mention-chip="true"][data-doc-chip-title="Home MCP Gateway"][data-mention-tool-name]'
        )

    async def _attach_gateway(self) -> None:
        editor = self.page.locator(_COMPOSER)
        chip = self._gateway_chip()
        option = self.page.locator('button[role=menuitem]:visible').filter(
            has_text=re.compile(r"^\s*Home MCP Gateway\s*$"))
        # Wait for the composer/mention plugin after dismissing the model menu.
        # Replacing an already-selected chip with plain text is not idempotent.
        if await _visible(chip) and _normalized_input(await editor.inner_text()) == "Home MCP Gateway":
            return
        try:
            for _ in range(2):
                if _normalized_input(await editor.inner_text()):
                    await _edit_composer(editor, "")
                await asyncio.sleep(0.4)
                await _edit_composer(editor, "@Home MCP Gateway")
                for _ in range(25):
                    if await _visible(chip) and _normalized_input(await editor.inner_text()) == "Home MCP Gateway":
                        return
                    if await _enabled(option):
                        await _click(option)
                        await chip.wait_for(state="visible", timeout=12000)
                        if await _visible(chip) and _normalized_input(await editor.inner_text()) == "Home MCP Gateway":
                            return
                        break
                    await asyncio.sleep(0.2)
        except Exception:
            pass
        raise GeminiWebError(FailureClass.TOOL_DENIED,
                             "Gemini Chat の Home MCP Gateway を選択できません。")

    async def attach_images(self, images: list[dict]) -> None:
        """Upload only the approved Job attachment payload to this turn's composer."""
        if not images:
            return
        if self.sent or self.page is None:
            raise _unavailable("Gemini Web の画像添付状態が不正です。")
        page = self.page
        try:
            await self._check_page()
            remove = page.get_by_role("button", name=re.compile(
                r"^(?:添付ファイルを閉じる|添付ファイルを削除|Remove (?:attachment|file|image))", re.I)).filter(visible=True)
            if await remove.count():
                raise _one_required("空の添付欄")
            upload = page.get_by_role("button", name=re.compile(
                r"^(?:アップロードとツール|Upload and tools|Upload files and tools)$", re.I)).filter(visible=True)
            await upload.first.wait_for(timeout=6000)
            await _click(upload)
            file_input = page.locator('uploader input[type=file][accept="image/*,video/*"]')
            await file_input.first.wait_for(state="attached", timeout=6000)
            if await file_input.count() != 1:
                raise _one_required("画像アップロード欄")
            await file_input.set_input_files(images, timeout=15000)
            for _ in range(100):
                if await remove.count() == len(images):
                    break
                await asyncio.sleep(0.2)
            else:
                raise _one_required("すべての画像の添付")
        except GeminiWebError:
            raise
        except Exception:
            raise _unavailable("Gemini Web の画像を添付できません。") from None


    async def prepare(self, prompt: str) -> str:
        """Fill and verify the entire literal draft; no external turn is sent."""
        if self.sent or self.page is None or self.marker not in prompt:
            raise _unavailable("Gemini Web への送信状態または識別子が不正です。")
        await self._check_page()
        editor = self.page.locator(_COMPOSER)
        gateway = self.workspace or self.task_mode
        if gateway:
            if _normalized_input(await editor.inner_text()) != "Home MCP Gateway":
                raise _one_required("コネクタ以外が空の入力欄")
            await _insert_prompt(editor, " " + prompt, append=True, session=self._focus_session)
        else:
            await _insert_prompt(editor, prompt, session=self._focus_session)
        if gateway and not await _visible(self._gateway_chip()):
            raise GeminiWebError(FailureClass.TOOL_DENIED, "Home MCP Gateway の選択が解除されました。")
        expected = _normalized_input(("Home MCP Gateway " if gateway else "") + prompt)
        for attempt in range(2):
            for _ in range(30):
                observed = _normalized_input(await editor.inner_text())
                if observed == expected:
                    self.expected_digest = prompt_digest(expected)
                    return expected
                await asyncio.sleep(0.1)
            _log_mismatch("draft", observed, self.marker, len(expected))
            # Only repair our own incomplete prefix on the original unsent tab.
            if attempt or self.sent or not expected.startswith(observed):
                break
            await self._check_page()
            if (await self._already_sent()
                    or _normalized_input(await editor.inner_text()) != observed):
                break
            if gateway:
                if not await _visible(self._gateway_chip()):
                    break
                # Preserve the chip and original line boundaries. Only append
                # when the literal draft is an exact prefix as well.
                raw = (await editor.inner_text()).replace("\ufeff", "").rstrip()
                full = "Home MCP Gateway " + prompt
                if not raw.startswith("Home MCP Gateway") or not full.startswith(raw):
                    break
                await _insert_prompt(editor, full[len(raw):], append=True, session=self._focus_session)
            else:
                await _insert_prompt(editor, prompt, session=self._focus_session)
        raise _one_required("入力した依頼文とターン識別子")

    async def send(self, prompt: str, *, before_submit=None) -> None:
        try:
            expected = await self.prepare(prompt)
            page = self.page
            button = page.get_by_role("button", name=_SEND)
            await button.wait_for(state="visible", timeout=5000)
            for _ in range(100):
                if await _enabled(button):
                    break
                await asyncio.sleep(0.2)
            else:
                raise _one_required("送信ボタン")
            # Fence the only action that can send the prompt. Draft validation
            # failures are not remote side effects and may safely fall back.
            async def before_click():
                await self._check_page()
                draft = await page.locator(_COMPOSER).inner_text()
                if (await self._already_sent()
                        or _normalized_input(draft) != expected
                        or ((self.workspace or self.task_mode) and not await _visible(self._gateway_chip()))):
                    _log_mismatch("before_click", draft, self.marker, len(expected))
                    raise _one_required("送信直前の依頼本文とターン")
                if before_submit is not None:
                    await before_submit(self.expected_digest)
                self.sent = True
            await _submit_click(button, before_click, session=self._focus_session)
            await _received_query(page, expected, self.marker, continues=self.continues)
            self.receipt_verified = True
            self._remember_conversation_url()
            _record(True, workspace=self.workspace, model=self.model_id)
        except GeminiWebError as exc:
            if exc.failure != FailureClass.CANCELLED and not isinstance(exc, GeminiConversationMissing):
                _record(False, workspace=self.workspace, model=self.model_id)
            raise
        except Exception:
            _record(False, workspace=self.workspace, model=self.model_id)
            raise _unavailable("Gemini Web の送信を確認できません。") from None

    def _check_conversation(self):
        if self.page.url != self.conversation_url:
            raise GeminiConversationMissing()

    async def _already_sent(self):
        turns = self.page.locator("user-query:visible")
        if self.continues:
            self._check_conversation()
            turns = turns.filter(has_text=self.marker)
        return self.sent or await turns.count() > 0

    async def _check_page(self):
        if self.page is None or self.page.is_closed() or not _on_gemini(self.page):
            raise _one_required("この試行の Gemini ページ")
        if await self.page.evaluate("window.name") != "aoitalk-gemini:" + self.marker:
            raise _one_required("この試行のタブ識別子")
        if self.continues and not self.sent:
            self._check_conversation()

    def _remember_conversation_url(self):
        # A URL is usable only when the matching turn is visible at that URL.
        url = self.page.url
        if _CONVERSATION.fullmatch(url):
            self.conversation_url = url

    @staticmethod
    async def _steps(responses) -> tuple[int, int]:
        return tuple(await responses.evaluate_all(
            """els => [
              els.reduce((n, e) => n + [...e.querySelectorAll('.step-row')]
                .filter(row => (row.innerText || '').includes('Home MCP Gateway')).length, 0),
              els.reduce((n, e) => n + (e.querySelector('message-content')?.innerText || '').length, 0)]"""
        ))

    async def look_again(self) -> str:
        """Load the same conversation again: "seen", "limited" or "unknown".

        A page stops hearing of its turn when Google refuses the profile for a while. The turn itself goes on there.
        """
        url, name, refused = self.conversation_url, _TAB + self.marker, _refused_in_a_row
        if not url or self.page is None or self.page.is_closed():
            return "unknown"
        try:
            if not self._away:
                await self._check_page()
                # A refused navigation would take the page away. Asking first leaves it as it is.
                status = await self.page.evaluate(
                    "async url => (await fetch(url, {cache: 'no-store', redirect: 'manual', signal: AbortSignal.timeout(20000)})).status", url)
                if status in (0, 429):
                    if not _profile_limited():
                        _navigation_limited()
                    return "limited"
            self._away = True  # A load that fails half-way leaves an error page. The next look tries again.
            response = await self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
            if response is not None and response.status == 429:
                if not _profile_limited():
                    _navigation_limited()
                return "limited"
            _check_gemini_origin(self.page)
            await self.page.evaluate("name => {window.name = name}", name)
            self._away = False
            await self.page.locator("user-query:visible").filter(has_text=self.marker).first.wait_for(timeout=25000)
            steps = None
            for _ in range(10):  # The steps appear one after another.
                await asyncio.sleep(2)
                before, steps = steps, await self._steps(self._responses())
                if steps == before:
                    break
            self.activity = steps
            _navigation_works(refused)
            return "seen"
        except GeminiWebError as exc:
            if self._away and exc.failure == FailureClass.RATE_LIMITED:
                return "limited"
            raise
        except Exception:
            return "limited" if self._away else "unknown"  # Away, the page says nothing about the turn.

    async def recover_current_turn(self) -> bool:
        """Reopen only the verified conversation in this same attempt tab."""
        if not self.receipt_verified or not self.expected_digest:
            return False
        try:
            await self._check_page()
            if self.page.url.rstrip("/") != HOME:
                return False
            self.recovery_turn_verified = False
            if self.conversation_url:
                self.recovery_url = self.conversation_url
                await self.page.goto(self.conversation_url, wait_until="domcontentloaded", timeout=25000)
                await self._check_page()
                return True

            # The receipt can appear before Gemini assigns the conversation URL.
            # Inspect a bounded set of visible history links without sending a
            # second prompt. A history title is not evidence of identity: only
            # the complete original prompt and its unique marker can identify it.
            links = await self.page.locator('a[href*="/app/"]:visible').evaluate_all(
                "els => els.map(e => e.href)")
            candidates = list(dict.fromkeys(url for url in links if isinstance(url, str) and
                _CONVERSATION.fullmatch(url)))[:10]
            for url in candidates:
                try:
                    await self.page.goto(url, wait_until="domcontentloaded", timeout=10000)
                    await self._check_page()
                    if self.page.url != url:
                        continue
                    turns = self.page.locator("user-query:visible")
                    await turns.first.wait_for(state="visible", timeout=5000)
                    texts = await _queries(turns, self.marker, self.continues)
                    if (len(texts) == 1 and self.marker in texts[0] and
                            prompt_digest(_normalized_input(texts[0])) == self.expected_digest):
                        self.conversation_url = self.recovery_url = url
                        return True
                except Exception:
                    continue
            # Keep the attempt tab at Home so a later explicit resume can retry.
            await self.page.goto(HOME, wait_until="domcontentloaded", timeout=10000)
            return False
        except Exception:
            return False

    def _responses(self):
        if self.continues:
            query = self.page.locator("user-query:visible").filter(has_text=self.marker)
            return query.locator("xpath=following::model-response").filter(visible=True)
        return self.page.locator("model-response:visible")

    async def _task_approval(self, rows):
        if not any(role == "user" and self.marker in body for role, body in rows):
            return False
        responses = self._responses()
        for index in range(await responses.count()):
            response = responses.nth(index)
            # Stale approvals remain visible after completion, but all buttons
            # are disabled. Never treat them as a new approval request.
            if not any([await _enabled(button) for button in await response.get_by_role("button", name=_ALLOW).all()]):
                continue
            if not self.always_allow_gateway:
                return True
            # The owner explicitly chose persistent permission for this connector, and only its banners are looked in.
            gateway = response.locator("gem-banner").filter(has=self.page.locator(
                '[data-test-id="gem-banner-title-slot"]', has_text=re.compile(r"^\s*Home MCP Gateway\s*$")))
            allow = next(iter([button for button in await gateway.get_by_role("button", name=_ALLOW).all() if await _enabled(button)]), None)
            if allow is None:
                return True
            banner = allow.locator("xpath=ancestor::gem-banner[1]")
            # What Gemini takes for sensitive, like a merge, it asks each time, without a button for always.
            always = banner.get_by_role("button", name=re.compile(r"^(?:常に許可|Always allow)$", re.I))
            if await _enabled(always):
                allow = always
            # A click must not be repeated while Gemini is processing it.
            asked = index, await response.locator("gem-banner").count(), _normalized_input(await banner.inner_text())
            if asked not in self.approved_banners:
                self.approved_banners.add(asked)
                await _click(allow)
            return True
        return False

    async def poll(self) -> tuple[str, str]:
        for retry in range(3):
            try:
                return await self._poll_once()
            except GeminiWebError:
                # An identity mismatch, quota notice or model change is not a
                # transient DOM error. Never retry or conceal those.
                raise
            except Exception as exc:
                if retry == 2:
                    logger.warning("Gemini Web response read failed: model=%s task=%s error_type=%s",
                                   self.model_id, self.task_mode, type(exc).__name__)
                    raise _unavailable("Gemini Web の応答を読み取れません。") from None
                self.final_snapshot = None
                await asyncio.sleep(1 + retry)
        raise AssertionError("unreachable")

    async def _poll_once(self, redraws=5) -> tuple[str, str]:
        if self._away:
            return "pending", ""
        await self._check_page()
        page = self.page
        # The model response is read only after a unique matching user turn.
        # A user opening this tab and interleaving another turn invalidates it.
        rows = await page.locator("user-query:visible,model-response:visible").evaluate_all(
            """rows => {
              const query = """ + _USER_QUERY_TEXT + """;
              return rows.map(e => e.matches('user-query')
                ? ['user', query(e)]
                : ['assistant', e.querySelector('message-content')?.innerText || '']);
            }""")
        if self.continues:
            start = next((i for i, (role, body) in enumerate(rows) if role == "user" and self.marker in body), len(rows))
            rows = rows[start:]
        # Thinking/tool progress can change while message-content is still
        # empty. Count rendered response text, not animation state or a
        # heartbeat, so a genuinely stalled turn still expires.
        responses = self._responses()
        response_progress = await responses.evaluate_all(
            """els => els.map(e => e.innerText || '')"""
        )
        self.observation = sha256(repr((rows, response_progress)).encode("utf-8")).hexdigest()
        # Tools that Gemini calls on the gateway itself never reach the Job broker. Each one is a step here.
        self.activity = await self._steps(responses)
        await _check_notices(page)
        picker = await _picker(page)
        if await _visible(picker):
            active = await picker.inner_text()
            if not active.strip():
                active = await picker.get_attribute("aria-label") or ""
            if _unexpected_active_model(active, self.model_id):
                raise _unavailable(f"Gemini Web が指定した {GEMINI_WEB_MODELS[self.model_id]} 以外のモデルに切り替わりました。")
        if self.expected_digest:
            matched = [body for role, body in rows if role == "user" and self.marker in body]
            users = [body for role, body in rows if role == "user"]
            if len(users) > 1 or (matched and (
                    len(matched) != 1 or len(users) != 1 or self.marker not in users[-1])):
                raise _unavailable("Gemini Web の会話ターンが一致しません。")
            if users and len(users) == 1 and (
                    not matched or prompt_digest(_normalized_input(users[-1])) != self.expected_digest):
                self.final_snapshot = None
                self.recovery_turn_verified = False
                if redraws:
                    await asyncio.sleep(0.2)
                    return await self._poll_once(redraws - 1)
                _log_mismatch("poll", users[-1], self.marker)
                raise _unavailable("Gemini Web の受領本文が一致しません。誤った依頼の回答は採用しません。")
            if matched:
                if self.recovery_url and page.url != self.recovery_url:
                    raise _unavailable("Gemini Web の復旧先の会話 URL が一致しません。")
                self.receipt_verified = True
                self.recovery_turn_verified = True
                self._remember_conversation_url()
            elif (self.receipt_verified and self.sent and not self.task_mode and not self.workspace
                  and not rows and page.url.rstrip("/") == HOME
                  and not await page.locator("user-query,model-response").count()):
                # The official landing page dropped a previously verified turn.
                # A transient redraw may restore it; let the executor measure
                # continuous absence before retiring this text-only request.
                self.final_snapshot = None
                self.recovery_turn_verified = False
                return "receipt_missing", ""
            else:
                self.final_snapshot = None
                self.recovery_turn_verified = False
                return "pending", ""
        if self.task_mode:
            status, text = _task_turn_result(rows, self.marker)
            if self.receipt_verified and await responses.count():
                terminal = responses.last.locator('[data-test-id="status-text"], .step-row.is-history > .step-text').last
                if (await _visible(terminal) and re.fullmatch(
                        r"(?:ステップ|操作|ツール呼び出し)(?:の?回数|数)?の?上限(?:に達しました|に到達しました|到達)|"
                        r"(?:Step|Tool call) limit reached", (await terminal.inner_text()).strip(), re.I)
                        and not await page.get_by_role("button", name=_STOP).filter(visible=True).count()):
                    return "step_limit", text
            if await self._task_approval(rows):
                return "approval", ""
        else:
            if self.workspace:
                approve = responses.get_by_role("button", name=re.compile(r"^(?:今回のみ許可|Allow once|Allow this time)$", re.I))
                if await _enabled(approve):
                    return "approval", ""
            if any(role == "user" and self.marker in body for role, body in rows):
                if sum(role == "user" for role, _ in rows) != 1:
                    raise _unavailable("Gemini Web の会話ターン数が一致しません。")
            status, text = _turn_result(rows, self.marker)
        if status != "done":
            self.final_snapshot = None
            return status, text
        stop_button = page.get_by_role("button", name=_STOP)
        if not await responses.count():
            self.final_snapshot = None
            return "pending", ""
        latest = responses.last
        # Do not confuse interim tool/thinking text with the final answer.
        # Gemini leaves processing-state-visible on a completed response.
        # Its visible answer actions and disappearing Stop button are the
        # actual terminal controls. Require two identical observations.
        copy = latest.get_by_role("button", name=re.compile(r"^(?:コピー|Copy)$", re.I))
        retry = latest.get_by_role("button", name=re.compile(r"^(?:やり直す|再生成|Retry|Regenerate)$", re.I))
        task_complete = False
        if self.task_mode:
            footer = latest.locator('[data-test-id="status-text"]').filter(visible=True)
            if await _visible(footer):
                task_complete = bool(re.fullmatch(r"完了しました|完了|Completed|Complete|Done|Task completed", (await footer.inner_text()).strip(), re.I))
            # Compact Task shows completion in its step history instead of a
            # footer, and no history at all for an answer without steps. Require
            # the answer-level controls and an idle response together.
            finished = task_complete
            if not await footer.count():
                finished = await latest.evaluate("""response => {
                    const outside = el => el && el.getClientRects().length && !el.closest('message-content');
                    const steps = [...response.querySelectorAll('.steps-list > .step-row')];
                    const history = steps.map(row => row.matches('.is-history') && row.querySelector(':scope > .step-text')).filter(outside);
                    return (!steps.length || !!history.length &&
                            /^(完了しました|完了|Completed|Complete|Done|Task completed)$/i.test(history.at(-1).innerText.trim())) &&
                        !response.querySelector('[aria-busy=true]') &&
                        ['thumb-up-button','thumb-down-button'].every(id => outside(response.querySelector('[data-test-id="' + id + '"]')));
                }""")
        else:
            finished = bool(await copy.filter(visible=True).count() or await retry.filter(visible=True).count())
        if (not finished or await stop_button.filter(visible=True).count()
                or (not task_complete and await latest.locator('message-content [aria-busy="true"]').count())):
            self.final_snapshot = None
            return "pending", ""
        if text != self.final_snapshot:
            self.final_snapshot = text
            return "pending", ""
        return "done", text

    async def _stop_answer(self) -> None:
        button = self.page.get_by_role("button", name=_STOP).filter(visible=True)
        if await button.count():
            await _click(button.last)
            await button.last.wait_for(state="hidden", timeout=5000)

    async def _rest(self) -> bool:
        """Leave the finished conversation open for what comes next in it."""
        try:
            if not self.conversation_url or self.page.is_closed() or self.page.url != self.conversation_url:
                return False
            await asyncio.wait_for(self.page.evaluate("name => {window.name = name}", _KEPT), 5)
            _kept.pop(self.conversation_url, None)
            _kept[self.conversation_url] = time.monotonic()
            await _close_unused(self.page.context)
            return True
        except Exception:
            _kept.pop(self.conversation_url, None)
            return False

    async def close(self, *, keep_tab: bool = False, rests: bool = False) -> None:
        # A wedged renderer must not keep an unsent attempt in restart drain.
        if self._focus_session is not None:
            with suppress(Exception):
                await asyncio.wait_for(self._focus_session.send("Emulation.setFocusEmulationEnabled", {"enabled": False}), 5)
            with suppress(Exception):
                await asyncio.wait_for(self._focus_session.detach(), 5)
            self._focus_session = None
        _open_markers.discard(self.marker)
        if self.page and not keep_tab:
            if self.sent:
                # Gemini works on after its tab is gone, beside whoever takes the card next.
                try:
                    await asyncio.wait_for(self._stop_answer(), 10)
                except Exception:
                    logger.warning("A Gemini answer could not be stopped before its tab closed", exc_info=True)
            if not rests or not await self._rest():
                with suppress(Exception):
                    await asyncio.wait_for(self.page.close(), 5)
        self.page = None
        if self.driver:
            with suppress(Exception):
                await asyncio.wait_for(self.driver.stop(), 5)
        self.driver = None


def _turn_result(rows, marker: str) -> tuple[str, str]:
    matches = [index for index, (role, text) in enumerate(rows) if role == "user" and marker in text]
    if not matches:
        return "pending", ""
    subsequent = rows[matches[0] + 1:]
    if len(matches) != 1 or any(role == "user" for role, _ in subsequent):
        raise _unavailable("この試行の後に別の Gemini ターンがあります。")
    answers = [text.strip() for role, text in subsequent if role == "assistant"]
    if answers and answers[-1]:
        return "done", answers[-1]
    return "pending", ""


_ALLOW = re.compile(r"^(?:常に許可|許可する|Always allow|Allow)$", re.I)
_PERMISSION = re.compile(r"使用を許可しますか|情報を共有することを許可しますか|Allow Gemini to (?:use|share)", re.I)


def _task_turn_result(rows, marker: str) -> tuple[str, str]:
    """Task adds one user turn per provider-generated approval response."""
    matches = [i for i, (role, text) in enumerate(rows) if role == "user" and marker in text]
    if not matches:
        return "pending", ""
    if len(matches) != 1 or matches[0] != 0:
        raise _unavailable("Gemini Task の依頼を一意に照合できません。")
    last = ""
    for role, text in rows[matches[0] + 1:]:
        if role == "assistant":
            last = text.strip()
        elif role == "user":
            if (not re.fullmatch(r"常に許可|今回のみ許可|許可する|Always allow|Allow once|Allow this time|Allow", text.strip(), re.I)
                    or not last.startswith("Home MCP Gateway") or not _PERMISSION.search(last)):
                raise _unavailable("Gemini Task に別の依頼が混在しています。")
            last = ""
    if not last or (last.startswith("Home MCP Gateway") and _PERMISSION.search(last)):
        return "pending", ""
    return "done", last


async def _preflight(*, workspace=False, send=False, always_allow=False, model=GEMINI_WEB_NEON, automatic=False) -> None:
    """Automatic readiness checks exercise the real editor but spend no quota.

    Only an explicit successful nonce read proves the workspace connector.
    """
    from src.jobs.provider_plans import plan_allows_model

    if not plan_allows_model("gemini_web", model):
        raise _unavailable("契約対象外の Gemini Web モデルです。")
    transport = GeminiWebTransport()
    transport.model_id = model
    transport.automatic_probe = automatic and not send
    transport.always_allow_gateway = always_allow or gateway_always_allowed()
    marker = "preflight-" + uuid4().hex
    prompt = ("Reply exactly AOITALK_PROBE_OK. This is a synthetic transport check. "
              "No tools or external actions are needed.\n\n# Heading\n- literal list item\n"
              "1. numbered item\n日本語の入力確認\n" + marker)
    scratch = None
    expected = "AOITALK_PROBE_OK"
    try:
        if workspace and send:
            runtime = HOME_ROOT / ".runtime"
            runtime.mkdir(parents=True, exist_ok=True)
            scratch = tempfile.TemporaryDirectory(prefix="gemini-probe-", dir=runtime)
            proof = Path(scratch.name) / "proof.txt"
            expected = "AOITALK_MCP_" + uuid4().hex
            proof.write_text(expected, encoding="utf-8")
            prompt = ("Call the attached Home MCP Gateway read_text tool (or its listed file-reading equivalent) with the exact Windows path " + str(proof) +
                      ". Return only its contents. Do not modify any files.\n" + marker)
        await transport.open(marker, workspace=workspace)
        if send:
            await transport.send(prompt)
            async with asyncio.timeout(180):
                while True:
                    status, reply = await transport.poll()
                    if status == "done":
                        if (workspace and expected not in reply) or (not workspace and reply.strip() != expected):
                            raise _unavailable("Gemini Web の疎通確認応答が一致しません。")
                        break
                    if status == "approval" and not transport.always_allow_gateway:
                        raise _unavailable("Gemini Web の疎通確認で手動承認が必要です。")
                    await asyncio.sleep(2)
        else:
            await transport.prepare(prompt)
        _record(True, workspace=workspace, model=model)
        if workspace and send:
            record_workspace_gateway(True)
            if always_allow:
                record_gateway_always_allow()
    except BaseException as exc:
        # An unconfirmed automatic check (picker not ready, timeout, cancel)
        # must not erase the receipt of a check that did succeed.
        unconfirmed = automatic and not send and (
            isinstance(exc, asyncio.CancelledError)
            or (isinstance(exc, GeminiWebError) and exc.failure == FailureClass.UNAVAILABLE))
        if not unconfirmed:
            _record(False, workspace=workspace, model=model)
        # A failed turn invalidates current readiness, not the owner's previously
        # proven connector. Readiness probes must be able to recover after a
        # provider limit, transport outage, or cancelled check.
        raise
    finally:
        await transport.close()
        if scratch is not None:
            scratch.cleanup()


def _open_native_login() -> None:
    """Open the installed Edge for manual Google sign-in, without CDP or Playwright.

    Do not stop a browser that may be handling a Job. The operator closes the
    dedicated execution window first; the usual browser broker refuses to
    attach while the ordinary browser owns this profile.
    """
    root = os.environ.get("LOCALAPPDATA")
    if not root or os.name != "nt":
        raise _unavailable("Gemini Web のログインには Windows の Edge が必要です。")
    edge = DedicatedEdge(profile_dir=Path(root) / "AoiTalk" / "gemini-web-profile")
    if edge._available_port() is not None or any(
        any(arg.startswith(("--remote-debugging-", "--headless")) or arg == "--enable-automation"
            for arg in (process.info.get("cmdline") or ()))
        for process in edge._matching_profile_processes()
    ):
        raise GeminiWebError(FailureClass.AUTHENTICATION,
                             "Gemini 専用の実行用 Edge を閉じてから login を再実行してください。")
    for model in GEMINI_WEB_MODELS:
        _record(False, workspace=False, model=model)
        _record(False, workspace=True, model=model)
    record_workspace_gateway(False)
    try:
        subprocess.Popen([str(edge._edge_executable()), f"--user-data-dir={edge.profile_dir}",
                          "--new-window", HOME], shell=False,
                         creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    except OSError as error:
        raise _unavailable("Google ログイン用の通常の Edge を開けません。") from error


async def _login(owner: str | None = None) -> None:
    if owner is not None:
        from src.jobs.gemini_web_owner import bind_gemini_web_owner
        await bind_gemini_web_owner(owner)
    await asyncio.to_thread(_open_native_login)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Gemini Web 専用 Edge のセットアップと接続確認")
    parser.add_argument("action", choices=("login", "check", "check-workspace", "check-e2e", "check-workspace-e2e"))
    parser.add_argument("--model", choices=tuple(GEMINI_WEB_MODELS), default=GEMINI_WEB_NEON)
    parser.add_argument("--always-allow", action="store_true", help="Home MCP Gateway の承認を常に許可する")
    parser.add_argument("--owner", help="Gemini を使う AoiTalk のユーザー名または UUID（login のみ）")
    args = parser.parse_args()
    action = args.action
    if args.owner is not None and action != "login":
        parser.error("--owner は login でのみ使用できます。")
    try:
        asyncio.run(_login(args.owner) if action == "login" else _preflight(workspace=action.startswith("check-workspace"), send=action.endswith("e2e"), always_allow=args.always_allow, model=args.model))
        print("通常の Edge を表示しました。Google に手動ログインし、Gemini が開いたらこの専用ウィンドウを閉じてください。" if action == "login" else
              f"Gemini Web {GEMINI_WEB_MODELS[args.model]} の送信・回答回収を確認しました。" if action.endswith("e2e") else
              f"Gemini Web {GEMINI_WEB_MODELS[args.model]} の接続・入力を確認しました（送信なし）。")
    except (GeminiWebError, ValueError) as error:
        raise SystemExit(str(error)) from None

"""Read provider-owned meters from AoiTalk's Grok dashboard and Muse execution profiles."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import os
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from src.runtime_paths import HOME_ROOT
from src.services.local_browser.login import LocalBrowserLogin

LOGIN_URLS = {
    "muse": "https://muse.ai/",
    "grok_bot": "https://grok.com/dashboard",
    "grok_bot_legacy": "https://cursor.com/dashboard/bot",
}
_SOURCES = {"muse": "Muse 設定", "grok_bot": "Grok 利用状況", "grok_bot_legacy": "Cursor の Grok Bot 利用状況"}
_AUTH_HOSTS = {"accounts.x.ai", "authenticator.cursor.sh", "auth0.cursor.sh", "auth.meta.com"}
_SIGN_IN = re.compile(r"^(sign in|log in|ログイン|サインイン)$", re.I)


def _grok_choice_path():
    root = Path(os.getenv("AOITALK_DATA_DIR") or HOME_ROOT / "data")
    return root / "provider_usage" / "grok_bot_surface"


def _grok_surfaces():
    try:
        chosen = _grok_choice_path().read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        chosen = None
    return (chosen,) if chosen in {"grok_bot", "grok_bot_legacy"} else ()


def open_quota_login(provider_id):
    """Open the chosen billing service in AoiTalk's shared, persistent profile."""
    if provider_id not in {"grok_bot", "grok_bot_legacy"}:
        raise ValueError("Use the executor's own login for this provider")
    result = LocalBrowserLogin().open_login_browser(LOGIN_URLS[provider_id])
    path = _grok_choice_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix("." + uuid4().hex)
    try:
        pending.write_text(provider_id, encoding="ascii")
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)
    return result


def _control(page, names):
    pattern = re.compile(r"^(?:" + names + ")$", re.I)
    for role in ("button", "link", "menuitem", "tab"):
        for item in page.get_by_role(role, name=pattern).all():
            if item.is_visible():
                item.click(timeout=1400)
                return True
    return False


# The meter and its reset must belong to the same small card. Never read the
# whole document into Python, or save text containing other account activity.
_METER = r"""(provider) => {
  const visible = e => !!e.getClientRects().length;
  const weekly = /\bweekly\b|\bweek(?:ly)? limit\b|週間|週ごと|週次|週の/i;
  const gemini = provider.startsWith('gemini_web_');
  const windowLabel = provider === 'gemini_web_session'
      ? /five.hours?|5[ -]?hours?|current session|5\s*時間|現在のセッション|現在の使用量|current usage/i : weekly;
  const usageTitle = /^(?:usage limits?|使用量(?:の)?上限|利用上限|利用制限|使用量制限)$/i;
  const percent = /\d+(?:[.,]\d+)?\s*[%％]/;
  const used = /\bused\b|\busage\b|consumed|使用済|利用済|使用中|利用中|使用率|使用量|(?:を|の)使用|(?:を|の)利用/i;
  const remaining = /remaining|left\b|残り|残量/i;
  const unrelated = /additional tokens|extra usage|top[- ]up|on[- ]demand|追加トークン|追加のトークン|従量課金/i;
  const bot = /Grok\s*Bot/i;
  const shared = /shared (?:weekly )?(?:usage|pool|limit)|weekly shared|共有.{0,8}(?:枠|上限|利用)/i;
  const dialogs = [...document.querySelectorAll('[role="dialog"],dialog')].filter(visible);
  const settings = /^(settings|general settings|設定|一般設定)$/i;
  const settingsView = [...document.querySelectorAll('main,[role="main"]')].find(main =>
      [...main.querySelectorAll('h1,h2,[role="heading"]')].some(h => visible(h) && settings.test(h.innerText.trim())) &&
      !main.querySelector('[contenteditable="true"],textarea,[role="log"]'));
  const geminiPanel = gemini && [...dialogs, ...document.querySelectorAll('section,main,[role="main"]')].find(el =>
      !el.querySelector('textarea,[contenteditable="true"],[role="log"]') &&
      (usageTitle.test(el.getAttribute('aria-label') || '') ||
       [...el.querySelectorAll('h1,h2,[role="heading"]')].some(h => visible(h) && usageTitle.test(h.innerText.trim()))));
  const panel = gemini ? geminiPanel : provider === 'muse' ? (dialogs.find(dialog =>
      [...dialog.querySelectorAll('h1,h2,[role="heading"]')].some(h => settings.test(h.innerText.trim())) ||
      settings.test(dialog.getAttribute('aria-label') || '')) || settingsView) :
      (document.querySelector('main,[role="main"]') || document.body);
  if (!panel) return [];
  const rows = [];
  for (const el of panel.querySelectorAll('p,span,div,li,section,[role="progressbar"],progress')) {
    if (!visible(el) || el.childElementCount > 1) continue;
    if (gemini && el.closest('nav,aside,[role=navigation]')) continue;
    const text = (el.innerText || '').trim();
    if (text.length > 85 || !percent.test(text)) continue;
    let meter;
    for (let card = el; card && panel.contains(card); card = card.parentElement) {
      const description = (card.innerText || '').trim();
      if (description.length > 520 || unrelated.test(description)) break;
      if (!windowLabel.test(description)) continue;
      if (provider === 'grok_bot_legacy' && !bot.test(description)) continue;
      if (provider === 'grok_bot' && !(shared.test(description) && bot.test(description))) continue;
      const matches = [...description.matchAll(/(\d+(?:[.,]\d+)?)\s*[%％]/g)];
      if (matches.length !== 1) continue;
      const line = description.split('\n').map(x => x.trim()).find(x => percent.test(x)) || '';
      let direction;
      if (remaining.test(line)) direction = 'remaining';
      else if (used.test(line)) direction = 'used';
      else if (used.test(description) && !remaining.test(description)) direction = 'used';
      if (!direction) continue;
      const resets = description.split('\n').map(x => x.trim()).filter(x => /reset|リセット|更新/i.test(x) && x.length < 160);
      const times = [...card.querySelectorAll('time[datetime]')];
      meter = {value: Number(matches[0][1].replace(',', '.')), direction,
                 reset: resets.length === 1 ? resets[0] : '',
                 datetime: times.length === 1 && resets.length === 1 ? times[0].dateTime : ''};
      if (meter.reset) break;
    }
    if (meter) rows.push(meter);
  }
  return rows;
}"""


_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH_NAME = (r"Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
               r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?")
_DATE_LABELS = (
    re.compile(r"(?<!\d)(?P<year>\d{4})[-/](?P<month>\d{1,2})[-/](?P<day>\d{1,2})(?!\d)"),
    re.compile(r"(?:(?P<year>\d{4})年\s*)?(?P<month>\d{1,2})月\s*(?P<day>\d{1,2})日"),
    re.compile(rf"\b(?P<month>{_MONTH_NAME})\.?\s+(?P<day>\d{{1,2}})\b(?:,\s*|\s+)?(?P<year>\d{{4}})?", re.I),
)
_CLOCK = re.compile(r"(?<![\d:+-])(?P<jp>午前|午後)?\s*(?P<hour>\d{1,2})"
                    r"(?:(?::(?P<minute>\d{2})(?::(?P<second>\d{2}))?)|時(?:\s*(?P<jpmin>\d{1,2})分)?)"
                    r"\s*(?P<ampm>am|pm)?", re.I)
_ZONE = re.compile(r"(?<![A-Za-z])(?:UTC|GMT)\s*(?P<sign>[+-])\s*(?P<hr>\d{1,2})(?::?(?P<min>\d{2}))?(?![\d:])|"
                   r"(?P<offset>[+-]\d{2}:?\d{2})(?![\d:])|"
                   r"(?<![A-Za-z])(?P<named>JST|UTC|GMT)(?![A-Za-z]|\s*[+-])|(?P<japan>日本(?:標準)?時間)", re.I)


def _calendar_date(text, now):
    """A yearless date on a weekly meter can only be from the adjoining week."""
    for pattern in _DATE_LABELS:
        match = pattern.search(text)
        if not match:
            continue
        month = match["month"].lower()
        month = int(month) if month.isdigit() else _MONTHS.index(month[:3]) + 1
        years = [int(match["year"])] if match["year"] else (now.year - 1, now.year, now.year + 1)
        for year in years:
            try:
                candidate = date(year, month, int(match["day"]))
            except ValueError:
                continue
            if match["year"] or -1 <= (candidate - now.date()).days <= 8:
                return candidate, text[match.end():]
        break
    return None, ""


def _local_reset(text, now, *, browser_zone=None):
    day, after_date = _calendar_date(text, now.astimezone(browser_zone) if browser_zone else now)
    clock = _CLOCK.search(after_date)
    zone = _ZONE.search(after_date) if clock else None
    if not (day and clock and (zone or browser_zone)):
        return None
    if zone is None:
        tz = browser_zone
    elif zone["sign"] or zone["offset"]:
        if zone["sign"]:
            sign, hour_offset, minute_offset = zone["sign"], int(zone["hr"]), int(zone["min"] or 0)
        else:
            offset = zone["offset"].replace(":", "")
            sign, hour_offset, minute_offset = offset[0], int(offset[1:3]), int(offset[3:])
        if hour_offset > 14 or minute_offset >= 60 or (hour_offset == 14 and minute_offset):
            return None
        tz = timezone(timedelta(minutes=(hour_offset * 60 + minute_offset) * (1 if sign == "+" else -1)))
    else:
        tz = timezone(timedelta(hours=9)) if zone["japan"] or zone["named"].upper() == "JST" else timezone.utc
    hour = int(clock["hour"])
    meridiem = clock["jp"] or clock["ampm"]
    if meridiem:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if meridiem.lower() in {"pm", "午後"} else 0)
    try:
        reset = datetime(day.year, day.month, day.day, hour,
                         int(clock["minute"] or clock["jpmin"] or 0), int(clock["second"] or 0), tzinfo=tz)
    except ValueError:
        return None
    return reset.astimezone(timezone.utc).isoformat() if reset > now else None


def _reset_at(raw, timestamp, now):
    raw = unicodedata.normalize("NFKC", raw or "")
    for value in (timestamp, raw):
        match = re.search(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)\b", value or "")
        if match:
            try:
                instant = datetime.fromisoformat(match.group().replace("Z", "+00:00"))
                if instant > now:
                    return instant.astimezone(timezone.utc).isoformat()
            except ValueError:
                pass
    local = _local_reset(raw, now)
    if local:
        return local
    # Only parse explicit relative durations, not a date-only reset at invented midnight.
    match = re.search(r"\bresets? in\s+((?:\d+\s*(?:days?|hours?|minutes?|[dhm])\b[\s,]*)+)", raw or "", re.I)
    japanese = re.search(r"((?:\d+\s*(?:日|時間|分)\s*)+)後", raw or "")
    if not japanese:
        japanese = re.search(r"あと\s*((?:\d+\s*(?:日|時間|分)\s*)+)(?:で|後に?)?\s*(?:リセット|更新)", raw)
    if not match and not japanese:
        return None
    phrase = (match or japanese).group(1)
    amount = sum(int(n) * (86400 if u.lower().startswith(("d", "日")) else
                           3600 if u.lower().startswith(("h", "時間")) else 60)
                 for n, u in re.findall(r"(\d+)\s*([a-z]+|時間|日|分)", phrase, re.I))
    return (now + timedelta(seconds=amount)).isoformat() if 0 < amount <= 8 * 86400 else None


def _gemini_reset_at(raw, timestamp, now, browser_timezone, duration):
    """Gemini /usage displays reset clocks in the browser's local zone."""
    explicit = _reset_at(raw, timestamp, now)
    if explicit:
        return explicit
    try:
        zone = ZoneInfo(browser_timezone)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        return None
    raw = unicodedata.normalize("NFKC", raw or "")
    dated = _local_reset(raw, now, browser_zone=zone)
    if dated:
        return dated
    # Current usage has a clock without a date (e.g. "2:03にリセット").
    # Only resolve it when the next occurrence fits the short window.
    if duration != 18000 or _calendar_date(raw, now.astimezone(zone))[0]:
        return None
    match = re.fullmatch(r"\s*(?:(?:Resets?\s+(?:at\s+)?)|)(?P<h>\d{1,2}):(?P<m>\d{2})(?:\s*(?P<meridiem>AM|PM))?\s*(?:にリセット(?:されます)?)?\s*", raw, re.I)
    if not match:
        return None
    hour, minute = int(match["h"]), int(match["m"])
    meridiem = match["meridiem"]
    if meridiem:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if meridiem.upper() == "PM" else 0)
    if hour > 23 or minute > 59:
        return None
    local = now.astimezone(zone)
    candidate = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= local:
        candidate += timedelta(days=1)
    if not timedelta(0) < candidate - local <= timedelta(seconds=duration):
        return None
    return candidate.astimezone(timezone.utc).isoformat()


def _observed_window(rows, now, *, key="weekly", label="週間利用枠", duration=604800, browser_timezone=None):
    from src.services.provider_usage_adapters import _window

    windows = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("direction") not in {"used", "remaining"}:
            continue
        p = row.get("value")
        if isinstance(p, bool) or not isinstance(p, (float, int)) or not 0 <= p <= 100:
            continue
        used = p if row["direction"] == "used" else 100 - p
        reset = (_gemini_reset_at(row.get("reset"), row.get("datetime"), now, browser_timezone, duration)
                 if browser_timezone else _reset_at(row.get("reset"), row.get("datetime"), now))
        w = _window(key, label, used, reset, duration)
        if not reset:
            raw = unicodedata.normalize("NFKC", row.get("reset") or "")
            shown, remainder = _calendar_date(row.get("datetime") or "", now)
            visible_date, visible_after_date = _calendar_date(raw, now)
            shown = shown or visible_date
            if shown:
                has_clock = _CLOCK.search(visible_after_date) or _CLOCK.search(remainder)
                precision = "時刻のタイムゾーン未確認" if has_clock else "時刻は非表示"
                w["note"] = f"表示上のリセット日: {shown.isoformat()}（{precision}）"
        if not w["note"] and (used, reset) in windows:
            continue
        windows[used, reset] = w
    if len({used for used, _ in windows}) != 1:
        return None
    with_reset = [w for (_, reset), w in windows.items() if reset]
    if len(with_reset) > 1:
        return None
    return with_reset[0] if with_reset else next(iter(windows.values()))


@contextmanager
def _background_page(context):
    # The target ID and unique URL both belong to this call, even if another
    # browser client opens a tab at the same time.
    marker = "about:blank#quota-" + uuid4().hex
    session = context.browser.new_browser_cdp_session()
    target_id = None
    try:
        with context.expect_page(predicate=lambda p: p.url == marker, timeout=4000) as created:
            target_id = session.send("Target.createTarget", {"url": marker, "background": True})["targetId"]
        yield created.value
    finally:
        try:
            if target_id:
                session.send("Target.closeTarget", {"targetId": target_id})
        finally:
            session.detach()


def _read_surface(context, surface):
    with _background_page(context) as page:
        return _read_page(page, surface)


def _read_page(page, surface):
    url = LOGIN_URLS[surface]
    origin = urlsplit(url).hostname
    page.goto(url, timeout=5000, wait_until="domcontentloaded")
    page.set_default_timeout(1500)
    # A name is matched against a live, visible button/link. A hydrated
    # dashboard may open later than domcontentloaded.
    for attempt in range(7):
        current = urlsplit(page.url)
        if current.hostname in _AUTH_HOSTS or (current.hostname == origin and
                re.search(r"/(?:login|sign-in|signin|auth)(?:/|$)", current.path, re.I)):
            return "auth_required", None
        if (current.scheme != "https" or current.hostname != origin or
                (surface.startswith("grok_bot") and not re.match(r"^/dashboard(?:/|$)", current.path))):
            return "unavailable", None
        if any(x.is_visible() for role in ("button", "link")
               for x in page.get_by_role(role, name=_SIGN_IN).all()):
            return "auth_required", None
        if surface == "grok_bot" and attempt in (1, 4):
            _control(page, "usage|使用量|利用状況|使用状況")
        row = _observed_window(page.evaluate(_METER, surface), datetime.now(timezone.utc))
        if row:
            return "ok", row
        page.wait_for_timeout(300)
    return "unavailable", None



def _read_browser(provider_id):
    from src.services.provider_usage_adapters import _result

    surfaces = _grok_surfaces() if provider_id == "grok_bot" else (provider_id,)
    if not surfaces:
        return _result(provider_id, "auth_required", "AoiTalk 内蔵ブラウザ",
                       "この Bot の契約に対応するログイン先を選び、同じアカウントでログインしてください")
    results = []
    try:
        with LocalBrowserLogin().managed_context() as context:
            for surface in surfaces:
                try:
                    state, row = _read_surface(context, surface)
                except Exception:
                    state, row = "unavailable", None
                if row is not None:
                    return _result(provider_id, "ok", _SOURCES[surface], None, [row])
                results.append(state)
    except Exception:
        return _result(provider_id, "unavailable", "AoiTalk 内蔵ブラウザ", "内蔵ブラウザに接続できません")
    if results and all(s == "auth_required" for s in results):
        return _result(provider_id, "auth_required", "AoiTalk 内蔵ブラウザ",
                       "内蔵ブラウザで、このエージェントが使うアカウントにログインしてください")
    return _result(provider_id, "unavailable", "AoiTalk 内蔵ブラウザ",
                   "このアカウントの週間利用枠を確認できません")


async def _click_control(page, names):
    pattern = re.compile(r"^(?:" + names + ")$", re.I)
    for role in ("button", "menuitem", "tab", "link"):
        for item in await page.get_by_role(role, name=pattern).all():
            if await item.is_visible():
                await item.click(timeout=1200)
                return True
    return False


async def _read_muse_usage():
    from src.services import muse_sign_in_service as login
    from src.services.provider_usage_adapters import _result

    def result(status, detail=None, windows=None):
        return _result("muse", status, "Muse 専用ブラウザの設定", detail, windows)
    if login.state().get("status") == "signing_in":
        return result("auth_required", "ログイン画面を表示してサインインを完了してください")
    if not login._profile().is_dir():
        return result("auth_required", "Muse の専用ブラウザでサインインしてください")
    if login._lock.locked():
        return result("unavailable", "Muse のサインイン・更新中です")
    async with login._lock:
        runtime = context = None
        try:
            runtime, context, page = await login._launch(True, quota_page=True)
            for attempt in range(7):
                if urlsplit(page.url).hostname != "muse.ai":
                    break
                for role in ("button", "link"):
                    for button in await page.get_by_role(role, name=_SIGN_IN).all():
                        if await button.is_visible():
                            return result("auth_required", "Muse の専用ブラウザでサインインしてください")
                if await _click_control(page, "settings|設定"):
                    for _ in range(7):
                        if urlsplit(page.url).hostname != "muse.ai":
                            break
                        row = _observed_window(await page.evaluate(_METER, "muse"), datetime.now(timezone.utc))
                        if row:
                            return result("ok", windows=[row])
                        await page.wait_for_timeout(250)
                    break
                if attempt in (1, 4):
                    await _click_control(page, "menu|メニュー")
                await page.wait_for_timeout(300)
        except Exception:
            return result("unavailable", "Muse 専用ブラウザが使用中、または利用状況画面を開けません")
        finally:
            try:
                if context is not None:
                    await context.close()
            finally:
                if runtime is not None:
                    await runtime.stop()
    return result("unavailable", "Muse 設定で、このアカウントの週間利用枠を確認できません")


_GEMINI_PLAN_LABELS = r"""() => {
  const labels = [];
  for (const el of document.querySelectorAll('main, [role="main"], [role="dialog"], header, [class*="plan-badge"], [class*="tier-badge"]')) {
    if (!el.getClientRects().length || el.closest('aside, nav, [role="navigation"], [role="log"]')) continue;
    for (const line of (el.innerText || '').split('\n')) {
      if (line.length < 80 && /plan|プラン|無料|free|google ai/i.test(line)) labels.push(line);
    }
  }
  return labels.join('\n');
}"""


def _gemini_plan(text: str) -> str | None:
    """Use plan labels only. Free trials and upgrade offers are not entitlements."""
    plans = set()
    for line in unicodedata.normalize("NFKC", text).casefold().splitlines():
        label = re.sub(r"^(?:current plan|your plan|現在のプラン|ご利用中のプラン)\s*:?\s*", "", line.strip())
        if re.fullmatch(r"(?:google ai |gemini )?(?:free(?: plan)?|無料(?:版|プラン)?)", label):
            plans.add("free")
        elif label != line.strip() and re.fullmatch(r"(?:google ai )?(?:plus|pro|ultra)(?: plan|\s*プラン)?", label):
            plans.add("paid")
    return plans.pop() if len(plans) == 1 else None


async def fetch_gemini_web_usage(config):
    from src.jobs.gemini_web_owner import gemini_web_owner_bound
    from src.services.gemini_web_transport import _new_turn_tab
    from src.services.local_browser.cdp_broker import open_gemini_browser
    from src.services.provider_usage_adapters import _result
    import os
    from pathlib import Path

    def result(status, detail=None, windows=None):
        return _result("gemini_web", status, "Gemini Web · Usage Limits", detail, windows)

    # Check if the persistent browser profile directory exists (user has set up Gemini Web)
    profile_dir = None
    root = os.environ.get("LOCALAPPDATA")
    if root and os.name == "nt":
        profile_dir = Path(root) / "AoiTalk" / "gemini-web-profile"
    if not gemini_web_owner_bound(config) or profile_dir is None or not profile_dir.is_dir():
        return result("not_configured", "Gemini Web の接続状態を確認してください。")
    runtime = page = None
    try:
        runtime, context = await open_gemini_browser(visible=False)
        # The actual settings menu links to /usage. Navigate directly in a
        # separate background tab, without touching a running Job's input/focus.
        page = await _new_turn_tab(context)
        await page.goto("https://gemini.google.com/usage", timeout=8000, wait_until="domcontentloaded")
        weekly = short = None
        plan_recorded = False
        for _ in range(20):
            location = urlsplit(page.url)
            if location.hostname == "accounts.google.com":
                return result("auth_required", "Gemini Web の専用ブラウザでログインしてください。")
            if location.hostname != "gemini.google.com" or location.path != "/usage":
                break
            now = datetime.now(timezone.utc)
            zone = await page.evaluate("Intl.DateTimeFormat().resolvedOptions().timeZone")
            weekly = _observed_window(await page.evaluate(_METER, "gemini_web_weekly"), now,
                                      browser_timezone=zone)
            short = _observed_window(await page.evaluate(_METER, "gemini_web_session"), now,
                                     key="session", label="5時間枠", duration=18000, browser_timezone=zone)
            if (weekly or short) and not plan_recorded:
                from src.jobs.provider_plans import record_plan
                try:
                    labels = await page.evaluate(_GEMINI_PLAN_LABELS)
                    if plan := _gemini_plan(labels):
                        plan_recorded = True
                        await asyncio.to_thread(record_plan, "gemini_web", plan,
                                                source="gemini-web-usage-page", observed_at=now)
                except Exception:
                    # The usage observation remains valid without a contract label.
                    plan_recorded = True
            if weekly and short:
                return result("ok", windows=[weekly, short])
            await asyncio.sleep(0.25)
        if location.hostname == "gemini.google.com" and location.path == "/usage" and (weekly or short):
            return result("ok", windows=[window for window in (weekly, short) if window])
        return result("unavailable", "Gemini Web の使用量上限を確認できません。")
    except Exception:
        return result("unavailable", "Gemini Web の使用量上限を開けません。")
    finally:
        try:
            if page is not None:
                await page.close()
        finally:
            if runtime is not None:
                await runtime.stop()


async def fetch_browser_usage(provider_id):
    if provider_id == "muse":
        return await _read_muse_usage()
    if provider_id != "grok_bot":
        raise ValueError("unknown quota provider")
    return await asyncio.to_thread(_read_browser, provider_id)


async def fetch_dots_usage(config=None):
    from src.jobs.team_detection import gpt_dots_readiness
    from src.services.provider_usage_adapters import _result

    if config is not None:
        ready, status, detail = await asyncio.to_thread(gpt_dots_readiness, config)
        if not ready:
            return _result("gpt_dots", status, "GPT dots (Slack)", detail)
    if config is None:
        return _result("gpt_dots", "not_configured", "GPT dots (Slack)", "接続設定を確認してください")
    return _result("gpt_dots", "ok", "AoiTalk 運用設定 / Slack 接続",
                   "ChatGPTとCodexの共有枠は減りません。1日の上限はありますが、残りを知る方法はありません。上限に達した時は、次の担当に替えます。")

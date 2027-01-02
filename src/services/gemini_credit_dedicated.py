"""Read Gemini API entitlements in a temporary tab of the signed-in Gemini Edge."""
from __future__ import annotations

import asyncio
import hashlib
import re
from collections import defaultdict
from contextlib import suppress
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from hmac import compare_digest
from urllib.parse import parse_qs, urlencode, urlsplit

from .gemini_credit_browser import (
    AI_STUDIO_BILLING_URL, GeminiCreditBrowserError, GeminiCreditObservation,
    _ACCOUNT_ID, _FINGERPRINT, _MAX_ROWS, _PROJECT_ID,
    _normalized, _parse_panel, _YEN_AMOUNT,
)
from .gemini_credit_evidence import google_account_fingerprint
from filelock import FileLock, Timeout

from .gemini_web_transport import _new_turn_tab, _state_file
from .local_browser.cdp_broker import open_gemini_browser

_STUDIO = "aistudio.google.com"
_CLOUD = "console.cloud.google.com"
_IDENTITY = re.compile(r"^(?:Google\s*)?(?:Account|アカウント)\s*[:：]", re.I)
_ADDRESS = re.compile(r"[\w.+%-]+@[\w.-]+\.[A-Za-z]{2,}")
_ELIGIBLE = re.compile(r"^対象\s*[（(]\s*(\d+)\s*[）)]$")
_OTHER = re.compile(r"^その他\s*[（(]\s*(\d+)\s*[）)]$")
_AMOUNT = re.compile(rf"¥\s*({_YEN_AMOUNT})")
_HEADERS = {
    "title": "クレジット名", "remaining": "残りの値", "original": "元の値",
    "id": "クレジット ID", "start": "開始日", "end": "終了日", "scope": "使用範囲",
}


def _location(url, host, path, *, project=None, alternatives=()):
    parsed = urlsplit(url)
    if parsed.scheme == "https" and parsed.netloc == "accounts.google.com":
        raise GeminiCreditBrowserError("google_login_required")
    matches = parsed.path in (path, *alternatives)
    if parsed.scheme != "https" or parsed.netloc != host or not matches:
        raise GeminiCreditBrowserError("billing_scope_mismatch")
    if project is not None and parse_qs(parsed.query).get("project") != [project]:
        raise GeminiCreditBrowserError("billing_scope_mismatch")


def _fingerprint(labels):
    fingerprints = set()
    for label in labels:
        if not _IDENTITY.match(_normalized(label)):
            continue
        addresses = _ADDRESS.findall(label)
        if label.count("@") != 1 or len(addresses) != 1:
            raise GeminiCreditBrowserError("google_account_unverified")
        fingerprints.add(google_account_fingerprint(addresses[0]))
    if len(fingerprints) > 1:
        raise GeminiCreditBrowserError("google_account_unverified")
    return next(iter(fingerprints), None)


async def _selected_identity(page, host):
    # Cloud Console hosts its selected-account button inside a same-origin frame.
    # Do not extract an address from the document body or an account chooser.
    for _ in range(30):
        labels = []
        for frame in page.frames:
            if urlsplit(frame.url).netloc != host or urlsplit(frame.url).scheme != "https":
                continue
            controls = frame.locator("button[aria-label]:visible,a[aria-label]:visible,[role=button][aria-label]:visible")
            labels.extend(await controls.evaluate_all(
                r"""els => els.map(e => e.getAttribute('aria-label')).filter(s =>
                /^(?:Google\s*)?(?:Account|アカウント)\s*[:：]/i.test(s) && s.includes('@'))"""
            ))
        if identity := _fingerprint(labels):
            return identity
        await asyncio.sleep(0.35)
    raise GeminiCreditBrowserError("google_account_unverified")


def _yen(value):
    match = _AMOUNT.fullmatch(_normalized(value))
    if not match:
        raise GeminiCreditBrowserError("credit_currency_unverified")
    return Decimal(match[1].replace(",", ""))


def _day(value):
    match = re.fullmatch(r"(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日", value)
    if not match:
        raise GeminiCreditBrowserError("credit_expiry_unverified")
    try:
        return date(*map(int, match.groups()))
    except ValueError:
        raise GeminiCreditBrowserError("credit_expiry_unverified") from None


def _cloud_rows(eligible, headings, cells, *, today):
    header = [_normalized(h) for h in headings]
    if any(header.count(label) != 1 for label in _HEADERS.values()):
        raise GeminiCreditBrowserError("credit_panel_unverified")
    columns = {key: header.index(label) for key, label in _HEADERS.items()}
    matched = []
    ids = set()
    groups = defaultdict(list)
    for studio in eligible:
        groups[(studio.title, studio.expires_on, studio.amount, studio.original_amount)].append(studio)
    for group in groups.values():
        studio = group[0]
        candidates = []
        for cell in cells:
            if len(cell) < len(header):
                continue
            row = {key: _normalized(cell[i]) for key, i in columns.items()}
            if row["title"] != studio.title or _day(row["end"]) != studio.expires_on:
                continue
            if not row["id"] or "Google Cloud Platform" not in row["scope"]:
                raise GeminiCreditBrowserError("credit_row_invalid")
            if today < _day(row["start"]):
                raise GeminiCreditBrowserError("credit_row_invalid")
            amount, original = _yen(row["remaining"]), _yen(row["original"])
            if amount > original:
                raise GeminiCreditBrowserError("credit_row_invalid")
            # Studio rounds yen for its compact rows. Cloud Billing provides the
            # exact value; require both displayed amounts and the expiry to agree.
            if any(exact.quantize(Decimal(1).scaleb(display.as_tuple().exponent), rounding=ROUND_HALF_UP) != display
                   for exact, display in ((amount, studio.amount), (original, studio.original_amount))):
                continue
            grant_id = "gcp-" + hashlib.sha256(row["id"].encode()).hexdigest()[:24]
            candidates.append(replace(studio, amount=amount, original_amount=original, grant_id=grant_id))
        # Multiple eligible Studio rows can have the same name, day and rounded
        # amounts. Admit them only when the complete set of Cloud grants matches.
        group_ids = {candidate.grant_id for candidate in candidates}
        if len(candidates) != len(group) or len(group_ids) != len(group) or ids & group_ids:
            raise GeminiCreditBrowserError("credit_row_count_mismatch")
        ids.update(group_ids)
        matched.extend(sorted(candidates, key=lambda candidate: candidate.grant_id))
    return tuple(matched)


async def _studio_credits(page, account, project):
    from playwright.async_api import expect

    await page.goto("https://" + _STUDIO + "/projects", wait_until="domcontentloaded", timeout=45000)
    _location(page.url, _STUDIO, "/projects")
    row = page.get_by_text(project, exact=True).locator("xpath=ancestor::tr[1]").filter(visible=True)
    await expect(row).to_have_count(1, timeout=30000)
    identity = await _selected_identity(page, _STUDIO)
    await page.goto(AI_STUDIO_BILLING_URL, wait_until="domcontentloaded", timeout=45000)
    _location(page.url, _STUDIO, "/billing")
    picker = page.get_by_role("combobox", name=re.compile("請求先アカウント"))
    await picker.focus(timeout=30000)
    await picker.press("Enter")
    option = page.get_by_role("option").filter(has_text=account)
    await expect(option).to_have_count(1, timeout=16000)
    if [line.strip() for line in (await option.inner_text()).splitlines()].count(account) != 1:
        raise GeminiCreditBrowserError("billing_scope_mismatch")
    await option.evaluate("e => e.click()")
    await expect(option).to_have_count(0, timeout=10000)
    await picker.focus()
    await picker.press("Enter")
    await expect(option).to_have_attribute("aria-selected", "true", timeout=10000)
    await picker.press("Escape")
    trigger = page.get_by_text(re.compile(r"^[￥¥].*分のご利用可能な GCP クレジット\s*$")).filter(visible=True)
    await expect(trigger).to_have_count(1, timeout=30000)
    summary = await trigger.inner_text()
    await trigger.evaluate("e => e.click()")
    panel = page.locator("mat-dialog-container:visible")
    await expect(panel).to_have_count(1, timeout=12000)
    eligible = panel.get_by_text(_ELIGIBLE).filter(visible=True)
    other = panel.get_by_text(_OTHER).filter(visible=True)
    await expect(eligible).to_have_count(1, timeout=10000)
    await expect(other).to_have_count(1, timeout=10000)
    count = int(_ELIGIBLE.fullmatch((await eligible.inner_text()).strip())[1])
    if count > _MAX_ROWS:
        raise GeminiCreditBrowserError("credit_row_count_mismatch")
    await eligible.evaluate("e => e.click()")
    await expect(eligible).to_have_attribute("aria-selected", "true", timeout=10000)
    if await other.get_attribute("aria-selected") == "true":
        raise GeminiCreditBrowserError("credit_panel_unverified")
    rows = panel.locator("table:visible tr").filter(has=page.locator("td"))
    await expect(rows).to_have_count(count, timeout=10000)
    result = _parse_panel({"count": count, "rows": await rows.all_inner_texts()}, summary)
    _location(page.url, _STUDIO, "/billing")
    if not compare_digest(identity, await _selected_identity(page, _STUDIO)):
        raise GeminiCreditBrowserError("google_account_mismatch")
    return identity, result


async def _read(page, account, project, expected):
    from playwright.async_api import expect

    query = urlencode({"project": project})
    await page.goto(f"https://{_CLOUD}/billing/linkedaccount?{query}", wait_until="domcontentloaded", timeout=45000)
    await page.wait_for_url(re.compile(r"^https://console\.cloud\.google\.com/billing/" + re.escape(account)
                                       + r"(?:[/?]|$)", re.I), timeout=40000, wait_until="domcontentloaded")
    scope = f"/billing/{account}"
    _location(page.url, _CLOUD, scope, project=project, alternatives=(scope + "/overview",))
    identity, studio = await _studio_credits(page, account, project)
    if expected is not None and not compare_digest(identity, expected):
        raise GeminiCreditBrowserError("google_account_mismatch")
    path = f"/billing/{account}/credits"
    await page.goto(f"https://{_CLOUD}{path}?{query}", wait_until="domcontentloaded", timeout=45000)
    _location(page.url, _CLOUD, path, project=project, alternatives=(path + "/all",))
    heading = page.get_by_role("columnheader", name="クレジット ID", exact=True)
    await expect(heading).to_be_attached(timeout=30000)
    table = heading.locator("xpath=ancestor::table[1]")
    await expect(table).to_have_count(1, timeout=10000)
    if not compare_digest(identity, await _selected_identity(page, _CLOUD)):
        raise GeminiCreditBrowserError("google_account_mismatch")
    data = table.locator("tr").filter(has=page.locator("td"))
    if studio:
        await expect(data.first).to_be_attached(timeout=15000)
    cells = await data.evaluate_all("rows => rows.map(r => Array.from(r.cells, c => c.innerText))")
    now = datetime.now(timezone.utc)
    headings = await heading.evaluate("h => Array.from(h.closest('tr').cells, c => c.innerText)")
    rows = _cloud_rows(studio, headings, cells,
                       today=now.astimezone(timezone(timedelta(hours=9))).date())
    _location(page.url, _CLOUD, path, project=project, alternatives=(path + "/all",))
    return identity, GeminiCreditObservation(now, account, project, rows)


async def _observe(account, project, expected):
    if not isinstance(account, str) or not _ACCOUNT_ID.fullmatch(account) or not isinstance(project, str) or not _PROJECT_ID.fullmatch(project):
        raise GeminiCreditBrowserError("billing_scope_unverified")
    state = _state_file(False)
    if state is None or not state.parent.is_dir():
        raise GeminiCreditBrowserError("google_login_required")
    lock = FileLock(str(state.parent / "aoitalk-credit-reader.lock"), thread_local=False)
    try:
        lock.acquire(timeout=0)
    except Timeout:
        raise GeminiCreditBrowserError("browser_busy") from None
    driver = page = None
    try:
        driver, context = await open_gemini_browser(visible=False)
        # Account pickers can store their selection across tabs. Defer if the
        # owner is already inspecting either billing application or signing in.
        if any(urlsplit(tab.url).hostname in {_CLOUD, _STUDIO, "accounts.google.com"} for tab in context.pages):
            raise GeminiCreditBrowserError("browser_busy")
        page = await _new_turn_tab(context)
        # Enable rendering only in the temporary target, without moving the OS foreground.
        focus = await context.new_cdp_session(page)
        await focus.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
        return await _read(page, account, project, expected)
    except GeminiCreditBrowserError:
        raise
    except Exception:
        if page and urlsplit(page.url).hostname == "accounts.google.com":
            raise GeminiCreditBrowserError("google_login_required") from None
        raise GeminiCreditBrowserError("credit_panel_unverified") from None
    finally:
        try:
            if page is not None:
                with suppress(Exception):
                    await page.close()
            if driver is not None:
                with suppress(Exception):
                    await driver.stop()
        finally:
            lock.release()


async def observe_dedicated_gemini_credits(*, billing_account_id: str, project_id: str, google_account_fingerprint: str) -> GeminiCreditObservation:
    if not isinstance(google_account_fingerprint, str) or not _FINGERPRINT.fullmatch(google_account_fingerprint):
        raise GeminiCreditBrowserError("google_account_unverified")
    _, observation = await _observe(billing_account_id, project_id, google_account_fingerprint)
    return observation


async def identify_dedicated_gemini_credits(*, billing_account_id: str, project_id: str) -> tuple[str, GeminiCreditObservation]:
    """Owner enrollment only. Verify the current identity independently on both sites."""
    return await _observe(billing_account_id, project_id, None)

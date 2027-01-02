"""Read the eligible Google AI Studio credit table on AoiTalk's dedicated Edge."""
from __future__ import annotations

import re
import unicodedata
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from hmac import compare_digest
from typing import Any
from urllib.parse import urlsplit

from . import local_browser
from .gemini_credit_evidence import google_account_fingerprint


AI_STUDIO_BILLING_URL = "https://aistudio.google.com/billing"
_ACCOUNT_ID = re.compile(r"[A-Z0-9]{6}(?:-[A-Z0-9]{6}){2}")
_PROJECT_ID = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
_GRANT_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_INTEGER = r"(?:0|[1-9][0-9]{0,11}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,3})"
_YEN_AMOUNT = rf"{_INTEGER}(?:\.[0-9]{{1,2}})?"
_TRIGGER_SUFFIX = "分のご利用可能な GCP クレジット"
_TRIGGER = re.compile(r"^[^\n]+\s*" + _TRIGGER_SUFFIX + r"$")
_SUMMARY = re.compile(rf"¥(?:(?P<exact>{_YEN_AMOUNT})|(?P<rounded>[1-9][0-9]{{0,5}}(?:\.[0-9]{{1,3}})?)\s*万)\s*{_TRIGGER_SUFFIX}")
_AMOUNTS = re.compile(rf"¥(?P<remaining>{_YEN_AMOUNT})\s+of\s+¥(?P<original>{_YEN_AMOUNT})\s+使用可能$")
_EXPIRY = re.compile(r"(?:^|\s)有効期限\s*:\s*(?P<day>[0-9]{4}/[0-9]{1,2}/[0-9]{1,2})(?!\S)")
_GRANT = re.compile(r"\s+(?:クレジット\s*ID|Credit ID)\s*:\s*(\S+)$")
_LOGIN_TEXT = re.compile(
    r"^(?:Sign in|Log in|ログイン|Google\s*でログイン|Google\s*アカウントでログイン|Sign in with Google|"
    r"Sign in to Google AI Studio|Google AI Studio\s*にログイン)$",
    re.I,
)
_MAX_ROWS = 200
_PAGE_TIMEOUT_MS = 15_000
_UI_TIMEOUT_MS = 5_000


class GeminiCreditBrowserError(RuntimeError):
    """A fixed failure reason that never contains Google page or account data."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class GeminiCreditRow:
    title: str
    amount: Decimal
    original_amount: Decimal
    expires_on: date
    expires_at: datetime
    grant_id: str | None
    currency: str = "JPY"


@dataclass(frozen=True)
class GeminiCreditObservation:
    observed_at: datetime
    billing_account_id: str
    project_id: str
    rows: tuple[GeminiCreditRow, ...]


# These scripts read rendered labels and links only. No page state, storage, network
# calls or page-provided scripts are used to derive the evidence.
_DOM_HELPERS = r"""
  const normalize = value => value.normalize('NFKC').replace(/\s+/g, ' ').trim();
  const visible = node => node.getClientRects().length > 0 && getComputedStyle(node).visibility === 'visible';
  const all = (root, selector) => Array.from(root.querySelectorAll(selector)).filter(visible);
  const text = node => normalize(node.innerText || '');
  const name = node => normalize(node.getAttribute('aria-label') || text(node));
  const titleMatches = (node, label) => name(node) === label ||
    (node.getAttribute('aria-labelledby') || '').split(/\s+/).some(id => {
      const labelNode = document.getElementById(id);
      return labelNode && visible(labelNode) && text(labelNode) === label;
    });
"""

_READ_SCOPE = r"""(body, config) => {
  if (location.href !== config.url) return null;
""" + _DOM_HELPERS + r"""
  const controls = all(body, 'button,[role="button"]');
  const buttons = controls.filter(node => name(node).endsWith(config.suffix));
  if (buttons.length !== 1) return null;
  const profilePattern = /^(?:Google Account|Google アカウント)\s*[:：]/i;
  const profileLabels = controls.map(node => ['aria-label', 'title', 'data-tooltip'].map(attribute =>
    (node.getAttribute(attribute) || '').replace(/\s+/g, ' ').trim()).filter(label => profilePattern.test(label))).filter(labels => labels.length);
  let email = null;
  if (profileLabels.length === 1) {
    const addresses = profileLabels[0].map(label => {
      const value = label.replace(profilePattern, '').trim();
      if ((value.match(/@/g) || []).length !== 1) return null;
      return value.match(/[(（]([^()（）\s]+@[^()（）\s]+)[)）]$/)?.[1] ||
        value.match(/^[^()（）\s]+@[^()（）\s]+$/)?.[0];
    });
    if (addresses.every(address => address && address === addresses[0])) email = addresses[0];
  }
  const button = buttons[0];
  const summary = name(button);
  const accountLabels = /(?:請求先アカウント\s*ID|Billing account ID)\s*:?\s*([A-Z0-9]{6}(?:-[A-Z0-9]{6}){2})(?![A-Z0-9-])/gi;
  const projectLabels = /(?:プロジェクト\s*ID|Project ID)\s*:?\s*([a-z][a-z0-9-]{4,28}[a-z0-9])(?![a-z0-9-])/g;
  const boundary = 'main,[role="main"],body,html,app-root';
  const group = 'section,article,fieldset,[role="region"],[role="group"],tr,[role="row"],mat-card,mat-expansion-panel';
  for (let block = button.parentElement; block && !block.matches(boundary); block = block.parentElement) {
    if (!block.matches(group)) continue;
    // A separate visible group may refer to a different account/project, even
    // when its ID is the only one elsewhere on the page.
    if (all(block, group).some(node => !node.contains(button))) break;
    const contents = text(block);
    if (contents.length > 32000) break;
    const accounts = new Set(Array.from(contents.matchAll(accountLabels), match => match[1].toUpperCase()));
    const projects = new Set(Array.from(contents.matchAll(projectLabels), match => match[1]));
    for (const link of all(block, 'a[href]')) {
      const url = new URL(link.href);
      if (url.origin !== 'https://console.cloud.google.com' || url.username || url.password) continue;
      const account = url.pathname.match(/^\/billing\/(?:accounts\/)?([A-Z0-9]{6}(?:-[A-Z0-9]{6}){2})(?:\/overview)?\/?$/);
      if (account) accounts.add(account[1]);
      if (/^\/(?:home\/dashboard|iam-admin\/settings|billing\/linkedaccount)\/?$/.test(url.pathname)) {
        const ids = url.searchParams.getAll('project');
        if (ids.length === 1 && /^[a-z][a-z0-9-]{4,28}[a-z0-9]$/.test(ids[0])) projects.add(ids[0]);
      }
    }
    // The closest enclosing block must attribute the trigger to a single scope.
    // A page-wide list containing unrelated projects or accounts is insufficient.
    if (accounts.size > 1 || projects.size > 1) break;
    if (accounts.size === 1 && projects.size === 1) {
      return {summary, account: [...accounts][0], project: [...projects][0], email};
    }
  }
  return {summary};
}"""

_READ_PANEL = r"""(heading, config) => {
  if (location.href !== config.url) return null;
""" + _DOM_HELPERS + r"""
  const tableTitle = '利用可能な GCP クレジット';
  for (let panel = heading.parentElement; panel && !panel.matches('main,[role="main"],body,html'); panel = panel.parentElement) {
    const tabs = all(panel, '[role="tab"]');
    if (tabs.length !== 2) continue;
    const eligible = tabs.filter(tab => /^対象\s*\(\s*[0-9]+\s*\)$/.test(name(tab)));
    const other = tabs.filter(tab => /^その他\s*\(\s*[0-9]+\s*\)$/.test(name(tab)));
    if (eligible.length !== 1 || other.length !== 1 || eligible[0].getAttribute('aria-selected') !== 'true' ||
        other[0].getAttribute('aria-selected') !== 'false') return null;
    const target = eligible[0].getAttribute('aria-controls');
    const section = target ? document.getElementById(target) : panel;
    if (!section || !panel.contains(section) || !visible(section)) return null;
    const tables = all(section, 'table,[role="table"]');
    if (tables.length !== 1) continue;
    const table = tables[0];
    const title = all(section, 'h1,h2,h3,h4,h5,h6,[role="heading"],caption').filter(node => text(node) === tableTitle);
    if (!titleMatches(table, tableTitle) && title.length !== 1) continue;
    const rows = all(table, 'tr,[role="row"]').filter(row =>
      !row.closest('thead') && !row.querySelector('[role="columnheader"]') &&
      !Array.from(row.children).every(child => child.matches('th:not([scope="row"])')));
    const count = Number(name(eligible[0]).match(/[0-9]+/)[0]);
    return {count, rows: rows.length > config.limit ? null : rows.map(text)};
  }
  return null;
}"""


def _normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).split())


def _parse_row(raw: Any) -> GeminiCreditRow:
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 1024:
        raise GeminiCreditBrowserError("credit_row_invalid")
    text = _normalized(raw)
    amounts = _AMOUNTS.search(text)
    if amounts is None:
        code = "credit_currency_unverified" if "¥" not in text else "credit_row_invalid"
        raise GeminiCreditBrowserError(code)
    details = text[:amounts.start()].strip()
    expiry = _EXPIRY.search(details)
    if expiry is None:
        raise GeminiCreditBrowserError("credit_expiry_unverified")
    title = details[:expiry.start()].strip()
    grant = _GRANT.fullmatch(details[expiry.end():])
    grant_id = grant[1] if grant else None
    if (
        not title or "有効期限" in title or "¥" in details
        or (grant_id is not None and not _GRANT_ID.fullmatch(grant_id))
        or (grant is None and expiry.end() != len(details))
    ):
        raise GeminiCreditBrowserError("credit_row_invalid")
    try:
        expires_on = date(*(int(part) for part in expiry["day"].split("/")))
        # AI Studio shows a calendar day without a zone or time. Close admission
        # before that day could begin in any civil time zone (UTC+14).
        expires_at = datetime.combine(expires_on, time.min, timezone(timedelta(hours=14))).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise GeminiCreditBrowserError("credit_expiry_unverified") from None
    remaining = Decimal(amounts["remaining"].replace(",", ""))
    original = Decimal(amounts["original"].replace(",", ""))
    if remaining > original:
        raise GeminiCreditBrowserError("credit_row_invalid")
    return GeminiCreditRow(title, remaining, original, expires_on, expires_at, grant_id)


def _parse_panel(panel: Any, summary: str) -> tuple[GeminiCreditRow, ...]:
    if not isinstance(panel, dict):
        raise GeminiCreditBrowserError("credit_panel_unverified")
    count, raws = panel.get("count"), panel.get("rows")
    if type(count) is not int or not 0 <= count <= _MAX_ROWS or not isinstance(raws, list) or len(raws) != count:
        raise GeminiCreditBrowserError("credit_row_count_mismatch")
    rows = tuple(_parse_row(row) for row in raws)
    ids = [row.grant_id.casefold() for row in rows if row.grant_id is not None]
    if len(set(ids)) != len(ids):
        raise GeminiCreditBrowserError("credit_row_invalid")
    total = sum((row.amount for row in rows), Decimal("0"))
    displayed = _SUMMARY.fullmatch(_normalized(summary))
    if displayed is None:
        raise GeminiCreditBrowserError("credit_currency_unverified" if "¥" not in _normalized(summary) else "credit_balance_mismatch")
    if displayed["exact"] is not None:
        matches = total == Decimal(displayed["exact"].replace(",", ""))
    else:
        rounded = Decimal(displayed["rounded"])
        precision = Decimal("10000").scaleb(rounded.as_tuple().exponent)
        displayed_yen = rounded * 10000
        # The compact label can be rounded or truncated. Only precise table
        # amounts are ever returned for admission.
        matches = displayed_yen - precision / 2 <= total < displayed_yen + precision
    if not matches:
        raise GeminiCreditBrowserError("credit_balance_mismatch")
    return rows


def _check_location(url: str) -> None:
    if url == AI_STUDIO_BILLING_URL:
        return
    parsed = urlsplit(url)
    if parsed.scheme == "https" and parsed.netloc == "accounts.google.com":
        raise GeminiCreditBrowserError("google_login_required")
    raise GeminiCreditBrowserError("billing_page_unexpected")


def _check_login_wall(page: Any) -> None:
    _check_location(page.url)
    for control in (page.get_by_role("button", name=_LOGIN_TEXT), page.get_by_role("link", name=_LOGIN_TEXT), page.get_by_text(_LOGIN_TEXT)):
        if control.count() and control.first.is_visible():
            raise GeminiCreditBrowserError("google_login_required")


def _scope(page: Any, billing_account_id: str, project_id: str, account_fingerprint: str) -> str:
    _check_location(page.url)
    scope = page.locator("body").evaluate(
        _READ_SCOPE, {"url": AI_STUDIO_BILLING_URL, "suffix": _TRIGGER_SUFFIX}, timeout=_UI_TIMEOUT_MS,
    )
    if not isinstance(scope, dict) or not all(isinstance(scope.get(field), str) for field in ("account", "project", "summary")):
        raise GeminiCreditBrowserError("billing_scope_unverified")
    if scope["account"] != billing_account_id or scope["project"] != project_id:
        raise GeminiCreditBrowserError("billing_scope_mismatch")
    email = scope.get("email")
    if not isinstance(email, str):
        raise GeminiCreditBrowserError("google_account_unverified")
    try:
        observed_fingerprint = google_account_fingerprint(email)
    except ValueError:
        raise GeminiCreditBrowserError("google_account_unverified") from None
    if not compare_digest(observed_fingerprint, account_fingerprint):
        raise GeminiCreditBrowserError("google_account_mismatch")
    return scope["summary"]


def _read_page(page: Any, billing_account_id: str, project_id: str, account_fingerprint: str) -> GeminiCreditObservation:
    page.goto(AI_STUDIO_BILLING_URL, wait_until="domcontentloaded", timeout=_PAGE_TIMEOUT_MS)
    _check_location(page.url)
    trigger = page.get_by_role("button", name=_TRIGGER)
    try:
        trigger.first.wait_for(state="visible", timeout=_UI_TIMEOUT_MS)
    except Exception:
        _check_login_wall(page)
        raise GeminiCreditBrowserError("credit_panel_unverified") from None
    if trigger.count() != 1:
        raise GeminiCreditBrowserError("credit_panel_unverified")
    summary = _scope(page, billing_account_id, project_id, account_fingerprint)
    trigger.click(timeout=_UI_TIMEOUT_MS)
    heading = page.get_by_text("GCP クレジット", exact=True).and_(page.locator(":visible"))
    try:
        heading.first.wait_for(state="visible", timeout=_UI_TIMEOUT_MS)
        if heading.count() != 1:
            raise GeminiCreditBrowserError("credit_panel_unverified")
        panel = heading.evaluate(_READ_PANEL, {"url": AI_STUDIO_BILLING_URL, "limit": _MAX_ROWS}, timeout=_UI_TIMEOUT_MS)
    except Exception:
        _check_login_wall(page)
        raise GeminiCreditBrowserError("credit_panel_unverified") from None
    if _scope(page, billing_account_id, project_id, account_fingerprint) != summary:
        raise GeminiCreditBrowserError("credit_balance_mismatch")
    return GeminiCreditObservation(datetime.now(timezone.utc), billing_account_id, project_id, _parse_panel(panel, summary))


def observe_gemini_credits(*, billing_account_id: str, project_id: str, google_account_fingerprint: str) -> GeminiCreditObservation:
    """Read the official billing UI with the shared local browser lock held."""
    if (
        not isinstance(billing_account_id, str) or not _ACCOUNT_ID.fullmatch(billing_account_id)
        or not isinstance(project_id, str) or not _PROJECT_ID.fullmatch(project_id)
    ):
        raise GeminiCreditBrowserError("billing_scope_unverified")
    if not isinstance(google_account_fingerprint, str) or not _FINGERPRINT.fullmatch(google_account_fingerprint):
        raise GeminiCreditBrowserError("google_account_unverified")
    status = local_browser.status()
    if not status.ready or not status.cdp_connected or status.mode != "dedicated":
        raise GeminiCreditBrowserError("browser_unavailable")
    lock = local_browser.bridge().operation_lock
    if not lock.acquire(blocking=False):
        raise GeminiCreditBrowserError("browser_busy")
    try:
        with local_browser.LocalBrowserLogin().managed_context() as context:
            page = context.new_page()
            try:
                return _read_page(page, billing_account_id, project_id, google_account_fingerprint)
            finally:
                with suppress(Exception):
                    page.close()
    except GeminiCreditBrowserError:
        raise
    except Exception:
        raise GeminiCreditBrowserError("browser_read_failed") from None
    finally:
        lock.release()

"""CrowdWorks の募集一覧と本文を読む、固定の読取コマンド。"""
from __future__ import annotations

import json
import re
from copy import deepcopy
from urllib.parse import urljoin, urlsplit, urlunsplit

from .edge import EdgeBridgeError
from .sites import AUTO_OPEN_ORIGINS as _CROWDWORKS_ORIGINS

_CROWDWORKS_HREF = re.compile(r"https://crowdworks\.jp/public/jobs/[0-9]+\Z")
_CROWDWORKS_TEXT_BYTES = 131_072
_CROWDWORKS_CONTEXT_BYTES = 16_000
_CROWDWORKS_TOTAL_BYTES = 524_288


class BrokeredInspection:
    """``BrokeredPlaywrightRuntime`` に足す mixin。"""

    def _site_command(self, args):
        if args == ("crowdworks-inspect",):
            return self._crowdworks_inspect()
        return None

    def _crowdworks_inspect(self):
        page = self._selected_page()
        origin = self._origin(page.url)
        if origin not in _CROWDWORKS_ORIGINS:
            return self._failure("CROWDWORKS_SCOPE_UNSUPPORTED")
        main = page.locator("main")
        main_count = main.count()
        if main_count > 1:
            return self._failure("CROWDWORKS_SCOPE_UNSUPPORTED")
        text_locator = main if main_count == 1 else page.locator("body")
        text = text_locator.inner_text(timeout=5000).strip()
        try:
            text_bytes = len(text.encode("utf-8"))
        except UnicodeError:
            return self._failure("CROWDWORKS_SCOPE_UNSUPPORTED")
        if text_bytes > _CROWDWORKS_TEXT_BYTES:
            return self._failure("CROWDWORKS_SCOPE_OVERFLOW")
        # One atomic read of every anchor: a page that re-renders between count() and
        # nth() would otherwise make a vanished anchor wait out Playwright's 30 s timeout.
        scan = page.locator("a[href]").evaluate_all("""elements => {
          const selector = 'tr,[role="row"],li,[role="listitem"],article';
          const jobPath = /^https:[/][/]crowdworks[.]jp[/]public[/]jobs[/][0-9]+$/;
          const rows = [];
          for (const element of elements) {
            const raw = element.getAttribute('href');
            if (typeof raw !== 'string') continue;
            let resolved;
            try {
              const url = new URL(raw, location.href);
              resolved = url.protocol + '//' + url.host + url.pathname;
            } catch (error) { continue; }
            if (!jobPath.test(resolved)) continue;
            const normalizeText = value => (typeof value === 'string' ? value.replace(/\\s+/g, ' ').trim() : '');
            const label = normalizeText(element.textContent);
            let context = label;
            try {
              let node = element;
              context = null;
              for (let depth = 0; node && depth < 8; depth += 1, node = node.parentElement) {
                if (node.matches(selector)) { context = normalizeText(node.textContent); break; }
              }
              if (context === null) {
                context = normalizeText(element.parentElement?.textContent || element.textContent);
              }
            } catch (error) { context = label; }
            rows.push({href: raw, label, context});
          }
          return {count: elements.length, rows};
        }""")
        if not isinstance(scan, dict) or not isinstance(scan.get("rows"), list) or type(scan.get("count")) is not int:
            return self._failure("CROWDWORKS_SCOPE_UNSUPPORTED")
        if scan["count"] > 4096:
            return self._failure("CROWDWORKS_SCOPE_OVERFLOW")
        candidates = {}
        total_bytes = text_bytes
        for row in scan["rows"]:
            if not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in ("href", "label", "context")):
                continue
            try:
                href = urljoin(page.url, row["href"])
                parsed = urlsplit(href)
                href = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
            except ValueError:
                continue
            if not _CROWDWORKS_HREF.fullmatch(href):
                continue
            label = row["label"].strip()
            if len(label.encode("utf-8")) > 4096:
                return self._failure("CROWDWORKS_SCOPE_OVERFLOW")
            context = row["context"].strip()
            if len(context.encode("utf-8")) > _CROWDWORKS_CONTEXT_BYTES:
                return self._failure("CROWDWORKS_SCOPE_OVERFLOW")
            total_bytes += len(href.encode("utf-8")) + len(label.encode("utf-8")) + len(context.encode("utf-8"))
            if total_bytes > _CROWDWORKS_TOTAL_BYTES:
                return self._failure("CROWDWORKS_SCOPE_OVERFLOW")
            key = f"cw_{len(candidates)}"
            candidates[key] = {"href": href, "label": label, "context": context}
            if len(candidates) > 200:
                return self._failure("CROWDWORKS_SCOPE_OVERFLOW")
        projection = {
            "origin": origin,
            "candidates": candidates,
            "text": text,
            "coverage": {
                "complete": True, "frame_scope": "main", "shadow_scope": "none",
                "candidate_count": len(candidates), "truncated": False, "unscanned": False,
            },
        }
        if len(json.dumps(projection, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > 786_432:
            return self._failure("CROWDWORKS_SCOPE_OVERFLOW")
        return self._success(projection)


class AdapterInspection:
    """``AgentBrowserBridge`` に足す mixin。"""

    def _site_command(self, command, target):
        if command == "crowdworks_inspect":
            return self._crowdworks_inspect(target)
        return None

    def _crowdworks_inspect(self, target):
        # The helper owns this fixed, read-only projection. cw_N identifiers
        # are observations, never strict refs or authority for later actions.
        self._invalidate()
        before = self._assert_bound(target)
        if not isinstance(before.get("origin"), str) or before["origin"] not in _CROWDWORKS_ORIGINS:
            raise EdgeBridgeError("crowdworks_selected_target_required")
        data = self._read(("crowdworks-inspect",), private=True)
        after = self._assert_bound(target)
        try:
            result = _crowdworks_projection(data)
            if result["origin"] != before.get("origin") or result["origin"] != after.get("origin"):
                raise ValueError
        except (ValueError, TypeError, UnicodeError, OverflowError, RecursionError):
            self._fault()
            raise EdgeBridgeError("crowdworks_inspection_invalid") from None
        return result


def _crowdworks_projection(data):
    """Validate the complete v1 safe projection, without truncating any field."""
    if (set(data) != {"origin", "candidates", "text", "coverage"}
            or data.get("origin") not in _CROWDWORKS_ORIGINS
            or not isinstance(data.get("candidates"), dict)
            or not isinstance(data.get("text"), str)
            or not isinstance(data.get("coverage"), dict)):
        raise ValueError
    candidates, coverage = data["candidates"], data["coverage"]
    count = len(candidates)
    if (count > 200 or set(candidates) != {f"cw_{index}" for index in range(count)}
            or set(coverage) != {"complete", "frame_scope", "shadow_scope", "candidate_count", "truncated", "unscanned"}
            or coverage.get("complete") is not True or coverage.get("truncated") is not False
            or coverage.get("unscanned") is not False or coverage.get("frame_scope") != "main"
            or coverage.get("shadow_scope") != "none"
            or type(coverage.get("candidate_count")) is not int or coverage["candidate_count"] != count):
        raise ValueError
    total = len(data["text"].encode("utf-8"))
    if total > 131072:
        raise ValueError
    for candidate in candidates.values():
        if (not isinstance(candidate, dict) or set(candidate) != {"href", "label", "context"}
                or any(not isinstance(candidate.get(key), str) for key in ("href", "label", "context"))
                or not _CROWDWORKS_HREF.fullmatch(candidate["href"])):
            raise ValueError
        label_bytes, context_bytes = len(candidate["label"].encode("utf-8")), len(candidate["context"].encode("utf-8"))
        if label_bytes > 4096 or context_bytes > 16000:
            raise ValueError
        total += len(candidate["href"].encode("utf-8")) + label_bytes + context_bytes
    if (total > 524288 or len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > 786432):
        raise ValueError
    return deepcopy(data)

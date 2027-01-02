"""HTML extractors used by the common acquisition contract.

Both extractors only parse HTML that the guarded HTTP gateway already fetched
and the sanitizer already cleaned; neither performs network access.  Scrapling
is used as a parsing library (``scrapling.Selector``) — its network fetchers,
browsers, spiders and MCP server are intentionally not imported here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from .models import AcquireOptions, AcquisitionError, FailureReason

SCRAPLING_REQUIREMENT = "scrapling==0.5.1"
_MAIN_SELECTORS = ("article, main, [role=main], #content, #main, #main-content, .content, "
                   ".post-content, .entry-content, .article-body, .article-content, .markdown-body")
_BOILERPLATE_TAGS = ("nav", "footer", "aside", "form", "button", "menu", "select", "dialog")
_META_KEYS = {"description", "keywords", "author", "robots", "og:title", "og:description",
              "og:type", "og:url", "og:image", "og:site_name", "og:locale",
              # edition:personal begin sns
              "twitter:title", "twitter:description", "twitter:image",
              # edition:personal end sns
              "article:published_time",
              "article:modified_time", "article:author", "citation_title", "citation_doi",
              "citation_pdf_url"}
_NOISE_TAGS = ("script", "style", "noscript", "svg", "template")


@dataclass
class Extraction:
    title: str = ""
    text: str = ""
    markdown: str = ""
    html: str = ""
    links: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    extracted: dict[str, list[str]] = field(default_factory=dict)
    link_text_chars: int = 0
    notes: dict[str, Any] = field(default_factory=dict)


def _collapse(text: str) -> str:
    text = re.sub(r"[ \t\r\f\v]+\n", "\n", text or "")
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def strip_boilerplate(html: str) -> str:
    """Drop navigation/footer/aside/forms; keep headers inside article/main."""
    soup = BeautifulSoup(html or "", "html.parser")
    for node in list(soup.find_all(_BOILERPLATE_TAGS)):
        if node.parent is not None:
            node.decompose()
    for node in list(soup.find_all("header")):
        if node.parent is not None and node.find_parent(["article", "main"]) is None:
            node.decompose()
    return str(soup)


def html_to_markdown(html: str) -> tuple[str, str]:
    """Return (markdown, converter); reuses markdownify when installed."""
    try:
        from markdownify import markdownify
    except ImportError:
        return "", "unavailable"
    return _collapse(markdownify(html or "", heading_style="ATX", strip=list(_NOISE_TAGS))), "markdownify"


def _http_links(values, base_url: str) -> list[str]:
    seen: list[str] = []
    for raw in values:
        if not raw:
            continue
        absolute = urljoin(base_url, str(raw).strip())
        parts = urlsplit(absolute)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            continue
        absolute = parts._replace(fragment="").geturl()
        if absolute not in seen:
            seen.append(absolute)
    return seen


def truncate_extraction(extraction: Extraction, max_chars: int | None) -> Extraction:
    if max_chars is None or max_chars <= 0:
        return extraction
    fields = {}
    for name in ("text", "markdown"):
        value = getattr(extraction, name)
        if len(value) > max_chars:
            fields[name] = value[:max_chars]
    if not fields:
        return extraction
    return replace(extraction, **fields, notes={**extraction.notes, "truncated": list(fields)})


def http_extract(html: str, url: str, options: AcquireOptions | None = None) -> Extraction:
    """Existing-style BeautifulSoup extractor (lightweight fallback)."""
    options = options or AcquireOptions()
    full = BeautifulSoup(html or "", "html.parser")
    metadata: dict[str, Any] = {}
    for meta in full.find_all("meta"):
        key = (meta.get("property") or meta.get("name") or "").strip().lower()
        if key in _META_KEYS and meta.get("content"):
            metadata.setdefault(key, str(meta.get("content")).strip())
    canonical = full.find("link", rel=lambda v: v and "canonical" in v)
    if canonical is not None and canonical.get("href"):
        metadata["canonical"] = urljoin(url, canonical["href"])
    html_tag = full.find("html")
    if html_tag is not None and html_tag.get("lang"):
        metadata["lang"] = str(html_tag.get("lang"))
    title = full.title.get_text(" ", strip=True) if full.title else metadata.get("og:title", "")
    links = _http_links((a.get("href") for a in full.find_all("a", href=True)), url)
    soup = BeautifulSoup(strip_boilerplate(html) if options.main_content_only else (html or ""), "html.parser")
    for tag in soup(list(_NOISE_TAGS)):
        tag.decompose()
    main = (soup.find("article") or soup.find("main") or soup.body or soup) if options.main_content_only else (soup.body or soup)
    text = _collapse(main.get_text("\n", strip=True))
    main_html = str(main)
    markdown, converter = html_to_markdown(main_html)
    extracted: dict[str, list[str]] = {}
    for name, selector in (options.css or {}).items():
        try:
            extracted[name] = [node.get_text(" ", strip=True) for node in full.select(selector)]
        except Exception as exc:  # soupsieve raises on unsupported selectors
            raise AcquisitionError(FailureReason.PARSE_ERROR, f"css selector {name!r}: {exc}") from exc
    link_chars = sum(len(a.get_text(" ", strip=True)) for a in main.find_all("a"))
    return truncate_extraction(Extraction(title=title, text=text, markdown=markdown, html=main_html, links=links,
                                metadata=metadata, extracted=extracted, link_text_chars=link_chars,
                                notes={"markdown_converter": converter}), options.max_chars)


def scrapling_version() -> str:
    try:
        return version("scrapling")
    except PackageNotFoundError:
        return ""


class ScraplingExtractor:
    """Scrapling ``Selector`` based extraction with adaptive element relocation."""

    def __init__(self, *, adaptive_storage_path: str | Path | None = None):
        self.adaptive_storage_path = Path(adaptive_storage_path) if adaptive_storage_path else None

    @staticmethod
    def _selector_class():
        try:
            from scrapling.parser import Selector
        except ImportError as exc:
            raise AcquisitionError(
                FailureReason.BACKEND_UNAVAILABLE,
                f"could not import scrapling.parser; install or repair {SCRAPLING_REQUIREMENT!r} (base package only)",
            ) from exc
        return Selector

    @staticmethod
    def _text(node) -> str:
        return _collapse(str(node.get_all_text(separator="\n", strip=True, ignore_tags=_NOISE_TAGS)))

    def extract(self, html: str, url: str, options: AcquireOptions | None = None, *,
                allow_adaptive: bool = True) -> Extraction:
        options = options or AcquireOptions()
        Selector = self._selector_class()
        notes: dict[str, Any] = {}
        try:
            page = Selector(content=html or "<html></html>", url=url)
            metadata: dict[str, Any] = {}
            for meta in page.css("meta"):
                attrs = meta.attrib
                key = str(attrs.get("property") or attrs.get("name") or "").strip().lower()
                if key in _META_KEYS and attrs.get("content"):
                    metadata.setdefault(key, str(attrs.get("content")).strip())
            canonical = page.css('link[rel="canonical"]::attr(href)').get()
            if canonical:
                metadata["canonical"] = page.urljoin(str(canonical))
            lang = page.css("html::attr(lang)").get()
            if lang:
                metadata["lang"] = str(lang)
            title = str(page.css("title::text").get() or metadata.get("og:title", "")).strip()
            links = _http_links(page.css("a[href]::attr(href)").getall(), url)

            content_page = (Selector(content=strip_boilerplate(html), url=url)
                            if options.main_content_only else page)
            body = content_page.css("body").first or content_page
            main = body
            if options.main_content_only:
                body_chars = len(self._text(body))
                best, best_chars = None, 0
                for candidate in content_page.css(_MAIN_SELECTORS):
                    chars = len(self._text(candidate))
                    if chars > best_chars:
                        best, best_chars = candidate, chars
                if best is not None and best_chars >= max(80, 0.25 * body_chars):
                    main = best
                    notes["main_selector"] = str(best.tag)
            text = self._text(main)
            main_html = str(main.html_content)
            markdown, converter = html_to_markdown(main_html)
            notes["markdown_converter"] = converter
            link_chars = sum(len(self._text(a)) for a in main.css("a"))
            extracted = self._css(Selector, html, url, options, notes, allow_adaptive)
        except AcquisitionError:
            raise
        except Exception as exc:
            raise AcquisitionError(FailureReason.PARSE_ERROR, f"scrapling: {type(exc).__name__}: {exc}") from exc
        return truncate_extraction(Extraction(title=title, text=text, markdown=markdown, html=main_html, links=links,
                                    metadata=metadata, extracted=extracted, link_text_chars=link_chars,
                                    notes=notes), options.max_chars)

    def _values(self, nodes, selector: str) -> list[str]:
        if "::" in selector:
            return [str(v).strip() for v in nodes.getall() if str(v).strip()]
        return [value for value in (self._text(node) for node in nodes) if value]

    def _css(self, Selector, html, url, options: AcquireOptions, notes, allow_adaptive) -> dict[str, list[str]]:
        if not options.css and not options.similar:
            return {}
        adaptive = bool(options.adaptive_id and self.adaptive_storage_path and allow_adaptive)
        if options.adaptive_id and not adaptive:
            notes["adaptive"] = "disabled" if not allow_adaptive else "no_storage"
        if adaptive:
            self.adaptive_storage_path.parent.mkdir(parents=True, exist_ok=True)
            page = Selector(content=html, url=url, adaptive=True,
                            storage_args={"storage_file": str(self.adaptive_storage_path), "url": url})
        else:
            page = Selector(content=html, url=url)
        extracted: dict[str, list[str]] = {}
        relocated: list[str] = []
        for name, selector in (options.css or {}).items():
            identifier = f"{options.adaptive_id}:{name}" if adaptive else ""
            if adaptive:
                nodes = page.css(selector, identifier=identifier, auto_save=True)
                if not nodes:
                    # Structure changed: relocate from the stored element signature.
                    nodes = page.css(selector, identifier=identifier, adaptive=True)
                    if nodes:
                        relocated.append(name)
            else:
                nodes = page.css(selector)
            extracted[name] = self._values(nodes, selector)
        for name, selector in (options.similar or {}).items():
            first = page.css(selector).first
            if first is None:
                extracted[name] = []
                continue
            extracted[name] = [self._text(first)] + [
                value for value in (self._text(node) for node in first.find_similar()) if value]
        if relocated:
            notes["adaptive_relocated"] = relocated
        return extracted

"""Zero-dependency detail-page main text & attachment extractor (pure Python stdlib)."""

from __future__ import annotations

import re
import urllib.parse
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

ATTACHMENT_EXTENSIONS: tuple[str, ...] = (
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".csv",
    ".ppt",
    ".pptx",
    ".wps",
    ".ofd",
    ".zip",
    ".rar",
    ".7z",
    ".tar",
    ".gz",
)

_SKIP_TAGS = frozenset(
    {"script", "style", "noscript", "svg", "nav", "header", "footer", "aside", "form", "iframe"}
)
_BLOCK_TAGS = frozenset(
    {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "br", "section", "article"}
)
_CONTENT_HINT_RE = re.compile(
    r"(?:article|content|detail|main[-_]?body|post[-_]?body|markdown|ucap|trs_editor|entry-content)",
    re.IGNORECASE,
)
_NOISE_HINT_RE = re.compile(
    r"(?:nav|menu|footer|header|sidebar|breadcrumb|comment|share|copyright|related|toolbar)",
    re.IGNORECASE,
)
_WHITESPACE_RE = re.compile(r"[ \t\u3000]+")
_MULTI_NL_RE = re.compile(r"\n{3,}")
_SAFE_FILENAME_RE = re.compile(r"[^\w\u4e00-\u9fff.\-()（）《》【】 ]+")


def _detect_attachment_ext(url: str, download_attr: str | None = None) -> str | None:
    """Return lowercase extension (without dot) if URL or download attr points to a file."""
    path = urllib.parse.urlsplit(url).path.lower()
    for ext in ATTACHMENT_EXTENSIONS:
        if path.endswith(ext):
            return ext.lstrip(".")
    if download_attr is not None:
        dl_clean = download_attr.strip().lower()
        for ext in ATTACHMENT_EXTENSIONS:
            if dl_clean.endswith(ext):
                return ext.lstrip(".")
    return None


class _DetailHtmlParser(HTMLParser):
    """Single-pass stdlib parser collecting main article text and downloadable attachment links."""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self._skip_depth = 0
        self._content_depth = 0
        self._in_title = False
        self.page_title_parts: list[str] = []

        self._all_text: list[str] = []
        self._focused_text: list[str] = []

        self._cur_anchor: dict[str, str | None] | None = None
        self._cur_anchor_text: list[str] = []
        self.raw_links: list[tuple[str, str, str | None, str | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if t == "title":
            self._in_title = True

        if self._skip_depth > 0:
            self._skip_depth += 1
            return

        ident = f"{attr_map.get('id', '')} {attr_map.get('class', '')} {attr_map.get('role', '')}"
        if t in _SKIP_TAGS or (
            t in ("div", "section", "ul")
            and _NOISE_HINT_RE.search(ident)
            and not _CONTENT_HINT_RE.search(ident)
        ):
            self._skip_depth = 1
            return

        if self._content_depth > 0:
            self._content_depth += 1
        elif t in ("article", "main") or _CONTENT_HINT_RE.search(ident):
            self._content_depth = 1

        if t in _BLOCK_TAGS:
            self._all_text.append("\n")
            if self._content_depth > 0:
                self._focused_text.append("\n")

        if t == "a":
            href = (
                attr_map.get("href") or attr_map.get("data-href") or attr_map.get("data-file") or ""
            ).strip()
            if href and not href.lower().startswith(("javascript:", "mailto:", "tel:", "#")):
                dl_val = attr_map.get("download") if "download" in attr_map else None
                title_val = attr_map.get("title") or None
                self._cur_anchor = {"href": href, "download": dl_val, "title": title_val}
                self._cur_anchor_text = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = False

        if self._skip_depth > 0:
            self._skip_depth -= 1
            return

        if t == "a" and self._cur_anchor is not None:
            href = str(self._cur_anchor["href"] or "")
            label = " ".join("".join(self._cur_anchor_text).split()).strip()
            self.raw_links.append(
                (href, label, self._cur_anchor.get("download"), self._cur_anchor.get("title"))
            )
            self._cur_anchor = None
            self._cur_anchor_text = []

        if t in _BLOCK_TAGS:
            self._all_text.append("\n")
            if self._content_depth > 0:
                self._focused_text.append("\n")

        if self._content_depth > 0:
            self._content_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.page_title_parts.append(data)
        if self._skip_depth > 0:
            return
        if self._cur_anchor is not None:
            self._cur_anchor_text.append(data)
        self._all_text.append(data)
        if self._content_depth > 0:
            self._focused_text.append(data)


def _normalize_body_text(chunks: list[str], max_chars: int) -> str:
    raw = "".join(chunks)
    lines = [_WHITESPACE_RE.sub(" ", ln).strip() for ln in raw.splitlines()]
    cleaned = "\n".join(ln for ln in lines if ln)
    cleaned = _MULTI_NL_RE.sub("\n\n", cleaned).strip()
    if max_chars > 0 and len(cleaned) > max_chars:
        return cleaned[:max_chars].rstrip() + "..."
    return cleaned


def extract_detail_content(
    raw_html: str,
    page_url: str,
    *,
    max_chars: int = 1500,
) -> dict[str, Any]:
    """Extract clean article body text and deduplicated attachment list from a detail HTML page."""
    parser = _DetailHtmlParser(page_url)
    parser.feed(raw_html)
    parser.close()

    focused = _normalize_body_text(parser._focused_text, max_chars=max_chars)
    fallback = _normalize_body_text(parser._all_text, max_chars=max_chars)
    body_text = focused if len(focused) >= 60 else fallback

    attachments: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for href, label, dl_attr, title_attr in parser.raw_links:
        resolved = urllib.parse.urljoin(page_url, href)
        ext = _detect_attachment_ext(resolved, dl_attr)
        if ext is None or resolved in seen_urls:
            continue
        seen_urls.add(resolved)

        url_filename = urllib.parse.unquote(Path(urllib.parse.urlsplit(resolved).path).name)
        chosen_name = label or (dl_attr or "").strip() or (title_attr or "").strip() or url_filename
        attachments.append(
            {
                "name": chosen_name,
                "url": resolved,
                "ext": ext,
            }
        )

    page_title = " ".join("".join(parser.page_title_parts).split()).strip()
    return {
        "page_title": page_title,
        "detail_text": body_text,
        "attachments": attachments,
    }


def sanitize_attachment_filename(name: str, ext: str, index: int) -> str:
    """Build a traversal-safe local filename preserving readable Chinese/English characters."""
    cleaned = _SAFE_FILENAME_RE.sub("_", name.strip()).strip(" ._")
    if not cleaned:
        cleaned = f"attachment_{index}"
    suffix = f".{ext.lower().lstrip('.')}"
    if not cleaned.lower().endswith(suffix):
        cleaned = f"{cleaned}{suffix}"
    if len(cleaned) > 140:
        cleaned = cleaned[: 140 - len(suffix)] + suffix
    return f"{index:02d}_{cleaned}"

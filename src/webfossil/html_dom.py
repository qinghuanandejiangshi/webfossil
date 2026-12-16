"""Deterministic HTML DOM table & repeating-card normalizer (stdlib html.parser only).

Hardened against real-world wild HTML:
- Nested layout `<table>` wrappers (e.g. Hacker News `#hnmain` wrapping `.itemlist`)
- Split multi-row records (`<tr class="athing">` + companion `<tr class="subtext">` rows)
- Deep modern utility-class cards (e.g. GitHub Trending `<article class="Box-row">` & Tailwind CSS)
- Dynamic per-row element IDs (`id="score_50882876"`) stripped so field keys stay stable across rows
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)
_IGNORE_SUBTREE_TAGS = frozenset({"script", "style", "noscript", "svg", "template", "head"})
_CONTAINER_TAGS = frozenset({"ul", "ol", "tbody", "div", "section", "main", "dl"})
_ITEM_CANDIDATE_TAGS = frozenset({"li", "tr", "article", "div", "section", "dd", "a"})
_BLOCK_TAGS = frozenset(
    {"div", "li", "ul", "ol", "table", "tr", "section", "article", "p", "h1", "h2", "h3", "h4"}
)
_SLUG_CLEAN_RE = re.compile(r"[^a-zA-Z0-9]+")
_DYNAMIC_ID_RE = re.compile(r"\d{3,}")
_PURE_WORD_SEG_RE = re.compile(r"^[a-zA-Z][a-zA-Z_\-]{2,20}$")
_NUMERIC_LIKE_TEXT_RE = re.compile(r"^[\d,\.\s]+[kKmMbB]?$")

# Common atomic layout utility classes (Tailwind / Primer / Bootstrap) ignored when naming fields
_UTILITY_CLASS_PATTERNS = re.compile(
    r"^(?:flex|d-flex|d-none|d-inline|d-block|grid|hidden|block|inline|relative|absolute|"
    r"items-|justify-|content-|self-|p[xytblr]?-\d|m[xytblr]?-\d|tmp-|gap-\d|space-[xy]-\d|"
    r"w-\d|h-\d|min-|max-|text-(?:xs|sm|base|lg|xl|\d|center|left|right|muted)|"
    r"font-(?:normal|medium|semibold|bold)|leading-|tracking-|rounded|border|shadow|bg-|color-fg-|"
    r"col-\d|lh-|v-align-|float-|clearfix|overflow-|cursor-|select-|transition|anim-)",
    re.IGNORECASE,
)


def _slugify(raw: str) -> str:
    cleaned = _SLUG_CLEAN_RE.sub("_", raw.strip()).strip("_").lower()
    if cleaned and cleaned[0].isdigit():
        cleaned = f"c_{cleaned}"
    return cleaned[:32]


@dataclass(slots=True)
class _DomNode:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[_DomNode] = field(default_factory=list)
    flow: list[_DomNode | str] = field(default_factory=list)
    text_parts: list[str] = field(default_factory=list)

    def full_text(self) -> str:
        pieces: list[str] = []
        self._collect_text(pieces)
        raw = " ".join(p for p in pieces if p)
        return re.sub(r"\s+", " ", raw).strip()

    def _collect_text(self, out: list[str]) -> None:
        if self.flow:
            for item in self.flow:
                if isinstance(item, str):
                    s = item.strip()
                    if s:
                        out.append(s)
                else:
                    item._collect_text(out)
            return
        for t in self.text_parts:
            s = t.strip()
            if s:
                out.append(s)
        for ch in self.children:
            ch._collect_text(out)

    def semantic_classes(self) -> list[str]:
        cls_raw = self.attrs.get("class", "").strip()
        if not cls_raw:
            return []
        meaningful: list[str] = []
        for token in cls_raw.split():
            if _UTILITY_CLASS_PATTERNS.match(token):
                continue
            slug = _slugify(token)
            if slug and slug not in meaningful:
                meaningful.append(slug)
        if not meaningful:
            first = _slugify(cls_raw.split()[0])
            return [first] if first else []
        return meaningful

    def primary_class_slug(self) -> str:
        classes = self.semantic_classes()
        if not classes:
            return ""
        # Combine up to 2 semantic classes (e.g. `cell item` -> `cell_item`) to separate items
        joined = "_".join(classes[:2])
        return joined[:28]

    def cluster_signature(self) -> tuple[str, str]:
        """Signature for grouping repeating sibling elements without layout/utility collisions."""
        sem_cls = self.semantic_classes()
        if sem_cls and not _UTILITY_CLASS_PATTERNS.match(sem_cls[0]):
            return (self.tag, "_".join(sem_cls[:2]))
        child_tags = ",".join(ch.tag for ch in self.children[:5])
        return (self.tag, f"{sem_cls[0] if sem_cls else ''}:{child_tags}")

    def semantic_key(self, fallback: str, *, inside_record: bool = False) -> str:
        data_key = _slugify(
            self.attrs.get("itemprop", "")
            or self.attrs.get("data-field", "")
            or self.attrs.get("data-testid", "")
        )
        if data_key:
            return data_key

        # Inside repeating records, avoid per-row numeric IDs like id="score_50882876"
        raw_id = self.attrs.get("id", "").strip()
        if raw_id and (not inside_record or not _DYNAMIC_ID_RE.search(raw_id)):
            el_id = _slugify(raw_id)
            if el_id:
                return el_id

        cls = self.primary_class_slug()
        if cls:
            return f"{self.tag}_{cls}" if len(cls) <= 20 else cls[:24]
        return fallback


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _DomNode(tag="document")
        self._stack: list[_DomNode] = [self.root]
        self._ignored_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if self._ignored_depth > 0 or t in _IGNORE_SUBTREE_TAGS:
            if t not in _VOID_TAGS:
                self._ignored_depth += 1
            return

        if t in ("tr", "li") and self._stack[-1].tag == t:
            self._stack.pop()
        elif t in ("td", "th") and self._stack[-1].tag in ("td", "th"):
            self._stack.pop()

        attr_map = {k.lower(): (v or "") for k, v in attrs if k}
        node = _DomNode(tag=t, attrs=attr_map)
        self._stack[-1].children.append(node)
        self._stack[-1].flow.append(node)
        if t not in _VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if self._ignored_depth > 0 or t in _IGNORE_SUBTREE_TAGS:
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs if k}
        node = _DomNode(tag=t, attrs=attr_map)
        self._stack[-1].children.append(node)
        self._stack[-1].flow.append(node)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._ignored_depth > 0:
            if t not in _VOID_TAGS:
                self._ignored_depth -= 1
            return
        if t in _VOID_TAGS:
            return
        for idx in range(len(self._stack) - 1, 0, -1):
            if self._stack[idx].tag == t:
                del self._stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if self._ignored_depth > 0:
            return
        if data and data.strip():
            self._stack[-1].text_parts.append(data)
            self._stack[-1].flow.append(data)


def _infer_generic_link_key(href: str, txt: str, fallback_key: str) -> str:
    """Derive a site-agnostic semantic key from any RESTful URL or query path."""
    split = urllib.parse.urlsplit(href)
    segments = [s for s in split.path.strip("/").split("/") if s]

    # Case 1: Query-driven endpoint like `user?id=alice` or `/profile?author=bob`
    if split.query and len(segments) == 1 and _PURE_WORD_SEG_RE.fullmatch(segments[0]):
        return f"a_{_slugify(segments[0])}"

    # Case 2: Numeric/metric link text pointing to a REST sub-resource (`/.../stargazers`)
    if len(segments) >= 2 and _PURE_WORD_SEG_RE.fullmatch(segments[-1]):
        if _NUMERIC_LIKE_TEXT_RE.fullmatch(txt.strip()):
            return f"a_{_slugify(segments[-1])}"

    # Case 3: Collection/entity route like `/users/alice`, `/authors/bob`, `/tags/python`
    if (
        len(segments) == 2
        and _PURE_WORD_SEG_RE.fullmatch(segments[0])
        and segments[0].lower() not in ("articles", "posts", "blog", "news", "p", "wiki")
        and len(txt.strip()) <= 32
    ):
        return f"a_{_slugify(segments[0])}"

    return fallback_key


def _first_href(node: _DomNode) -> str | None:
    if node.tag == "a" and node.attrs.get("href"):
        return node.attrs["href"].strip()
    for ch in node.children:
        found = _first_href(ch)
        if found:
            return found
    return None


def _extract_card_fields(items: list[_DomNode]) -> dict[str, Any]:
    """Extract named scalar & link fields from one or more grouped DOM nodes forming a record."""
    fields: dict[str, Any] = {}
    leaf_counter = 0

    for item in items:
        for attr_k, attr_v in item.attrs.items():
            if (attr_k == "id" or attr_k.startswith("data-")) and attr_v.strip():
                if attr_k == "id":
                    fields.setdefault("row_id", attr_v.strip())
                elif not attr_k.startswith("data-hydro") and len(attr_v) <= 120:
                    clean_k = _slugify(attr_k[5:])
                    if clean_k:
                        fields.setdefault(f"data_{clean_k}", attr_v.strip())

    def _walk_card(node: _DomNode, roots: set[int], depth: int) -> None:
        nonlocal leaf_counter
        if depth > 9:
            return

        has_block_children = any(ch.tag in _BLOCK_TAGS for ch in node.children)
        is_heading_or_link = node.tag in ("a", "h1", "h2", "h3", "h4", "time")
        is_leaf_inline = (not node.children) or (
            not has_block_children
            and len(node.children) <= 3
            and node.tag in ("a", "h1", "h2", "h3", "h4", "p", "span", "strong", "em", "time")
        )

        if id(node) not in roots and is_leaf_inline:
            txt = node.full_text()
            base_key = node.semantic_key(f"{node.tag}_{leaf_counter}", inside_record=True)
            href = _first_href(node)
            if href and base_key.startswith(("a_", "link")):
                base_key = _infer_generic_link_key(href, txt, base_key)

            key = base_key
            if txt:
                if key in fields:
                    key = f"{key}_{leaf_counter}"
                fields[key] = txt
                leaf_counter += 1
            if node.tag == "time" and node.attrs.get("datetime"):
                fields.setdefault(f"{key}_datetime", node.attrs["datetime"].strip())
            if href and (is_heading_or_link or len(node.children) <= 3):
                href_key = f"{key}_href"
                fields.setdefault(href_key, href)
            return

        if node.text_parts:
            direct_txt = " ".join(t.strip() for t in node.text_parts if t.strip()).strip()
            if direct_txt and len(direct_txt) > 1:
                key = node.semantic_key(f"text_{leaf_counter}", inside_record=True)
                if key in fields:
                    key = f"{key}_{leaf_counter}"
                fields[key] = direct_txt
                leaf_counter += 1

        for ch in node.children:
            _walk_card(ch, roots, depth + 1)

    root_ids = {id(it) for it in items}
    for it in items:
        _walk_card(it, root_ids, 0)
    return fields


def _collect_own_rows(n: _DomNode, bucket: list[_DomNode]) -> None:
    if n.tag == "tr":
        bucket.append(n)
        return
    for ch in n.children:
        if ch.tag != "table":
            _collect_own_rows(ch, bucket)


def _extract_tables(root: _DomNode) -> dict[str, list[dict[str, Any]]]:
    tables: dict[str, list[dict[str, Any]]] = {}
    table_nodes: list[_DomNode] = []

    def _find_all_tables(n: _DomNode) -> None:
        if n.tag == "table":
            table_nodes.append(n)
        # Continue recursing so nested data tables inside outer layout tables are discovered!
        for ch in n.children:
            _find_all_tables(ch)

    _find_all_tables(root)

    for t_idx, tbl in enumerate(table_nodes):
        rows: list[_DomNode] = []
        _collect_own_rows(tbl, rows)
        if len(rows) < 2:
            continue

        # Detect split multi-row tables (e.g. Hacker News: <tr class="athing"> + companion <tr>)
        anchor_classes: dict[str, int] = {}
        for r in rows:
            cls = r.primary_class_slug()
            if cls and cls != "spacer":
                anchor_classes[cls] = anchor_classes.get(cls, 0) + 1

        dominant_anchor = next(
            (cls for cls, cnt in anchor_classes.items() if cnt >= 2 and cnt <= len(rows) // 2),
            None,
        )
        if dominant_anchor is not None:
            grouped_records: list[dict[str, Any]] = []
            cur_group: list[_DomNode] = []
            for r in rows:
                r_cls = r.primary_class_slug()
                if r_cls == dominant_anchor:
                    if cur_group:
                        rec = _extract_card_fields(cur_group)
                        if len(rec) >= 2:
                            grouped_records.append(rec)
                    cur_group = [r]
                elif cur_group and r_cls != "spacer" and r.full_text():
                    cur_group.append(r)
            if cur_group:
                rec = _extract_card_fields(cur_group)
                if len(rec) >= 2:
                    grouped_records.append(rec)
            if len(grouped_records) >= 2:
                tbl_key = tbl.semantic_key(dominant_anchor)
                if tbl_key in tables:
                    tbl_key = f"{tbl_key}_{t_idx}"
                tables[tbl_key] = grouped_records
                continue

        # Classic 1-row-per-record HTML table
        headers: list[str] = []
        data_start = 0
        first_cells = [c for c in rows[0].children if c.tag in ("th", "td")]
        if first_cells and all(c.tag == "th" for c in first_cells):
            for c_idx, cell in enumerate(first_cells):
                h_slug = _slugify(cell.full_text())
                headers.append(h_slug or f"col_{c_idx}")
            data_start = 1

        records: list[dict[str, Any]] = []
        for tr in rows[data_start:]:
            # Skip layout wrapper rows that merely hold a nested sub-table
            if any(grand.tag == "table" for c in tr.children for grand in ([c] + c.children)):
                continue
            cells = [c for c in tr.children if c.tag in ("td", "th")]
            if not cells:
                continue
            rec = {}
            non_empty = 0
            for c_idx, cell in enumerate(cells):
                col_key = headers[c_idx] if c_idx < len(headers) else f"col_{c_idx}"
                txt = cell.full_text()
                if txt:
                    non_empty += 1
                rec[col_key] = txt
                pos_key = f"col_{c_idx}"
                if pos_key not in rec:
                    rec[pos_key] = txt
                href = _first_href(cell)
                if href:
                    rec[f"{col_key}_href"] = href
            if non_empty > 0:
                records.append(rec)

        if len(records) >= 1 and (headers or len(records) >= 2):
            tbl_key = tbl.semantic_key(f"table_{t_idx}")
            if tbl_key in tables:
                tbl_key = f"{tbl_key}_{t_idx}"
            tables[tbl_key] = records

    return tables


def _extract_repeating_lists(root: _DomNode) -> dict[str, list[dict[str, Any]]]:
    lists: dict[str, list[dict[str, Any]]] = {}
    per_key_seq: dict[str, int] = {}
    anon_counter = 0

    def _visit(parent: _DomNode) -> None:
        nonlocal anon_counter
        if parent.tag == "table":
            for ch in parent.children:
                _visit(ch)
            return

        if parent.tag in _CONTAINER_TAGS or parent.tag == "body":
            groups: dict[tuple[str, str], list[_DomNode]] = {}
            for ch in parent.children:
                if ch.tag in _ITEM_CANDIDATE_TAGS and ch.tag != "tr":
                    sig = ch.cluster_signature()
                    groups.setdefault(sig, []).append(ch)

            for (child_tag, _), siblings in groups.items():
                if len(siblings) < 2:
                    continue
                records = [_extract_card_fields([sib]) for sib in siblings]
                valid_records = [r for r in records if len(r) >= 2]
                if len(valid_records) >= 2:
                    avg_fields = sum(len(r) for r in valid_records) / len(valid_records)
                    # Skip outer layout boxes that swallow dozens of child items into 100+ leaves
                    if len(valid_records) <= 4 and avg_fields > 65:
                        continue
                    sem_cls = siblings[0].primary_class_slug()
                    parent_id = _slugify(parent.attrs.get("id", ""))
                    if sem_cls and parent_id and not _DYNAMIC_ID_RE.search(parent_id):
                        base_name = f"{parent_id}_{sem_cls}"
                    elif sem_cls:
                        base_name = sem_cls
                    else:
                        anon_counter += 1
                        base_name = parent.semantic_key(f"{child_tag}_list_{anon_counter}")

                    key = _slugify(base_name) or f"list_{anon_counter}"
                    if key in lists:
                        seq = per_key_seq.get(key, 1) + 1
                        per_key_seq[key] = seq
                        key = f"{key}_{seq}"
                    lists[key] = valid_records

        for ch in parent.children:
            _visit(ch)

    _visit(root)
    return lists


def parse_html_dom_payload(html_body: str) -> dict[str, Any] | None:
    """Parse classic HTML tables and repeating card lists into a structured JSON tree."""
    if "<" not in html_body:
        return None

    builder = _TreeBuilder()
    try:
        builder.feed(html_body)
        builder.close()
    except Exception:
        return None

    tables = _extract_tables(builder.root)
    lists = _extract_repeating_lists(builder.root)
    if not tables and not lists:
        return None

    out: dict[str, Any] = {}
    if tables:
        out["tables"] = tables
    if lists:
        out["lists"] = lists
    return out

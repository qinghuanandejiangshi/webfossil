"""Universal payload unpacker & deterministic path engine (zero site-specific hardcoding).

Unpacks structured data across 9 universal Web protocols using Python stdlib only:
1. Standard JSON / GraphQL / XSSI-prefixed JSON
2. NDJSON / JSON Lines streaming APIs
3. Next.js Pages Router (`<script id="__NEXT_DATA__">`)
4. Next.js App Router React Server Components (`self.__next_f.push([...])` Flight streams)
5. Generic `<script type="application/json">` & Islands/Inertia (`data-page`, `data-props`)
6. Window global hydration (`window.__INITIAL_STATE__`, `__NUXT__`, `__APOLLO_STATE__`, etc.)
7. Schema.org `application/ld+json` (including `@graph` & `ItemList`)
8. XML / RSS 2.0 / Atom feeds
9. Pure HTML DOM tables & repeating cards (`html_dom.py`)
"""

from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
from typing import Any

from webfossil.html_dom import parse_html_dom_payload
from webfossil.models import CapturedExchange, PayloadSourceKind

_XSSI_PREFIXES = (")]}',\n", ")]}'", "for(;;);", "while(1);")

_NEXT_DATA_RE = re.compile(
    r"<script[^>]*\bid=[\"']__NEXT_DATA__[\"'][^>]*>(.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)
_JSON_LD_RE = re.compile(
    r"<script[^>]*\btype=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)
_GENERIC_JSON_SCRIPT_RE = re.compile(
    r"<script(?P<attrs>[^>]*)\btype=[\"']application/json[\"'][^>]*>(?P<body>.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)
_DATA_JSON_ATTR_RE = re.compile(
    r"\bdata-(?:page|props|initial-props|state|payload)=([\"'])(?P<val>\{.*?\})\1",
    re.IGNORECASE | re.DOTALL,
)
_NEXT_FLIGHT_RE = re.compile(
    r"self\.__next_f\.push\(\s*\[\s*\d+\s*,\s*(\"(?:\\.|[^\"\\])*\")\s*\]\s*\)",
    re.DOTALL,
)
_WINDOW_STATE_MARKERS = (
    "window.__INITIAL_STATE__",
    "window.__PRELOADED_STATE__",
    "window.__NUXT__",
    "window.__APP_INITIAL_STATE__",
    "window.__APOLLO_STATE__",
    "window.__RELAY_STORE__",
    "window.__DATA__",
)
_IGNORE_JSON_SCRIPT_TYPES = ("importmap", "speculationrules")
_REL_SEG_RE = re.compile(r"([^\.\[\]]+)(?:\[(\d+|\*)\])?")


def strip_xssi_prefix(raw: str) -> str:
    text = raw.lstrip()
    for prefix in _XSSI_PREFIXES:
        if text.startswith(prefix):
            return text[len(prefix) :].lstrip()
    return text


def extract_balanced_json(text: str, start_pos: int) -> str | None:
    """Extract a balanced {...} or [...] JSON substring starting at or after start_pos."""
    idx = start_pos
    n = len(text)
    while idx < n and text[idx] not in "{[":
        if text[idx] in ";\n<" and idx - start_pos > 32:
            return None
        idx += 1
    if idx >= n:
        return None

    opener = text[idx]
    closer = "}" if opener == "{" else "]"
    depth = 0
    in_str = False
    escape = False

    for pos in range(idx, n):
        ch = text[pos]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue

        if ch == '"':
            in_str = True
        elif ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                return text[idx : pos + 1]
    return None


def _try_parse_ndjson(cleaned: str) -> list[dict[str, Any]] | None:
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    if len(lines) < 2 or not all(ln.startswith("{") and ln.endswith("}") for ln in lines[:10]):
        return None
    items: list[dict[str, Any]] = []
    for ln in lines:
        try:
            obj = json.loads(ln)
            if isinstance(obj, dict):
                items.append(obj)
            else:
                return None
        except json.JSONDecodeError:
            return None
    return items if len(items) >= 2 else None


def _extract_rsc_flight_objects(html_body: str) -> list[Any]:
    """Reassemble Next.js App Router `self.__next_f.push` chunks and extract JSON arrays/dicts."""
    chunks: list[str] = []
    for m in _NEXT_FLIGHT_RE.finditer(html_body):
        try:
            decoded_chunk = json.loads(m.group(1))
            if isinstance(decoded_chunk, str):
                chunks.append(decoded_chunk)
        except json.JSONDecodeError:
            continue
    if not chunks:
        return []

    combined = "".join(chunks)
    extracted: list[Any] = []
    # RSC lines look like `12:["$","div",null,{"items":[{...},{...}]}]` or `8:{"data":[...]}`
    for line in combined.splitlines():
        colon = line.find(":")
        if colon == -1 or colon > 12:
            continue
        payload_part = line[colon + 1 :].lstrip()
        if not payload_part.startswith(("{", "[")):
            continue
        cand = extract_balanced_json(payload_part, 0)
        if not cand:
            continue
        try:
            parsed = json.loads(cand)
            if isinstance(parsed, (dict, list)):
                extracted.append(parsed)
        except json.JSONDecodeError:
            continue
    return extracted


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _xml_elem_to_dict(elem: ET.Element) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for ak, av in elem.attrib.items():
        clean_ak = _local_tag(ak)
        if av.strip():
            out[clean_ak] = av.strip()

    for child in elem:
        ctag = _local_tag(child.tag)
        # Atom <link href="..."/>
        if ctag == "link" and child.attrib.get("href") and not (child.text and child.text.strip()):
            rel = child.attrib.get("rel", "alternate")
            key = "link" if rel == "alternate" else f"link_{rel}"
            out.setdefault(key, child.attrib["href"].strip())
            continue

        grand = list(child)
        if not grand:
            txt = (child.text or "").strip()
            if txt:
                out[ctag] = txt
            elif child.attrib.get("href"):
                out[ctag] = child.attrib["href"].strip()
        else:
            nested = _xml_elem_to_dict(child)
            if nested:
                out[ctag] = nested
    return out


def _try_parse_xml_feed(body: str, mime_type: str) -> dict[str, Any] | None:
    stripped = body.lstrip()
    is_xml = (
        stripped.startswith("<?xml")
        or stripped.startswith("<rss")
        or stripped.startswith("<feed")
        or "xml" in mime_type.lower()
        or "rss" in mime_type.lower()
        or "atom" in mime_type.lower()
    )
    if not is_xml or stripped.lower().startswith("<!doctype html"):
        return None
    try:
        root = ET.fromstring(stripped)
    except ET.ParseError:
        return None

    # Group repeating sibling elements (e.g. RSS <item>, Atom <entry>, Sitemap <url>)
    groups: dict[str, list[dict[str, Any]]] = {}

    def _walk_xml(parent: ET.Element) -> None:
        by_tag: dict[str, list[ET.Element]] = {}
        for ch in parent:
            by_tag.setdefault(_local_tag(ch.tag), []).append(ch)
        for tname, elems in by_tag.items():
            if len(elems) >= 2:
                rows = [_xml_elem_to_dict(e) for e in elems]
                valid = [r for r in rows if len(r) >= 2]
                if len(valid) >= 2:
                    groups.setdefault(tname, []).extend(valid)
                    continue
            for e in elems:
                if list(e):
                    _walk_xml(e)

    _walk_xml(root)
    return {"feeds": groups} if groups else None


def unpack_payloads(
    body: str,
    mime_type: str = "",
) -> list[tuple[PayloadSourceKind, Any]]:
    """Unpack structured data trees from API JSON, NDJSON, XML/RSS, SSR Hydration, or HTML DOM."""
    if not body or not body.strip():
        return []

    results: list[tuple[PayloadSourceKind, Any]] = []
    cleaned = strip_xssi_prefix(body)
    mime_lower = mime_type.lower()

    # 1. Pure JSON & NDJSON
    if cleaned.startswith(("{", "[")) or "json" in mime_lower:
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, (dict, list)):
                results.append((PayloadSourceKind.JSON, parsed))
                return results
        except json.JSONDecodeError:
            nd = _try_parse_ndjson(cleaned)
            if nd:
                results.append((PayloadSourceKind.NDJSON, {"items": nd}))
                return results

    # 2. XML / RSS / Atom feeds
    xml_payload = _try_parse_xml_feed(body, mime_type)
    if xml_payload:
        results.append((PayloadSourceKind.XML_FEED, xml_payload))
        return results

    # 3. HTML SSR Hydration, RSC Flight, Islands JSON, JSON-LD, and DOM
    lower_head = body[:4096].lower()
    is_html = (
        "html" in mime_lower
        or "<html" in lower_head
        or "<!doctype html" in lower_head
        or "<table" in body.lower()
        or "<ul" in body.lower()
        or "<div" in body.lower()
        or "<script" in body.lower()
    )
    if is_html:
        for match in _NEXT_DATA_RE.finditer(body):
            raw_json = html.unescape(match.group(1).strip())
            try:
                parsed = json.loads(raw_json)
                if isinstance(parsed, (dict, list)):
                    results.append((PayloadSourceKind.NEXT_DATA, parsed))
            except json.JSONDecodeError:
                continue

        if "__next_f" in body:
            flight_objs = _extract_rsc_flight_objects(body)
            if flight_objs:
                results.append((PayloadSourceKind.RSC_FLIGHT, {"chunks": flight_objs}))

        # Generic <script type="application/json"> (GitHub embeddedData, Django, Shopify, etc.)
        embedded_blocks: dict[str, Any] = {}
        for idx, match in enumerate(_GENERIC_JSON_SCRIPT_RE.finditer(body)):
            attrs_str = match.group("attrs").lower()
            if "__next_data__" in attrs_str or any(
                ig in attrs_str for ig in _IGNORE_JSON_SCRIPT_TYPES
            ):
                continue
            raw_json = html.unescape(match.group("body").strip())
            if len(raw_json) < 16 or not raw_json.startswith(("{", "[")):
                continue
            try:
                parsed = json.loads(raw_json)
                if isinstance(parsed, (dict, list)):
                    id_m = re.search(
                        r'\b(?:id|data-target)=["\']([^"\']+)["\']',
                        match.group("attrs"),
                        re.IGNORECASE,
                    )
                    key = (
                        re.sub(r"[^A-Za-z0-9_\-]+", "_", id_m.group(1)) if id_m else f"script_{idx}"
                    )
                    embedded_blocks[key] = parsed
            except json.JSONDecodeError:
                continue

        # Islands / Inertia.js (`data-page="{...}"`, `data-props="{...}"`)
        for idx, match in enumerate(_DATA_JSON_ATTR_RE.finditer(body)):
            unescaped = html.unescape(match.group("val").strip())
            if len(unescaped) < 24:
                continue
            try:
                parsed = json.loads(unescaped)
                if isinstance(parsed, (dict, list)):
                    embedded_blocks[f"island_{idx}"] = parsed
            except json.JSONDecodeError:
                continue

        if embedded_blocks:
            results.append((PayloadSourceKind.EMBEDDED_JSON, embedded_blocks))

        for marker in _WINDOW_STATE_MARKERS:
            pos = body.find(marker)
            while pos != -1:
                eq_pos = body.find("=", pos + len(marker))
                if eq_pos != -1:
                    candidate = extract_balanced_json(body, eq_pos + 1)
                    if candidate:
                        try:
                            parsed = json.loads(candidate)
                            if isinstance(parsed, (dict, list)):
                                results.append((PayloadSourceKind.INITIAL_STATE, parsed))
                        except json.JSONDecodeError:
                            pass
                pos = body.find(marker, pos + len(marker))

        ld_items: list[Any] = []
        for match in _JSON_LD_RE.finditer(body):
            raw_ld = match.group(1).strip()
            try:
                parsed = json.loads(raw_ld)
                ld_items.append(parsed)
            except json.JSONDecodeError:
                continue
        if ld_items:
            payload = ld_items[0] if len(ld_items) == 1 else {"items": ld_items}
            if isinstance(payload, (dict, list)):
                results.append((PayloadSourceKind.JSON_LD, payload))

        dom_tree = parse_html_dom_payload(body)
        if dom_tree:
            results.append((PayloadSourceKind.HTML_DOM, dom_tree))

    return results


def unpack_exchange_payloads(exchange: CapturedExchange) -> list[tuple[PayloadSourceKind, Any]]:
    return unpack_payloads(exchange.response_body, exchange.mime_type)


def extract_records_by_path(root: Any, record_list_path: str) -> list[dict[str, Any]]:
    """Evaluate a deterministic container path like '$.data.orders[*]' into a list of dicts."""
    path = record_list_path.strip()
    if path == "$":
        if isinstance(root, list):
            return [x for x in root if isinstance(x, dict)]
        if isinstance(root, dict):
            return [root]
        return []
    if path == "$[*]":
        if isinstance(root, list):
            return [x for x in root if isinstance(x, dict)]
        return []

    if path.startswith("$."):
        path = path[2:]
    elif path.startswith("$"):
        path = path[1:]

    nodes: list[Any] = [root]
    for part in path.split("."):
        if not part:
            continue
        match = _REL_SEG_RE.fullmatch(part)
        if not match:
            return []
        key, idx_token = match.group(1), match.group(2)
        next_nodes: list[Any] = []
        for node in nodes:
            if not isinstance(node, dict) or key not in node:
                continue
            val = node[key]
            if idx_token is None:
                next_nodes.append(val)
            elif idx_token == "*":
                if isinstance(val, list):
                    next_nodes.extend(val)
            else:
                idx = int(idx_token)
                if isinstance(val, list) and 0 <= idx < len(val):
                    next_nodes.append(val[idx])
        nodes = next_nodes
        if not nodes:
            return []

    out: list[dict[str, Any]] = []
    for item in nodes:
        if isinstance(item, dict):
            out.append(item)
        elif isinstance(item, list):
            out.extend(x for x in item if isinstance(x, dict))
    return out


def apply_transform(value: Any, transform: str) -> Any:
    """Apply lightweight deterministic field transformation."""
    if value is None or transform == "identity":
        return value
    try:
        if transform == "div_100":
            return round(float(value) / 100.0, 4)
        if transform == "mul_100":
            return int(round(float(value) * 100))
        if transform == "to_float":
            if isinstance(value, str):
                cleaned = re.sub(r"[^\d\.\-]", "", value)
                return float(cleaned)
            return float(value)
        if transform == "to_int":
            if isinstance(value, str):
                cleaned = re.sub(r"[^\d\-]", "", value)
                return int(cleaned)
            return int(value)
        if transform == "to_str":
            return str(value)
        if transform == "strip":
            return str(value).strip()
    except (ValueError, TypeError):
        return None
    return value


def extract_field_value(record: dict[str, Any], rel_path: str, transform: str = "identity") -> Any:
    """Extract a nested scalar/value from a record dict using relative dotted path."""
    if not rel_path:
        return None
    cur: Any = record
    for part in rel_path.split("."):
        if cur is None:
            return None
        match = _REL_SEG_RE.fullmatch(part)
        if not match:
            if isinstance(cur, dict):
                cur = cur.get(part)
                continue
            return None
        key, idx_token = match.group(1), match.group(2)
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
        if idx_token is not None:
            if idx_token == "*":
                if isinstance(cur, list):
                    cur = cur[0] if cur else None
                else:
                    return None
            else:
                idx = int(idx_token)
                if isinstance(cur, list) and 0 <= idx < len(cur):
                    cur = cur[idx]
                else:
                    return None
    return apply_transform(cur, transform)


def iter_object_arrays(root: Any, max_depth: int = 9) -> list[tuple[str, list[dict[str, Any]]]]:
    """Discover all candidate arrays of dict objects (and singleton dicts) in a JSON/RSC tree."""
    found: list[tuple[str, list[dict[str, Any]]]] = []

    def _walk(node: Any, path: str, depth: int) -> None:
        if depth > max_depth:
            return
        if isinstance(node, list):
            dicts = [item for item in node if isinstance(item, dict)]
            if dicts:
                arr_path = "$[*]" if path == "$" else f"{path}[*]"
                found.append((arr_path, dicts))
                sample_dict = dicts[0]
                for k, v in sample_dict.items():
                    if isinstance(v, (dict, list)) and re.fullmatch(r"[A-Za-z0-9_\-@:]+", str(k)):
                        _walk(v, f"{arr_path}.{k}", depth + 1)
            # Also traverse nested lists (e.g. Next.js RSC Flight trees `["$","div",null,{...}]`)
            for idx, elem in enumerate(node[:15]):
                if isinstance(elem, (dict, list)) and not (dicts and isinstance(elem, dict)):
                    elem_path = f"$[{idx}]" if path == "$" else f"{path}[{idx}]"
                    _walk(elem, elem_path, depth + 1)
        elif isinstance(node, dict):
            for k, v in node.items():
                ks = str(k)
                if not re.fullmatch(r"[A-Za-z0-9_\-@:]+", ks):
                    continue
                child_path = f"$.{ks}" if path == "$" else f"{path}.{ks}"
                _walk(v, child_path, depth + 1)

    _walk(root, "$", 0)
    if not found and isinstance(root, dict):
        found.append(("$", [root]))
    return found


def flatten_record_leaves(
    record: dict[str, Any],
    max_depth: int = 4,
) -> dict[str, Any]:
    """Flatten a single record object into relative_path -> scalar value pairs."""
    leaves: dict[str, Any] = {}

    def _walk(node: Any, prefix: str, depth: int) -> None:
        if depth > max_depth:
            return
        if isinstance(node, dict):
            for k, v in node.items():
                if not re.fullmatch(r"[A-Za-z0-9_\-@:]+", str(k)):
                    continue
                rel = str(k) if not prefix else f"{prefix}.{k}"
                _walk(v, rel, depth + 1)
        elif isinstance(node, list):
            if node and isinstance(node[0], (str, int, float, bool)):
                leaves[f"{prefix}[0]"] = node[0]
            elif node and isinstance(node[0], dict):
                _walk(node[0], f"{prefix}[0]", depth + 1)
        elif isinstance(node, (str, int, float, bool)):
            if prefix:
                leaves[prefix] = node

    _walk(record, "", 0)
    return leaves

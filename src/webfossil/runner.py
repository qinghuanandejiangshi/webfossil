"""Deterministic $0-token Fossil replay engine (L1 HTTP / L2 CDP Fetch / L3 SSR HTML)."""

from __future__ import annotations

import gzip
import json
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from webfossil.capture import cdp_in_page_fetch, sync_cdp_credentials
from webfossil.contract import evaluate_contract
from webfossil.models import (
    Diagnosis,
    ExecutionResult,
    ExecutionTier,
    FailureKind,
    Fossil,
    PayloadSourceKind,
    RequestSpec,
)
from webfossil.payload import extract_field_value, extract_records_by_path, unpack_payloads


@dataclass(slots=True)
class RawHttpResponse:
    status_code: int
    final_url: str
    headers: dict[str, str]
    body: str


class HttpTransport(Protocol):
    def send(
        self,
        *,
        method: str,
        url: str,
        headers: dict[str, str],
        body: str | None,
        timeout: float,
    ) -> RawHttpResponse: ...


class StdlibHttpTransport:
    """Zero-dependency HTTP client supporting gzip/deflate and HTTP error body inspection."""

    def send(
        self,
        *,
        method: str,
        url: str,
        headers: dict[str, str],
        body: str | None,
        timeout: float = 15.0,
    ) -> RawHttpResponse:
        req_headers = dict(headers)
        if not any(k.lower() == "accept-encoding" for k in req_headers):
            req_headers["Accept-Encoding"] = "gzip, deflate"
        if not any(k.lower() == "user-agent" for k in req_headers):
            req_headers["User-Agent"] = (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
            )

        data_bytes = body.encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data_bytes, headers=req_headers, method=method)

        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_bytes = resp.read()
                resp_headers = {k: v for k, v in resp.headers.items()}
                text = _decode_body(raw_bytes, resp_headers)
                return RawHttpResponse(
                    status_code=int(resp.status),
                    final_url=str(resp.geturl()),
                    headers=resp_headers,
                    body=text,
                )
        except urllib.error.HTTPError as err:
            raw_bytes = err.read() if err.fp else b""
            resp_headers = {k: v for k, v in err.headers.items()} if err.headers else {}
            text = _decode_body(raw_bytes, resp_headers)
            return RawHttpResponse(
                status_code=int(err.code),
                final_url=str(err.geturl() or url),
                headers=resp_headers,
                body=text,
            )
        except OSError as err:
            return RawHttpResponse(
                status_code=0,
                final_url=url,
                headers={},
                body=f"Network error: {err}",
            )


_CHARSET_HEADER_RE = re.compile(r"charset=([A-Za-z0-9_\-]+)", re.IGNORECASE)
_META_CHARSET_RE = re.compile(
    r"<meta[^>]+charset=[\"']?([A-Za-z0-9_\-]+)",
    re.IGNORECASE,
)


def _decode_body(raw: bytes, headers: dict[str, str]) -> str:
    enc = ""
    content_type = ""
    for k, v in headers.items():
        kl = k.lower()
        if kl == "content-encoding":
            enc = v.lower()
        elif kl == "content-type":
            content_type = v
    if "gzip" in enc:
        try:
            raw = gzip.decompress(raw)
        except OSError:
            pass
    elif "deflate" in enc:
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            try:
                raw = zlib.decompress(raw, -zlib.MAX_WBITS)
            except zlib.error:
                pass

    # 1. Explicit Content-Type charset
    m_cs = _CHARSET_HEADER_RE.search(content_type)
    if m_cs:
        declared = m_cs.group(1).strip().lower()
        if declared in ("gb2312", "gbk"):
            declared = "gb18030"
        try:
            return raw.decode(declared)
        except (LookupError, UnicodeDecodeError):
            pass

    # 2. Strict UTF-8 (covers >95% of modern web & JSON APIs)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass

    # 3. HTML <meta charset="..."> or GB18030 fallback for Chinese legacy portals
    head_ascii = raw[:2048].decode("latin-1", errors="ignore")
    m_meta = _META_CHARSET_RE.search(head_ascii)
    if m_meta:
        meta_cs = m_meta.group(1).strip().lower()
        if meta_cs in ("gb2312", "gbk"):
            meta_cs = "gb18030"
        try:
            return raw.decode(meta_cs)
        except (LookupError, UnicodeDecodeError):
            pass

    try:
        return raw.decode("gb18030")
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace")


def _coerce_param_type(val: Any, default_val: Any) -> Any:
    """Preserve int/float/bool JSON types for strict GraphQL/JSON-RPC variables."""
    if default_val is None or isinstance(val, type(default_val)):
        return val
    if isinstance(default_val, bool):
        if isinstance(val, str):
            return val.lower() in ("true", "1", "yes")
        return bool(val)
    if isinstance(default_val, int) and not isinstance(default_val, bool):
        try:
            return int(val)
        except (ValueError, TypeError):
            return val
    if isinstance(default_val, float):
        try:
            return float(val)
        except (ValueError, TypeError):
            return val
    return val


def _set_nested_body_key(root: dict[str, Any], dotted_key: str, val: Any) -> None:
    parts = dotted_key.split(".")
    cur = root
    for seg in parts[:-1]:
        nxt = cur.get(seg)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[seg] = nxt
        cur = nxt
    cur[parts[-1]] = val


def materialize_request(
    spec: RequestSpec,
    runtime_params: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[str, str, dict[str, str], str | None]:
    """Build concrete (method, full_url, headers, body) applying runtime parameter overrides."""
    query = dict(spec.query_params)
    body = spec.body
    body_json: dict[str, Any] | None = None

    if body:
        try:
            parsed = json.loads(body)
            if isinstance(parsed, dict):
                body_json = parsed
        except json.JSONDecodeError:
            body_json = None

    param_locs = {p.name: p for p in spec.params}
    for k, v in (runtime_params or {}).items():
        if k in param_locs:
            p_spec = param_locs[k]
            if p_spec.location == "query":
                query[p_spec.path_or_key] = str(v)
            elif p_spec.location == "json_body" and body_json is not None:
                typed_v = _coerce_param_type(v, p_spec.default_value)
                _set_nested_body_key(body_json, p_spec.path_or_key, typed_v)
        elif body_json is not None and k in body_json:
            body_json[k] = _coerce_param_type(v, body_json[k])
        elif (
            body_json is not None
            and isinstance(body_json.get("variables"), dict)
            and k in body_json["variables"]
        ):
            body_json["variables"][k] = _coerce_param_type(v, body_json["variables"][k])
        else:
            query[k] = str(v)

    if body_json is not None:
        body = json.dumps(body_json, ensure_ascii=False)

    full_url = spec.url
    if query:
        qs = urllib.parse.urlencode(query)
        sep = "&" if "?" in full_url else "?"
        full_url = f"{full_url}{sep}{qs}"

    headers = dict(spec.headers)
    if extra_headers:
        headers.update(extra_headers)

    return spec.method, full_url, headers, body


def project_records_from_body(
    fossil: Fossil,
    raw_body: str,
    mime_type: str = "",
) -> tuple[Any | None, list[dict[str, Any]]]:
    """Unpack response body and project clean target records according to ExtractionSpec."""
    unpacked = unpack_payloads(raw_body, mime_type)
    if not unpacked:
        return None, []

    desired_kind = fossil.extraction.source_kind
    chosen_root: Any | None = None
    for kind, root in unpacked:
        if kind.value == desired_kind:
            chosen_root = root
            break
    if chosen_root is None:
        chosen_root = unpacked[0][1]

    raw_items = extract_records_by_path(chosen_root, fossil.extraction.record_list_path)
    projected: list[dict[str, Any]] = []
    for item in raw_items:
        row: dict[str, Any] = {}
        for fm in fossil.extraction.fields:
            row[fm.target_field] = extract_field_value(
                item,
                fm.source_rel_path,
                transform=fm.transform,
            )
        projected.append(row)

    return chosen_root, projected


_CURSOR_PARAM_NAMES = ("cursor", "page_token", "pagetoken", "after", "next_cursor")
_PAGE_PARAM_NAMES = ("page", "page_no", "pageno", "page_num", "pagenum", "p")
_LIMIT_PARAM_NAMES = ("limit", "page_size", "pagesize", "per_page", "size")


def _extract_pagination_meta(root: Any) -> dict[str, Any]:
    """Inspect top-level and common pagination envelopes for cursor/has_more/total signals."""
    if not isinstance(root, dict):
        return {}
    envelopes: list[dict[str, Any]] = [root]
    for sub_key in ("data", "meta", "pagination", "page_info", "pageInfo", "payload", "result"):
        sub = root.get(sub_key)
        if isinstance(sub, dict):
            envelopes.append(sub)
            for v in sub.values():
                if isinstance(v, dict):
                    if any(
                        pk in v
                        for pk in ("hasNextPage", "has_more", "endCursor", "lastPage", "total")
                    ):
                        envelopes.append(v)
                    nested_pi = v.get("pageInfo") or v.get("pagination")
                    if isinstance(nested_pi, dict):
                        envelopes.append(nested_pi)

    meta: dict[str, Any] = {}
    for env in envelopes:
        for hm_key in ("has_more", "hasMore", "has_next", "hasNextPage"):
            if hm_key in env and isinstance(env[hm_key], bool):
                meta.setdefault("has_more", env[hm_key])
        for cur_key in (
            "next_cursor",
            "nextCursor",
            "next_page_token",
            "nextPageToken",
            "endCursor",
        ):
            if cur_key in env:
                meta.setdefault("next_cursor", env[cur_key])
        for tot_key in ("total", "total_count", "totalCount"):
            if (
                tot_key in env
                and isinstance(env[tot_key], int)
                and not isinstance(env[tot_key], bool)
            ):
                meta.setdefault("total", env[tot_key])
        for tp_key in ("total_pages", "totalPages", "page_count", "lastPage", "nbPages"):
            if tp_key in env and isinstance(env[tp_key], int) and not isinstance(env[tp_key], bool):
                meta.setdefault("total_pages", env[tp_key])
    return meta


def _collect_effective_params(
    spec: RequestSpec,
    runtime_overrides: dict[str, Any],
) -> dict[str, Any]:
    merged: dict[str, Any] = dict(spec.query_params)
    if spec.body:
        try:
            parsed = json.loads(spec.body)
            if isinstance(parsed, dict):
                merged.update(parsed)
        except json.JSONDecodeError:
            pass
    for p in spec.params:
        if p.default_value is not None:
            merged.setdefault(p.name, p.default_value)
    merged.update(runtime_overrides)
    return merged


def _compute_next_page_overrides(
    spec: RequestSpec,
    current_overrides: dict[str, Any],
    unpacked_root: Any,
    last_page_count: int,
    total_collected: int,
) -> dict[str, Any] | None:
    """Determine runtime_params for the next page, or None when pagination is exhausted."""
    meta = _extract_pagination_meta(unpacked_root)
    if meta.get("has_more") is False:
        return None
    if "total" in meta and total_collected >= int(meta["total"]):
        return None

    effective = _collect_effective_params(spec, current_overrides)
    lower_to_actual = {k.lower(): k for k in effective}

    # 1. Cursor-based pagination
    cursor_param_key = next(
        (lower_to_actual[c] for c in _CURSOR_PARAM_NAMES if c in lower_to_actual),
        None,
    )
    if "next_cursor" in meta:
        nxt_cur = meta["next_cursor"]
        if not nxt_cur or not str(nxt_cur).strip():
            return None
        target_key = cursor_param_key or "cursor"
        if str(effective.get(target_key, "")) == str(nxt_cur):
            return None
        nxt = dict(current_overrides)
        nxt[target_key] = str(nxt_cur)
        return nxt
    if cursor_param_key is not None:
        return None

    # 2. Offset-based pagination
    if "offset" in lower_to_actual:
        off_key = lower_to_actual["offset"]
        try:
            cur_offset = int(effective[off_key])
        except (ValueError, TypeError):
            return None
        limit_key = next(
            (lower_to_actual[lk] for lk in _LIMIT_PARAM_NAMES if lk in lower_to_actual), None
        )
        step = last_page_count
        if limit_key is not None:
            try:
                step = max(1, int(effective[limit_key]))
            except (ValueError, TypeError):
                step = max(1, last_page_count)
        if step <= 0:
            return None
        next_offset = cur_offset + step
        if "total" in meta and next_offset >= int(meta["total"]):
            return None
        nxt = dict(current_overrides)
        nxt[off_key] = next_offset
        return nxt

    # 3. Page-number pagination
    page_key = next(
        (lower_to_actual[pk] for pk in _PAGE_PARAM_NAMES if pk in lower_to_actual), None
    )
    if page_key is not None:
        try:
            cur_page = int(effective[page_key])
        except (ValueError, TypeError):
            return None
        next_page = cur_page + 1
        if "total_pages" in meta and next_page > int(meta["total_pages"]):
            return None
        nxt = dict(current_overrides)
        nxt[page_key] = next_page
        return nxt

    return None


def _execute_single_request(
    active_fossil: Fossil,
    *,
    overrides: dict[str, Any] | None,
    extra_headers: dict[str, str] | None,
    cdp_endpoint: str | None,
    http: HttpTransport,
    timeout: float,
) -> tuple[str, int, str, str, dict[str, str], str, Diagnosis | None]:
    method, full_url, headers, body = materialize_request(
        active_fossil.request,
        runtime_params=overrides,
        extra_headers=extra_headers,
    )
    tier_used = active_fossil.tier
    if active_fossil.tier == ExecutionTier.L2_CDP_FETCH.value and cdp_endpoint:
        try:
            status_code, resp_headers, raw_body = cdp_in_page_fetch(
                cdp_endpoint,
                method=method,
                url=full_url,
                headers=headers,
                body=body,
                target_url_hint=active_fossil.origin_page_url or full_url,
            )
            return tier_used, status_code, full_url, full_url, resp_headers, raw_body, None
        except Exception as exc:
            return (
                ExecutionTier.L2_CDP_FETCH.value,
                0,
                full_url,
                full_url,
                {},
                "",
                Diagnosis(
                    ok=False,
                    failure_kind=FailureKind.TRANSIENT_NETWORK.value,
                    reason=f"L2 CDP in-page fetch failed: {exc}",
                ),
            )

    if active_fossil.tier == ExecutionTier.L2_CDP_FETCH.value and not cdp_endpoint:
        tier_used = ExecutionTier.L1_HTTP.value
    resp = http.send(
        method=method,
        url=full_url,
        headers=headers,
        body=body,
        timeout=timeout,
    )
    return tier_used, resp.status_code, resp.final_url, full_url, resp.headers, resp.body, None


def _find_record_detail_url(record: dict[str, Any], base_url: str) -> str | None:
    """Locate and resolve the primary detail link inside a projected record."""
    preferred_keys = ("url", "link", "href", "detail_url", "html_url")
    for pk in preferred_keys:
        val = record.get(pk)
        if isinstance(val, str) and val.strip():
            resolved = urllib.parse.urljoin(base_url, val.strip())
            if resolved.startswith(("http://", "https://")):
                return resolved
    for k, val in record.items():
        if isinstance(val, str) and (
            val.startswith(("http://", "https://", "/")) or "url" in k.lower()
        ):
            resolved = urllib.parse.urljoin(base_url, val.strip())
            if resolved.startswith(("http://", "https://")):
                return resolved
    return None


def _download_binary_http(
    url: str,
    headers: dict[str, str],
    timeout: float = 20.0,
) -> bytes:
    clean_hdrs = {
        k: v
        for k, v in headers.items()
        if not k.startswith(":")
        and not str(v).startswith("<REDACTED:")
        and k.lower() not in ("content-length", "host", "accept-encoding")
    }
    clean_hdrs.setdefault("User-Agent", "Mozilla/5.0 (compatible; WebFossil/1.0)")
    req = urllib.request.Request(url, headers=clean_hdrs, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return bytes(resp.read())


def _enrich_records_with_details(
    records: list[dict[str, Any]],
    *,
    fossil: Fossil,
    extra_headers: dict[str, str],
    cdp_endpoint: str | None,
    http: HttpTransport,
    timeout: float,
    max_chars: int = 1500,
    download_dir: Path | None = None,
) -> None:
    """Follow each record's detail URL to attach concrete body text & attachments ($0 tokens)."""
    from webfossil.capture import cdp_in_page_fetch, cdp_in_page_fetch_bytes
    from webfossil.detail import extract_detail_content, sanitize_attachment_filename

    base_url = fossil.origin_page_url or fossil.request.url
    merged_headers = dict(fossil.request.headers)
    merged_headers.update(extra_headers)
    use_cdp = bool(
        cdp_endpoint
        and (fossil.tier == ExecutionTier.L2_CDP_FETCH.value or fossil.request.waf_protected)
    )

    if download_dir is not None:
        download_dir.mkdir(parents=True, exist_ok=True)

    att_counter = 0
    for rec in records:
        detail_url = _find_record_detail_url(rec, base_url)
        if not detail_url:
            continue
        rec["detail_url"] = detail_url
        try:
            if use_cdp and cdp_endpoint:
                st_code, _, detail_html = cdp_in_page_fetch(
                    cdp_endpoint,
                    method="GET",
                    url=detail_url,
                    headers=merged_headers,
                    target_url_hint=base_url,
                )
            else:
                d_resp = http.send(
                    method="GET",
                    url=detail_url,
                    headers=merged_headers,
                    body=None,
                    timeout=timeout,
                )
                st_code = d_resp.status_code
                detail_html = d_resp.body
                if d_resp.final_url:
                    detail_url = d_resp.final_url
                    rec["detail_url"] = detail_url

            if st_code >= 400 or not detail_html:
                rec["detail_error"] = f"HTTP {st_code}"
                rec["attachments"] = []
                continue

            parsed_detail = extract_detail_content(
                detail_html,
                detail_url,
                max_chars=max_chars,
            )
            rec["detail_text"] = parsed_detail["detail_text"]
            attachments: list[dict[str, Any]] = parsed_detail["attachments"]

            if download_dir is not None and attachments:
                for att in attachments:
                    att_counter += 1
                    fname = sanitize_attachment_filename(
                        str(att["name"]),
                        str(att["ext"]),
                        att_counter,
                    )
                    dest = download_dir / fname
                    try:
                        if use_cdp and cdp_endpoint:
                            raw_bytes = cdp_in_page_fetch_bytes(
                                cdp_endpoint,
                                url=str(att["url"]),
                                target_url_hint=detail_url,
                            )
                        else:
                            raw_bytes = _download_binary_http(
                                str(att["url"]),
                                headers=merged_headers,
                                timeout=max(timeout, 20.0),
                            )
                        dest.write_bytes(raw_bytes)
                        att["saved_path"] = str(dest)
                        att["size_bytes"] = len(raw_bytes)
                    except Exception as dl_exc:
                        att["download_error"] = str(dl_exc)

            rec["attachments"] = attachments
        except Exception as exc:
            rec["detail_error"] = str(exc)
            rec["attachments"] = []


def run_fossil(
    fossil: Fossil,
    *,
    runtime_params: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
    cdp_endpoint: str | None = None,
    transport: HttpTransport | None = None,
    auto_heal: bool = False,
    persist_path: str | Path | None = None,
    timeout: float = 15.0,
    max_pages: int = 1,
    page_delay_ms: float = 0.0,
    deduplicate: bool = True,
    allow_unsafe_l1: bool = False,
    limit: int | None = None,
    follow_details: bool = False,
    detail_max_chars: int = 1500,
    download_attachments_dir: str | Path | None = None,
) -> ExecutionResult:
    """Execute a Fossil at $0 token cost, enforce DataContract, paginate, and auto-heal on drift."""
    t0 = time.perf_counter()
    custom_transport_injected = transport is not None
    http = transport or StdlibHttpTransport()
    active_fossil = fossil
    current_overrides: dict[str, Any] = dict(runtime_params or {})

    # Anti-Self-Sabotage Gate: when target is WAF-protected (e.g. Cloudflare `cf_clearance`),
    # auto-attach to user's daily Chrome (`auto`) and refuse unsafe raw Python TLS downgrade!
    effective_cdp = cdp_endpoint
    if active_fossil.request.waf_protected and not effective_cdp and not custom_transport_injected:
        from webfossil.capture import discover_cdp_page_ws

        try:
            discover_cdp_page_ws(
                "auto", target_url_hint=active_fossil.origin_page_url or active_fossil.request.url
            )
            effective_cdp = "auto"
        except Exception:
            if not allow_unsafe_l1:
                vendors = ", ".join(active_fossil.request.waf_signals) or "waf"
                elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
                return ExecutionResult(
                    ok=False,
                    fossil_name=active_fossil.name,
                    tier_used=ExecutionTier.L2_CDP_FETCH.value,
                    records=[],
                    elapsed_ms=elapsed,
                    status_code=0,
                    diagnosis=Diagnosis(
                        ok=False,
                        failure_kind=FailureKind.ANTI_BOT_CHALLENGE.value,
                        reason=(
                            f"WAF-protected target [{vendors}]: blocked unsafe Python TLS "
                            "downgrade that would trigger verification/ban your session. Open "
                            "chrome://inspect/#remote-debugging in your daily logged-in Chrome "
                            "(or run `webfossil browser`), or pass --allow-unsafe-l1 to force."
                        ),
                    ),
                    pages_fetched=0,
                )

    all_records: list[dict[str, Any]] = []
    seen_digests: set[str] = set()
    pages_fetched = 0
    healed = False
    heal_summary: str | None = None
    tokens_used = 0
    last_status = 0
    tier_used = active_fossil.tier
    last_diag = Diagnosis(ok=True, failure_kind=FailureKind.NONE.value, reason="ok")

    active_extra_headers = dict(extra_headers or {})
    if effective_cdp and active_fossil.tier != ExecutionTier.L2_CDP_FETCH.value:
        # Proactively sync fresh cookies/bearer token from live Chrome when --cdp is supplied
        want_bearer = any(k.lower() == "authorization" for k in active_fossil.request.headers)
        try:
            fresh_creds = sync_cdp_credentials(
                effective_cdp,
                active_fossil.origin_page_url or active_fossil.request.url,
                want_bearer=want_bearer,
            )
            for hk, hv in fresh_creds.items():
                active_extra_headers.setdefault(hk, hv)
        except Exception:
            pass

    page_limit = max(1, int(max_pages))
    # Default polite human rhythm (1.4s base with random jitter) on WAF-protected multi-page runs
    base_delay_ms = (
        page_delay_ms
        if page_delay_ms > 0
        else (
            1400.0
            if (active_fossil.request.waf_protected and not custom_transport_injected)
            else 0.0
        )
    )

    for page_idx in range(page_limit):
        if page_idx > 0 and base_delay_ms > 0:
            jittered_sec = (base_delay_ms / 1000.0) * random.uniform(0.8, 1.35)
            time.sleep(jittered_sec)

        (
            tier_used,
            status_code,
            final_url,
            full_url,
            resp_headers,
            raw_body,
            early_err,
        ) = _execute_single_request(
            active_fossil,
            overrides=current_overrides,
            extra_headers=active_extra_headers,
            cdp_endpoint=effective_cdp,
            http=http,
            timeout=timeout,
        )
        last_status = status_code
        if early_err is not None:
            elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
            return ExecutionResult(
                ok=False,
                fossil_name=active_fossil.name,
                tier_used=tier_used,
                records=[],
                elapsed_ms=elapsed,
                status_code=status_code,
                diagnosis=early_err,
                pages_fetched=pages_fetched,
            )

        mime_type = ""
        for k, v in resp_headers.items():
            if k.lower() == "content-type":
                mime_type = v
                break
        if not mime_type and active_fossil.extraction.source_kind != PayloadSourceKind.JSON.value:
            mime_type = "text/html"

        unpacked_root, page_records = project_records_from_body(active_fossil, raw_body, mime_type)

        # On page >= 2, an empty record array on HTTP 200 (with no auth/bot wall) means end of list
        if page_idx > 0 and status_code == 200 and unpacked_root is not None and not page_records:
            check_wall = evaluate_contract(
                active_fossil.contract,
                status_code=status_code,
                final_url=final_url,
                original_url=full_url,
                raw_body=raw_body,
                unpacked_root=unpacked_root,
                records=[],
            )
            if check_wall.failure_kind in (
                FailureKind.AUTH_EXPIRED.value,
                FailureKind.ANTI_BOT_CHALLENGE.value,
            ):
                last_diag = check_wall
                all_records = []
            break

        diagnosis = evaluate_contract(
            active_fossil.contract,
            status_code=status_code,
            final_url=final_url,
            original_url=full_url,
            raw_body=raw_body,
            unpacked_root=unpacked_root,
            records=page_records,
        )

        if (
            not diagnosis.ok
            and diagnosis.failure_kind == FailureKind.AUTH_EXPIRED.value
            and active_fossil.request.dynamic_signature_headers
            and not effective_cdp
        ):
            sigs = ", ".join(active_fossil.request.dynamic_signature_headers)
            diagnosis = Diagnosis(
                ok=False,
                failure_kind=diagnosis.failure_kind,
                reason=(
                    f"{diagnosis.reason} (Endpoint uses dynamic signature header [{sigs}]; "
                    "pass --cdp http://127.0.0.1:9222 to replay via L2 browser window.fetch)"
                ),
            )

        if (
            not diagnosis.ok
            and auto_heal
            and diagnosis.failure_kind == FailureKind.SCHEMA_DRIFT.value
        ):
            from webfossil.healer import heal_fossil_from_payload

            heal_outcome = heal_fossil_from_payload(
                active_fossil,
                raw_body=raw_body,
                mime_type=mime_type,
                persist_path=persist_path,
            )
            tokens_used += heal_outcome.tokens_used
            if heal_outcome.ok and heal_outcome.updated_fossil is not None:
                healed = True
                heal_summary = heal_outcome.summary
                active_fossil = heal_outcome.updated_fossil
                unpacked_root, page_records = project_records_from_body(
                    active_fossil,
                    raw_body,
                    mime_type,
                )
                diagnosis = Diagnosis(ok=True, failure_kind=FailureKind.NONE.value, reason="healed")

        last_diag = diagnosis
        if not diagnosis.ok:
            all_records = []
            break

        pages_fetched += 1
        new_unique_on_page = 0
        for rec in page_records:
            if deduplicate:
                digest = json.dumps(rec, sort_keys=True, ensure_ascii=False)
                if digest in seen_digests:
                    continue
                seen_digests.add(digest)
            all_records.append(rec)
            new_unique_on_page += 1

        # Guard against buggy servers returning the last page forever
        if deduplicate and page_idx > 0 and new_unique_on_page == 0:
            break

        if limit is not None and limit > 0 and len(all_records) >= limit:
            break

        if page_idx + 1 >= page_limit:
            break

        next_overrides = _compute_next_page_overrides(
            active_fossil.request,
            current_overrides,
            unpacked_root,
            last_page_count=len(page_records),
            total_collected=len(all_records),
        )
        if next_overrides is None:
            break
        current_overrides = next_overrides

    if last_diag.ok:
        if limit is not None and limit > 0:
            all_records = all_records[:limit]
        dl_dir = Path(download_attachments_dir) if download_attachments_dir else None
        if follow_details or dl_dir is not None:
            _enrich_records_with_details(
                all_records,
                fossil=active_fossil,
                extra_headers=active_extra_headers,
                cdp_endpoint=effective_cdp,
                http=http,
                timeout=timeout,
                max_chars=detail_max_chars,
                download_dir=dl_dir,
            )

    elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
    return ExecutionResult(
        ok=last_diag.ok,
        fossil_name=active_fossil.name,
        tier_used=tier_used,
        records=all_records if last_diag.ok else [],
        elapsed_ms=elapsed,
        status_code=last_status,
        diagnosis=last_diag,
        tokens_used=tokens_used,
        healed=healed,
        heal_summary=heal_summary,
        pages_fetched=max(1, pages_fetched) if last_diag.ok else pages_fetched,
    )

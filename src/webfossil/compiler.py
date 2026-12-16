"""Reverse-provenance compiler: distills raw exchanges + sample anchors into a $0-token Fossil."""

from __future__ import annotations

import json
import os
import re
import urllib.parse
from dataclasses import dataclass
from typing import Any

from webfossil.models import (
    CapturedExchange,
    DataContract,
    ExecutionTier,
    ExtractionSpec,
    FieldFingerprint,
    FieldMapping,
    Fossil,
    ParamSpec,
    PayloadSourceKind,
    RequestSpec,
)
from webfossil.payload import (
    extract_field_value,
    flatten_record_leaves,
    iter_object_arrays,
    unpack_exchange_payloads,
)

_DROP_HEADERS = {
    ":authority",
    ":method",
    ":path",
    ":scheme",
    "accept-encoding",
    "cache-control",
    "connection",
    "content-length",
    "host",
    "pragma",
    "priority",
    "sec-ch-ua",
    "sec-ch-ua-arch",
    "sec-ch-ua-bitness",
    "sec-ch-ua-full-version-list",
    "sec-ch-ua-mobile",
    "sec-ch-ua-model",
    "sec-ch-ua-platform",
    "sec-ch-ua-platform-version",
    "sec-fetch-dest",
    "sec-fetch-mode",
    "sec-fetch-site",
    "sec-fetch-user",
    "upgrade-insecure-requests",
}

_SENSITIVE_HEADER_MARKERS = (
    "authorization",
    "cookie",
    "token",
    "api-key",
    "apikey",
    "secret",
    "session",
    "auth",
)

_DYNAMIC_SIGNATURE_MARKERS = (
    "x-sign",
    "x-signature",
    "a_bogus",
    "x-bogus",
    "anti-content",
    "x-s",
    "_signature",
    "signature",
)

_WAF_RESPONSE_HEADER_RULES: tuple[tuple[str, str, str], ...] = (
    ("cf-ray", "", "cloudflare"),
    ("cf-mitigated", "", "cloudflare"),
    ("server", "cloudflare", "cloudflare"),
    ("server", "akamaighost", "akamai"),
    ("x-datadome", "", "datadome"),
    ("x-px", "", "perimeterx"),
    ("x-cdn", "imperva", "imperva"),
    ("x-sucuri-id", "", "sucuri"),
    ("x-amzn-waf-action", "", "aws-waf"),
)

_WAF_COOKIE_MARKERS: tuple[tuple[str, str], ...] = (
    ("cf_clearance", "cloudflare"),
    ("__cf_bm", "cloudflare"),
    ("_cfuvid", "cloudflare"),
    ("ak_bmsc", "akamai"),
    ("bm_sz", "akamai"),
    ("datadome", "datadome"),
    ("_px3", "perimeterx"),
    ("_pxhd", "perimeterx"),
    ("incap_ses", "imperva"),
    ("visid_incap", "imperva"),
)


def detect_waf_signals(exchange: CapturedExchange) -> list[str]:
    """Detect WAF / TLS-bound session protection (Cloudflare, Akamai, DataDome, etc.)."""
    signals: list[str] = []

    def _add(tag: str) -> None:
        if tag not in signals:
            signals.append(tag)

    for hk, hv in exchange.response_headers.items():
        hkl = hk.lower()
        hvl = hv.lower()
        for rule_hdr, rule_sub, vendor in _WAF_RESPONSE_HEADER_RULES:
            if hkl == rule_hdr and (not rule_sub or rule_sub in hvl):
                _add(vendor)
        if hkl == "set-cookie":
            for c_mark, vendor in _WAF_COOKIE_MARKERS:
                if c_mark in hvl:
                    _add(vendor)

    for hk, hv in exchange.request_headers.items():
        if hk.lower() == "cookie":
            hvl = hv.lower()
            for c_mark, vendor in _WAF_COOKIE_MARKERS:
                if c_mark in hvl:
                    _add(vendor)

    return signals


_PARAM_CANDIDATE_KEYS = {
    "page",
    "page_no",
    "pageno",
    "page_num",
    "pagenum",
    "page_size",
    "pagesize",
    "perpage",
    "per_page",
    "first",
    "after",
    "limit",
    "offset",
    "cursor",
    "q",
    "query",
    "keyword",
    "search",
    "status",
    "tab",
    "sort",
    "start_date",
    "end_date",
}

_NESTED_BODY_PARAM_CONTAINERS = {"variables", "pagination", "params", "filter", "input", "page"}

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_URL_RE = re.compile(r"^https?://\S+$")
_ID_CODE_RE = re.compile(r"^[A-Za-z]{2,8}[-_][A-Za-z0-9\-_]{2,}$")


@dataclass(slots=True)
class CandidateScore:
    """Inspection summary for a candidate exchange and object array container."""

    exchange: CapturedExchange
    source_kind: PayloadSourceKind
    record_list_path: str
    record_count: int
    matched_fields: dict[str, tuple[str, str]]  # target_field -> (source_rel_path, transform)
    sample_rows_hit: int
    score: float


def tokenize_key(path_or_key: str) -> list[str]:
    """Split camelCase, snake_case, and dotted paths into normalized lowercase word stems."""
    tail = path_or_key.split(".")[-1]
    tail = re.sub(r"\[\d+\]", "", tail)
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", tail)
    tokens = [t.lower() for t in re.split(r"[^A-Za-z0-9]+", spaced) if t]
    return tokens


def _parse_numeric(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        stripped = val.strip()
        # Only parse currency/number strings like "$199.50", "¥1,200.00", "199.5"
        if re.fullmatch(r"[\$¥€£]?\s*-?\d[\d,]*(?:\.\d+)?", stripped):
            cleaned = re.sub(r"[^\d\.\-]", "", stripped)
            try:
                return float(cleaned)
            except ValueError:
                return None
    return None


def match_sample_to_leaf(sample_val: Any, leaf_val: Any) -> tuple[float, str]:
    """Compare a user-provided sample value against a raw payload leaf value.

    Returns (match_confidence 0.0..1.0, transform_name).
    """
    if sample_val is None or leaf_val is None:
        return 0.0, "identity"

    if isinstance(sample_val, bool) or isinstance(leaf_val, bool):
        if sample_val is leaf_val:
            return 1.0, "identity"
        return 0.0, "identity"

    # Exact equality
    if sample_val == leaf_val:
        return 1.0, "identity"

    # Numeric & cents-scaling matching (e.g. UI displays 199.50 yuan, API returns 19950 cents)
    s_num = _parse_numeric(sample_val)
    l_num = _parse_numeric(leaf_val)
    if s_num is not None and l_num is not None:
        if abs(s_num - l_num) < 1e-6:
            if isinstance(sample_val, (int, float)) and isinstance(leaf_val, str):
                transform = "to_int" if isinstance(sample_val, int) else "to_float"
                return 0.96, transform
            return 0.96, "identity"
        if s_num != 0 and isinstance(leaf_val, int) and abs(round(s_num * 100) - l_num) < 1e-6:
            return 0.93, "div_100"

    # Normalized string matching
    s_str = str(sample_val).strip()
    l_str = str(leaf_val).strip()
    if not s_str or not l_str:
        return 0.0, "identity"

    if s_str == l_str:
        transform = "strip" if str(leaf_val) != l_str else "identity"
        return 0.98, transform
    if s_str.lower() == l_str.lower():
        return 0.94, "identity"
    # UI often truncates or formats strings slightly
    if len(s_str) >= 4 and (s_str in l_str or l_str in s_str):
        ratio = min(len(s_str), len(l_str)) / max(len(s_str), len(l_str))
        if ratio >= 0.5:
            return 0.75 + 0.15 * ratio, "identity"

    return 0.0, "identity"


def infer_pattern_kind(values: list[Any]) -> str | None:
    str_vals = [str(v) for v in values if isinstance(v, str) and v.strip()]
    if not str_vals:
        return None
    n = len(str_vals)
    if sum(1 for s in str_vals if _ISO_DATE_RE.match(s)) / n >= 0.8:
        return "iso_date"
    if sum(1 for s in str_vals if _EMAIL_RE.match(s)) / n >= 0.8:
        return "email"
    if sum(1 for s in str_vals if _URL_RE.match(s)) / n >= 0.8:
        return "url"
    if sum(1 for s in str_vals if _ID_CODE_RE.match(s)) / n >= 0.8:
        return "id_code"
    if sum(1 for s in str_vals if s.isdigit()) / n >= 0.8:
        return "numeric_str"
    return "free_text"


def infer_prefix_hint(values: list[Any]) -> str | None:
    str_vals = [v for v in values if isinstance(v, str) and len(v) >= 4]
    if len(str_vals) < 2:
        if len(str_vals) == 1 and _ID_CODE_RE.match(str_vals[0]):
            sep_match = re.match(r"^([A-Za-z]{2,8}[-_])", str_vals[0])
            return sep_match.group(1) if sep_match else None
        return None

    common = os.path.commonprefix(str_vals)
    if len(common) < 2:
        return None
    # Trim trailing digits so "ORD-202601" & "ORD-202602" yields stable prefix "ORD-" or "ORD-2026"
    sep_match = re.match(r"^([A-Za-z]{2,10}[-_:])", common)
    if sep_match:
        return sep_match.group(1)
    alpha_prefix = re.match(r"^([A-Za-z]{3,10})", common)
    if alpha_prefix:
        return alpha_prefix.group(1)
    return None


def build_fingerprint(
    records: list[dict[str, Any]],
    rel_path: str,
    transform: str,
) -> FieldFingerprint:
    """Build a compact structural & statistical fingerprint for 0-token drift recovery."""
    extracted = [extract_field_value(rec, rel_path, transform=transform) for rec in records]
    non_null = [v for v in extracted if v is not None]

    if not non_null:
        return FieldFingerprint(source_key_tokens=tokenize_key(rel_path))

    first = non_null[0]
    if isinstance(first, bool):
        inferred_type = "bool"
    elif isinstance(first, int):
        inferred_type = "int"
    elif isinstance(first, float):
        inferred_type = "float"
    else:
        inferred_type = "str"

    # Upgrade int to float if mixed int/float appears
    if inferred_type == "int" and any(
        isinstance(v, float) and not isinstance(v, bool) for v in non_null
    ):
        inferred_type = "float"

    num_vals = [
        float(v) for v in non_null if isinstance(v, (int, float)) and not isinstance(v, bool)
    ]
    numeric_range = [min(num_vals), max(num_vals)] if num_vals else None

    return FieldFingerprint(
        inferred_type=inferred_type,
        prefix_hint=infer_prefix_hint(non_null),
        pattern_kind=infer_pattern_kind(non_null),
        sample_values=non_null[:5],
        numeric_range=numeric_range,
        source_key_tokens=tokenize_key(rel_path),
    )


def rank_candidates(
    exchanges: list[CapturedExchange],
    *,
    samples: list[dict[str, Any]] | None = None,
    sample_texts: list[str] | None = None,
    auto_expand_fields: bool = False,
) -> list[CandidateScore]:
    """Rank all captured exchanges and nested object arrays by sample provenance alignment."""
    if not samples and not sample_texts:
        raise ValueError("Provide either structured `samples` or `sample_texts` anchors.")

    structured_samples = list(samples or [])
    free_texts = [t.strip() for t in (sample_texts or []) if t.strip()]

    candidates: list[CandidateScore] = []

    for ex in exchanges:
        if ex.status_code >= 400:
            continue
        unpacked = unpack_exchange_payloads(ex)
        for source_kind, root in unpacked:
            for list_path, records in iter_object_arrays(root):
                if not records:
                    continue

                flattened_rows = [flatten_record_leaves(r) for r in records[:50]]
                matched_fields: dict[str, tuple[str, str]] = {}
                rows_hit = 0
                raw_score = 0.0

                if structured_samples:
                    target_keys = list(structured_samples[0].keys())
                    # Vote across sample rows for best (rel_path, transform) per target_field
                    votes: dict[str, dict[tuple[str, str], float]] = {k: {} for k in target_keys}
                    hit_row_indices: set[int] = set()

                    for s_row in structured_samples:
                        for r_idx, leaves in enumerate(flattened_rows):
                            row_matched_any = False
                            for t_key, s_val in s_row.items():
                                if t_key not in votes:
                                    votes[t_key] = {}
                                for rel_path, l_val in leaves.items():
                                    conf, tfm = match_sample_to_leaf(s_val, l_val)
                                    if conf > 0:
                                        # Tie-breaker: shared stems > shallower depth > public keys
                                        s_tokens = set(tokenize_key(t_key))
                                        l_tokens = set(tokenize_key(rel_path))
                                        key_bonus = 0.03 if (s_tokens & l_tokens) else 0.0
                                        depth_pen = rel_path.count(".") * 0.008 + (
                                            0.015 if rel_path.startswith("_") else 0.0
                                        )
                                        votes[t_key][(rel_path, tfm)] = (
                                            votes[t_key].get((rel_path, tfm), 0.0)
                                            + conf
                                            + key_bonus
                                            - depth_pen
                                        )
                                        row_matched_any = True
                            if row_matched_any:
                                hit_row_indices.add(r_idx)

                    used_rel_paths: set[str] = set()
                    for t_key in target_keys:
                        if not votes.get(t_key):
                            continue
                        ranked_opts = sorted(
                            votes[t_key].items(),
                            key=lambda kv: kv[1],
                            reverse=True,
                        )
                        chosen_pair, best_val = ranked_opts[0]
                        for pair, val in ranked_opts:
                            if pair[0] not in used_rel_paths:
                                chosen_pair, best_val = pair, val
                                break
                        used_rel_paths.add(chosen_pair[0])
                        matched_fields[t_key] = chosen_pair
                        raw_score += best_val

                    if not matched_fields:
                        continue
                    coverage = len(matched_fields) / max(1, len(target_keys))
                    rows_hit = len(hit_row_indices)
                    raw_score = coverage * 100.0 + raw_score * 10.0 + min(rows_hit, 10) * 2.0

                else:
                    # Free-text anchor mode
                    hit_texts: set[str] = set()
                    hit_row_indices = set()
                    for text_anchor in free_texts:
                        for r_idx, leaves in enumerate(flattened_rows):
                            for rel_path, l_val in leaves.items():
                                conf, tfm = match_sample_to_leaf(text_anchor, l_val)
                                if conf > 0:
                                    hit_texts.add(text_anchor)
                                    hit_row_indices.add(r_idx)
                                    field_alias = rel_path.replace(".", "_").replace("[0]", "")
                                    matched_fields.setdefault(field_alias, (rel_path, tfm))

                    if not hit_texts:
                        continue
                    coverage = len(hit_texts) / max(1, len(free_texts))
                    rows_hit = len(hit_row_indices)
                    raw_score = coverage * 100.0 + len(hit_texts) * 15.0 + min(rows_hit, 10) * 2.0

                if auto_expand_fields and flattened_rows:
                    existing_paths = {pair[0] for pair in matched_fields.values()}
                    for rel_path in flattened_rows[0]:
                        if rel_path not in existing_paths:
                            alias = rel_path.replace(".", "_").replace("[0]", "")
                            if alias not in matched_fields:
                                matched_fields[alias] = (rel_path, "identity")

                # Prefer cleaner JSON API > SSR Hydration > HTML DOM on ties
                size_kb = max(1.0, len(ex.response_body) / 1024.0)
                if source_kind == PayloadSourceKind.JSON:
                    purity_bonus = 8.0
                elif source_kind != PayloadSourceKind.HTML_DOM:
                    purity_bonus = 4.0
                else:
                    purity_bonus = 0.0
                final_score = round(raw_score + purity_bonus - min(4.0, size_kb * 0.02), 3)

                candidates.append(
                    CandidateScore(
                        exchange=ex,
                        source_kind=source_kind,
                        record_list_path=list_path,
                        record_count=len(records),
                        matched_fields=matched_fields,
                        sample_rows_hit=rows_hit,
                        score=final_score,
                    )
                )

    candidates.sort(key=lambda c: c.score, reverse=True)
    return candidates


def distill_request_and_tier(
    exchange: CapturedExchange,
    source_kind: PayloadSourceKind,
    *,
    prefer_browser: bool = False,
) -> tuple[RequestSpec, ExecutionTier]:
    """Minimize headers, extract runtime params, detect WAF, and select safest execution tier."""
    split = urllib.parse.urlsplit(exchange.url)
    base_url = urllib.parse.urlunsplit((split.scheme, split.netloc, split.path, "", ""))
    query_pairs = urllib.parse.parse_qsl(split.query, keep_blank_values=True)
    query_params = {k: v for k, v in query_pairs}

    clean_headers: dict[str, str] = {}
    sensitive_headers: list[str] = []
    dynamic_sig_headers: list[str] = []

    for name, val in exchange.request_headers.items():
        lower = name.lower()
        if lower in _DROP_HEADERS or lower.startswith(":"):
            continue
        clean_headers[name] = val
        if any(marker in lower for marker in _SENSITIVE_HEADER_MARKERS):
            sensitive_headers.append(name)
        if any(marker in lower for marker in _DYNAMIC_SIGNATURE_MARKERS) and len(val) >= 12:
            dynamic_sig_headers.append(name)

    # Check query parameters for anti-bot dynamic signatures as well
    has_query_sig = any(
        any(marker in k.lower() for marker in _DYNAMIC_SIGNATURE_MARKERS) for k in query_params
    )

    params: list[ParamSpec] = []
    for k, v in query_params.items():
        if k.lower() in _PARAM_CANDIDATE_KEYS:
            params.append(ParamSpec(name=k, location="query", path_or_key=k, default_value=v))

    if exchange.request_body:
        try:
            parsed_body = json.loads(exchange.request_body)
            if isinstance(parsed_body, dict):
                seen_param_names = {p.name for p in params}
                for k, v in parsed_body.items():
                    if (
                        k.lower() in _PARAM_CANDIDATE_KEYS
                        and isinstance(v, (str, int, float, bool))
                        and k not in seen_param_names
                    ):
                        # Avoid treating GraphQL raw `query` string as a search keyword param
                        if (
                            k == "query"
                            and "operationName" in parsed_body
                            or (k == "query" and isinstance(v, str) and "{" in v)
                        ):
                            continue
                        params.append(
                            ParamSpec(
                                name=k,
                                location="json_body",
                                path_or_key=k,
                                default_value=v,
                            )
                        )
                        seen_param_names.add(k)
                    elif k.lower() in _NESTED_BODY_PARAM_CONTAINERS and isinstance(v, dict):
                        for sub_k, sub_v in v.items():
                            if (
                                sub_k.lower() in _PARAM_CANDIDATE_KEYS
                                and isinstance(sub_v, (str, int, float, bool))
                                and sub_k not in seen_param_names
                            ):
                                params.append(
                                    ParamSpec(
                                        name=sub_k,
                                        location="json_body",
                                        path_or_key=f"{k}.{sub_k}",
                                        default_value=sub_v,
                                    )
                                )
                                seen_param_names.add(sub_k)
        except json.JSONDecodeError:
            pass

    waf_signals = detect_waf_signals(exchange)
    waf_protected = bool(waf_signals) or prefer_browser

    direct_api_kinds = (
        PayloadSourceKind.JSON,
        PayloadSourceKind.NDJSON,
        PayloadSourceKind.XML_FEED,
    )
    # Anti-Self-Sabotage Rule: WAF-protected targets (even HTML/SSR) MUST stay on L2 browser
    # fetch so Python's urllib TLS fingerprint never collides with Chrome's `cf_clearance` cookie!
    if waf_protected or dynamic_sig_headers or has_query_sig:
        tier = ExecutionTier.L2_CDP_FETCH
    elif source_kind not in direct_api_kinds:
        tier = ExecutionTier.L3_SSR_HTML
    else:
        tier = ExecutionTier.L1_HTTP

    req_spec = RequestSpec(
        method=exchange.method,
        url=base_url,
        query_params=query_params,
        headers=clean_headers,
        sensitive_headers=sensitive_headers,
        dynamic_signature_headers=dynamic_sig_headers,
        waf_protected=waf_protected,
        waf_signals=waf_signals,
        body=exchange.request_body,
        params=params,
    )
    return req_spec, tier


def compile_fossil(
    exchanges: list[CapturedExchange],
    *,
    name: str,
    goal: str,
    samples: list[dict[str, Any]] | None = None,
    sample_texts: list[str] | None = None,
    auto_expand_fields: bool = False,
    origin_page_url: str | None = None,
    prefer_browser: bool = False,
) -> Fossil:
    """Compile captured network exchanges and sample anchors into a replayable Fossil."""
    ranked = rank_candidates(
        exchanges,
        samples=samples,
        sample_texts=sample_texts,
        auto_expand_fields=auto_expand_fields,
    )
    if not ranked:
        raise ValueError(
            "No captured network exchange matched the provided sample anchors. "
            "Verify the HAR/CDP capture includes the data load request."
        )

    winner = ranked[0]
    unpacked_map = dict(unpack_exchange_payloads(winner.exchange))
    root_payload = unpacked_map[winner.source_kind]
    from webfossil.payload import extract_records_by_path

    records = extract_records_by_path(root_payload, winner.record_list_path)
    req_spec, tier = distill_request_and_tier(
        winner.exchange,
        winner.source_kind,
        prefer_browser=prefer_browser,
    )

    field_mappings: list[FieldMapping] = []
    field_types: dict[str, str] = {}
    required_fields: list[str] = []

    for target_field, (rel_path, transform) in winner.matched_fields.items():
        fp = build_fingerprint(records, rel_path, transform)
        non_null_count = sum(
            1 for r in records if extract_field_value(r, rel_path, transform=transform) is not None
        )
        non_null_ratio = non_null_count / max(1, len(records))
        is_required = non_null_ratio >= 0.8

        field_mappings.append(
            FieldMapping(
                target_field=target_field,
                source_rel_path=rel_path,
                transform=transform,
                required=is_required,
                fingerprint=fp,
            )
        )
        field_types[target_field] = fp.inferred_type
        if is_required:
            required_fields.append(target_field)

    contract = DataContract(
        min_records=1,
        min_non_null_ratio=0.5,
        required_fields=required_fields,
        field_types=field_types,
    )

    extraction = ExtractionSpec(
        source_kind=winner.source_kind.value,
        record_list_path=winner.record_list_path,
        fields=field_mappings,
    )

    return Fossil(
        name=name,
        goal=goal,
        tier=tier.value,
        origin_page_url=origin_page_url,
        request=req_spec,
        extraction=extraction,
        contract=contract,
        compile_stats={
            "exchanges_scanned": len(exchanges),
            "candidates_matched": len(ranked),
            "winner_exchange_id": winner.exchange.exchange_id,
            "winner_score": winner.score,
            "baseline_records": len(records),
            "original_headers_count": len(winner.exchange.request_headers),
            "distilled_headers_count": len(req_spec.headers),
            "heal_count": 0,
        },
    )

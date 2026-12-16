"""Dual-mode schema drift self-healer: 0-token topological fingerprint alignment + optional LLM."""

from __future__ import annotations

import copy
import json
import math
import os
import shutil
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from webfossil.compiler import (
    build_fingerprint,
    infer_pattern_kind,
    infer_prefix_hint,
    tokenize_key,
)
from webfossil.contract import evaluate_contract
from webfossil.models import ExtractionSpec, FieldMapping, Fossil, utc_now_iso
from webfossil.payload import (
    apply_transform,
    flatten_record_leaves,
    iter_object_arrays,
    unpack_payloads,
)
from webfossil.runner import project_records_from_body

_SYNONYM_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"id", "no", "num", "number", "code", "sn", "uid", "key"}),
    frozenset(
        {
            "amount",
            "price",
            "total",
            "pay",
            "payment",
            "fee",
            "cost",
            "money",
            "cents",
            "yuan",
            "usd",
        }
    ),
    frozenset(
        {"reason", "note", "remark", "desc", "description", "comment", "msg", "message", "cause"}
    ),
    frozenset({"status", "state", "phase", "stage"}),
    frozenset({"time", "date", "at", "ts", "timestamp", "created", "updated"}),
    frozenset({"user", "buyer", "customer", "member", "author", "owner", "account", "seller"}),
    frozenset({"title", "name", "subject", "label", "heading", "repo", "project"}),
    frozenset({"star", "stars", "score", "points", "votes", "likes", "count", "rating"}),
    frozenset({"url", "href", "link", "uri"}),
)


def _stem_tokens(tokens: set[str]) -> set[str]:
    out = set(tokens)
    for t in tokens:
        if len(t) >= 4 and t.endswith("s") and not t.endswith(("ss", "us", "is")):
            out.add(t[:-1])
    return out


@dataclass(slots=True)
class HealOutcome:
    ok: bool
    strategy_used: str  # "fingerprint_0token" | "llm_semantic" | "none"
    summary: str
    updated_fossil: Fossil | None = None
    tokens_used: int = 0
    backup_path: str | None = None


LlmCompletionFn = Callable[[str, str], tuple[str, int]]


def _expand_synonyms(tokens: set[str]) -> set[str]:
    expanded = set(tokens)
    for grp in _SYNONYM_GROUPS:
        if tokens & grp:
            expanded |= grp
    return expanded


def _type_of_val(val: Any) -> str:
    if isinstance(val, bool):
        return "bool"
    if isinstance(val, int):
        return "int"
    if isinstance(val, float):
        return "float"
    return "str"


def _candidate_transforms_for_field(fm: FieldMapping, raw_vals: list[Any]) -> list[str]:
    expected = fm.fingerprint.inferred_type
    non_null = [v for v in raw_vals if v is not None]
    if not non_null:
        return ["identity"]

    sample = non_null[0]
    if expected in ("float", "int"):
        if isinstance(sample, bool):
            return []
        if isinstance(sample, int):
            # Check if integer values represent cents (100x expected range)
            if fm.fingerprint.numeric_range:
                lo, hi = fm.fingerprint.numeric_range
                mid_expected = (abs(lo) + abs(hi)) / 2.0
                avg_cand = sum(
                    abs(float(v)) for v in non_null if isinstance(v, (int, float))
                ) / len(non_null)
                if mid_expected > 0 and 40.0 <= (avg_cand / mid_expected) <= 250.0:
                    return ["div_100", "identity"]
            return ["identity", "div_100"]
        if isinstance(sample, float):
            return ["identity"]
        if isinstance(sample, str):
            return ["to_float" if expected == "float" else "to_int"]
        return []

    if expected == "bool":
        return ["identity"] if isinstance(sample, bool) else []

    # expected == "str"
    if isinstance(sample, str):
        return ["identity"]
    return []


def _score_field_candidate(
    fm: FieldMapping,
    cand_rel_path: str,
    raw_vals: list[Any],
    transform: str,
) -> float:
    transformed = [apply_transform(v, transform) for v in raw_vals]
    non_null = [v for v in transformed if v is not None]
    if not non_null:
        return 0.0

    fp = fm.fingerprint
    expected_type = fp.inferred_type
    # Strict type compatibility gate
    valid_typed = 0
    for v in non_null:
        vt = _type_of_val(v)
        if vt == expected_type or (expected_type == "float" and vt == "int"):
            valid_typed += 1
    if valid_typed / len(non_null) < 0.8:
        return 0.0

    score = 0.12  # Base score for passing type gate

    # 1. Historical sample value overlap (strongest anchor when records overlap)
    if fp.sample_values:
        old_set = {str(v).strip().lower() for v in fp.sample_values if v is not None}
        new_set = {str(v).strip().lower() for v in non_null}
        overlap = len(old_set & new_set)
        if overlap > 0:
            score += min(0.50, 0.25 + 0.12 * overlap)
        elif expected_type in ("int", "float"):
            # Numeric exact match within epsilon
            old_nums = [float(v) for v in fp.sample_values if isinstance(v, (int, float))]
            new_nums = [float(v) for v in non_null if isinstance(v, (int, float))]
            num_hits = sum(1 for on in old_nums if any(abs(on - nn) < 1e-4 for nn in new_nums))
            if num_hits > 0:
                score += min(0.45, 0.22 + 0.12 * num_hits)

    # 2. Structural prefix & pattern signature (e.g. "ORD-", ISO dates, emails)
    cand_prefix = infer_prefix_hint(non_null)
    if fp.prefix_hint:
        if cand_prefix == fp.prefix_hint or any(
            isinstance(v, str) and v.startswith(fp.prefix_hint) for v in non_null
        ):
            score += 0.35
        else:
            score -= 0.15

    cand_pattern = infer_pattern_kind(non_null)
    if fp.pattern_kind and cand_pattern:
        if fp.pattern_kind == cand_pattern:
            score += 0.16
        elif {fp.pattern_kind, cand_pattern} & {"iso_date", "email", "url", "id_code"}:
            score -= 0.12

    # 3. Key stem & domain synonym similarity
    old_tokens = _stem_tokens(set(fp.source_key_tokens) | set(tokenize_key(fm.target_field)))
    cand_tokens = _stem_tokens(set(tokenize_key(cand_rel_path)))
    if old_tokens and cand_tokens:
        direct_overlap = len(old_tokens & cand_tokens) / max(1, len(old_tokens | cand_tokens))
        syn_overlap = len(_expand_synonyms(old_tokens) & _expand_synonyms(cand_tokens))
        if direct_overlap > 0:
            score += 0.28 * direct_overlap + 0.08
        elif syn_overlap > 0:
            score += 0.18

    # 4. Numeric magnitude proximity (separates quantities 1..5 vs prices 99..999 vs timestamps)
    if expected_type in ("int", "float") and fp.numeric_range:
        lo, hi = fp.numeric_range
        old_mid = max(1e-3, (abs(lo) + abs(hi)) / 2.0)
        nums = [abs(float(v)) for v in non_null if isinstance(v, (int, float))]
        if nums:
            new_mid = max(1e-3, sum(nums) / len(nums))
            log_diff = abs(math.log10(new_mid) - math.log10(old_mid))
            if log_diff <= 0.5:
                score += 0.20
            elif log_diff <= 1.0:
                score += 0.10
            elif log_diff >= 2.0:
                score -= 0.20

    return round(score, 4)


_MIN_AMBIGUITY_MARGIN = 0.08
_HIGH_CONFIDENCE_BYPASS = 0.72


def _structural_fingerprint_heal(
    fossil: Fossil,
    unpacked: list[tuple[Any, Any]],
) -> tuple[Fossil | None, str]:
    """Attempt $0-token deterministic healing with strict ambiguity refusal guard."""
    best_total = 0.0
    best_candidate: tuple[str, str, list[FieldMapping], list[dict[str, Any]]] | None = None
    last_ambiguity_reason: str | None = None

    for source_kind, root in unpacked:
        for list_path, records in iter_object_arrays(root):
            if len(records) < fossil.contract.min_records:
                continue

            sample_rows = records[:30]
            flattened_rows = [flatten_record_leaves(r) for r in sample_rows]
            all_cand_paths: list[str] = []
            seen_paths: set[str] = set()
            for row in flattened_rows:
                for p in row:
                    if p not in seen_paths:
                        seen_paths.add(p)
                        all_cand_paths.append(p)

            if not all_cand_paths:
                continue

            raw_by_path: dict[str, list[Any]] = {
                p: [row.get(p) for row in flattened_rows] for p in all_cand_paths
            }

            # Track best score per (field_idx, cand_path) to detect near-tie ambiguity
            per_field_ranked: dict[int, list[tuple[float, str, str]]] = {}
            scored_pairs: list[tuple[float, int, str, str]] = []
            for f_idx, fm in enumerate(fossil.extraction.fields):
                field_opts: list[tuple[float, str, str]] = []
                for c_path in all_cand_paths:
                    c_vals = raw_by_path[c_path]
                    best_for_path: tuple[float, str] | None = None
                    for tfm in _candidate_transforms_for_field(fm, c_vals):
                        sc = _score_field_candidate(fm, c_path, c_vals, tfm)
                        if sc >= 0.35 and (best_for_path is None or sc > best_for_path[0]):
                            best_for_path = (sc, tfm)
                    if best_for_path is not None:
                        field_opts.append((best_for_path[0], c_path, best_for_path[1]))
                        scored_pairs.append((best_for_path[0], f_idx, c_path, best_for_path[1]))
                field_opts.sort(key=lambda x: x[0], reverse=True)
                per_field_ranked[f_idx] = field_opts

            scored_pairs.sort(key=lambda item: item[0], reverse=True)
            assigned_fields: dict[int, tuple[str, str, float]] = {}
            used_paths: set[str] = set()

            for sc, f_idx, c_path, tfm in scored_pairs:
                if f_idx in assigned_fields or c_path in used_paths:
                    continue
                assigned_fields[f_idx] = (c_path, tfm, sc)
                used_paths.add(c_path)

            # Every required field must be confidently & unambiguously matched
            all_required_ok = True
            for f_idx, fm in enumerate(fossil.extraction.fields):
                if fm.required and f_idx not in assigned_fields:
                    all_required_ok = False
                    break
                if f_idx in assigned_fields:
                    chosen_path, _, chosen_sc = assigned_fields[f_idx]
                    # Ambiguity Guard: reject blind guesses when runner-up field is nearly tied
                    # (ignore exact positional duplicate aliases like col_1 vs header name)
                    chosen_vals = raw_by_path[chosen_path]
                    runners_up = [
                        (alt_sc, alt_path)
                        for alt_sc, alt_path, _ in per_field_ranked.get(f_idx, [])
                        if alt_path != chosen_path and raw_by_path[alt_path] != chosen_vals
                    ]
                    if (
                        runners_up
                        and chosen_sc < _HIGH_CONFIDENCE_BYPASS
                        and (chosen_sc - runners_up[0][0]) < _MIN_AMBIGUITY_MARGIN
                    ):
                        alt_sc, alt_path = runners_up[0]
                        last_ambiguity_reason = (
                            f"Ambiguous drift on field {fm.target_field!r}: "
                            f"{chosen_path!r} ({chosen_sc:.2f}) vs {alt_path!r} ({alt_sc:.2f}) "
                            f"within margin {_MIN_AMBIGUITY_MARGIN} — refusing blind 0-token guess"
                        )
                        all_required_ok = False
                        break

            if not all_required_ok:
                continue

            total_score = sum(v[2] for v in assigned_fields.values())
            if total_score > best_total:
                new_mappings: list[FieldMapping] = []
                for f_idx, old_fm in enumerate(fossil.extraction.fields):
                    if f_idx in assigned_fields:
                        new_rel, new_tfm, _ = assigned_fields[f_idx]
                        refreshed_fp = build_fingerprint(records, new_rel, new_tfm)
                        if not refreshed_fp.prefix_hint and old_fm.fingerprint.prefix_hint:
                            refreshed_fp.prefix_hint = old_fm.fingerprint.prefix_hint
                        new_mappings.append(
                            FieldMapping(
                                target_field=old_fm.target_field,
                                source_rel_path=new_rel,
                                transform=new_tfm,
                                required=old_fm.required,
                                fingerprint=refreshed_fp,
                            )
                        )
                    else:
                        new_mappings.append(copy.deepcopy(old_fm))

                best_total = total_score
                best_candidate = (source_kind.value, list_path, new_mappings, records)

    if best_candidate is None:
        return None, (
            last_ambiguity_reason
            or "0-token fingerprint healer could not confidently align all required fields"
        )

    new_source_kind, new_list_path, new_mappings, _ = best_candidate
    healed = copy.deepcopy(fossil)
    diffs: list[str] = []

    if healed.extraction.source_kind != new_source_kind:
        diffs.append(f"source_kind: {healed.extraction.source_kind} -> {new_source_kind}")
    if healed.extraction.record_list_path != new_list_path:
        diffs.append(f"container: {healed.extraction.record_list_path} -> {new_list_path}")

    for old_fm, new_fm in zip(healed.extraction.fields, new_mappings, strict=True):
        if (old_fm.source_rel_path, old_fm.transform) != (new_fm.source_rel_path, new_fm.transform):
            diffs.append(
                f"{old_fm.target_field}: {old_fm.source_rel_path}({old_fm.transform}) "
                f"-> {new_fm.source_rel_path}({new_fm.transform})"
            )

    healed.extraction = ExtractionSpec(
        source_kind=new_source_kind,
        record_list_path=new_list_path,
        fields=new_mappings,
    )
    healed.updated_at = utc_now_iso()
    healed.compile_stats["heal_count"] = int(healed.compile_stats.get("heal_count", 0)) + 1
    healed.compile_stats["last_heal_strategy"] = "fingerprint_0token"

    summary = "; ".join(diffs) if diffs else "re-validated existing extraction paths"
    return healed, summary


def _truncate_skeleton(node: Any, depth: int = 0) -> Any:
    """Create a compact (<800 token) payload skeleton for optional LLM semantic healing."""
    if depth > 5:
        return "..."
    if isinstance(node, list):
        return [_truncate_skeleton(x, depth + 1) for x in node[:2]]
    if isinstance(node, dict):
        return {str(k): _truncate_skeleton(v, depth + 1) for k, v in list(node.items())[:25]}
    if isinstance(node, str) and len(node) > 80:
        return node[:77] + "..."
    return node


def _default_openai_compatible_call(system_prompt: str, user_prompt: str) -> tuple[str, int]:
    api_key = os.environ.get("WEBFOSSIL_LLM_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("WEBFOSSIL_LLM_API_KEY is not configured")
    base_url = os.environ.get("WEBFOSSIL_LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.environ.get("WEBFOSSIL_LLM_MODEL", "gpt-4o-mini")

    payload = json.dumps(
        {
            "model": model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20.0) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    content = str(data["choices"][0]["message"]["content"])
    tokens = int(data.get("usage", {}).get("total_tokens", 0))
    return content, tokens


def _llm_semantic_heal(
    fossil: Fossil,
    unpacked: list[tuple[Any, Any]],
    llm_fn: LlmCompletionFn,
) -> tuple[Fossil | None, str, int]:
    source_kind, root = unpacked[0]
    skeleton = _truncate_skeleton(root)
    old_spec = {
        "record_list_path": fossil.extraction.record_list_path,
        "fields": [
            {
                "target_field": f.target_field,
                "old_rel_path": f.source_rel_path,
                "expected_type": f.fingerprint.inferred_type,
                "sample_values": f.fingerprint.sample_values[:2],
            }
            for f in fossil.extraction.fields
        ],
    }

    sys_prompt = (
        "You repair drifted JSON extraction mappings. Return strict JSON only with keys: "
        '{"record_list_path": "$.path.to.array[*]", "fields": '
        '[{"target_field": "...", "source_rel_path": "...", '
        '"transform": "identity|div_100|to_float|to_int"}]}.'
    )
    user_prompt = (
        f"Goal: {fossil.goal}\n"
        f"Previous extraction spec:\n{json.dumps(old_spec, ensure_ascii=False)}\n"
        f"New payload skeleton:\n{json.dumps(skeleton, ensure_ascii=False)}"
    )

    raw_reply, tokens_used = llm_fn(sys_prompt, user_prompt)
    patch = json.loads(raw_reply)

    patch_by_target = {str(f["target_field"]): f for f in patch.get("fields", [])}
    healed = copy.deepcopy(fossil)
    new_list_path = str(patch.get("record_list_path", healed.extraction.record_list_path))
    diffs: list[str] = []

    if new_list_path != healed.extraction.record_list_path:
        diffs.append(f"container: {healed.extraction.record_list_path} -> {new_list_path}")

    new_mappings: list[FieldMapping] = []
    for old_fm in healed.extraction.fields:
        p_item = patch_by_target.get(old_fm.target_field)
        if p_item:
            new_rel = str(p_item["source_rel_path"])
            new_tfm = str(p_item.get("transform", "identity"))
            if (new_rel, new_tfm) != (old_fm.source_rel_path, old_fm.transform):
                diffs.append(
                    f"{old_fm.target_field}: {old_fm.source_rel_path}({old_fm.transform}) "
                    f"-> {new_rel}({new_tfm})"
                )
            updated_fm = copy.deepcopy(old_fm)
            updated_fm.source_rel_path = new_rel
            updated_fm.transform = new_tfm
            new_mappings.append(updated_fm)
        else:
            new_mappings.append(copy.deepcopy(old_fm))

    healed.extraction = ExtractionSpec(
        source_kind=source_kind.value,
        record_list_path=new_list_path,
        fields=new_mappings,
    )
    healed.updated_at = utc_now_iso()
    healed.compile_stats["heal_count"] = int(healed.compile_stats.get("heal_count", 0)) + 1
    healed.compile_stats["last_heal_strategy"] = "llm_semantic"

    return healed, ("; ".join(diffs) or "LLM semantic mapping patch"), tokens_used


def _verify_candidate(candidate: Fossil, raw_body: str, mime_type: str) -> bool:
    unpacked_root, projected = project_records_from_body(candidate, raw_body, mime_type)
    diag = evaluate_contract(
        candidate.contract,
        status_code=200,
        final_url=candidate.request.url,
        original_url=candidate.request.url,
        raw_body=raw_body,
        unpacked_root=unpacked_root,
        records=projected,
    )
    return diag.ok


def _atomic_persist_with_backup(fossil: Fossil, persist_path: str | Path) -> str | None:
    target = Path(persist_path)
    backup_str: str | None = None
    if target.exists():
        hist_dir = target.parent / ".history"
        hist_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        bak = hist_dir / f"{target.stem}.{stamp}.bak.json"
        shutil.copy2(target, bak)
        backup_str = str(bak)
    fossil.save(target)
    return backup_str


def heal_fossil_from_payload(
    fossil: Fossil,
    *,
    raw_body: str,
    mime_type: str = "",
    persist_path: str | Path | None = None,
    prefer_llm: bool = False,
    llm_fn: LlmCompletionFn | None = None,
) -> HealOutcome:
    """Repair a drifted Fossil against a new payload, verifying contract before committing."""
    unpacked = unpack_payloads(raw_body, mime_type)
    if not unpacked:
        return HealOutcome(
            ok=False,
            strategy_used="none",
            summary="Cannot heal: new response contains no unpackable structured JSON/SSR payload",
        )

    # Tier A: $0-token deterministic topological & fingerprint healing
    fp_reason = "0-token fingerprint healer skipped"
    if not prefer_llm:
        cand_fossil, summary = _structural_fingerprint_heal(fossil, unpacked)
        fp_reason = summary
        if cand_fossil is not None and _verify_candidate(cand_fossil, raw_body, mime_type):
            backup = (
                _atomic_persist_with_backup(cand_fossil, persist_path) if persist_path else None
            )
            return HealOutcome(
                ok=True,
                strategy_used="fingerprint_0token",
                summary=summary,
                updated_fossil=cand_fossil,
                tokens_used=0,
                backup_path=backup,
            )

    # Tier B: Optional pluggable LLM semantic healing
    active_llm = llm_fn
    if active_llm is None and os.environ.get("WEBFOSSIL_LLM_API_KEY", "").strip():
        active_llm = _default_openai_compatible_call

    if active_llm is not None:
        try:
            cand_llm, llm_summary, tokens = _llm_semantic_heal(fossil, unpacked, active_llm)
            if cand_llm is not None and _verify_candidate(cand_llm, raw_body, mime_type):
                backup = (
                    _atomic_persist_with_backup(cand_llm, persist_path) if persist_path else None
                )
                return HealOutcome(
                    ok=True,
                    strategy_used="llm_semantic",
                    summary=llm_summary,
                    updated_fossil=cand_llm,
                    tokens_used=tokens,
                    backup_path=backup,
                )
            return HealOutcome(
                ok=False,
                strategy_used="llm_semantic",
                summary="LLM patch rejected: failed DataContract verification gate",
                tokens_used=tokens,
            )
        except Exception as exc:
            return HealOutcome(
                ok=False,
                strategy_used="llm_semantic",
                summary=f"LLM semantic heal failed: {exc}",
            )

    return HealOutcome(
        ok=False,
        strategy_used="none",
        summary=f"{fp_reason} (set WEBFOSSIL_LLM_API_KEY for semantic LLM fallback)",
    )

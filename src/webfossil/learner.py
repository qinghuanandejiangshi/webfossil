"""Sample-free `learn` workflow: synthesizes anchor samples from natural-language goals.

Hardened with variance/entropy column scoring, nesting-depth penalties, and noise-key filtering
so 80-field API objects (like GitHub's repository schema) select `stargazers_count` & `html_url`
instead of constant `score=1.0` or nested `owner.avatar_url`.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any

from webfossil.compiler import compile_fossil, tokenize_key
from webfossil.healer import LlmCompletionFn, _default_openai_compatible_call
from webfossil.models import CapturedExchange, Fossil, PayloadSourceKind
from webfossil.payload import flatten_record_leaves, iter_object_arrays, unpack_exchange_payloads

# (canonical_name, goal_triggers, primary_stems, secondary_stems)
_INTENT_CONCEPTS: tuple[tuple[str, tuple[str, ...], tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "id",
        ("单号", "订单号", "编号", "工单", "id", "order", "sku", "code", "sn", "ticket"),
        ("order_no", "order_sn", "refund_sn", "id", "no", "sn", "sku", "code"),
        ("num", "number", "uid", "key", "row_id"),
    ),
    (
        "title",
        (
            "标题",
            "名称",
            "商品名",
            "项目",
            "仓库",
            "文章",
            "title",
            "name",
            "repo",
            "headline",
            "subject",
        ),
        ("full_name", "title", "titleline", "name", "headline", "subject", "h2"),
        ("label", "repo", "item", "summary"),
    ),
    (
        "amount",
        (
            "金额",
            "价格",
            "总价",
            "退款额",
            "费用",
            "薪资",
            "amount",
            "price",
            "cost",
            "fare",
            "pay",
            "fee",
        ),
        ("amount", "price", "pay", "cents", "yuan", "usd", "fare", "total"),
        ("fee", "cost", "money"),
    ),
    (
        "reason",
        (
            "原因",
            "理由",
            "备注",
            "说明",
            "描述",
            "简介",
            "评论",
            "reason",
            "note",
            "comment",
            "description",
        ),
        ("reason", "buyer_reason", "description", "remark", "note", "comment"),
        ("desc", "detail", "msg", "content"),
    ),
    (
        "status",
        ("状态", "进度", "阶段", "status", "state", "stage"),
        ("status", "state"),
        ("phase", "stage"),
    ),
    (
        "user",
        (
            "用户",
            "买家",
            "客户",
            "作者",
            "负责人",
            "卖家",
            "user",
            "buyer",
            "author",
            "owner",
            "customer",
        ),
        ("buyer", "author", "hnuser", "username", "owner", "user", "customer"),
        ("member", "seller", "creator", "login"),
    ),
    (
        "stars",
        ("星标", "star", "stars", "stargazers"),
        ("stargazers_count", "stargazers", "stars", "star"),
        ("watchers_count", "score", "points"),
    ),
    (
        "score",
        ("评分", "分数", "点赞", "热度", "积分", "score", "points", "votes", "rating"),
        ("points", "votes", "likes", "rating", "score"),
        ("count", "rank"),
    ),
    (
        "url",
        ("链接", "网址", "地址", "url", "link", "href"),
        ("html_url", "href", "titleline_href", "link", "url"),
        ("homepage", "uri"),
    ),
    (
        "created_at",
        (
            "时间",
            "日期",
            "创建时间",
            "提交时间",
            "发布时间",
            "time",
            "date",
            "created",
            "timestamp",
        ),
        (
            "created_at",
            "submitted_time",
            "updated_at",
            "published_at",
            "publish_time",
            "pubtime",
            "pubtimestr",
            "date",
            "time",
            "age",
        ),
        ("at", "ts", "timestamp"),
    ),
)

_NOISE_URL_OR_META_TOKENS = frozenset(
    {
        "avatar",
        "avatar_url",
        "gravatar",
        "icon",
        "logo",
        "followers_url",
        "following_url",
        "gists_url",
        "starred_url",
        "subscriptions_url",
        "organizations_url",
        "repos_url",
        "events_url",
        "received_events_url",
        "hooks_url",
        "keys_url",
        "node_id",
        "sponsor",
    }
)

_NAV_NOISE_PATH_MARKERS = ("nav", "menu", "footer", "header", "sidebar", "breadcrumb", "linklist")


@dataclass(slots=True)
class _TableCandidate:
    exchange: CapturedExchange
    source_kind: PayloadSourceKind
    list_path: str
    records: list[dict[str, Any]]
    flattened_sample: list[dict[str, Any]]
    richness_score: float


_CURRENCY_VAL_RE = re.compile(
    r"^(?:[\$¥€£]\s*-?\d[\d,]*(?:\.\d+)?|-?\d[\d,]*(?:\.\d+)?\s*(?:元|美元|USD|EUR|GBP|CNY|RMB))$",
    re.IGNORECASE,
)
_DATE_OR_REL_TIME_RE = re.compile(
    r"^(?:\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?|\d+\s*(?:sec|min|hour|day|week|month|year)s?\s*ago|"
    r"\d+\s*(?:秒|分钟|小时|天|周|个月|年)前|[A-Z][a-z]{2}\s+\d{1,2},?\s+\d{4})",
    re.IGNORECASE,
)
_METRIC_COUNT_VAL_RE = re.compile(
    r"^(?:\d[\d,]*(?:\.\d+)?\s*[kKmM]?|\d[\d,]*\s*(?:points?|stars?|votes?|likes?|downloads?))$",
    re.IGNORECASE,
)
_STATIC_ASSET_URL_RE = re.compile(
    r"\.(?:png|jpg|jpeg|gif|svg|webp|ico|css|js)(?:\?|$)", re.IGNORECASE
)


def _value_morphology_bonus(canonical_name: str, rel_path: str, vals: list[Any]) -> float:
    """Infer column semantics purely from value shapes when keys are opaque (Tailwind/minified)."""
    str_vals = [str(v).strip() for v in vals if v not in (None, "")]
    if not str_vals:
        return 0.0
    n = len(str_vals)
    tail = rel_path.split(".")[-1].lower()

    if canonical_name == "amount":
        curr_ratio = sum(1 for s in str_vals if _CURRENCY_VAL_RE.match(s)) / n
        return 4.8 if curr_ratio >= 0.6 else 0.0

    if canonical_name == "url":
        url_ratio = (
            sum(
                1
                for s in str_vals
                if s.startswith(("http://", "https://", "/"))
                and len(s) > 2
                and not _STATIC_ASSET_URL_RE.search(s)
            )
            / n
        )
        return 3.6 if url_ratio >= 0.7 else 0.0

    if canonical_name == "created_at":
        if tail.startswith("time_") or "datetime" in tail:
            return 4.5
        dt_ratio = sum(1 for s in str_vals if _DATE_OR_REL_TIME_RE.match(s)) / n
        return 4.2 if dt_ratio >= 0.6 else 0.0

    if canonical_name == "title":
        if tail.startswith(("h1", "h2", "h3", "h4")) and not tail.endswith("_href"):
            return 4.2
        non_url_text = [
            s
            for s in str_vals
            if 5 <= len(s) <= 140
            and not s.startswith(("http://", "https://", "/"))
            and not _METRIC_COUNT_VAL_RE.match(s)
            and not _DATE_OR_REL_TIME_RE.match(s)
        ]
        if len(non_url_text) / n >= 0.8 and len(set(non_url_text)) == len(non_url_text):
            return 2.2
        return 0.0

    if canonical_name in ("stars", "score"):
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
            return 1.6
        metric_ratio = sum(1 for s in str_vals if _METRIC_COUNT_VAL_RE.match(s)) / n
        if metric_ratio >= 0.7 and not tail.endswith("_href"):
            return 2.4
        return 0.0

    return 0.0


def _detect_requested_concepts(goal: str) -> list[tuple[str, set[str], set[str]]]:
    goal_lower = goal.lower()
    goal_tokens = set(tokenize_key(goal))
    matched: list[tuple[str, set[str], set[str]]] = []
    for canonical_name, triggers, primary, secondary in _INTENT_CONCEPTS:
        hit = False
        for trig in triggers:
            if re.fullmatch(r"[a-z0-9_]+", trig):
                if trig in goal_tokens or trig in goal_lower.split():
                    hit = True
                    break
            elif trig in goal_lower:
                hit = True
                break
        if hit:
            matched.append((canonical_name, set(primary), set(secondary)))
    return matched


def _consensus_keys_and_medoid_row(rows: list[dict[str, Any]]) -> tuple[list[str], dict[str, Any]]:
    """Select common schema keys across rows and pick the most representative (non-ad) row."""
    key_freq: dict[str, int] = {}
    for r in rows:
        for k, v in r.items():
            if v not in (None, ""):
                key_freq[k] = key_freq.get(k, 0) + 1

    min_freq = 2 if len(rows) >= 3 else 1
    common_keys = [k for k, cnt in key_freq.items() if cnt >= min_freq]
    if not common_keys:
        common_keys = list(rows[0].keys())

    common_set = set(common_keys)
    best_row = max(
        rows,
        key=lambda r: sum(1 for k in common_set if r.get(k) not in (None, "")),
    )
    return common_keys, best_row


def _collect_ranked_tables(
    exchanges: list[CapturedExchange],
    goal: str,
) -> list[_TableCandidate]:
    requested_concepts = _detect_requested_concepts(goal)
    goal_tokens = set(tokenize_key(goal))
    candidates: list[_TableCandidate] = []

    for ex in exchanges:
        if ex.status_code >= 400:
            continue
        for source_kind, root in unpack_exchange_payloads(ex):
            for list_path, records in iter_object_arrays(root):
                if not records:
                    continue
                flat_rows = [flatten_record_leaves(r) for r in records[:15]]
                non_empty_rows = [r for r in flat_rows if len(r) >= 2]
                if not non_empty_rows:
                    continue

                all_keys, _ = _consensus_keys_and_medoid_row(non_empty_rows)
                key_token_pool: set[str] = set()
                for k in all_keys:
                    key_token_pool.update(tokenize_key(k))

                concept_hits = 0.0
                for _, primary, secondary in requested_concepts:
                    if key_token_pool & primary:
                        concept_hits += 1.0
                    elif key_token_pool & secondary:
                        concept_hits += 0.6

                direct_goal_hits = len(goal_tokens & key_token_pool)

                # Penalize obvious site navigation/footer link lists
                path_lower = list_path.lower()
                nav_penalty = 25.0 if any(m in path_lower for m in _NAV_NOISE_PATH_MARKERS) else 0.0

                # Penalize outer page-section wrappers (e.g. 2 huge layout boxes with 60+ leaves)
                avg_leaf_count = sum(len(r) for r in non_empty_rows) / len(non_empty_rows)
                wrapper_penalty = 35.0 if (len(records) <= 3 and avg_leaf_count > 35) else 0.0

                row_bonus = min(len(records), 30) * 1.6 if len(records) >= 2 else -8.0
                col_bonus = min(len(all_keys), 14) * 1.3
                source_bonus = (
                    6.0
                    if source_kind == PayloadSourceKind.JSON
                    else (3.0 if source_kind != PayloadSourceKind.HTML_DOM else 0.0)
                )
                score = round(
                    concept_hits * 25.0
                    + direct_goal_hits * 10.0
                    + row_bonus
                    + col_bonus
                    + source_bonus
                    - nav_penalty
                    - wrapper_penalty,
                    3,
                )

                candidates.append(
                    _TableCandidate(
                        exchange=ex,
                        source_kind=source_kind,
                        list_path=list_path,
                        records=records,
                        flattened_sample=non_empty_rows,
                        richness_score=score,
                    )
                )

    candidates.sort(key=lambda c: c.richness_score, reverse=True)
    return candidates


def _score_column_for_concept(
    rel_path: str,
    rows: list[dict[str, Any]],
    canonical_name: str,
    primary_stems: set[str],
    secondary_stems: set[str],
    goal: str,
) -> float:
    tail_key = rel_path.split(".")[-1].lower()
    p_tokens = set(tokenize_key(rel_path)) | {tail_key}

    prim_hits = len(p_tokens & primary_stems)
    sec_hits = len(p_tokens & secondary_stems)
    vals = [r.get(rel_path) for r in rows if r.get(rel_path) not in (None, "")]
    if not vals:
        return -999.0

    morph_bonus = _value_morphology_bonus(canonical_name, rel_path, vals)
    if prim_hits == 0 and sec_hits == 0 and morph_bonus <= 0:
        return -999.0

    score = prim_hits * 4.0 + sec_hits * 1.5 + morph_bonus

    # 1. Nesting depth penalty: top-level fields (`html_url`) beat nested (`owner.avatar_url`)
    depth = rel_path.count(".")
    score -= depth * 1.8

    # 2. Noise sub-key penalty (avatars, API template URLs containing `{...}`, sponsor buttons)
    goal_lower = goal.lower()
    if (p_tokens & _NOISE_URL_OR_META_TOKENS) and "avatar" not in goal_lower and "头像" not in goal:
        score -= 4.5

    first_val = vals[0]
    if isinstance(first_val, bool) and canonical_name != "status":
        score -= 6.0
    # Penalize GitHub REST template URLs like "https://api.github.com/repos/.../issues{/number}"
    if isinstance(first_val, str) and ("{/" in first_val or "api.github.com/" in first_val):
        if canonical_name == "url":
            score -= 3.5

    # For `url` concept, strongly prefer primary heading/title links and demote auth/action links
    if canonical_name == "url":
        if isinstance(first_val, str) and (
            first_val.startswith(("http://", "https://", "/")) or "href" in tail_key
        ):
            score += 2.5
            if any(
                h in tail_key for h in ("title", "h1", "h2", "h3", "headline", "html_url", "repo")
            ):
                score += 3.0
            if isinstance(first_val, str) and any(
                act in first_val.lower()
                for act in ("/login", "return_to=", "vote?", "/sponsors/", "user?id=")
            ):
                score -= 5.0
        else:
            score -= 3.0

    # 3. Row-variance bonus: real metrics vary across rows; dummy `score=1.0` stays constant!
    if len(vals) >= 2:
        distinct_count = len({str(v) for v in vals})
        if distinct_count > 1:
            score += 2.0 + min(1.5, distinct_count * 0.25)
        else:
            score -= 1.8

    return round(score, 4)


def _heuristic_synthesize_samples(
    cand: _TableCandidate,
    goal: str,
) -> list[dict[str, Any]]:
    """Synthesize clean anchor sample(s) at $0 token cost from the consensus medoid row."""
    rows = cand.flattened_sample
    consensus_keys, rep_row = _consensus_keys_and_medoid_row(rows)
    requested = _detect_requested_concepts(goal)
    want_yuan = (
        "元" in goal or "yuan" in goal.lower() or "usd" in goal.lower() or "dollar" in goal.lower()
    )

    sample: dict[str, Any] = {}
    used_paths: set[str] = set()

    for canonical_name, primary, secondary in requested:
        best_path: str | None = None
        best_score = -100.0
        for rel_path in consensus_keys:
            val = rep_row.get(rel_path)
            if rel_path in used_paths or val is None or val == "":
                continue
            col_sc = _score_column_for_concept(
                rel_path,
                rows,
                canonical_name,
                primary,
                secondary,
                goal,
            )
            if col_sc > best_score:
                best_score = col_sc
                best_path = rel_path

        if best_path is not None and best_score > 0:
            used_paths.add(best_path)
            val = rep_row[best_path]
            if (
                canonical_name == "amount"
                and want_yuan
                and "cent" in best_path.lower()
                and isinstance(val, int)
                and not isinstance(val, bool)
            ):
                val = round(val / 100.0, 2)
            sample[canonical_name] = val

    if len(sample) < 2:
        for rel_path in consensus_keys:
            val = rep_row.get(rel_path)
            if rel_path in used_paths or val is None or val == "":
                continue
            if re.fullmatch(r"col_\d+", rel_path) and len(consensus_keys) > 2:
                continue
            if set(tokenize_key(rel_path)) & _NOISE_URL_OR_META_TOKENS:
                continue
            alias = rel_path.replace(".", "_").replace("[0]", "")
            sample[alias] = val
            used_paths.add(rel_path)
            if len(sample) >= 6:
                break

    return [sample]


def _llm_synthesize_samples(
    top_candidates: list[_TableCandidate],
    goal: str,
    llm_fn: LlmCompletionFn,
) -> tuple[list[dict[str, Any]], int]:
    digest = [
        {
            "candidate_index": idx,
            "url": c.exchange.url,
            "source_kind": c.source_kind.value,
            "list_path": c.list_path,
            "row_count": len(c.records),
            "sample_rows": [
                {k: v for k, v in list(r.items())[:35]} for r in c.flattened_sample[:2]
            ],
        }
        for idx, c in enumerate(top_candidates[:4])
    ]
    sys_prompt = (
        "Select the best data array matching the user's goal and output 1 anchor sample row "
        "mapping clean snake_case target field names to exact values from sample_rows[0] "
        "(convert integer cents to float dollars/yuan ONLY if the key indicates cents and the "
        "user asked for currency). "
        'Return strict JSON: {"sample": {"field_name": "value_from_row_0"}}.'
    )
    user_prompt = f"Goal: {goal}\nCandidates:\n{json.dumps(digest, ensure_ascii=False)}"
    raw_reply, tokens = llm_fn(sys_prompt, user_prompt)
    parsed = json.loads(raw_reply)
    sample_obj = parsed.get("sample")
    if not isinstance(sample_obj, dict) or not sample_obj:
        raise ValueError("LLM did not return a non-empty 'sample' dictionary")
    return [sample_obj], tokens


def learn_fossil(
    exchanges: list[CapturedExchange],
    *,
    name: str,
    goal: str,
    origin_page_url: str | None = None,
    use_llm: bool = True,
    llm_fn: LlmCompletionFn | None = None,
    prefer_browser: bool = False,
) -> tuple[Fossil, dict[str, Any]]:
    """One-step autonomous compilation from natural-language goal without manual sample anchors."""
    ranked_tables = _collect_ranked_tables(exchanges, goal)
    if not ranked_tables:
        raise ValueError(
            "No structured JSON, SSR hydration, or HTML table/list candidates found in traffic."
        )

    tokens_used = 0
    strategy = "heuristic_0token"
    warnings: list[str] = []
    active_llm = llm_fn
    if active_llm is None and use_llm and os.environ.get("WEBFOSSIL_LLM_API_KEY", "").strip():
        active_llm = _default_openai_compatible_call

    inferred_samples: list[dict[str, Any]] | None = None
    if active_llm is not None:
        try:
            inferred_samples, tokens_used = _llm_synthesize_samples(ranked_tables, goal, active_llm)
            strategy = "llm_anchor"
        except Exception as exc:
            warnings.append(f"LLM anchor synthesis failed ({exc}), fell back to heuristic")
            inferred_samples = None

    if not inferred_samples:
        if (
            len(ranked_tables) >= 2
            and ranked_tables[0].exchange.url != ranked_tables[1].exchange.url
            and (ranked_tables[0].richness_score - ranked_tables[1].richness_score) < 5.0
        ):
            warnings.append(
                f"Close candidate tie between {ranked_tables[0].exchange.url} and "
                f"{ranked_tables[1].exchange.url}; pass `compile --sample-text` if table is wrong."
            )
        inferred_samples = _heuristic_synthesize_samples(ranked_tables[0], goal)
        strategy = "heuristic_0token"

    fossil = compile_fossil(
        exchanges,
        name=name,
        goal=goal,
        samples=inferred_samples,
        origin_page_url=origin_page_url,
        prefer_browser=prefer_browser,
    )
    fossil.compile_stats["learn_strategy"] = strategy
    fossil.compile_stats["learn_tokens_used"] = tokens_used
    return fossil, {
        "strategy": strategy,
        "tokens_used": tokens_used,
        "inferred_sample": inferred_samples[0],
        "warnings": warnings,
    }

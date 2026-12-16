#!/usr/bin/env python3
"""Reproducible multi-architecture wild-web live benchmark matrix (12+ public targets)."""

from __future__ import annotations

import json
import tempfile

from webfossil.browser import find_chromium_binary, launch_debug_browser, stop_debug_browser
from webfossil.capture import capture_via_cdp
from webfossil.learner import learn_fossil
from webfossil.models import CapturedExchange
from webfossil.runner import StdlibHttpTransport, run_fossil


def main() -> int:
    tx = StdlibHttpTransport()
    passed = 0
    total = 0

    def report(name: str, arch: str, ok: bool, count: int, src: str, sample: object) -> None:
        nonlocal passed, total
        total += 1
        good = ok and count > 0
        if good:
            passed += 1
        tag = "PASS" if good else "FAIL"
        print(f"[{tag}] {name:<30} | {arch:<23} | src={src:<13} | rows={count}")
        if sample:
            print("       sample:", json.dumps(sample, ensure_ascii=False)[:160])

    # 1. Pure SPA via real local Chrome CDP (if Chrome is installed)
    if find_chromium_binary():
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as prof:
            launch_debug_browser(port=19229, profile_dir=prof, headless=True, wait_sec=10.0)
            try:
                spa_ex = capture_via_cdp(
                    "http://127.0.0.1:19229",
                    navigate_url="https://crates.io/",
                    duration_sec=4.5,
                )
            finally:
                stop_debug_browser("http://127.0.0.1:19229")
        f_spa, _ = learn_fossil(spa_ex, name="crates", goal="提取包名称和描述", use_llm=False)
        r_spa = run_fossil(f_spa, transport=tx)
        report(
            "crates.io (Pure SPA)",
            "Chrome CDP -> L1 HTTP",
            r_spa.ok,
            len(r_spa.records),
            f_spa.extraction.source_kind,
            r_spa.records[0] if r_spa.records else None,
        )

    # 2. Public GraphQL POST + 3-page typed variable auto-pagination
    gql_q = (
        "query ($page: Int, $perPage: Int) { Page(page: $page, perPage: $perPage) { "
        "pageInfo { hasNextPage lastPage } media(type: ANIME, sort: POPULARITY_DESC) { "
        "id title { romaji } averageScore siteUrl } } }"
    )
    gql_body = json.dumps({"query": gql_q, "variables": {"page": 1, "perPage": 4}})
    gql_r = tx.send(
        method="POST",
        url="https://graphql.anilist.co",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        body=gql_body,
        timeout=12.0,
    )
    gql_ex = CapturedExchange(
        exchange_id="gql",
        method="POST",
        url="https://graphql.anilist.co",
        request_headers={"Content-Type": "application/json", "Accept": "application/json"},
        request_body=gql_body,
        response_body=gql_r.body,
        mime_type="application/json",
    )
    f_gql, _ = learn_fossil([gql_ex], name="anilist", goal="提取标题、评分和链接", use_llm=False)
    r_gql = run_fossil(f_gql, transport=tx, max_pages=3)
    report(
        "graphql.anilist.co",
        "POST GraphQL 3-Page",
        r_gql.ok and r_gql.pages_fetched == 3,
        len(r_gql.records),
        f_gql.extraction.source_kind,
        r_gql.records[0] if r_gql.records else None,
    )

    # 3..13 Diverse HTTP/SSR/Islands/XML/HTML public targets
    targets = [
        (
            "huggingface.co/papers",
            "Tailwind + Islands",
            "https://huggingface.co/papers",
            "提取标题和链接",
        ),
        (
            "wikipedia.org (Multi-Table)",
            "10+ HTML Tables",
            "https://en.wikipedia.org/wiki/Programming_languages_used_in_most_popular_websites",
            "提取名称和链接",
        ),
        ("lobste.rs", "Nested Semantic HTML", "https://lobste.rs/", "提取标题、作者、评分和链接"),
        (
            "pypi.org (RSS XML)",
            "RSS 2.0 XML",
            "https://pypi.org/rss/updates.xml",
            "提取标题、描述和链接",
        ),
        (
            "cpython releases.atom",
            "Namespaced Atom XML",
            "https://github.com/python/cpython/releases.atom",
            "提取标题、时间和链接",
        ),
        (
            "github.com/mcp/issues",
            "React embeddedData",
            "https://github.com/modelcontextprotocol/servers/issues",
            "提取标题、状态和编号",
        ),
        ("dev.to", "Ad-skip Portal Cards", "https://dev.to/", "提取标题、作者和链接"),
        (
            "v2ex.com/?tab=tech",
            "Chinese Forum HTML",
            "https://www.v2ex.com/?tab=tech",
            "提取标题、作者和链接",
        ),
        (
            "books.toscrape.com",
            "E-commerce Price Cards",
            "https://books.toscrape.com/",
            "提取商品名称、价格和链接",
        ),
        (
            "registry.npmjs.org",
            "Deep REST JSON",
            "https://registry.npmjs.org/-/v1/search?text=mcp&size=5",
            "提取包名称、描述和链接",
        ),
        (
            "github.com/trending",
            "Primer Complex HTML",
            "https://github.com/trending",
            "提取仓库名称、星标数和链接",
        ),
        (
            "news.ycombinator.com",
            "Split-Row Legacy Table",
            "https://news.ycombinator.com/",
            "提取标题、作者、评分和链接",
        ),
    ]
    for label, arch, url, goal in targets:
        resp = tx.send(
            method="GET",
            url=url,
            headers={
                "Accept": "text/html,application/xhtml+xml,application/xml,application/json;q=0.9"
            },
            body=None,
            timeout=12.0,
        )
        ex = CapturedExchange(
            exchange_id=label,
            method="GET",
            url=url,
            response_body=resp.body,
            mime_type=resp.headers.get("Content-Type", ""),
        )
        f_cur, _ = learn_fossil([ex], name="live-check", goal=goal, use_llm=False)
        r_cur = run_fossil(f_cur, transport=tx)
        report(
            label,
            arch,
            r_cur.ok,
            len(r_cur.records),
            f_cur.extraction.source_kind,
            r_cur.records[0] if r_cur.records else None,
        )

    print(f"\nSummary: {passed}/{total} live wild-web architectures passed ($0 replay tokens).")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())

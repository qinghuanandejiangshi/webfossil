"""Comprehensive tests for HTML DOM normalization/healing, pagination, learn, browser, and MCP."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from webfossil.browser import build_browser_launch_cmd
from webfossil.cli import main as cli_main
from webfossil.compiler import compile_fossil
from webfossil.exporter import export_skill_bundle
from webfossil.healer import heal_fossil_from_payload
from webfossil.learner import learn_fossil
from webfossil.mcp_server import handle_mcp_message, serve_mcp_stdio
from webfossil.models import CapturedExchange, PayloadSourceKind
from webfossil.runner import RawHttpResponse, run_fossil


def test_html_table_and_card_compilation_plus_dom_redesign_healing() -> None:
    html_table = """
    <html><body>
      <table id="leaderboard">
        <tr><th>Rank</th><th>Project</th><th>Stars</th></tr>
        <tr><td>1</td><td><a href="https://github.com/org/webfossil">webfossil</a></td><td>12500</td></tr>
        <tr><td>2</td><td><a href="https://github.com/org/workfs">workfs</a></td><td>9800</td></tr>
      </table>
    </body></html>
    """
    ex = CapturedExchange(
        exchange_id="tbl-1",
        method="GET",
        url="https://news.example.com/trending",
        response_body=html_table,
        mime_type="text/html",
    )
    fossil = compile_fossil(
        [ex],
        name="trending-table",
        goal="Extract trending repos from HTML table",
        samples=[{"repo": "webfossil", "stars": 12500, "url": "https://github.com/org/webfossil"}],
    )
    assert fossil.extraction.source_kind == PayloadSourceKind.HTML_DOM.value
    assert fossil.extraction.record_list_path == "$.tables.leaderboard[*]"

    # Site redesigns HTML table into <div class="repo-item"> cards!
    html_cards_v2 = """
    <html><body>
      <div class="feed">
        <div class="repo-item">
          <a class="repo-link" href="https://github.com/org/webfossil">webfossil</a>
          <span class="star-count">13200</span>
        </div>
        <div class="repo-item">
          <a class="repo-link" href="https://github.com/org/workfs">workfs</a>
          <span class="star-count">10100</span>
        </div>
      </div>
    </body></html>
    """

    class _StaticHtmlTransport:
        def send(self, **kwargs: Any) -> RawHttpResponse:
            return RawHttpResponse(
                status_code=200,
                final_url=str(kwargs["url"]),
                headers={"Content-Type": "text/html"},
                body=html_cards_v2,
            )

    res = run_fossil(fossil, transport=_StaticHtmlTransport(), auto_heal=True)
    assert res.ok
    assert res.healed
    assert res.tokens_used == 0
    assert res.records[0] == {
        "repo": "webfossil",
        "stars": 13200,
        "url": "https://github.com/org/webfossil",
    }


def test_auto_pagination_cursor_offset_and_duplicate_loop_guard() -> None:
    # 1. Cursor pagination stopping on has_more=False
    ex_cur = CapturedExchange(
        exchange_id="cur-1",
        method="GET",
        url="https://api.example.com/events?cursor=init",
        response_body=json.dumps(
            {
                "items": [{"id": "EV-1"}, {"id": "EV-2"}],
                "next_cursor": "c2",
                "has_more": True,
            }
        ),
        mime_type="application/json",
    )
    fossil_cur = compile_fossil(
        [ex_cur],
        name="events-cursor",
        goal="Fetch events",
        samples=[{"id": "EV-1"}],
    )

    class _CursorTransport:
        def __init__(self) -> None:
            self.calls = 0

        def send(self, **kwargs: Any) -> RawHttpResponse:
            self.calls += 1
            url = str(kwargs["url"])
            if "cursor=c2" in url:
                payload = {"items": [{"id": "EV-3"}], "next_cursor": "c3", "has_more": False}
            else:
                payload = {
                    "items": [{"id": "EV-1"}, {"id": "EV-2"}],
                    "next_cursor": "c2",
                    "has_more": True,
                }
            return RawHttpResponse(
                200, url, {"Content-Type": "application/json"}, json.dumps(payload)
            )

    cur_tx = _CursorTransport()
    res_cur = run_fossil(fossil_cur, transport=cur_tx, max_pages=10)
    assert res_cur.ok
    assert res_cur.pages_fetched == 2
    assert cur_tx.calls == 2
    assert [r["id"] for r in res_cur.records] == ["EV-1", "EV-2", "EV-3"]

    # 2. Buggy page-based API returning the last page forever -> stopped by duplicate digest guard!
    ex_buggy = CapturedExchange(
        exchange_id="pg-1",
        method="GET",
        url="https://api.example.com/posts?page=1",
        response_body=json.dumps({"posts": [{"id": "P-1"}, {"id": "P-2"}]}),
        mime_type="application/json",
    )
    fossil_pg = compile_fossil(
        [ex_buggy],
        name="posts-paged",
        goal="Fetch posts",
        samples=[{"id": "P-1"}],
    )

    class _InfiniteLastPageTransport:
        def __init__(self) -> None:
            self.calls = 0

        def send(self, **kwargs: Any) -> RawHttpResponse:
            self.calls += 1
            url = str(kwargs["url"])
            if "page=1" in url:
                payload = {"posts": [{"id": "P-1"}, {"id": "P-2"}]}
            else:
                # Server repeats page 2 forever even for page=3, 4, 5...
                payload = {"posts": [{"id": "P-3"}, {"id": "P-4"}]}
            return RawHttpResponse(
                200, url, {"Content-Type": "application/json"}, json.dumps(payload)
            )

    bug_tx = _InfiniteLastPageTransport()
    res_pg = run_fossil(fossil_pg, transport=bug_tx, max_pages=8)
    assert res_pg.ok
    # Fetched page 1, page 2, saw 0 new records on page 3 and stopped immediately (calls == 3 < 8)
    assert bug_tx.calls == 3
    assert [r["id"] for r in res_pg.records] == ["P-1", "P-2", "P-3", "P-4"]


def test_sample_free_learn_heuristic_and_llm_modes() -> None:
    ex_noise = CapturedExchange(
        exchange_id="n-1",
        method="GET",
        url="https://api.example.com/me",
        response_body=json.dumps({"user": "admin"}),
        mime_type="application/json",
    )
    ex_orders = CapturedExchange(
        exchange_id="o-1",
        method="GET",
        url="https://api.example.com/refunds",
        response_body=json.dumps(
            {
                "rows": [
                    {"order_sn": "SN-801", "pay_cents": 15800, "remark": "破损退货"},
                    {"order_sn": "SN-802", "pay_cents": 6600, "remark": "不想要了"},
                ]
            },
            ensure_ascii=False,
        ),
        mime_type="application/json",
    )

    # Mode A: $0-token bilingual heuristic
    fossil_h, meta_h = learn_fossil(
        [ex_noise, ex_orders],
        name="auto-refunds",
        goal="提取订单号、金额(元)和原因",
        use_llm=False,
    )
    assert meta_h["strategy"] == "heuristic_0token"
    assert meta_h["tokens_used"] == 0
    fields_h = {f.target_field: f for f in fossil_h.extraction.fields}
    assert fields_h["amount"].transform == "div_100"

    # Mode B: Pluggable LLM anchor synthesis
    def fake_llm(_sys: str, _usr: str) -> tuple[str, int]:
        return (
            json.dumps(
                {"sample": {"refund_id": "SN-801", "yuan": 158.0, "note": "破损退货"}},
                ensure_ascii=False,
            ),
            280,
        )

    fossil_llm, meta_llm = learn_fossil(
        [ex_noise, ex_orders],
        name="llm-refunds",
        goal="Extract refund_id, yuan, and note",
        llm_fn=fake_llm,
    )
    assert meta_llm["strategy"] == "llm_anchor"
    assert meta_llm["tokens_used"] == 280
    fields_llm = {f.target_field: f for f in fossil_llm.extraction.fields}
    assert fields_llm["yuan"].transform == "div_100"


def test_browser_loopback_safety_and_mcp_stdio_server(tmp_path: Path) -> None:
    cmd = build_browser_launch_cmd(
        "/usr/bin/chromium",
        port=9333,
        profile_dir=tmp_path / "prof",
        start_url="https://example.com",
        headless=True,
    )
    assert "--remote-debugging-address=127.0.0.1" in cmd
    assert "--remote-debugging-port=9333" in cmd
    assert cli_main(["browser", "--dry-run", "--port", "9333"]) == 0

    # Prepare a Fossil inside tmp_path for MCP server testing
    ex = CapturedExchange(
        exchange_id="m-1",
        method="GET",
        url="https://api.example.com/items",
        response_body=json.dumps({"items": [{"code": "A-1", "price": 19.9}]}),
        mime_type="application/json",
    )
    fossil = compile_fossil(
        [ex],
        name="catalog-items",
        goal="Fetch catalog items",
        samples=[{"code": "A-1", "price": 19.9}],
    )
    fossil.save(tmp_path / "catalog-items.fossil.json")

    class _McpFakeTransport:
        def send(self, **kwargs: Any) -> RawHttpResponse:
            return RawHttpResponse(
                200,
                str(kwargs["url"]),
                {"Content-Type": "application/json"},
                json.dumps(
                    {"items": [{"code": "A-1", "price": 19.9}, {"code": "A-2", "price": 29.9}]}
                ),
            )

    # Verify path traversal attempt is rejected safely
    traversal_resp = handle_mcp_message(
        {
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {"name": "run_fossil", "arguments": {"name": "../outside"}},
        },
        tmp_path,
        transport=_McpFakeTransport(),
    )
    assert traversal_resp is not None
    assert traversal_resp["result"]["isError"] is True

    # Run full stdio session (initialize -> notify -> tools/list -> list_fossils)
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05"},
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "list_fossils", "arguments": {}},
        },
    ]
    in_buf = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n")
    out_buf = io.StringIO()
    assert serve_mcp_stdio(tmp_path, stdin=in_buf, stdout=out_buf) == 0

    replies = [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]
    assert len(replies) == 3  # Notification produces no reply
    assert len(replies[1]["result"]["tools"]) == 2  # Constant 2-tool schema!
    listed = json.loads(replies[2]["result"]["content"][0]["text"])
    assert listed["fossils"][0]["name"] == "catalog-items"

    # Also test direct run_fossil tool execution via fake transport
    call_resp = handle_mcp_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "run_fossil", "arguments": {"name": "catalog-items"}},
        },
        tmp_path,
        transport=_McpFakeTransport(),
    )
    assert call_resp is not None
    assert call_resp["result"]["isError"] is False
    run_data = json.loads(call_resp["result"]["content"][0]["text"])
    assert run_data["count"] == 2


def test_ambiguity_guard_refuses_blind_guess_across_similar_money_fields() -> None:
    """When same-magnitude money fields tie without value overlap, refuse blind 0-token guess."""
    v1_orders = {
        "orders": [
            {"order_id": "ORD-11", "refund_amount": 120.5},
            {"order_id": "ORD-12", "refund_amount": 88.0},
        ]
    }
    ex = CapturedExchange(
        exchange_id="amb-1",
        method="GET",
        url="https://api.example.com/orders",
        response_body=json.dumps(v1_orders),
        mime_type="application/json",
    )
    fossil = compile_fossil(
        [ex],
        name="ambiguous-orders",
        goal="Extract order_id and refund amount",
        samples=[{"order_id": "ORD-11", "refund": 120.5}],
    )

    # Backend v2 introduces THREE indistinguishable same-scale money columns with opaque names
    v2_ambiguous = json.dumps(
        {
            "orders_v2": [
                {"order_id": "ORD-91", "fee_col_a": 110.0, "fee_col_b": 105.0, "fee_col_c": 99.0},
                {"order_id": "ORD-92", "fee_col_a": 210.0, "fee_col_b": 195.0, "fee_col_c": 180.0},
            ]
        }
    )
    outcome = heal_fossil_from_payload(fossil, raw_body=v2_ambiguous)
    assert not outcome.ok
    assert "ambiguous drift" in outcome.summary.lower()


def test_nested_split_row_html_and_isolated_python_standalone_export(
    tmp_path: Path,
) -> None:
    """Verify nested wrapper tables + HN split rows + `python -I` isolated HTML skill runner."""
    from webfossil.demo_target import DemoPortalServer

    hn_like_html = """
    <html><body>
      <table id="outer-layout">
        <tr><td>Header Nav</td></tr>
        <tr><td>
          <table class="itemlist">
            <tr class="athing" id="101">
              <td class="title"><span class="titleline">
                <a href="https://example.com/a">Post Alpha</a>
              </span></td>
            </tr>
            <tr>
              <td class="subtext">
                <span class="score" id="score_101">320 points</span>
                by <a href="user?id=alice">alice</a>
              </td>
            </tr>
            <tr class="spacer"></tr>
            <tr class="athing" id="102">
              <td class="title"><span class="titleline">
                <a href="https://example.com/b">Post Beta</a>
              </span></td>
            </tr>
            <tr>
              <td class="subtext">
                <span class="score" id="score_102">180 points</span>
                by <a href="user?id=bob">bob</a>
              </td>
            </tr>
          </table>
        </td></tr>
      </table>
    </body></html>
    """
    ex = CapturedExchange(
        exchange_id="hn-1",
        method="GET",
        url="https://news.example.com/",
        response_body=hn_like_html,
        mime_type="text/html",
    )
    fossil, _ = learn_fossil(
        [ex],
        name="hn-front",
        goal="提取标题、作者、评分和链接",
        use_llm=False,
    )
    fields = {f.target_field: f.source_rel_path for f in fossil.extraction.fields}
    assert set(fields.keys()) >= {"title", "user", "score", "url"}

    # Export classic HTML fossil targeting live local DemoPortalServer and execute with `python -I`!
    with DemoPortalServer() as portal:
        live_html_ex = CapturedExchange(
            exchange_id="live-h1",
            method="GET",
            url=f"{portal.base_url}/legacy/tickets",
            response_body=(
                '<ul class="ticket-board">'
                '<li class="ticket-card"><span class="ticket-id">TKT-701</span>'
                '<a class="ticket-title" href="/tickets/701">网关证书续期告警</a>'
                '<span class="ticket-owner">Alice</span></li>'
                '<li class="ticket-card"><span class="ticket-id">TKT-702</span>'
                '<a class="ticket-title" href="/tickets/702">日志归档分区扩容</a>'
                '<span class="ticket-owner">Bob</span></li></ul>'
            ),
            mime_type="text/html",
        )
        live_fossil = compile_fossil(
            [live_html_ex],
            name="isolated-html-tickets",
            goal="Extract tickets",
            samples=[{"id": "TKT-701", "title": "网关证书续期告警"}],
        )
        bundle = export_skill_bundle(live_fossil, tmp_path / "iso_skill")
        proc = subprocess.run(
            [sys.executable, "-I", str(bundle["script"])],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        parsed = json.loads(proc.stdout)
        assert parsed["ok"] is True
        assert parsed["count"] == 2
        assert parsed["records"][0]["id"] == "TKT-701"


def test_80_field_noisy_schema_selects_high_variance_top_level_columns() -> None:
    """Ensure `learn` picks `stargazers_count` & `html_url` over `score=1.0` & `avatar_url`."""
    noisy_items = [
        {
            "id": 1001,
            "name": "rea",
            "full_name": "morluto/rea",
            "owner": {"login": "morluto", "avatar_url": "https://avatars.example.com/1"},
            "html_url": "https://github.com/morluto/rea",
            "events_url": "https://api.github.com/repos/morluto/rea/events",
            "stargazers_count": 49800,
            "score": 1.0,
        },
        {
            "id": 1002,
            "name": "ECC",
            "full_name": "affaan-m/ECC",
            "owner": {"login": "affaan-m", "avatar_url": "https://avatars.example.com/2"},
            "html_url": "https://github.com/affaan-m/ECC",
            "events_url": "https://api.github.com/repos/affaan-m/ECC/events",
            "stargazers_count": 32200,
            "score": 1.0,
        },
    ]
    ex = CapturedExchange(
        exchange_id="gh80",
        method="GET",
        url="https://api.github.com/search/repositories",
        response_body=json.dumps({"items": noisy_items}),
        mime_type="application/json",
    )
    fossil, _ = learn_fossil(
        [ex],
        name="gh-search",
        goal="提取仓库名称、星标数和链接",
        use_llm=False,
    )
    by_target = {f.target_field: f.source_rel_path for f in fossil.extraction.fields}
    assert by_target["stars"] == "stargazers_count"
    assert by_target["url"] == "html_url"
